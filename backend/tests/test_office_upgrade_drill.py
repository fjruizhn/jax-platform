"""The upgrade rehearsal of the Office pair runs the migrators on a throwaway copy only (OP 531)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ops/virtualoffice/tests/office-upgrade-drill.py"
LAUNCHER = SCRIPT.with_suffix(".sh")
STEPS = ("previous", "target", "rollback")
# The migrator command line of the launcher (office-pair-exec.py), after its chdir.
MIGRATE_CODE = ("import runpy,sys;sys.path.insert(0,sys.argv[1]);"
                "runpy.run_module('office_db_migrate',run_name='__main__')")
# What the provisioner grants the migration principal (provision-db-runtime.sh).
PROVISIONER_PRIVILEGES = "SELECT, INSERT, UPDATE, DELETE, CREATE, DROP, ALTER, INDEX, TRIGGER, REFERENCES, CREATE VIEW"
HOST_SENTINEL = "valor-centinela-del-anfitrion-4d9a"
ENVIRONMENT = ("# the migration environment of the Office\n"
               "\n"
               "JAX_DB_HOST=127.0.0.1\n"
               "JAX_DB_PORT=3310\n"
               "JAX_DB_NAME=axioma_office\n"
               "JAX_DB_USER=officemigratedb\n"
               "JAX_DB_PASSWORD=CLAVE-DE-PRODUCCION-7b2e\n"
               "OFFICE_DEDICATED_DB=1\n"
               "OFFICE_DB_SERVER_ID=771\n"
               "OFFICE_DB_HOSTNAME=axioma-office-db\n"
               "OFFICE_MFA_POLICY=optional\n"
               "JAX_MIGRATE_DB_READINESS_ATTEMPTS=12\n"
               "JAX_MIGRATE_DB_READINESS_TIMEOUT_SECONDS=CENTINELA-ENTORNO-9c1f\n")
DUMP = b"CREATE TABLE t (i INT);\nINSERT INTO t VALUES (1);\n-- Dump completed on 2026-12-28 23:59:59\n"
# Handshake v10: three bytes of length, the sequence, 10, then the server version.
GREETING = b"\x61\x00\x00\x00\x0a12.3.3-MariaDB-ubu2404\x00" + b"\x00" * 71

# A docker stand-in.  Every invocation is logged with its argv and stdin; the
# answers come from docker-config.json, which the FakeDocker object rewrites
# whenever one of its public attributes changes.
FAKE_DOCKER = r'''#!__PYTHON__
"""Logged docker stand-in: every answer comes from docker-config.json."""
import json
import os
from pathlib import Path
import re
import sys

here = Path(__file__).resolve().parent
config = json.loads((here / "docker-config.json").read_text(encoding="utf-8"))
state_file = here / "docker-state.json"
state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
argv = sys.argv[1:]
stdin = sys.stdin.buffer.read() if "-i" in argv else b""
entry = {"argv": argv, "stdin": stdin.decode("utf-8", "replace")}
if argv[0] == "run":
    # What the host shows of the throwaway password's file when the container starts.
    entry["env_file"] = argv[argv.index("--env-file") + 1]
    entry["env_file_mode"] = os.stat(entry["env_file"]).st_mode & 0o777
    entry["env_file_text"] = Path(entry["env_file"]).read_text(encoding="utf-8")
with (here / "docker-calls.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps(entry) + "\n")


def leave(code, out=b"", err=b""):
    # What docker says on stderr for a subcommand, when the test asks for it.
    sys.stdout.buffer.write(out)
    sys.stderr.buffer.write(err + config["stderr"].get(command, "").encode())
    raise SystemExit(code)


command, *rest = argv
if command == "exec":
    if rest[0] != "-i" or rest[2:4] != ["sh", "-ec"]:
        leave(64, err=b"unexpected exec shape\n")
    script, sql = rest[4], stdin.decode("utf-8", "replace")
    if "--batch --skip-column-names" not in script:
        # The only command without the batch client is the import.
        if config["import_fails"]:
            leave(1, err=b"ERROR 1064 (42000) at line 3 in file: '<stdin>': near 'KABOOM'\n")
        leave(0)
    if sql.strip() == "SELECT 1":
        if config["ready"]:
            leave(0, b"1\n")
        leave(1, err=b"can't connect to server\n")
    if "CREATE USER" in sql:
        leave(0)
    leave(64, err=b"unexpected query\n")
if command == "run":
    # With run_leaks_env_file the stand-in does what docker does with a malformed
    # env line: it names the line, value included.
    leak = f"the env file says: {entry['env_file_text']}".encode() if config["run_leaks_env_file"] else b""
    leave(config["exits"].get("run", config["run_exit"]), b"0" * 64 + b"\n", leak)
if command == "rm":
    state["removed"] = rest[-1]
    state_file.write_text(json.dumps(state), encoding="utf-8")
    leave(config["exits"].get("rm", 0))
if command == "port":
    # Docker prints what was published for the container port it was asked about.
    leave(config["exits"].get("port", 0), f"127.0.0.1:{config['port']}\n".encode() if config["port"] else b"")
if command == "ps":
    # Docker prints the names its name filter selects; whatever exists is one of them.
    pattern = next(arg.split("=", 1)[1] for arg in rest if arg.startswith("name="))
    names = list(config["existing_containers"])
    if config["leftover_after_rm"] and "removed" in state:
        names.append(state["removed"])
    leave(config["exits"].get("ps", 0), "".join(f"{name}\n" for name in names if re.search(pattern, name)).encode())
leave(64, err=b"unexpected docker subcommand\n")
'''

# A runuser stand-in.  Each call writes its argv, its environment and its
# working directory to a log; then it writes one line to stderr and either
# exits as told or blocks until a signal reaches it, which it notes down.
FAKE_RUNUSER = r'''#!__PYTHON__
"""Logged runuser stand-in: it blocks or exits as runuser-config.json says."""
import json
import os
from pathlib import Path
import signal
import sys
import time

here = Path(__file__).resolve().parent
config = json.loads((here / "runuser-config.json").read_text(encoding="utf-8"))
log = here / "runuser-calls.jsonl"
calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def note(entry):
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry) + "\n")


# /proc, not os.environ: the interpreter itself adds LC_CTYPE when it coerces the locale.
started = Path("/proc/self/environ").read_bytes().decode("utf-8", "replace")
note({"argv": sys.argv[1:], "env": dict(pair.split("=", 1) for pair in started.split("\0") if "=" in pair),
      "cwd": os.getcwd()})
sys.stderr.write(config["stderr_line"])
sys.stderr.flush()
number = len(calls)
codes = config["exit_codes"]
if config["block_at"] == number:
    def terminated(signum, frame):
        note({"terminated": os.getpid()})
        raise SystemExit(143)
    signal.signal(signal.SIGTERM, terminated)
    note({"blocked": os.getpid()})
    time.sleep(600)
    raise SystemExit(99)
raise SystemExit(codes[number] if number < len(codes) else codes[-1])
'''


class FakeDocker:
    """Answers of the fake docker, steered through attributes; each change rewrites its config."""
    port = None
    run_exit = 0
    import_fails = False
    ready = True
    existing_containers = ()
    leftover_after_rm = False
    # What a subcommand prints on stderr, and the exit it takes instead of its own.
    stderr = {}
    exits = {}
    run_leaks_env_file = False

    def __init__(self, path: Path):
        self._path = path
        self._config = path.with_name("docker-config.json")
        self._calls = path.with_name("docker-calls.jsonl")
        self._state = path.with_name("docker-state.json")
        self._write()

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)
        if not name.startswith("_"):
            self._write()

    def _write(self):
        self._config.write_text(json.dumps({
            "port": self.port, "run_exit": self.run_exit, "import_fails": self.import_fails,
            "ready": self.ready, "existing_containers": list(self.existing_containers),
            "leftover_after_rm": self.leftover_after_rm,
            "stderr": self.stderr, "exits": self.exits, "run_leaks_env_file": self.run_leaks_env_file,
        }), encoding="utf-8")

    def install(self):
        self._path.write_text(FAKE_DOCKER.replace("__PYTHON__", sys.executable), encoding="utf-8")
        self._path.chmod(0o755)

    def forget(self):
        """Drop the log and the memory of removals, so that a case starts from nothing."""
        for path in (self._calls, self._state):
            path.unlink(missing_ok=True)

    def log(self) -> list[dict]:
        if not self._calls.exists():
            return []
        return [json.loads(line) for line in self._calls.read_text(encoding="utf-8").splitlines()]

    def calls(self) -> list[list[str]]:
        return [entry["argv"] for entry in self.log()]


class FakeRunuser:
    """Answers of the fake runuser: one exit code per call, and the call that blocks instead."""
    exit_codes = [0, 0, 0]
    block_at = None
    stderr_line = "migrator output\n"

    def __init__(self, path: Path):
        self._path = path
        self._config = path.with_name("runuser-config.json")
        self._calls = path.with_name("runuser-calls.jsonl")
        self._write()

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)
        if not name.startswith("_"):
            self._write()

    def _write(self):
        self._config.write_text(json.dumps({
            "exit_codes": self.exit_codes, "block_at": self.block_at, "stderr_line": self.stderr_line,
        }), encoding="utf-8")

    def install(self):
        self._path.write_text(FAKE_RUNUSER.replace("__PYTHON__", sys.executable), encoding="utf-8")
        self._path.chmod(0o755)

    def log(self) -> list[dict]:
        if not self._calls.exists():
            return []
        return [json.loads(line) for line in self._calls.read_text(encoding="utf-8").splitlines()]


class PublishedPort:
    """A stand-in for the port docker publishes on 127.0.0.1: every connection gets one greeting."""

    def __init__(self):
        self._socket = socket.socket()
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(8)
        self.port = self._socket.getsockname()[1]
        self.greeting = GREETING
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while True:
            try:
                connection, _ = self._socket.accept()
            except OSError:
                return  # closed
            with connection:
                try:
                    connection.sendall(self.greeting)
                except OSError:  # fail-soft: the probe closed early
                    pass

    def close(self):
        self._socket.close()


def release(path: Path, revision: str) -> Path:
    """A release directory as the pair installer lays it out."""
    backend = path / "jax-platform" / "backend"
    (backend / ".venv" / "bin").mkdir(parents=True)
    (backend / ".venv" / "bin" / "python").touch()
    (path / "jax" / "memory").mkdir(parents=True)
    (path / "pair-manifest.json").write_text(
        json.dumps({"jax_platform_revision": revision, "jax_revision": "c" * 40}), encoding="utf-8")
    return path


@pytest.fixture
def rig(tmp_path, monkeypatch):
    work = tmp_path / "work"
    (tmp_path / "bin").mkdir()
    work.mkdir()
    port = PublishedPort()
    docker = FakeDocker(tmp_path / "bin" / "docker")
    docker.port = port.port
    docker.install()
    runuser = FakeRunuser(tmp_path / "bin" / "runuser")
    runuser.install()
    spec = importlib.util.spec_from_file_location("office_upgrade_drill_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Only the stand-ins are on the PATH: neither docker nor runuser of the host can be reached.
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    # The temporary directory belongs to whoever runs the tests, not to root.  In this
    # process tempfile has cached its directory already; a process of its own reads the variable.
    monkeypatch.setattr(tempfile, "tempdir", str(work))
    monkeypatch.setenv("TMPDIR", str(work))
    monkeypatch.setenv("DRILL_HOST_SENTINEL", HOST_SENTINEL)
    monkeypatch.setattr(module.os, "geteuid", lambda: 0)
    releases = tmp_path / "releases"
    previous = release(releases / "previous", "a" * 40)
    target = release(releases / "target", "b" * 40)
    env_file = tmp_path / "migrate.env"
    env_file.write_text(ENVIRONMENT, encoding="utf-8")
    dump = tmp_path / "axioma_office.sql"
    dump.write_bytes(DUMP)
    yield SimpleNamespace(module=module, docker=docker, runuser=runuser, port=port, work=work,
                          previous=previous, target=target, env_file=env_file, dump=dump, args=lambda *extra: [
                              "--previous-release", str(previous), "--target-release", str(target),
                              "--dump", str(dump), "--migrate-env", str(env_file), *extra])
    port.close()


def line(forward: str, back: str, **steps) -> str:
    """The contract's line, in the contract's key order."""
    return json.dumps({"forward": forward, "rollback": back, "previous": "a" * 40, "target": "b" * 40,
                       "dump_sha256": hashlib.sha256(DUMP).hexdigest(),
                       "steps": {step: steps[step] for step in STEPS}}, separators=(",", ":")) + "\n"


def file_values(rig) -> dict[str, str]:
    return dict(line.split("=", 1) for line in ENVIRONMENT.splitlines() if line and not line.startswith("#"))


# What the migration environment holds and the drill must never print: its
# secrets, its principal, and the sentinel of the host.
UNPRINTABLE = ("CLAVE-DE-PRODUCCION-7b2e", "CENTINELA-ENTORNO-9c1f", "officemigratedb", HOST_SENTINEL)


def test_launcher_only_checks_root_and_docker_then_delegates():
    text = LAUNCHER.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "#!/bin/bash -p"
    assert subprocess.run(["/bin/bash", "-n", str(LAUNCHER)], capture_output=True).returncode == 0
    body = [line for line in text.splitlines()[1:] if line.strip() and not line.lstrip().startswith("#")]
    assert "set -euo pipefail" in body
    delegated = next(line for line in body if line.startswith("exec "))
    assert delegated == 'exec /usr/bin/python3 -I "$(dirname -- "$0")/office-upgrade-drill.py" "$@"'
    root_gate = next(number for number, line in enumerate(body) if "EUID" in line)
    docker_gate = next(number for number, line in enumerate(body) if "command -v docker" in line)
    assert root_gate < docker_gate < body.index(delegated)
    assert any("exit 2" in line for line in body[root_gate:docker_gate])
    assert any("exit 77" in line for line in body[docker_gate:body.index(delegated)])
    # Nothing beyond the two gates: no docker to run, nothing to write, nothing to stop.
    for line in body:
        assert not re.search(r"(?<![\w-])(docker (run|exec|rm|ps|pull)|systemctl|runuser|install |rm |mktemp)", line), line
    # Executed without root (or without docker when the tests run as root): one line, the gate's code.
    expected = (2, "drill refused: root required\n") if os.geteuid() != 0 else (77, "drill refused: docker is not in PATH\n")
    refused = subprocess.run([str(LAUNCHER), "--help"], env={"PATH": "/nonexistent"}, capture_output=True, text=True)
    assert (refused.returncode, refused.stdout, refused.stderr) == (expected[0], "", expected[1])


def test_happy_path_prints_the_contract_line_and_exits_zero(rig, capsys):
    assert rig.module.run(rig.args()) == 0
    out, err = capsys.readouterr()
    assert out == line("ok", "ok", previous="ok", target="ok", rollback="ok")
    # Each migrator's output reaches the drill's stderr under its step's label.
    assert err == "[previous] migrator output\n[target] migrator output\n[rollback] migrator output\n"


def test_container_runs_pull_never_on_loopback_with_a_private_env_file(rig):
    assert rig.module.run(rig.args()) == 0
    module = rig.module
    run, = [call for call in rig.docker.calls() if call[0] == "run"]
    value = lambda flag: run[run.index(flag) + 1]
    assert run[1:4] == ["-d", "--pull", "never"]
    assert value("--name") == f"axioma-office-drill-test-{os.getpid()}"
    assert value("--publish") == "127.0.0.1::3306"
    assert "0.0.0.0" not in " ".join(run) and not any(arg.startswith(("::", "[")) for arg in run)
    assert value("--tmpfs") == "/var/lib/mysql:rw,size=1g"
    assert value("--hostname") == module.HOSTNAME
    assert run[run.index(module.IMAGE) + 1:] == [*module.SERVER, f"--server-id={module.SERVER_ID}"]
    assert {"--env", "-e", "--network"}.isdisjoint(run)
    start, = [entry for entry in rig.docker.log() if entry["argv"][0] == "run"]
    assert Path(start["env_file"]).parent.parent == rig.work and start["env_file_mode"] == 0o600
    assert not Path(start["env_file"]).exists()
    written = dict(line.split("=", 1) for line in start["env_file_text"].splitlines())
    assert written["MARIADB_DATABASE"] == "axioma_office" and re.fullmatch(r"[0-9a-f]{64}", written["MARIADB_ROOT_PASSWORD"])
    # The root password goes into the container through that file alone.
    for entry in rig.docker.log():
        assert written["MARIADB_ROOT_PASSWORD"] not in " ".join(entry["argv"]) + entry["stdin"]


def test_each_migrator_runs_as_officemigrate_in_the_unit_order(rig):
    rig.module.run(rig.args())
    calls = rig.runuser.log()
    assert len(calls) == 3
    assert [Path(call["cwd"]) for call in calls] == [release / "jax-platform" / "backend"
                                                     for release in (rig.previous, rig.target, rig.previous)]
    for call, release in zip(calls, (rig.previous, rig.target, rig.previous)):
        backend = release / "jax-platform" / "backend"
        assert call["argv"] == ["-u", "officemigrate", "--", str(backend / ".venv" / "bin" / "python"),
                                "-I", "-B", "-c", MIGRATE_CODE, str(backend)]
    # That command line is the one the migration unit gets through the launcher.
    launcher = (ROOT / "ops/virtualoffice/office-pair-exec.py").read_text(encoding="utf-8")
    unit = (ROOT / "ops/virtualoffice/systemd/axioma-office-migrate.service").read_text(encoding="utf-8")
    assert "User=officemigrate" in unit and "ExecStart=/usr/bin/python3 -I -S /usr/local/libexec/axioma-office-pair-exec.py office-migrate" in unit
    for fragment in ("argv = [python,'-I','-B','-c',", f'"{MIGRATE_CODE}",', "str(backend)]",
                     "backend=release/'jax-platform'/'backend'; os.chdir(backend)",
                     "python=str(backend/'.venv/bin/python')", "os.execve(python,argv,child)"):
        assert fragment in launcher, fragment


def test_migrator_environment_redirects_six_keys_and_carries_nothing_of_the_host(rig):
    rig.module.run(rig.args())
    module = rig.module
    written = file_values(rig)
    port = f"127.0.0.1:{rig.port.port}"
    assert len(rig.runuser.log()) == 3
    for call, release in zip(rig.runuser.log(), (rig.previous, rig.target, rig.previous)):
        child = call["env"]
        assert set(child) == set(written) | {"PATH", "JAX_REPO_PATH"}
        unchanged = set(written) - {"JAX_DB_HOST", "JAX_DB_PORT", "JAX_DB_USER", "JAX_DB_PASSWORD",
                                    "OFFICE_DB_SERVER_ID", "OFFICE_DB_HOSTNAME"}
        assert {key: child[key] for key in unchanged} == {key: written[key] for key in unchanged}
        assert child["JAX_DB_HOST"] == "127.0.0.1" and f"{child['JAX_DB_HOST']}:{child['JAX_DB_PORT']}" == port
        assert child["JAX_DB_USER"] == module.DB_USER != written["JAX_DB_USER"]
        assert re.fullmatch(r"[0-9a-f]{64}", child["JAX_DB_PASSWORD"]) and child["JAX_DB_PASSWORD"] != written["JAX_DB_PASSWORD"]
        assert child["OFFICE_DB_SERVER_ID"] == module.SERVER_ID != written["OFFICE_DB_SERVER_ID"]
        assert child["OFFICE_DB_HOSTNAME"] == module.HOSTNAME != written["OFFICE_DB_HOSTNAME"]
        assert child["JAX_REPO_PATH"] == str(release / "jax") and child["PATH"] == "/usr/bin:/bin"
        assert "DRILL_HOST_SENTINEL" not in child
    # The migration environment is read under the launcher's rules, or refused by line number.
    refused = {
        "migration environment has a line without an assignment: line 2": "JAX_DB_NAME=axioma_office\nBROKEN\n",
        "migration environment has a key that is not a name: line 1": "1KEY=x\n",
        "migration environment assigns a key twice: line 2": "A=1\nA=2\n",
        "migration environment does not name the axioma_office database": "JAX_DB_NAME=jax_memory\n",
        "migration environment is empty": "\n# only a comment\n",
        f"the Office declares the drill server id {module.SERVER_ID} in the migration environment": ENVIRONMENT.replace(
            "OFFICE_DB_SERVER_ID=771", f"OFFICE_DB_SERVER_ID={module.SERVER_ID}"),
    }
    for message, text in refused.items():
        rig.env_file.write_text(text, encoding="utf-8")
        with pytest.raises(module.DrillError, match=re.escape(message)):
            module.environment(rig.env_file)


def test_migration_principal_gets_exactly_the_provisioner_privileges(rig):
    rig.module.run(rig.args())
    module = rig.module
    creation, = [entry["stdin"] for entry in rig.docker.log() if "CREATE USER" in entry["stdin"]]
    statements = [statement.strip() for statement in creation.strip().split(";")]
    assert statements[0] == f"CREATE USER '{module.DB_USER}'@'%' IDENTIFIED BY '{rig.runuser.log()[0]['env']['JAX_DB_PASSWORD']}'"
    assert statements[1] == f"GRANT USAGE ON *.* TO '{module.DB_USER}'@'%'"
    assert statements[2] == f"GRANT {PROVISIONER_PRIVILEGES} ON `axioma_office`.* TO '{module.DB_USER}'@'%'"
    # That is the list the provisioner grants; nothing wider.
    provisioner = (ROOT / "ops/migration/provision-db-runtime.sh").read_text(encoding="utf-8")
    assert f"printf 'GRANT {PROVISIONER_PRIVILEGES} ON `%s`.* TO %s@%s;\\n'" in provisioner
    assert '"GRANT USAGE ON *.* TO \'$MIGRATE_USER\'@\'$HOST\'"' in provisioner
    for wider in ("ALL", "SUPER", "GRANT OPTION", "WITH GRANT OPTION"):
        assert not re.search(rf"\b{wider}\b", creation)
    # The throwaway password reaches the server through stdin alone.
    for entry in rig.docker.log():
        assert rig.runuser.log()[0]["env"]["JAX_DB_PASSWORD"] not in " ".join(entry["argv"])


def test_failed_target_migrator_fails_the_drill_but_the_rollback_step_still_runs(rig, capsys):
    rig.runuser.exit_codes = [0, 1, 0]
    assert rig.module.run(rig.args()) == 3
    assert capsys.readouterr().out == line("failed", "ok", previous="ok", target="failed", rollback="ok")
    assert len(rig.runuser.log()) == 3


def test_failed_rollback_step_is_restore_required_with_a_zero_exit(rig, capsys):
    rig.runuser.exit_codes = [0, 0, 1]
    assert rig.module.run(rig.args()) == 0
    assert capsys.readouterr().out == line("ok", "restore_required", previous="ok", target="ok", rollback="failed")


def test_failed_previous_migrator_fails_the_drill(rig, capsys):
    rig.runuser.exit_codes = [1, 0, 0]
    assert rig.module.run(rig.args()) == 3
    assert capsys.readouterr().out == line("failed", "ok", previous="failed", target="ok", rollback="ok")


def test_refusals_before_the_first_migrator_leave_nothing_behind(rig, capsys, monkeypatch):
    def refused(cause: str) -> str:
        assert rig.module.run(rig.args()) == 1
        out, err = capsys.readouterr()
        assert out == "" and err.startswith("drill refused: ") and cause in err, err
        assert err.count("\n") == 1
        assert rig.runuser.log() == [] and list(rig.work.iterdir()) == []
        return err

    name = f"axioma-office-drill-test-{os.getpid()}"
    docker = rig.docker
    docker.forget()
    docker.existing_containers = ["axioma-office-drill-test-999-1"]
    # A drill container of another run: named, never removed here.
    refused("drill container of an earlier run is still present: axioma-office-drill-test-999-1; "
            "remove it with docker rm -f axioma-office-drill-test-999-1")
    assert docker.calls() == [["ps", "-a", "--filter", "name=axioma-office-drill-test-", "--format", "{{.Names}}"]]
    docker.existing_containers = ()
    # A dump that is absent, or cut before its closing marker.
    rig.dump.unlink()
    refused("dump cannot be read")
    rig.dump.write_bytes(b"CREATE TABLE t (i INT);\n")
    refused("dump is incomplete")
    rig.dump.write_bytes(DUMP)
    # A container that does not start.
    docker.forget()
    docker.run_exit = 125
    refused("container start: docker exited 125")
    assert ["rm", "-f", name] in docker.calls()
    # An import that fails names the server's error, never the dump.
    docker.forget()
    docker.run_exit = 0
    docker.import_fails = True
    refused("import: docker exited 1 (ERROR 1064 (42000) at line 3)")
    assert ["rm", "-f", name] in docker.calls()
    assert "KABOOM" not in capsys.readouterr().err
    # A server that never answers.
    docker.forget()
    docker.import_fails = False
    docker.ready = False
    monkeypatch.setattr(rig.module, "START_TIMEOUT", 0)
    # The timeout names the last cause, so that nobody has to look for it by hand.
    refused(f"{name} did not become ready within 0 seconds; last error: readiness of {name}: docker exited 1")
    assert ["rm", "-f", name] in docker.calls()
    # A published port that answers with something else.
    docker.forget()
    docker.ready = True
    rig.port.greeting = b"HTTP/1.1 400 Bad Request\r\n\r\n"
    refused("does not answer the MariaDB handshake")
    rig.port.greeting = GREETING


def test_a_failed_docker_call_names_its_cause_and_never_a_value(rig, capsys):
    name = f"axioma-office-drill-test-{os.getpid()}"
    docker = rig.docker
    # A docker that names the lines of the env file, as the real one does for a malformed line.
    docker.stderr = {"run": "docker: Error response from daemon: No such image: mariadb:12.3.3\n"
                            "See 'docker run --help'.\n"}
    docker.exits = {"run": 125}
    docker.run_leaks_env_file = True
    assert rig.module.run(rig.args()) == 1
    out, err = capsys.readouterr()
    start, = [entry for entry in docker.log() if entry["argv"][0] == "run"]
    password = dict(line.split("=", 1) for line in start["env_file_text"].splitlines())["MARIADB_ROOT_PASSWORD"]
    assert password not in err and "MARIADB_ROOT_PASSWORD=[hidden]" in err
    assert out == "" and err == (
        "drill refused: container start: docker exited 125 (the env file says: MARIADB_ROOT_PASSWORD=[hidden] "
        "MARIADB_DATABASE=axioma_office docker: Error response from daemon: No such image: mariadb:12.3.3 "
        "See 'docker run --help'.)\n")
    for value in UNPRINTABLE:
        assert value not in out + err, value
    assert rig.runuser.log() == [] and ["rm", "-f", name] in docker.calls() and list(rig.work.iterdir()) == []
    # The other subcommands that never see the dump say their cause too.
    docker.forget()
    docker.stderr = {"port": f"Error: No such container: {name}\n"}
    docker.exits = {"port": 1}
    assert rig.module.run(rig.args()) == 1
    out, err = capsys.readouterr()
    assert out == "" and err == f"drill refused: published port: docker exited 1 (Error: No such container: {name})\n"
    assert ["rm", "-f", name] in docker.calls() and list(rig.work.iterdir()) == []


# The redirections of `rig`, for a process of its own: the module under test,
# loaded with the fake docker and runuser, entered through the command line.
OWN_PROCESS = r'''
import importlib.util, sys
spec = importlib.util.spec_from_file_location("office_upgrade_drill_signal_test", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.os.geteuid = lambda: 0
sys.exit(module.run(sys.argv[2:]))
'''


def test_sigterm_with_a_blocked_migrator_removes_the_container_and_fails(rig):
    rig.runuser.block_at = 0
    process = subprocess.Popen([sys.executable, "-I", "-c", OWN_PROCESS, str(SCRIPT), *rig.args()],
                               env=dict(os.environ), start_new_session=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 30
        blocked = None
        while blocked is None:
            assert process.poll() is None, "the drill exited before its migrator blocked"
            assert time.monotonic() < deadline, "the drill never reached its migrator"
            blocked = next((entry["blocked"] for entry in rig.runuser.log() if "blocked" in entry), None)
            time.sleep(0.02)
        process.send_signal(signal.SIGTERM)
        out, err = process.communicate(timeout=30)
    finally:
        # The drill owns its own group; the blocked stand-in has one of its own.
        for group in (process.pid, blocked):
            if group is not None:
                try:
                    os.killpg(group, signal.SIGKILL)
                except ProcessLookupError:  # fail-soft: that process group was already gone
                    pass
        process.wait()
    assert process.returncode == 1
    assert out == b"" and b"drill refused: interrupted by SIGTERM\n" in err
    name = f"axioma-office-drill-test-{process.pid}"
    assert ["rm", "-f", name] in rig.docker.calls()
    assert ["ps", "-a", "--filter", f"name={name}", "--format", "{{.Names}}"] in rig.docker.calls()
    # The blocked migrator was ended by the drill, not left working on the copy.
    call, blocked_note, ended = rig.runuser.log()
    assert "argv" in call and blocked_note == {"blocked": blocked} and ended == {"terminated": blocked}
    assert list(rig.work.iterdir()) == []


def test_no_environment_value_is_printed_and_the_temporary_directory_is_gone(rig, capsys, monkeypatch):
    created = []
    real_mkdtemp = tempfile.mkdtemp

    def recording_mkdtemp(*args, **kwargs):
        created.append(real_mkdtemp(*args, **kwargs))
        return created[-1]

    monkeypatch.setattr(rig.module.tempfile, "mkdtemp", recording_mkdtemp)
    assert rig.module.run(rig.args()) == 0
    out, err = capsys.readouterr()
    # Not one value of the migration environment, nor of the host, is printed.
    for value in UNPRINTABLE:
        assert value not in out + err, value
    assert json.loads(out)["dump_sha256"] == hashlib.sha256(DUMP).hexdigest()
    assert len(created) == 1 and not any(Path(path).exists() for path in created)
    assert list(rig.work.iterdir()) == []
    # The same holds for a refusal: it names the line, never what the line says.
    rig.docker.forget()
    rig.env_file.write_text("JAX_DB_NAME=axioma_office\nOFFICE_MFA_POLICY=CENTINELA-ENTORNO-e511\nOFFICE_MFA_POLICY=x\n",
                            encoding="utf-8")
    assert rig.module.run(rig.args()) == 1
    out, err = capsys.readouterr()
    assert out == "" and err == "drill refused: migration environment assigns a key twice: line 3\n"
    assert rig.docker.calls() == [] and list(rig.work.iterdir()) == []
    # The same for a refusal that comes after the migrators: their output is relayed, nothing else is added.
    rig.env_file.write_text(ENVIRONMENT, encoding="utf-8")
    rig.docker.forget()
    rig.docker.leftover_after_rm = True
    assert rig.module.run(rig.args()) == 1
    out, err = capsys.readouterr()
    assert out == "" and err.splitlines()[-1] == (
        f"drill refused: container axioma-office-drill-test-{os.getpid()} is still present")
    for value in UNPRINTABLE:
        assert value not in out + err, value
    assert not any(Path(path).exists() for path in created) and list(rig.work.iterdir()) == []
