"""The Office database backup exists only once a restore of it has been proven (OP 531)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "ops/virtualoffice/office-db-backup.py"

# A docker stand-in.  Every invocation is logged with its argv and stdin; the
# answers come from docker-config.json, which the FakeDocker object rewrites
# whenever one of its public attributes changes.
FAKE_DOCKER = r'''#!__PYTHON__
"""Logged docker stand-in: every answer comes from docker-config.json."""
import json
from pathlib import Path
import sys

here = Path(__file__).resolve().parent
config = json.loads((here / "docker-config.json").read_text(encoding="utf-8"))
state_file = here / "docker-state.json"
state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {"live_counts": 0}
argv = sys.argv[1:]
stdin = sys.stdin.buffer.read() if "-i" in argv else b""
with (here / "docker-calls.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "stdin": stdin.decode("utf-8", "replace")}) + "\n")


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
        if config["import_fails"]:
            leave(1, err=b"ERROR 1064 (42000) at line 3 in file: '<stdin>': near 'KABOOM'\n")
        leave(0)
    if sql.strip() == "SELECT 1":
        leave(0, b"1\n")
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
    leave(0)
if command == "ps":
    # Docker prints the names the filter selects; a leftover container is one of them.
    name = next(arg.split("=", 1)[1].strip("^$") for arg in rest if arg.startswith("name="))
    leave(0, (name + "\n").encode() if config["leftover_after_rm"] else b"")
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
    leftover_after_rm = False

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
            "import_fails": self.import_fails, "leftover_after_rm": self.leftover_after_rm,
        }), encoding="utf-8")

    def install(self):
        self._path.write_text(FAKE_DOCKER.replace("__PYTHON__", sys.executable), encoding="utf-8")
        self._path.chmod(0o755)

    def calls(self) -> list[list[str]]:
        if not self._calls.exists():
            return []
        return [json.loads(line)["argv"] for line in self._calls.read_text(encoding="utf-8").splitlines()]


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
