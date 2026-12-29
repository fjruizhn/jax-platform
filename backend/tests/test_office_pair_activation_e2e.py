"""Root-temporary exercise of the Office pair activator: journal, resume, rollback.

Every fake records its calls.  Nothing is written outside a disposable tree
under /tmp, and one test proves it with a read-only photo of the real Office
taken before and after.  OP 531.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest


REPO = Path(__file__).resolve().parents[2]
ACTIVATOR = REPO / "ops" / "virtualoffice" / "activate-office-pair-release.sh"
SEP = "\x1f"
CLEAN_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
# Real entries the activator could touch: photo of them is read-only.
PHOTO_DIRS = ("/opt/axioma-office-pair", "/etc/axioma-office", "/srv/jax-data/respaldo-oficina")
PHOTO_PATTERNS = ("/usr/local/libexec/axioma-office-*", "/opt/axioma-office-dedicated-delivery*",
                  "/etc/systemd/system/axioma-office-*")
REAL_SELECTION = Path("/etc/axioma-office/platform-pair-selection.json")
REAL_CURRENT = Path("/opt/axioma-office-pair/current")

# The real attestor refuses every tree under /tmp; this one checks only the two
# revisions the activator passes, which is all the activator relies on.
ATTESTOR = """#!/usr/bin/python3
import json, sys
from pathlib import Path
try:
    manifest = json.loads((Path(sys.argv[1]) / "pair-manifest.json").read_text(encoding="utf-8"))
    matched = sys.argv[2:4] == [manifest["jax_platform_revision"], manifest["jax_revision"]]
except (OSError, ValueError, KeyError):
    matched = False
sys.exit(0 if matched else 1)
"""


def _record(name: str) -> str:
    """Head of every fake: log the call and the environment it was started with."""
    return (
        "#!/bin/bash\n"
        "# Test fake: records the call and the environment it was started with.\n"
        "umask 022\n"
        "printf '%s\\037' \"$0\" \"$@\" >> \"$JAX_OFFICE_PAIR_TEST_CALLS\"; printf '\\n' >> \"$JAX_OFFICE_PAIR_TEST_CALLS\"\n"
        "printf '" + name + "\\t%s\\t%s\\t%s\\t%s\\n' \"${LD_PRELOAD:-}\" \"${PYTHONPATH:-}\" \"${BASH_ENV:-}\" \"${PATH:-}\""
        " >> \"$JAX_OFFICE_PAIR_TEST_ENVLOG\"\n"
    )


# Like the real manager: a stop clears the active state, a failed unit keeps its
# failed state and result until reset-failed, and the API answers with the PID
# of a process started from the selected release.
FAKE_SYSTEMCTL = _record("systemctl") + r"""state=$JAX_OFFICE_PAIR_TEST_STATE
unit_state() {
  if [[ -f $state/$1.active ]]; then echo active
  elif [[ -f $state/$1.activating ]]; then echo activating
  elif [[ -f $state/$1.failed ]]; then echo failed
  else echo inactive; fi
}
backend_pid() {
  if [[ -f $state/backend.pid ]] && kill -0 "$(cat "$state/backend.pid")" 2>/dev/null; then cat "$state/backend.pid"; else echo 0; fi
}
[[ $# -ge 1 ]] || exit 2
cmd=$1
case $cmd in
  show)
    property= unit=
    shift
    for argument in "$@"; do
      case $argument in
        --value) ;;
        --property=*) property=${argument#--property=} ;;
        *) unit=$argument ;;
      esac
    done
    [[ $property && $unit ]] || { echo "fake: incomplete show: $*" >&2; exit 2; }
    # With SWITCH_PID the answering process changes right after the first probe.
    if [[ ${JAX_OFFICE_PAIR_TEST_SWITCH_PID:-} == 1 && $unit == axioma-office-backend.service && -f $state/probes && ! -f $state/switched ]]; then
      env JAX_REPO_PATH=other sleep 10 >/dev/null 2>&1 &
      echo $! > "$state/backend.pid"
      : > "$state/switched"
    fi
    current=$(unit_state "$unit")
    case $current in
      active|activating) substate=running; result=success ;;
      failed) substate=failed; result=exit-code ;;
      *) substate=dead; result=success ;;
    esac
    [[ $unit == *.timer && $current == active ]] && substate=waiting
    [[ $unit == axioma-office-migrate.service && $current == active ]] && substate=exited
    case $property in
      ActiveState) echo "$current" ;;
      SubState) echo "$substate" ;;
      MainPID) if [[ $unit == axioma-office-backend.service ]]; then backend_pid; else echo 0; fi ;;
      Result) echo "$result" ;;
      *) echo "fake: unexpected property $property" >&2; exit 2 ;;
    esac ;;
  stop)
    unit=$2
    if [[ ${JAX_OFFICE_PAIR_TEST_STOP_REFUSED:-} == "$unit" ]]; then echo "simulated stop refusal: $unit" >&2; exit 1; fi
    if [[ $unit == axioma-office-backend.service ]]; then
      if [[ -f $state/backend.pid ]]; then kill "$(cat "$state/backend.pid")" 2>/dev/null; fi
      rm -f "$state/backend.pid"
    fi
    rm -f "$state/$unit.active" "$state/$unit.activating" ;;
  reset-failed)
    rm -f "$state/$2.failed" ;;
  start)
    unit=$2
    case $unit in
      axioma-office-migrate.service)
        if [[ ${JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS:-} == 1 ]]; then
          echo 'simulated migration failure' >&2
          rm -f "$state/$unit.active"
          : > "$state/$unit.failed"
          exit 1
        fi
        rm -f "$state/$unit.failed"
        : > "$state/$unit.active" ;;
      axioma-office-backend.service)
        release=$(/usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["release"])' "$JAX_OFFICE_PAIR_TEST_SELECTION")
        env JAX_REPO_PATH="$release/jax" sleep 10 >/dev/null 2>&1 &
        echo $! > "$state/backend.pid"
        : > "$state/$unit.active" ;;
      *) : > "$state/$unit.active" ;;
    esac ;;
  enable)
    if [[ ${2:-} == --now ]]; then : > "$state/$3.active"; fi ;;
  disable)
    if [[ ${2:-} == --now ]]; then rm -f "$state/$3.active"; fi ;;
esac
exit 0
"""

# Prints the HTTP code like the probe the activator must send; any other
# invocation is a contract break and fails the activation.
FAKE_HEALTH = _record("health") + r"""[[ $# -eq 8 && $1 == --silent && $2 == --output && $3 == /dev/null && $4 == --write-out && $5 == %{http_code} && $6 == --max-time && $7 == 1 ]] || {
  echo "fake health: unexpected probe: $*" >&2
  exit 9
}
: > "$JAX_OFFICE_PAIR_TEST_STATE/probes"
if [[ ${JAX_OFFICE_PAIR_TEST_HEALTH_DOWN:-} == 1 ]]; then echo 000; exit 0; fi
case $8 in
  */api/apariencia) echo 200 ;;
  */api/virtual-office/session) echo 401 ;;
  *) echo 000 ;;
esac
"""

FAKE_PROVISIONER = _record("provisioner") + r"""if [[ ${JAX_OFFICE_PAIR_TEST_PROVISION_FAILS:-} == 1 ]]; then
  echo 'simulated provisioner failure' >&2
  exit 1
fi
"""

FAKE_BACKUP = _record("backup") + r"""[[ $1 == --output-dir && $# -eq 2 ]] || { echo "fake backup: unexpected arguments: $*" >&2; exit 9; }
if [[ ${JAX_OFFICE_PAIR_TEST_BACKUP_FAILS:-} == 1 ]]; then
  echo 'office backup refused: simulated' >&2
  exit 1
fi
printf 'CREATE TABLE t (i INT);\n-- Dump completed on simulated\n' > "$2/axioma_office-simulated.sql"
printf '{"restore_test":"ok"}\n' > "$2/receipt.json"
printf '%s\n' '{"dump":"axioma_office-simulated.sql","restore_test":"ok"}'
"""

# Stages the reviewed release under releases like the real installer does.
FAKE_PAIR_INSTALL = _record("pair-install") + r"""[[ " $* " == *" --stage-only "* ]] || { echo "fake pair installer: expected --stage-only" >&2; exit 9; }
source= platform= jax=
while [[ $# -gt 0 ]]; do
  case $1 in
    --source-release) source=$2 ;;
    --expected-platform-sha) platform=$2 ;;
    --expected-jax-sha) jax=$2 ;;
  esac
  shift
done
if [[ ${JAX_OFFICE_PAIR_TEST_PAIR_INSTALL_FAILS:-} == 1 ]]; then
  # What the real installer prints: the refusal and, as its chained cause, the attestor's line.
  echo 'RuntimeError: staged pair differs from reviewed release' >&2
  echo 'The above exception was the direct cause of the following exception:' >&2
  echo 'pair artifact readiness: unsafe node' >&2
  exit 1
fi
target=$JAX_OFFICE_PAIR_TEST_ROOT/releases/$platform-$jax
if [[ -e $target ]]; then echo "Office pair already staged $target"; exit 0; fi
stage=$(mktemp -d "$JAX_OFFICE_PAIR_TEST_ROOT/releases/.office-pair.XXXXXXXX")
if ! { cp -r "$source/." "$stage/" && mv -T "$stage" "$target"; }; then rm -rf "$stage"; exit 1; fi
echo "Office pair staged $target"
"""

# Replaces the helpers inside the test root the way the upgrade phase does:
# the previous ones change and the two new files appear.
FAKE_BASE_INSTALL = _record("base-install") + r"""[[ $1 == --source && $3 == --revision && $5 == --phase && $6 == upgrade && $# -eq 6 ]] || { echo "fake base installer: unexpected arguments: $*" >&2; exit 9; }
if [[ ${JAX_OFFICE_PAIR_TEST_BASE_INSTALL_FAILS:-} == 1 ]]; then
  echo 'simulated base install failure' >&2
  exit 1
fi
helpers=$JAX_OFFICE_PAIR_TEST_ROOT/usr-local-libexec
units=$JAX_OFFICE_PAIR_TEST_ROOT/systemd-system
echo "upgraded by $4" > "$helpers/axioma-office-pair-exec.py"
echo "upgraded by $4" > "$helpers/axioma-office-db-runtime/provision-db-runtime.sh"
echo "new in $4" > "$helpers/axioma-office-pair-activate"
echo "new in $4" > "$helpers/axioma-office-db-backup"
printf '# upgraded by %s\n' "$4" >> "$units/axioma-office-migrate.service"
"""

FAKE_WORKER_RELEASE = _record("worker-release") + r"""[[ $1 == --release && $3 == --revision && $5 == --wheelhouse && $7 == --lock && $# -eq 8 ]] || { echo "fake worker installer: unexpected arguments: $*" >&2; exit 9; }
if [[ ${JAX_OFFICE_PAIR_TEST_WORKER_FAILS:-} == release ]]; then echo 'simulated worker installer failure' >&2; exit 1; fi
# The real installer sets the previous release aside and publishes a manifest naming the revision.
mv -T "$2" "$2.previous.$(date +%s)"
mkdir -p "$2"
printf '{"source_revision":"%s"}\n' "$4" > "$2/release-manifest.json"
"""

# Like the real one, the delivery units are replaced before its final gate runs.
FAKE_WORKER_RUNTIME = _record("worker-runtime") + r"""[[ $1 == --source && $3 == --revision && $# -eq 4 ]] || { echo "fake runtime installer: unexpected arguments: $*" >&2; exit 9; }
printf '# delivery units of %s\n' "$4" >> "$JAX_OFFICE_PAIR_TEST_ROOT/systemd-system/axioma-office-delivery.timer"
if [[ ${JAX_OFFICE_PAIR_TEST_WORKER_FAILS:-} == runtime ]]; then echo 'simulated runtime installer failure' >&2; exit 1; fi
"""

FAKE_TIMER = _record("timer") + r"""[[ $1 == --source && $3 == --revision && $# -eq 4 ]] || { echo "fake timer script: unexpected arguments: $*" >&2; exit 9; }
if [[ ${JAX_OFFICE_PAIR_TEST_TIMER_FAILS:-} == 1 ]]; then echo 'simulated timer preflight failure' >&2; exit 1; fi
"$JAX_OFFICE_PAIR_SYSTEMCTL_BIN" enable --now axioma-office-delivery.timer
"""


def _sudo_available() -> bool:
    return subprocess.run(["sudo", "-n", "true"], capture_output=True, check=False).returncode == 0


requires_sudo = pytest.mark.skipif(not _sudo_available(), reason="requires passwordless sudo for a root-run activator in a temporary tree")


def _script(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def _photo() -> list[str]:
    """Read-only, non-recursive photo of the real entries the activator could touch."""
    lines: list[str] = []
    entries = [*PHOTO_DIRS, *(path for pattern in PHOTO_PATTERNS for path in sorted(glob.glob(pattern)))]
    for entry in entries:
        found = subprocess.run(["sudo", "-n", "find", entry, "-maxdepth", "1", "-printf", "%p %s %T@\n"],
                               capture_output=True, text=True, check=False)
        if found.returncode != 0:
            pytest.fail(f"photo entry unreadable: {entry}: {found.stderr.strip()}")
        for line in sorted(found.stdout.splitlines()):
            if entry == "/opt/axioma-office-pair" and line.split(" ", 1)[0] == "/opt/axioma-office-pair/releases":
                continue  # never written in test mode; its entries change with every staged release
            lines.append(line)
    lines.append(f"selection {REAL_SELECTION.read_text(encoding='utf-8').strip()}")
    lines.append(f"current {os.readlink(REAL_CURRENT)}")
    backend = subprocess.run(["/usr/bin/systemctl", "show", "axioma-office-backend.service", "-p", "ActiveState", "-p", "MainPID"],
                             capture_output=True, text=True, check=False)
    if backend.returncode != 0:
        pytest.fail(f"the real API unit cannot be read: {backend.stderr.strip()}")
    lines.extend(backend.stdout.splitlines())
    return lines


class Box:
    """A disposable Office pair tree: release ``a`` active, ``b`` and ``c`` reviewed."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.root = work / "pair-root"
        self.root.mkdir()
        self.calls_log = work / "calls.log"
        self.env_log = work / "env.log"
        self.state = work / "state"
        self.state.mkdir()
        self.source = work / "source"
        self.worker_dir = work / "worker-bin"
        self.worker_dir.mkdir()
        self.releases: dict[str, SimpleNamespace] = {}
        for key in "abc":
            platform = jax = key * 40
            path = self.root / ("releases" if key == "a" else "source-releases") / f"{platform}-{jax}"
            self.releases[key] = SimpleNamespace(platform=platform, jax=jax, path=path,
                                                 digest=self._write_release(path, platform, jax, platform, jax))
        active = self.releases["a"]
        (self.root / "current").symlink_to(f"releases/{active.path.name}")
        selection = {"release": str(active.path), "jax_platform_revision": active.platform,
                     "jax_revision": active.jax, "manifest_sha256": active.digest}
        (self.root / "platform-pair-selection.json").write_text(json.dumps(selection, separators=(",", ":")) + "\n", encoding="utf-8")
        for name, body in (("deployment.env", ""), ("runtime.env", "OFFICE_BACKEND_BIND=127.0.0.1\nOFFICE_BACKEND_PORT=8081\n")):
            (self.root / name).write_text(body, encoding="utf-8")
            (self.root / name).chmod(0o600)
        (self.root / "libexec").mkdir()
        (self.root / "libexec" / "pair_artifact_readiness.py").write_text(ATTESTOR, encoding="utf-8")
        helpers = self.root / "usr-local-libexec"
        units = self.root / "systemd-system"
        units.mkdir()
        for helper in ("axioma-office-pair-exec.py", "axioma-office-base-artifact-readiness", "axioma-office-mariadb-admin",
                       "axioma-office-db-runtime/provision-db-runtime.sh"):
            _text_file(helpers / helper, f"previous helper {helper}\n")
        for unit in ("axioma-office-backend.service", "axioma-office-migrate.service",
                     "axioma-office-delivery.service", "axioma-office-delivery.timer"):
            _text_file(units / unit, f"[Unit]\n# previous unit {unit}\n")
        worker = self.root / "axioma-office-dedicated-delivery"
        worker.mkdir()
        (worker / "release-manifest.json").write_text(json.dumps({"source_revision": active.platform}) + "\n", encoding="utf-8")
        older_worker = self.root / "axioma-office-dedicated-delivery.previous.1700000000"
        older_worker.mkdir()
        (older_worker / "release-manifest.json").write_text(json.dumps({"source_revision": "8" * 40}) + "\n", encoding="utf-8")
        scripts = {
            work / "bin" / "systemctl": FAKE_SYSTEMCTL,
            work / "bin" / "health": FAKE_HEALTH,
            work / "bin" / "axioma-office-db-runtime" / "provision-db-runtime.sh": FAKE_PROVISIONER,
            work / "bin" / "axioma-office-db-backup": FAKE_BACKUP,
            work / "bin" / "axioma-office-base-install": FAKE_BASE_INSTALL,
            work / "bin" / "axioma-office-pair-install": FAKE_PAIR_INSTALL,
            self.worker_dir / "install-invitation-worker-release.sh": FAKE_WORKER_RELEASE,
            self.worker_dir / "install-office-delivery-runtime.sh": FAKE_WORKER_RUNTIME,
            self.source / "ops" / "virtualoffice" / "enable-office-delivery-timer.sh": FAKE_TIMER,
        }
        for path, body in scripts.items():
            _script(path, body)
        self.systemctl = work / "bin" / "systemctl"
        self.provisioner = work / "bin" / "axioma-office-db-runtime" / "provision-db-runtime.sh"
        self.base_install = work / "bin" / "axioma-office-base-install"
        self.backup = work / "bin" / "axioma-office-db-backup"
        self.worker_release = self.worker_dir / "install-invitation-worker-release.sh"
        self.worker_runtime = self.worker_dir / "install-office-delivery-runtime.sh"
        self.timer = self.source / "ops" / "virtualoffice" / "enable-office-delivery-timer.sh"
        _text_file(self.source / "ops" / "virtualoffice" / "worker-requirements.lock", "--hash=sha256:simulated\n")

    @staticmethod
    def _write_release(path: Path, platform: str, jax: str, platform_predecessor: str, jax_predecessor: str) -> str:
        (path / "jax-platform" / "backend").mkdir(parents=True)
        (path / "jax" / "jax").mkdir(parents=True)
        _text_file(path / "jax" / "jax" / "jax.py", "x = 1\n")
        manifest = json.dumps({"schema": "axioma.jax-platform-pair/v1", "jax_platform_revision": platform, "jax_revision": jax,
                               "dependency_lock_sha256": "1" * 64, "wheelhouse_manifest_sha256": "2" * 64,
                               "jax_links": [], "files": []}, separators=(",", ":")) + "\n"
        _text_file(path / "pair-manifest.json", manifest)
        Box._write_lineage(path, platform_predecessor, jax_predecessor)
        return hashlib.sha256(manifest.encode("utf-8")).hexdigest()

    @staticmethod
    def _write_lineage(path: Path, platform_predecessor: str, jax_predecessor: str) -> None:
        _text_file(path / "release-lineage.json", json.dumps({"schema": "axioma.pair-lineage/v1",
                                                               "platform_predecessor": platform_predecessor,
                                                               "jax_predecessor": jax_predecessor}) + "\n")

    def _start_state(self, *, timer_active: bool, delivery_running: bool) -> None:
        # Production has the mail timer active: the activator must stop it first and refit it last.
        for name, present in (("axioma-office-delivery.timer.active", timer_active),
                              ("axioma-office-delivery.service.activating", delivery_running)):
            marker = self.state / name
            marker.unlink(missing_ok=True)
            if present:
                marker.touch()

    def activate(self, *, extra=(), release="b", lineage="ok", skip_workers=True, timer_active=True, delivery_running=False,
                 **env) -> subprocess.CompletedProcess:
        """Run the activator as root against this tree with ``release`` as the target."""
        target = self.releases[release]
        installed = self.releases["a"]
        self._write_lineage(target.path, *((installed.platform, installed.jax) if lineage == "ok" else ("9" * 40, "9" * 40)))
        self._start_state(timer_active=timer_active, delivery_running=delivery_running)
        hooks = {
            "JAX_OFFICE_PAIR_SYSTEMCTL_BIN": self.systemctl, "JAX_OFFICE_PAIR_HEALTH_BIN": self.work / "bin" / "health",
            "JAX_OFFICE_PAIR_PROVISIONER_BIN": self.provisioner, "JAX_OFFICE_PAIR_BACKUP_BIN": self.backup,
            "JAX_OFFICE_PAIR_BASE_INSTALL_BIN": self.base_install, "JAX_OFFICE_PAIR_PAIR_INSTALL_BIN": self.work / "bin" / "axioma-office-pair-install",
            "JAX_OFFICE_PAIR_WORKER_INSTALL_DIR": self.worker_dir, "JAX_OFFICE_PAIR_TEST_ROOT": self.root,
            "JAX_OFFICE_PAIR_TEST_STATE": self.state, "JAX_OFFICE_PAIR_TEST_ENVLOG": self.env_log,
            "JAX_OFFICE_PAIR_TEST_SELECTION": self.root / "platform-pair-selection.json",
            "JAX_OFFICE_PAIR_TEST_SOURCE": self.source,
        }
        command = ["sudo", "-n", "env", "JAX_OFFICE_PAIR_TEST_MODE=1", f"JAX_OFFICE_PAIR_TEST_CALLS={self.calls_log}",
                   *[f"{key}={value}" for key, value in hooks.items()], *[f"{key}={value}" for key, value in env.items()],
                   str(ACTIVATOR), "--root", str(self.root), "--release", str(target.path), "--source", str(self.source),
                   "--revision", target.platform, "--expected-jax-sha", target.jax, "--expected-manifest-sha256", target.digest,
                   "--previous-manifest-sha256", installed.digest, "--measured-grantee-host", "127.0.0.1",
                   *(["--skip-workers"] if skip_workers else []), *extra]
        return subprocess.run(command, capture_output=True, text=True, check=False, timeout=120)

    def calls(self) -> list[list[str]]:
        if not self.calls_log.exists():
            return []
        return [line.split(SEP)[:-1] for line in self.calls_log.read_text(encoding="utf-8").splitlines()]

    def reset_calls(self) -> None:
        for log in (self.calls_log, self.env_log):
            log.unlink(missing_ok=True)

    def journal(self) -> dict:
        return json.loads((self.root / "activation-journal.json").read_text(encoding="utf-8"))

    def journal_exists(self) -> bool:
        return (self.root / "activation-journal.json").exists()

    def selection(self) -> dict:
        return json.loads((self.root / "platform-pair-selection.json").read_text(encoding="utf-8"))

    def started(self, unit: str) -> bool:
        return any(call[0] == str(self.systemctl) and call[1:3] == ["start", unit] for call in self.calls())

    def stopped_anything(self) -> bool:
        return any(call[0] == str(self.systemctl) and call[1] != "show" for call in self.calls())

    def systemctl_calls(self) -> list[list[str]]:
        return [call for call in self.calls() if call[0] == str(self.systemctl)]

    def children_environment(self) -> list[tuple[str, str, str, str, str]]:
        if not self.env_log.exists():
            return []
        return [tuple(line.split("\t")) for line in self.env_log.read_text(encoding="utf-8").splitlines()]  # type: ignore[misc]

    def worker_revision(self, directory: str = "axioma-office-dedicated-delivery") -> str:
        return json.loads((self.root / directory / "release-manifest.json").read_text(encoding="utf-8"))["source_revision"]


def _text_file(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


@pytest.fixture
def box(tmp_path: Path, request: pytest.FixtureRequest) -> Box:
    work = tmp_path / "work"
    work.mkdir()
    if not str(work.resolve()).startswith("/tmp/"):
        pytest.skip("the activator accepts a test root only under /tmp")
    request.addfinalizer(lambda: subprocess.run(["sudo", "-n", "rm", "-rf", "--", str(work)], capture_output=True, check=False))
    return Box(work)


@requires_sudo
def test_activation_orders_stop_journal_migrate_provision_start_health(box):
    result = box.activate()
    assert result.returncode == 0 and "Office pair activated" in result.stdout
    names = [f"{c[1]} {c[2]}" for c in box.calls() if c[0].endswith("systemctl") and c[1] in ("stop", "start")]
    assert names.index("stop axioma-office-delivery.timer") < names.index("stop axioma-office-backend.service") < names.index("stop axioma-office-migrate.service")
    assert names.index("start axioma-office-migrate.service") < names.index("start axioma-office-backend.service")
    assert sum("provision-db-runtime.sh" in " ".join(c) for c in box.calls()) == 1
    assert any(c[0].endswith("health") and c[-1].endswith("/api/apariencia") for c in box.calls())
    assert any(c[0].endswith("health") and c[-1].endswith("/api/virtual-office/session") for c in box.calls())
    assert not box.journal_exists()


@requires_sudo
def test_kill_after_publish_then_rollback_restores_the_previous_release(box):
    killed = box.activate(JAX_OFFICE_PAIR_TEST_KILL_AT="after_publish")
    assert killed.returncode != 0
    assert box.journal()["state"] == "PRE_DDL"
    result = box.activate(extra=["--rollback"])
    assert result.returncode == 0 and "Office pair rolled back" in result.stdout
    assert box.selection()["jax_platform_revision"] == "a" * 40 and not box.journal_exists()


@requires_sudo
def test_failed_migration_keeps_the_journal_and_leaves_everything_stopped(box):
    result = box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    assert result.returncode == 1
    assert "migration service did not complete cleanly" in result.stderr and "RECOVERY_REQUIRED" in result.stderr
    assert box.journal()["state"] == "DDL_STARTED"
    assert not box.started("axioma-office-backend.service")
    assert not any("provision-db-runtime.sh" in " ".join(c) for c in box.calls())


@requires_sudo
def test_rerun_after_a_failed_migration_resumes_without_repeating_publish(box):
    box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    box.reset_calls()
    assert box.activate().returncode == 0 and not box.journal_exists()
    assert not any("office-db-backup" in " ".join(c) or "axioma-office-pair-install" in " ".join(c) for c in box.calls())


@requires_sudo
def test_resume_with_a_different_release_is_refused(box):
    box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    box.reset_calls()
    result = box.activate(release="c")
    assert result.returncode == 1 and "RECOVERY_REQUIRED" in result.stderr and box.calls() == []


@requires_sudo
def test_rollback_when_the_previous_migrator_rejects_the_schema_reports_restore_required(box):
    box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    result = box.activate(extra=["--rollback"], JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    assert result.returncode == 1 and "RESTORE_REQUIRED" in result.stderr and "pre-upgrade" in result.stderr
    assert not box.started("axioma-office-backend.service")
    assert not box.journal_exists() and list(box.root.glob("activation-journal.rolled-back-*.json"))


@requires_sudo
def test_rollback_when_the_previous_provisioner_rejects_the_privileges_reports_restore_required(box):
    box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    result = box.activate(extra=["--rollback"], JAX_OFFICE_PAIR_TEST_PROVISION_FAILS="1")
    assert result.returncode == 1 and "RESTORE_REQUIRED" in result.stderr
    assert not box.started("axioma-office-backend.service")


@requires_sudo
def test_lineage_mismatch_is_refused_before_stopping_anything(box):
    result = box.activate(lineage="wrong")
    assert result.returncode == 1 and "release lineage does not descend from current pair" in result.stderr
    assert not box.stopped_anything()


@requires_sudo
def test_backup_failure_refuses_before_stopping_anything(box):
    result = box.activate(JAX_OFFICE_PAIR_TEST_BACKUP_FAILS="1")
    assert result.returncode == 1 and not box.stopped_anything() and not box.journal_exists()


@requires_sudo
def test_health_rejects_a_process_that_is_not_the_selected_service(box):
    result = box.activate(JAX_OFFICE_PAIR_TEST_SWITCH_PID="1")
    assert result.returncode == 1 and "web service" in result.stderr


@requires_sudo
def test_activation_scrubs_the_environment(box):
    result = box.activate(PATH="/attacker", BASH_ENV="/attacker/env", LD_PRELOAD="/attacker.so", PYTHONPATH="/attacker")
    assert result.returncode == 0


# Controller notes of 29-dic (reviews of Tasks 2 and 3), which bind like the rest.

@requires_sudo
def test_failed_base_install_keeps_the_journal_and_names_the_cause(box):
    result = box.activate(JAX_OFFICE_PAIR_TEST_BASE_INSTALL_FAILS="1")
    assert result.returncode == 1 and "RECOVERY_REQUIRED" in result.stderr
    assert "simulated base install failure" in result.stderr and "upgrade" in result.stderr
    assert box.journal()["state"] == "DDL_STARTED"
    assert not box.started("axioma-office-backend.service")
    assert not any("provision-db-runtime.sh" in " ".join(c) for c in box.calls())


@requires_sudo
def test_activation_and_rollback_in_test_mode_leave_the_real_office_untouched(box):
    before = _photo()
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    middle = _photo()
    assert box.activate(extra=["--rollback"]).returncode == 0
    after = _photo()
    assert middle == before and after == before


def test_every_call_to_the_unit_manager_goes_through_one_variable():
    script = ACTIVATOR.read_text(encoding="utf-8")
    code = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    assert [line for line in code if "systemctl" in line] == ["SYSTEMCTL=/usr/bin/systemctl"]

# Beyond the brief: paths its eleven tests do not reach.

def _verbs(box: Box) -> list[str]:
    """Every call of the fake unit manager that changes state, as ``verb [unit]``, in order."""
    return [" ".join(call[1:3]) for call in box.systemctl_calls() if call[1] != "show"]


def _position(calls: list[list[str]], program_suffix: str, *arguments: str) -> int:
    """Position of the first call of a program ending in ``program_suffix`` that starts with ``arguments``."""
    for position, call in enumerate(calls):
        if call[0].endswith(program_suffix) and call[1:1 + len(arguments)] == list(arguments):
            return position
    raise AssertionError(f"no call of *{program_suffix} starting with {list(arguments)}")


@requires_sudo
def test_rollback_after_the_migration_committed_restores_release_and_helpers_and_leaves_an_untouched_worker(box):
    helpers = box.root / "usr-local-libexec"
    unit = box.root / "systemd-system" / "axioma-office-migrate.service"
    watched = ("axioma-office-pair-exec.py", "axioma-office-db-runtime/provision-db-runtime.sh")
    before = {name: (helpers / name).read_text(encoding="utf-8") for name in watched}
    before_unit = unit.read_text(encoding="utf-8")
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    assert (helpers / watched[0]).read_text(encoding="utf-8") != before[watched[0]]
    box.reset_calls()
    result = box.activate(extra=["--rollback"])
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"Office pair rolled back to {box.releases['a'].path.resolve()}"]
    assert box.selection()["jax_platform_revision"] == "a" * 40
    assert os.readlink(box.root / "current") == f"releases/{box.releases['a'].path.name}"
    assert not box.journal_exists() and len(list(box.root.glob("activation-journal.rolled-back-*.json"))) == 1
    assert {name: (helpers / name).read_text(encoding="utf-8") for name in watched} == before
    assert unit.read_text(encoding="utf-8") == before_unit
    # Declared harmless in the activator: the two files this release adds outlive a rollback.
    assert (helpers / "axioma-office-pair-activate").exists() and (helpers / "axioma-office-db-backup").exists()
    assert _verbs(box) == [
        "stop axioma-office-delivery.timer", "stop axioma-office-backend.service", "stop axioma-office-migrate.service",
        # The migrator still shows the failed run; the recorded result predates the stop.
        "reset-failed axioma-office-migrate.service", "stop axioma-office-migrate.service",
        "start axioma-office-migrate.service", "daemon-reload", "start axioma-office-backend.service",
        # Last, and only through the timer script of the previous revision.
        "enable --now",
    ]
    calls = box.calls()
    assert calls[_position(calls, "provision-db-runtime.sh")] == [
        str(box.provisioner), "--env", str(box.root / "deployment.env"), "--state-root", str(box.root / "state"),
        "--admin-transport", str(helpers / "axioma-office-mariadb-admin"), "--skip-os-identities",
        "--measured-grantee-host", "127.0.0.1"]
    # The workers were skipped, so this activation never set a worker release aside: nothing is restored.
    assert box.worker_revision() == "a" * 40
    assert (box.root / "axioma-office-dedicated-delivery.previous.1700000000").is_dir()
    assert not list(box.root.glob("axioma-office-dedicated-delivery.rolled-back.*"))


@requires_sudo
def test_rollback_without_a_journal_is_a_no_op(box):
    result = box.activate(extra=["--rollback"])
    assert result.returncode == 0 and "nothing to roll back" in result.stdout
    assert box.calls() == [] and not box.journal_exists()
    assert box.selection()["jax_platform_revision"] == "a" * 40


@requires_sudo
def test_activation_stops_a_running_delivery_service_right_after_its_timer_and_refits_the_timer_last(box):
    result = box.activate(delivery_running=True)
    assert result.returncode == 0, result.stderr
    assert _verbs(box)[:5] == ["stop axioma-office-delivery.timer", "stop axioma-office-delivery.service",
                               "stop axioma-office-backend.service", "stop axioma-office-migrate.service",
                               "start axioma-office-migrate.service"]
    calls = box.calls()
    timer = calls.index([str(box.timer), "--source", str(box.source), "--revision", "b" * 40])
    assert timer > _position(calls, "/systemctl", "start", "axioma-office-backend.service")
    assert (box.state / "axioma-office-delivery.timer.active").exists()


@requires_sudo
def test_a_failed_timer_preflight_leaves_a_warning_and_the_activation_succeeds(box):
    result = box.activate(JAX_OFFICE_PAIR_TEST_TIMER_FAILS="1")
    assert result.returncode == 0, result.stderr
    assert "WARNING: delivery timer left disabled; rerun enable-office-delivery-timer.sh after fixing its preflight" in result.stderr
    assert not (box.state / "axioma-office-delivery.timer.active").exists()


@requires_sudo
def test_activation_calls_every_installer_with_the_office_arguments_in_order(box):
    wheelhouse = box.work / "wheelhouse"
    wheelhouse.mkdir()
    result = box.activate(skip_workers=False, extra=["--worker-wheelhouse", str(wheelhouse)])
    assert result.returncode == 0, result.stderr
    root = box.root.resolve()
    assert result.stdout.splitlines()[0] == f"Office pair activated {root / 'releases' / box.releases['b'].path.name}"
    calls = box.calls()
    backup_dir = calls[_position(calls, "axioma-office-db-backup", "--output-dir")][2]
    pre_upgrade = f"{root}/respaldo-oficina/pre-upgrade/"
    assert calls[_position(calls, "axioma-office-db-backup")] == [str(box.backup), "--output-dir", backup_dir]
    assert re.fullmatch(r"20\d{6}T\d{6}Z-b{8}", backup_dir.removeprefix(pre_upgrade)) and backup_dir.startswith(pre_upgrade)
    assert result.stdout.splitlines()[1:] == [f"Office pre-upgrade backup receipt: {backup_dir}/receipt.json"]
    assert calls[_position(calls, "axioma-office-base-install")] == [
        str(box.base_install), "--source", str(box.source), "--revision", "b" * 40, "--phase", "upgrade"]
    release_install = _position(calls, "install-invitation-worker-release.sh")
    assert calls[release_install] == [
        str(box.worker_release), "--release", str(root / "axioma-office-dedicated-delivery"), "--revision", "b" * 40,
        "--wheelhouse", str(wheelhouse), "--lock", str(box.source / "ops" / "virtualoffice" / "worker-requirements.lock")]
    runtime_install = _position(calls, "install-office-delivery-runtime.sh")
    assert calls[runtime_install] == [str(box.worker_runtime), "--source", str(box.source), "--revision", "b" * 40]
    assert (_position(calls, "/systemctl", "start", "axioma-office-migrate.service")
            < _position(calls, "provision-db-runtime.sh") < release_install < runtime_install
            < _position(calls, "/systemctl", "start", "axioma-office-backend.service"))
    assert box.worker_revision() == "b" * 40
    # Without a wheelhouse the activation refuses before any tool runs.
    box.reset_calls()
    refused = box.activate(skip_workers=False)
    assert refused.returncode == 2 and box.calls() == []


@requires_sudo
def test_rollback_after_the_workers_were_replaced_restores_the_previous_worker_release(box):
    timer_unit = box.root / "systemd-system" / "axioma-office-delivery.timer"
    previous_timer_unit = timer_unit.read_text(encoding="utf-8")
    failed = box.activate(skip_workers=False, extra=["--worker-wheelhouse", str(box.work)],
                          JAX_OFFICE_PAIR_TEST_WORKER_FAILS="runtime")
    assert failed.returncode == 1 and "RECOVERY_REQUIRED" in failed.stderr
    assert box.worker_revision() == "b" * 40 and box.journal()["state"] == "DDL_STARTED"
    # The runtime installer had already replaced a delivery unit when its gate failed.
    assert timer_unit.read_text(encoding="utf-8") != previous_timer_unit
    result = box.activate(extra=["--rollback"])
    assert result.returncode == 0, result.stderr
    assert timer_unit.read_text(encoding="utf-8") == previous_timer_unit
    assert box.worker_revision() == "a" * 40
    assert [path.name for path in box.root.glob("axioma-office-dedicated-delivery.previous.*")] == [
        "axioma-office-dedicated-delivery.previous.1700000000"]
    rolled_back = list(box.root.glob("axioma-office-dedicated-delivery.rolled-back.*"))
    assert len(rolled_back) == 1 and box.worker_revision(rolled_back[0].name) == "b" * 40


@requires_sudo
def test_a_unit_that_does_not_stop_cleanly_refuses_before_starting_anything(box):
    result = box.activate(JAX_OFFICE_PAIR_TEST_STOP_REFUSED="axioma-office-backend.service")
    assert result.returncode == 1 and "service did not stop cleanly: axioma-office-backend.service" in result.stderr
    assert not box.started("axioma-office-migrate.service") and not box.journal_exists()
    assert "stop axioma-office-migrate.service" not in _verbs(box)


@requires_sudo
def test_a_failed_pair_install_passes_its_chained_cause_through_and_stops_nothing(box):
    result = box.activate(JAX_OFFICE_PAIR_TEST_PAIR_INSTALL_FAILS="1")
    assert result.returncode == 1 and not box.stopped_anything() and not box.journal_exists()
    assert "staged pair differs from reviewed release" in result.stderr and "pair artifact readiness: unsafe node" in result.stderr


@requires_sudo
def test_children_of_the_activator_inherit_no_hostile_environment(box):
    bash_env = box.work / "bash-env"
    sourced = box.work / "bash-env.sourced"
    bash_env.write_text(f'echo "$0" >> "{sourced}"\n', encoding="utf-8")
    result = box.activate(PATH="/attacker", BASH_ENV=str(bash_env), LD_PRELOAD="/attacker.so", PYTHONPATH="/attacker",
                          PYTHONHOME="/attacker")
    assert result.returncode == 0, result.stderr
    # Only the activator's own shell reads BASH_ENV, before it can scrub; no child does.
    assert sourced.read_text(encoding="utf-8").splitlines() == [str(ACTIVATOR)]
    environment = box.children_environment()
    assert {"systemctl", "health", "provisioner", "backup", "pair-install", "base-install"} <= {seen[0] for seen in environment}
    assert all(seen[1:4] == ("", "", "") and seen[4] == CLEAN_PATH for seen in environment)


@requires_sudo
def test_rerun_after_a_kill_before_ddl_recovers_instead_of_reporting_the_release_active(box):
    killed = box.activate(JAX_OFFICE_PAIR_TEST_KILL_AT="after_current")
    assert killed.returncode != 0 and box.journal()["state"] == "PRE_DDL"
    result = box.activate()
    assert result.returncode == 0, result.stderr
    assert box.selection()["jax_platform_revision"] == "b" * 40 and not box.journal_exists()


@requires_sudo
def test_rerun_of_a_finished_activation_stops_nothing(box):
    assert box.activate().returncode == 0
    box.reset_calls()
    result = box.activate()
    assert result.returncode == 0 and "Office pair activated" in result.stdout and box.calls() == []


@requires_sudo
def test_rerun_after_a_failed_base_install_resumes_without_repeating_the_backup(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_BASE_INSTALL_FAILS="1").returncode == 1
    box.reset_calls()
    result = box.activate()
    assert result.returncode == 0, result.stderr
    assert box.selection()["jax_platform_revision"] == "b" * 40 and not box.journal_exists()
    assert not any("office-db-backup" in " ".join(call) or "axioma-office-pair-install" in " ".join(call) for call in box.calls())


@requires_sudo
def test_the_test_hooks_are_refused_for_a_tree_outside_tmp(box):
    # The second --root wins: the gate must refuse it before any tool or real path is used.
    result = box.activate(extra=["--root", "/home"])
    assert result.returncode == 2 and "test root rejected" in result.stderr
    assert box.calls() == [] and box.selection()["jax_platform_revision"] == "a" * 40
