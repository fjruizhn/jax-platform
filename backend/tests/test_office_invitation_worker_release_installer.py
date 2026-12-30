"""The real installer of the invitation worker release, run as root where it crosses to another user.

``ops/virtualoffice/install-invitation-worker-release.sh`` checks its inputs as
root and then runs pip as an unprivileged build user.  Root reads a path whatever
its mode, so what root checked says nothing about what that user will see: a
lock the operator passes may be unreadable to the build user, and pip is where
the refusal would come from, late.  No double of the installer shows that
crossing.  These tests run the real script, as root, with the privileges it uses.

Each test builds, without privileges, a wheel with the standard library alone, a
hashed lock in the layout pip-compile writes and a local origin.  One bash script
then runs as root inside a private mount namespace with a disposable directory
mounted over ``/opt``: the installer accepts no release path outside its two
production ones, and the real ``/opt`` must never be written.  The script stops
by itself, before the installer runs, unless the mount took (a marker file).
The build user is ``nobody``: it exists on every Linux host and its home is
``/nonexistent``, like ``jaxbuild``.  Everything the build user has to reach
lives under that mounted ``/opt`` and is named by its ``/opt`` path: the
ancestors of pytest's ``tmp_path`` are ``0700``, and no other user crosses them.

These tests fail, they never skip: a host without root (``sudo -n``), ``unshare``,
``runuser`` or ``git`` cannot say whether the installer's contract holds.
"""
from __future__ import annotations

import base64
import glob
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest


REPO = Path(__file__).resolve().parents[2]
INSTALLER = REPO / "ops" / "virtualoffice" / "install-invitation-worker-release.sh"
RELEASE = "/opt/axioma-office-dedicated-delivery"
RELEASE_NAME = "axioma-office-dedicated-delivery"
# Written into the disposable tree before it covers /opt: once /opt is that tree
# the marker is there, and on the real /opt it never is.
MARKER = ".jax-office-installer-test-root"
WHEEL = "office_worker_probe-1.0-py3-none-any.whl"
DIST_INFO = "office_worker_probe-1.0.dist-info"
CLEAN_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
# The interpreter the installer creates the venv with: the one running this suite, outside
# any virtual environment.
BASE_PYTHON = str(Path(getattr(sys, "_base_executable", sys.executable)).resolve())
# Temporary directories the installer names: its trusted clones and the tree a
# check extracts into.  Its exit trap removes both, whatever the exit.
CLONE_GLOBS = ("/var/tmp/axioma-office-worker-source.*", "/var/tmp/axioma-office-worker-check.*")
CHECK_PASSED = "invitation worker release check passed"
INSTALLED = "root-owned invitation worker release installed; verify readiness before enabling the timer"

# Runs as root inside a private mount namespace, fed through stdin.  Its
# environment is PATH and LANG alone, so the case arrives as arguments and the
# paths it shares with Python are spliced in by _root_script().
_ROOT_SCRIPT = r"""set -euo pipefail
umask 022
tree=$1 mode=$2 wheelhouse_mode=$3 revision=$4 installer=$5 prepared=$6 python=$7
fail() { echo "test setup failed: $*" >&2; exit 90; }
[[ $(id -u) == 0 ]] || fail 'not root'
# The interpreter that runs pytest builds the venv: it arrives as an argument, never through
# the environment, and a python3 on the minimal PATH may lack ensurepip.
[[ -n $python && -x $python ]] || fail 'no python3 interpreter to build the venv with'
install -d -o root -g root -m 0755 "$tree" "$tree/opt" "$tree/opt/repo"
: > "$tree/opt/@MARKER@"
install -d -o root -g root -m "$wheelhouse_mode" "$tree/opt/wheelhouse"
install -d -o root -g root -m 0700 "$tree/opt/private"
install -o root -g root -m 0644 "$prepared/wheel" "$tree/opt/wheelhouse/@WHEEL@"
install -o root -g root -m 0644 "$prepared/lock" "$tree/opt/private/worker-requirements.lock"
cp -r "$prepared/src" "$tree/opt/repo/src"
chown -R root:root "$tree/opt/repo"
git clone -q --bare "$tree/opt/repo/src" "$tree/opt/repo/origin.git"
mount --bind "$tree/opt" /opt
[[ -e /opt/@MARKER@ ]] || fail '/opt is not the tree of this test: the real /opt was not replaced'
arguments=()
if [[ $mode == check ]]; then arguments=(--check); fi
"$installer" "${arguments[@]}" --release @RELEASE@ --revision "$revision" --wheelhouse /opt/wheelhouse \
  --lock /opt/private/worker-requirements.lock --origin /opt/repo/origin.git --python "$python" --build-user nobody </dev/null && rc=0 || rc=$?
echo "rc=$rc"
exit "$rc"
"""


def _root_script() -> str:
    script = _ROOT_SCRIPT
    for token, value in (("@MARKER@", MARKER), ("@WHEEL@", WHEEL), ("@RELEASE@", RELEASE)):
        script = script.replace(token, value)
    return script


def _how_to_be_root() -> list[str]:
    """The prefix that makes a command root here; fails by name where nothing can."""
    for tool in ("unshare", "runuser", "git", "mount"):
        if shutil.which(tool) is None:
            pytest.fail(f"{tool} is not installed: the real installer cannot be run as root on this host")
    if os.geteuid() == 0:
        return []
    if shutil.which("sudo") is None or subprocess.run(["sudo", "-n", "true"], capture_output=True, check=False).returncode != 0:
        pytest.fail("the real installer runs as root and this user has no passwordless sudo: run the suite as root or grant sudo -n")
    return ["sudo", "-n"]


def _record_hash(body: bytes) -> str:
    """The hash column of a wheel RECORD: SHA-256 in urlsafe base64, unpadded."""
    return base64.urlsafe_b64encode(hashlib.sha256(body).digest()).rstrip(b"=").decode("ascii")


def _wheel_bytes() -> bytes:
    """A pure-Python wheel that carries one package, written with the standard library alone."""
    files = {
        "office_worker_probe/__init__.py": b"PROBE = 1\n",
        f"{DIST_INFO}/METADATA": b"Metadata-Version: 2.1\nName: office-worker-probe\nVersion: 1.0\n",
        f"{DIST_INFO}/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = "".join(f"{name},sha256={_record_hash(body)},{len(body)}\n" for name, body in files.items())
    files[f"{DIST_INFO}/RECORD"] = f"{record}{DIST_INFO}/RECORD,,\n".encode("ascii")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, body in files.items():
            entry = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, body)
    return buffer.getvalue()


def _lock(digest: str) -> bytes:
    """A one-pin hashed lock in the layout pip-compile writes: the pin continues into its hash line."""
    return f"office-worker-probe==1.0 \\\n    --hash=sha256:{digest}\n".encode("ascii")


def _git(*arguments: str, cwd: Path) -> str:
    done = subprocess.run(["git", *arguments], cwd=cwd, capture_output=True, text=True, check=False)
    assert done.returncode == 0, f"git {' '.join(arguments)} in {cwd} failed: {done.stderr}"
    return done.stdout


def _prepare(work: Path, *, archived_lock: bytes | None = None) -> SimpleNamespace:
    """The inputs of one case under ``work``, none of it needing root: a wheel, the lock the
    operator passes and a committed origin whose tree archives ``archived_lock`` (by default
    that same lock)."""
    prepared = work / "prepared"
    source = prepared / "src"
    wheel = _wheel_bytes()
    lock = _lock(hashlib.sha256(wheel).hexdigest())
    for directory in ("backend", "ops/virtualoffice"):
        (source / directory).mkdir(parents=True)
    (source / "backend" / "requirements.txt").write_text("office-worker-probe\n", encoding="utf-8")
    (source / "backend" / "constraints.txt").write_text("office-worker-probe==1.0\n", encoding="utf-8")
    (source / "ops" / "virtualoffice" / "worker-requirements.lock").write_bytes(archived_lock if archived_lock is not None else lock)
    (prepared / "wheel").write_bytes(wheel)
    (prepared / "lock").write_bytes(lock)
    _git("init", "-q", cwd=source)
    _git("add", "--", "backend/requirements.txt", "backend/constraints.txt", "ops/virtualoffice/worker-requirements.lock", cwd=source)
    _git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
         "commit", "-q", "-m", "fixture", cwd=source)
    return SimpleNamespace(prepared=prepared, revision=_git("rev-parse", "HEAD", cwd=source).strip(),
                           lock_digest=hashlib.sha256(lock).hexdigest())


@pytest.fixture
def case(tmp_path: Path, request: pytest.FixtureRequest) -> SimpleNamespace:
    """A fresh case per test: ``work`` is the test user's and ``tree`` the directory root will own,
    removed as root once the test is over."""
    root = _how_to_be_root()
    case_tree = tmp_path / "root"
    request.addfinalizer(lambda: subprocess.run([*root, "rm", "-rf", "--", str(case_tree)], capture_output=True, check=False))
    work = tmp_path / "work"
    work.mkdir()
    return SimpleNamespace(root=root, tree=case_tree, work=work)


def _install(case: SimpleNamespace, *, mode: str, wheelhouse_mode: str = "0755",
             archived_lock: bytes | None = None, revision: str | None = None) -> SimpleNamespace:
    """Run the real installer once on a fresh case; ``rc`` is the installer's own exit status."""
    prepared = _prepare(case.work, archived_lock=archived_lock)
    command = [*case.root, "env", "-i", f"PATH={CLEAN_PATH}", "LANG=C.UTF-8",
               "unshare", "--mount", "--propagation", "private", "bash", "-s", "--",
               str(case.tree), mode, wheelhouse_mode, revision or prepared.revision, str(INSTALLER), str(prepared.prepared),
               BASE_PYTHON]
    done = subprocess.run(command, input=_root_script(), capture_output=True, text=True, check=False, timeout=600,
                          env={"PATH": CLEAN_PATH})
    lines = done.stdout.splitlines()
    if not lines or not lines[-1].startswith("rc="):
        pytest.fail(f"the root script did not reach the installer (exit {done.returncode}):\n{done.stderr}\n{done.stdout}")
    return SimpleNamespace(prepared=prepared, rc=int(lines[-1].removeprefix("rc=")), stdout="\n".join(lines[:-1]), stderr=done.stderr)


def _release_written(case: SimpleNamespace) -> bool:
    return (case.tree / "opt" / RELEASE_NAME).exists()


def test_the_installer_builds_from_a_lock_the_build_user_cannot_reach(case: SimpleNamespace):
    # The operator's lock sits under a directory only root crosses: pip reads the copy the
    # installer extracts from the audited revision, never that one.
    result = _install(case, mode="install")
    assert result.rc == 0, result.stderr + result.stdout
    assert result.stdout.splitlines()[-1] == INSTALLED
    installed = case.tree / "opt" / RELEASE_NAME
    manifest = json.loads((installed / "release-manifest.json").read_text(encoding="utf-8"))
    assert manifest["source_revision"] == result.prepared.revision
    assert manifest["lock_sha256"] == result.prepared.lock_digest
    assert list(installed.glob("backend/.venv/lib/python*/site-packages/office_worker_probe/__init__.py"))
    assert stat.S_IMODE((case.tree / "opt" / "private").stat().st_mode) == 0o700


def test_check_passes_and_leaves_nothing(case: SimpleNamespace):
    before = [glob.glob(pattern) for pattern in CLONE_GLOBS]
    result = _install(case, mode="check")
    assert result.rc == 0, result.stderr + result.stdout
    assert result.stdout.splitlines() == [CHECK_PASSED]
    assert not _release_written(case)
    assert [glob.glob(pattern) for pattern in CLONE_GLOBS] == before


def test_check_refuses_a_wheelhouse_the_build_user_cannot_read(case: SimpleNamespace):
    result = _install(case, mode="check", wheelhouse_mode="0700")
    assert result.rc != 0
    assert "nobody" in result.stderr and "wheelhouse" in result.stderr
    assert not _release_written(case)


def test_check_refuses_a_revision_whose_archived_lock_is_not_the_given_one(case: SimpleNamespace):
    # The origin archives a lock whose hash names another wheel than the given lock does.
    result = _install(case, mode="check", archived_lock=_lock("f" * 64))
    assert result.rc != 0
    assert "wheelhouse lock is not the audited revision lock" in result.stderr
    assert not _release_written(case)


def test_check_refuses_a_revision_the_origin_does_not_serve(case: SimpleNamespace):
    absent = "0" * 40
    result = _install(case, mode="check", revision=absent)
    assert result.rc != 0
    assert absent in result.stderr
    assert not _release_written(case)
