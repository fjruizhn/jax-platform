"""The Office database backup exists only once a restore of it has been proven (OP 531)."""
from __future__ import annotations

from datetime import datetime, timezone
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "ops/virtualoffice/office-db-backup.py"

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
import time

here = Path(__file__).resolve().parent
config = json.loads((here / "docker-config.json").read_text(encoding="utf-8"))
state_file = here / "docker-state.json"
state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {"live_counts": 0}
argv = sys.argv[1:]
stdin = sys.stdin.buffer.read() if "-i" in argv else b""
entry = {"argv": argv, "stdin": stdin.decode("utf-8", "replace")}
if argv[0] == "run":
    # What the host shows of the throwaway password's file when the container starts.
    entry["env_file"] = argv[argv.index("--env-file") + 1]
    entry["env_file_mode"] = os.stat(entry["env_file"]).st_mode & 0o777
with (here / "docker-calls.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps(entry) + "\n")


def leave(code, out=b"", err=b""):
    sys.stdout.buffer.write(out)
    sys.stderr.buffer.write(err)
    raise SystemExit(code)


def save():
    state_file.write_text(json.dumps(state), encoding="utf-8")


def is_restore(container):
    return container.startswith("axioma-office-restore-test-")


command, *rest = argv
if command == "exec":
    if rest[0] != "-i" or rest[2:4] != ["sh", "-ec"]:
        leave(64, err=b"unexpected exec shape\n")
    container, script, sql = rest[1], rest[4], stdin.decode("utf-8", "replace")
    if "mariadb-dump" in script:
        leave(0, config["dump"].encode("latin-1"))
    if "--batch --skip-column-names" not in script:
        # The only command without the batch client is the import into the restore container.
        time.sleep(config["import_seconds"])
        if config["import_fails"]:
            leave(1, err=b"ERROR 1064 (42000) at line 3 in file: '<stdin>': near 'KABOOM'\n")
        leave(0)
    if sql.strip() == "SELECT 1":
        # What the server of a restore container answers while it is starting: nothing.
        if config["ready"]:
            leave(0, b"1\n")
        leave(1, err=b"can't connect to server\n")
    if "@@server_id" in sql:
        # The identity probe opens a backup run: the live counts start over.
        state["live_counts"] = 0
        save()
        leave(0, (config["server_id"] + "\n").encode())
    if "BASE TABLE" in sql:
        # Table listing: the first one of a run precedes the dump, the second follows it.
        if not is_restore(container):
            state["live_counts"] += 1
            save()
        counts = config["restored"] if is_restore(container) else (
            config["live_before"] if state["live_counts"] == 1 else config["live_after"])
        names = sorted(key[len("table:"):] for key in counts if key.startswith("table:"))
        leave(0, ("\n".join(names) + "\n").encode())
    if "COUNT(*)" in sql:
        # One number per statement: the tables in listed order, then routines and triggers.
        counts = config["restored"] if is_restore(container) else (
            config["live_before"] if state["live_counts"] == 1 else config["live_after"])
        rows = [counts[key] for key in sorted(counts) if key.startswith("table:")]
        leave(0, "".join(f"{count}\n" for count in rows + [counts["routines"], counts["triggers"]]).encode())
    leave(65, err=b"unexpected query\n")
if command == "run":
    leave(0, b"0" * 64 + b"\n")
if command == "rm":
    state["removed"] = rest[-1]
    save()
    leave(0)
if command == "ps":
    # Docker prints the names its name filter selects; whatever exists is one of them.
    pattern = next(arg.split("=", 1)[1] for arg in rest if arg.startswith("name="))
    names = list(config["existing_containers"])
    if config["leftover_after_rm"] and "removed" in state:
        names.append(state["removed"])
    leave(0, "".join(f"{name}\n" for name in names if re.search(pattern, name)).encode())
leave(64, err=b"unexpected docker subcommand\n")
'''


class FakeDocker:
    """Answers of the fake docker, steered through attributes; each change rewrites its config."""

    dump_bytes = (b"INSERT INTO jax_users VALUES (1,'$2b$12$" + b"a" * 53 + b"');\n"
                  b"-- Dump completed on 2026-12-28 23:59:59\n")
    live_before = {"table:jax_users": 5, "table:facts": 10, "routines": 7, "triggers": 54}
    live_after = live_before
    restored = live_before
    server_id = "771"
    import_fails = False
    import_seconds = 0
    leftover_after_rm = False
    existing_containers = ()
    ready = True

    def __init__(self, path: Path):
        self._path = path
        self._config = path.with_name("docker-config.json")
        self._calls = path.with_name("docker-calls.jsonl")
        self._write()

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)
        if not name.startswith("_"):
            self._write()

    def _write(self):
        self._config.write_text(json.dumps({
            "dump": self.dump_bytes.decode("latin-1"), "live_before": self.live_before,
            "live_after": self.live_after, "restored": self.restored, "server_id": self.server_id,
            "import_fails": self.import_fails, "import_seconds": self.import_seconds,
            "leftover_after_rm": self.leftover_after_rm, "existing_containers": list(self.existing_containers),
            "ready": self.ready,
        }), encoding="utf-8")

    def install(self):
        self._path.write_text(FAKE_DOCKER.replace("__PYTHON__", sys.executable), encoding="utf-8")
        self._path.chmod(0o755)

    def log(self) -> list[dict]:
        if not self._calls.exists():
            return []
        return [json.loads(line) for line in self._calls.read_text(encoding="utf-8").splitlines()]

    def calls(self) -> list[list[str]]:
        return [entry["argv"] for entry in self.log()]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    fake = FakeDocker(tmp_path / "bin" / "docker")
    fake.install()
    spec = importlib.util.spec_from_file_location("office_db_backup_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    compose_env = tmp_path / "compose.env"
    compose_env.write_text("OFFICE_DB_SERVER_ID=771\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    out.chmod(0o700)
    # The temporary directory belongs to whoever runs the tests, not to root.
    monkeypatch.setattr(module, "DOCKER", str(tmp_path / "bin" / "docker"))
    monkeypatch.setattr(module, "COMPOSE_ENV", compose_env)
    monkeypatch.setattr(module, "OWNER", (os.getuid(), os.getgid()))
    monkeypatch.setattr(module.os, "geteuid", lambda: 0)
    return SimpleNamespace(module=module, fake=fake, out=out.resolve())


def test_dump_command_never_puts_the_password_in_argv(rig):
    rig.module.dump(rig.module.CONTAINER)
    command = " ".join(rig.fake.calls()[0])
    assert "mariadb-dump" in command and "-uroot" in command
    assert "/run/secrets/office_mariadb_root_password" in command
    assert "--password" not in command and " -p" not in command


def test_redaction_leaves_no_bcrypt_hash(rig):
    m = rig.module
    data = b"a $2b$12$" + b"a" * 53 + b" b $2y$31$" + b"." * 53 + b" c $2a$04$" + b"/" * 53
    clean, remaining = m.redact(data)
    assert remaining == 0 and m.HASH.search(clean) is None and clean.count(m.REDACTED) == 3


def test_truncated_dump_is_refused(rig):
    rig.fake.dump_bytes = b"CREATE TABLE t (i INT);\n"
    with pytest.raises(rig.module.BackupError, match="dump is incomplete"):
        rig.module.main(["--output-dir", str(rig.out)])
    assert list(rig.out.iterdir()) == []


def test_hash_that_survives_redaction_fails_closed(rig, monkeypatch):
    monkeypatch.setattr(rig.module, "redact", lambda data: (data, 1))
    with pytest.raises(rig.module.BackupError, match="password hash was not redacted"):
        rig.module.main(["--output-dir", str(rig.out)])
    assert list(rig.out.iterdir()) == []


def test_restore_requires_every_count_within_live_bounds(rig):
    rig.fake.live_before = {"table:jax_users": 5, "table:facts": 10, "routines": 7, "triggers": 54}
    rig.fake.live_after = {"table:jax_users": 6, "table:facts": 10, "routines": 7, "triggers": 54}
    rig.fake.restored = {"table:jax_users": 4, "table:facts": 10, "routines": 7, "triggers": 54}
    with pytest.raises(rig.module.BackupError, match="table:jax_users"):
        rig.module.main(["--output-dir", str(rig.out)])
    rig.fake.restored = {"table:jax_users": 5, "table:facts": 10, "routines": 7, "triggers": 54}
    assert rig.module.main(["--output-dir", str(rig.out)]) == 0


def test_restore_container_is_removed_even_when_import_fails(rig):
    rig.fake.import_fails = True
    with pytest.raises(rig.module.BackupError, match="restore test failed"):
        rig.module.restore_test(b"-- Dump completed on x\n")
    assert any("rm" in c and "-f" in c for c in rig.fake.calls())


def test_restore_test_that_never_gets_ready_names_its_last_error(rig, monkeypatch):
    # A timeout without the last cause sent the operator to look for it by hand.
    rig.fake.ready = False
    monkeypatch.setattr(rig.module, "START_TIMEOUT", 0)
    with pytest.raises(rig.module.BackupError, match=r"restore test failed: axioma-office-restore-test-\d+-\d+ did not become ready within 0 seconds; "
                                                     r"last error: restore test failed \(query on axioma-office-restore-test-\d+-\d+\): docker exited 1$"):
        rig.module.restore_test(b"-- Dump completed on x\n")
    assert any("rm" in c and "-f" in c for c in rig.fake.calls())


def test_server_identity_mismatch_is_refused(rig):
    rig.fake.server_id = "772"
    with pytest.raises(rig.module.BackupError, match="server identity differs"):
        rig.module.main(["--output-dir", str(rig.out)])
    assert list(rig.out.iterdir()) == []


def test_restore_container_leftover_is_reported(rig):
    rig.fake.leftover_after_rm = True
    with pytest.raises(rig.module.BackupError, match="axioma-office-restore-test-"):
        rig.module.restore_test(b"-- Dump completed on x\n")


def test_receipt_is_json_with_sha256(rig, capsys):
    rig.fake.live_before = rig.fake.live_after = rig.fake.restored = {"table:jax_users": 5, "routines": 7, "triggers": 54}
    assert rig.module.main(["--output-dir", str(rig.out)]) == 0
    receipt = json.loads((rig.out / "receipt.json").read_text(encoding="utf-8"))
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == receipt
    assert receipt["restore_test"] == "ok" and receipt["server_id"] == 771
    assert receipt["sha256"] == hashlib.sha256(Path(receipt["dump"]).read_bytes()).hexdigest()
    assert Path(receipt["dump"]).stat().st_mode & 0o777 == 0o600


def test_failed_publication_leaves_the_output_dir_untouched(rig, monkeypatch, capsys):
    real_fsync, real_link = os.fsync, os.link
    fsyncs = []

    def no_space_on_the_sidecar_fsync(fd):
        fsyncs.append(fd)
        if len(fsyncs) == 2:
            raise OSError(errno.ENOSPC, "No space left on device")
        real_fsync(fd)

    def no_space_on_the_sidecar_link(source, destination, **options):
        if str(destination).endswith(".sha256"):
            raise OSError(errno.ENOSPC, "No space left on device")
        real_link(source, destination, **options)

    # Each way the sidecar can fail, twice: write() on its own, and the whole
    # run through the command line.  Neither may leave anything behind.
    # The dump is complete on disk and the sidecar cannot be written: nothing may land.
    # Then the dump has landed under its final name and the sidecar cannot: the dump must go too.
    original = {"fsync": os.fsync, "link": os.link}
    moment = datetime(2026, 12, 28, 23, 59, 59, tzinfo=timezone.utc)
    statuses, leftovers = [], []
    for attribute, broken in (("fsync", no_space_on_the_sidecar_fsync), ("link", no_space_on_the_sidecar_link)):
        monkeypatch.setattr(rig.module.os, attribute, broken)
        with pytest.raises(rig.module.BackupError, match="No space left on device"):
            rig.module.write(b"-- Dump completed on x\n", rig.out, moment)
        assert [path.name for path in rig.out.iterdir()] == []
        fsyncs.clear()
        statuses.append(rig.module.run(["--output-dir", str(rig.out)]))
        leftovers.append([path.name for path in rig.out.iterdir()])
        monkeypatch.setattr(rig.module.os, attribute, original[attribute])
    lines = capsys.readouterr().err.splitlines()
    assert statuses == [1, 1]
    assert [line.startswith("office backup refused:") for line in lines] == [True, True]
    assert leftovers == [[], []]


def test_unexpected_error_is_a_refusal_without_traceback(rig, monkeypatch, capsys):
    real_publish = rig.module.publish

    def publish_until_the_receipt(output_dir, name, payload):
        # The dump and its sidecar have landed by the time the receipt is
        # written, so an empty output directory afterwards means the cleanup ran.
        if name == "receipt.json":
            raise RuntimeError("secreto")
        real_publish(output_dir, name, payload)

    monkeypatch.setattr(rig.module, "publish", publish_until_the_receipt)
    assert rig.module.run(["--output-dir", str(rig.out)]) == 1
    err = capsys.readouterr().err
    assert "office backup refused: unexpected error (RuntimeError)" in err
    assert "secreto" not in err and "Traceback" not in err
    assert list(rig.out.iterdir()) == []


def test_restore_test_refuses_while_a_leftover_container_exists(rig):
    rig.fake.existing_containers = ["axioma-office-restore-test-999-1"]
    with pytest.raises(rig.module.BackupError, match="axioma-office-restore-test-999-1") as refusal:
        rig.module.restore_test(b"-- Dump completed on x\n")
    assert "docker rm -f axioma-office-restore-test-999-1" in str(refusal.value)
    assert [call[0] for call in rig.fake.calls()] == ["ps"]


# The redirections of `rig`, for a process of its own: the script under test,
# loaded with the fake docker and the temporary files, entered through the
# command line.
OWN_PROCESS = r'''
import importlib.util, os, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("office_db_backup_signal_test", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.DOCKER, module.COMPOSE_ENV = sys.argv[2], Path(sys.argv[3])
module.OWNER = (os.getuid(), os.getgid())
module.os.geteuid = lambda: 0
sys.exit(module.run(["--output-dir", sys.argv[4]]))
'''


def test_sigterm_during_the_restore_test_still_removes_the_container(rig, tmp_path):
    rig.fake.import_seconds = 60
    process = subprocess.Popen(
        [sys.executable, "-I", "-c", OWN_PROCESS, str(SCRIPT), rig.module.DOCKER,
         str(rig.module.COMPOSE_ENV), str(rig.out)],
        env={**os.environ, "TMPDIR": str(tmp_path)}, start_new_session=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 30
        importing = None
        while importing is None:
            assert process.poll() is None, "the backup exited before it reached the import"
            assert time.monotonic() < deadline, "the backup never reached the import"
            importing = next((call[2] for call in rig.fake.calls()
                              if len(call) == 6 and call[5] == rig.module.RESTORE_IMPORT), None)
            time.sleep(0.02)
        process.send_signal(signal.SIGTERM)
        _, err = process.communicate(timeout=30)
    finally:
        # The sleeping fake docker belongs to that process group.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:  # fail-soft: that process group was already gone
            pass
        process.wait()
    assert process.returncode != 0
    calls = rig.fake.calls()
    assert ["rm", "-f", importing] in calls
    assert ["ps", "-a", "--filter", f"name={importing}", "--format", "{{.Names}}"] in calls
    assert b"office backup refused: interrupted by SIGTERM" in err
    assert list(tmp_path.glob("office-backup-restore-*")) == []
    assert list(rig.out.iterdir()) == []


def test_restore_test_password_never_reaches_argv(rig, monkeypatch):
    created = []
    real_mkdtemp = tempfile.mkdtemp

    def recording_mkdtemp(*args, **kwargs):
        created.append(real_mkdtemp(*args, **kwargs))
        return created[-1]

    monkeypatch.setattr(rig.module.tempfile, "mkdtemp", recording_mkdtemp)
    assert rig.module.restore_test(b"-- Dump completed on x\n") == rig.fake.restored
    rig.fake.import_fails = True
    with pytest.raises(rig.module.BackupError, match="restore test failed"):
        rig.module.restore_test(b"-- Dump completed on x\n")
    # The staging directory of each call, the one that held the password file, is gone.
    assert len(created) == 2 and not any(Path(path).exists() for path in created)
    for call in rig.fake.calls():
        assert not {"-e", "--env"} & set(call)
        assert not any(element.startswith("MARIADB_ROOT_PASSWORD=") for element in call)
    starts = [entry for entry in rig.fake.log() if entry["argv"][0] == "run"]
    assert [Path(entry["env_file"]).parent for entry in starts] == [Path(path) for path in created]
    assert [entry["env_file_mode"] for entry in starts] == [0o600, 0o600]
