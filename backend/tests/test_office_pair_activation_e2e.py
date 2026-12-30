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
import signal
import subprocess
import time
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
if [[ $cmd == show && ${JAX_OFFICE_PAIR_TEST_SHOW_FAILS:-} == 1 ]]; then echo "simulated show failure: $*" >&2; exit 1; fi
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
    # No service answers like this: with the switch on, the reading is not the one of a unit that stopped.
    [[ ${JAX_OFFICE_PAIR_TEST_EMPTY_MAIN_PID:-} == "$unit" && $property == MainPID ]] && { echo; exit 0; }
    case $property in
      ActiveState) echo "$current" ;;
      SubState) echo "$substate" ;;
      MainPID)
        # Like systemd: a unit without a main process of its own, a timer for one,
        # answers an empty value; a service answers its PID or 0.
        if [[ $unit == *.timer ]]; then echo
        elif [[ $unit == axioma-office-backend.service ]]; then backend_pid
        else echo 0; fi ;;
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
  daemon-reload)
    if [[ ${JAX_OFFICE_PAIR_TEST_DAEMON_RELOAD_FAILS:-} == 1 ]]; then echo 'simulated daemon-reload failure' >&2; exit 1; fi ;;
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
# With HOLD_SECONDS the call stays busy: the activator keeps its locks meanwhile.
if [[ -n ${JAX_OFFICE_PAIR_TEST_HOLD_SECONDS:-} ]]; then sleep "$JAX_OFFICE_PAIR_TEST_HOLD_SECONDS"; fi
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

# Like the real one, --check answers and leaves the release alone: the activation runs it
# before it stops anything, and a refusal there must cost nothing.
FAKE_WORKER_RELEASE = _record("worker-release") + r"""if [[ $1 == --check ]]; then
  [[ $2 == --release && $4 == --revision && $6 == --wheelhouse && $8 == --lock && $# -eq 9 ]] || { echo "fake worker installer: unexpected arguments: $*" >&2; exit 9; }
  if [[ ${JAX_OFFICE_PAIR_TEST_WORKER_CHECK_REFUSED:-} == 1 ]]; then echo 'simulated worker check refusal' >&2; exit 1; fi
  exit 0
fi
[[ $1 == --release && $3 == --revision && $5 == --wheelhouse && $7 == --lock && $# -eq 8 ]] || { echo "fake worker installer: unexpected arguments: $*" >&2; exit 9; }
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
    """Read-only, non-recursive photo of the real entries the activator could touch.

    An entry that cannot be read, or a pattern that matches nothing, fails the test by name.
    """
    matched = {pattern: sorted(glob.glob(pattern)) for pattern in PHOTO_PATTERNS}
    for pattern, paths in matched.items():
        if not paths:
            pytest.fail(f"photo pattern matched nothing: {pattern}")
    lines: list[str] = []
    for entry in [*PHOTO_DIRS, *(path for paths in matched.values() for path in paths)]:
        found = subprocess.run(["sudo", "-n", "find", entry, "-maxdepth", "1", "-printf", "%p %s %T@\n"],
                               capture_output=True, text=True, check=False)
        printed = sorted(found.stdout.splitlines())
        if found.returncode != 0 or not printed:
            pytest.fail(f"photo entry unreadable: {entry}: {found.stderr.strip() or 'find printed nothing'}")
        for line in printed:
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

    def command(self, *, extra=(), release="b", lineage="ok", skip_workers=True, timer_active=True, delivery_running=False,
               raw_env=None, **env) -> list[str]:
        """Argv that runs the activator as root against this tree with ``release`` as the target.

        ``raw_env`` carries variables whose names Python cannot spell, such as exported functions.
        """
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
                   *[f"{key}={value}" for key, value in (raw_env or {}).items()],
                   str(ACTIVATOR), "--root", str(self.root), "--release", str(target.path), "--source", str(self.source),
                   "--revision", target.platform, "--expected-jax-sha", target.jax, "--expected-manifest-sha256", target.digest,
                   "--previous-manifest-sha256", installed.digest, "--measured-grantee-host", "127.0.0.1",
                   *(["--skip-workers"] if skip_workers else []), *extra]
        return command

    def activate(self, **options) -> subprocess.CompletedProcess:
        """Run the activator once; see ``command`` for the options."""
        return subprocess.run(self.command(**options), capture_output=True, text=True, check=False, timeout=120)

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
        pytest.fail(f"the activator accepts a test root only under /tmp, not {work}")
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
    assert box.journal()["state"] == "DDL_STARTED" and not list(box.root.glob("activation-journal.rolled-back-*.json"))


@requires_sudo
def test_rollback_when_the_previous_provisioner_rejects_the_privileges_reports_restore_required(box):
    box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    result = box.activate(extra=["--rollback"], JAX_OFFICE_PAIR_TEST_PROVISION_FAILS="1")
    assert result.returncode == 1 and "RESTORE_REQUIRED" in result.stderr
    assert not box.started("axioma-office-backend.service")
    assert box.journal()["state"] == "DDL_STARTED"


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
    assert "simulated base install failure" in result.stderr
    assert f"base runtime upgrade failed: phase=upgrade revision={'b' * 40} exit=1" in result.stderr
    assert box.journal()["state"] == "DDL_STARTED"
    assert not box.started("axioma-office-backend.service")
    assert not any("provision-db-runtime.sh" in " ".join(c) for c in box.calls())


@requires_sudo
def test_activation_and_rollback_in_test_mode_leave_the_real_office_untouched(box):
    # A runner with passwordless sudo but no Office (the CI corridor) has nothing to photograph.
    # Where the real Office lives the selection exists and the photo below stays strict.
    if not REAL_SELECTION.exists():
        pytest.skip("not an Office host: there is no real Office to photograph")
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

def _rollbacking(box: Box) -> Path:
    """Where a rollback keeps its journal while a unit has to be started."""
    return box.root / "activation-journal.rollbacking.json"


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
    assert not _rollbacking(box).exists()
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
    # The record of the stop outlives the warning: the next activation tries the timer again.
    assert (box.root / "activation-timer.was-active").exists()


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
    release_install = _position(calls, "install-invitation-worker-release.sh", "--release")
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
    # No journal exists yet: the way back is this same command, not a rollback.
    assert "the Office services are stopped; rerun this command\n" in result.stderr and "--rollback" not in result.stderr
    assert not box.started("axioma-office-migrate.service") and not box.journal_exists()
    assert "stop axioma-office-migrate.service" not in _verbs(box)


@requires_sudo
def test_a_service_answering_an_empty_main_pid_is_not_read_as_stopped(box):
    # The manager answers an empty MainPID for a timer, which has no process of its own.  On a
    # service that is not the reading of a stop, and the stop gate refuses it.
    result = box.activate(JAX_OFFICE_PAIR_TEST_EMPTY_MAIN_PID="axioma-office-backend.service")
    assert result.returncode == 1 and "service did not stop cleanly: axioma-office-backend.service" in result.stderr
    assert "the Office services are stopped; rerun this command\n" in result.stderr and "--rollback" not in result.stderr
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
    # Privileged bash reads no BASH_ENV: neither the activator's own shell nor a child ever sources it.
    assert not sourced.exists()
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


# Fix round 1: the controller's rulings of 29-dic on 3878d305.


def _assert_rollback_completed(box: Box, result: subprocess.CompletedProcess) -> None:
    """The end of a rollback whose activation had the mail timer on.  Runs after the first pass
    ``timer_active=False``: that run already stopped the timer, and the harness would otherwise
    switch it back on as if no run had ever stopped it."""
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"Office pair rolled back to {box.releases['a'].path.resolve()}"]
    assert box.selection()["jax_platform_revision"] == "a" * 40
    kept = list(box.root.glob("activation-journal.rolled-back-*.json"))
    assert len(kept) == 1 and re.fullmatch(r"activation-journal\.rolled-back-\d{8}T\d{6}Z\.json", kept[0].name)
    assert json.loads(kept[0].read_text(encoding="utf-8"))["state"] == "DDL_STARTED"
    assert not box.journal_exists() and not _rollbacking(box).exists()
    assert box.started("axioma-office-backend.service")
    # The mail timer was on before the activation being undone, and its first stop may belong to an earlier run.
    assert (box.state / "axioma-office-delivery.timer.active").exists()
    assert not (box.root / "activation-timer.was-active").exists()


def test_the_script_is_privileged_bash_and_ends_with_a_single_newline():
    script = ACTIVATOR.read_text(encoding="utf-8")
    assert script.splitlines()[0] == "#!/bin/bash -p"
    assert script.endswith("\n") and not script.endswith("\n\n") and "```" not in script


@requires_sudo
def test_a_second_activation_gives_up_on_the_exclusive_activation_lock_before_stopping_anything(box):
    # The first activation stays busy in its pair installer: it holds the activation lock meanwhile.
    holder = subprocess.Popen(box.command(JAX_OFFICE_PAIR_TEST_HOLD_SECONDS="4"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    shared_log = box.calls_log
    own_log = box.work / "calls-locked.log"
    try:
        deadline = time.monotonic() + 20
        while not any("axioma-office-pair-install" in " ".join(call) for call in box.calls()):
            assert holder.poll() is None and time.monotonic() < deadline, "the holder never reached its pair installer"
            time.sleep(0.05)
        box.calls_log = own_log
        refused = box.activate(JAX_OFFICE_PAIR_TEST_LOCK_SECONDS="1")
        assert holder.poll() is None and not box.journal_exists()
    finally:
        box.calls_log = shared_log
        _, holder_error = holder.communicate(timeout=60)
    assert refused.returncode == 1 and "activation lock timeout: another activation of this pair holds it" in refused.stderr
    # Before the stop gate the refusal does not speak of stopped services: this run stopped none,
    # and the run that holds the lock owns the state of the Office until it ends.
    assert refused.stderr.splitlines()[-2:] == [
        "activation lock timeout: another activation of this pair holds it",
        "nothing was stopped by this run; rerun this command once the lock can be taken",
    ]
    assert not own_log.exists()
    # The lock dies with its holder: the first activation ran to its end.
    assert holder.returncode == 0, holder_error
    assert box.selection()["jax_platform_revision"] == "b" * 40
    # The hook takes a number of seconds and nothing else.
    assert box.activate(JAX_OFFICE_PAIR_TEST_LOCK_SECONDS="abc").returncode == 2


@requires_sudo
def test_the_base_install_failure_line_precedes_the_recovery_line(box):
    result = box.activate(JAX_OFFICE_PAIR_TEST_BASE_INSTALL_FAILS="1")
    stderr = result.stderr.splitlines()
    line = f"base runtime upgrade failed: phase=upgrade revision={'b' * 40} exit=1"
    assert stderr.index(line) < next(position for position, text in enumerate(stderr) if text.startswith("RECOVERY_REQUIRED"))


@requires_sudo
def test_repeating_a_rollback_after_restore_required_completes_it(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    refused = box.activate(extra=["--rollback"], JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1", timer_active=False)
    assert refused.returncode == 1 and not _rollbacking(box).exists()
    # What the operator does once the dump is back: the same rollback, with healthy tools.
    box.reset_calls()
    _assert_rollback_completed(box, box.activate(extra=["--rollback"], timer_active=False))


@requires_sudo
def test_a_failure_right_after_the_previous_migration_leaves_the_journal_and_a_repeat_completes(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    box.reset_calls()
    failed = box.activate(extra=["--rollback"], JAX_OFFICE_PAIR_TEST_DAEMON_RELOAD_FAILS="1", timer_active=False)
    assert failed.returncode == 1 and "the unit manager could not reload the restored units" in failed.stderr
    assert box.journal()["state"] == "DDL_STARTED" and not _rollbacking(box).exists()
    assert not list(box.root.glob("activation-journal.rolled-back-*.json"))
    assert not box.started("axioma-office-backend.service")
    box.reset_calls()
    _assert_rollback_completed(box, box.activate(extra=["--rollback"], timer_active=False))


@requires_sudo
def test_a_failure_starting_the_previous_backend_puts_the_journal_back_and_a_repeat_completes(box):
    # Inside the second window the journal is set aside; the exit trap returns it.
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    failed = box.activate(extra=["--rollback"], JAX_OFFICE_PAIR_TEST_SWITCH_PID="1", timer_active=False)
    assert failed.returncode == 1 and "web service did not become healthy" in failed.stderr
    assert box.journal()["state"] == "DDL_STARTED" and not _rollbacking(box).exists()
    box.reset_calls()
    _assert_rollback_completed(box, box.activate(extra=["--rollback"], timer_active=False))


@requires_sudo
def test_death_during_the_previous_migration_refuses_a_forward_activation_until_the_rollback_is_repeated(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    killed = box.activate(extra=["--rollback"], JAX_OFFICE_PAIR_TEST_KILL_AT="during_previous_migration", timer_active=False)
    assert killed.returncode != 0
    assert _rollbacking(box).exists() and not box.journal_exists()
    box.reset_calls()
    refused = box.activate()
    assert refused.returncode == 1 and "a rollback was interrupted; rerun with --rollback" in refused.stderr
    assert box.calls() == [] and _rollbacking(box).exists()
    box.reset_calls()
    _assert_rollback_completed(box, box.activate(extra=["--rollback"], timer_active=False))


@requires_sudo
def test_the_unit_manager_not_answering_follows_the_protocol_of_a_failed_stop(box):
    box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    box.reset_calls()
    result = box.activate(JAX_OFFICE_PAIR_TEST_SHOW_FAILS="1")
    assert result.returncode == 1 and "cannot read ActiveState of axioma-office-delivery.timer" in result.stderr
    assert "RECOVERY_REQUIRED" in result.stderr and "pass --rollback" in result.stderr
    assert box.journal()["state"] == "DDL_STARTED" and not box.started("axioma-office-backend.service")


@requires_sudo
def test_a_runtime_env_without_an_assignment_with_a_repeated_key_or_with_a_key_that_is_not_a_name_is_refused_before_stopping_anything(box):
    # The launcher refuses all three; the activator refuses them before anything is stopped.
    runtime_env = box.root / "runtime.env"
    for body in ("OFFICE_BACKEND_BIND=127.0.0.1\nno assignment here\n",
                 "OFFICE_BACKEND_PORT=8081\nOFFICE_BACKEND_BIND=127.0.0.1\nOFFICE_BACKEND_PORT=8081\n",
                 "office_backend_bind=127.0.0.1\nOFFICE_BACKEND_PORT=8081\n"):
        runtime_env.write_text(body, encoding="utf-8")
        box.reset_calls()
        result = box.activate()
        assert result.returncode == 1 and "runtime environment" in result.stderr, result.stderr
        assert not box.stopped_anything() and not box.journal_exists()


@requires_sudo
def test_the_receipt_line_names_the_newest_receipt_of_the_revision(box):
    # M1 of the tier-3 audit of 29-dic.  A second attempt of the same revision after a rollback
    # takes its own dump, the real state of that moment; the line used to name the dump of the
    # first attempt, older than what was written while the previous release served again.
    # Every fresh activation takes its dump before touching the database and a resume never
    # repeats it: the newest receipt of the revision is always the one of the activation being
    # run.  The receipt of another revision is dated after any run of this test, so a choice by
    # date alone, without the revision, would name it.
    pre_upgrade = box.root / "respaldo-oficina" / "pre-upgrade"
    planted = [pre_upgrade / name for name in ("20260101T000000Z-bbbbbbbb", "20260102T000000Z-bbbbbbbb",
                                                 "29991231T235959Z-cccccccc")]
    for directory in planted:
        (directory / "receipt.json").parent.mkdir(parents=True)
        (directory / "receipt.json").write_text("{}\n", encoding="utf-8")
    result = box.activate()
    assert result.returncode == 0, result.stderr
    calls = box.calls()
    taken = Path(calls[_position(calls, "axioma-office-db-backup", "--output-dir")][2]) / "receipt.json"
    assert re.fullmatch(r"20\d{6}T\d{6}Z-b{8}", taken.parent.name)
    # Of this revision: the two planted ones and the one this activation took, which is the newest.
    assert [path.name for path in sorted(pre_upgrade.glob("*-bbbbbbbb"))] == [directory.name for directory in planted[:2]] + [taken.parent.name]
    assert (planted[2] / "receipt.json").exists()
    assert result.stdout.splitlines()[1:] == [f"Office pre-upgrade backup receipt: {taken}"]


@requires_sudo
def test_an_exported_function_shadowing_a_bare_command_does_not_change_the_activation(box):
    marker = box.work / "shadowed"
    shadowed = '() { : >> "%s"; exit 99; }' % marker
    exported = {f"BASH_FUNC_{name}%%": shadowed for name in ("stat", "sha256sum", "tar", "find", "sync")}
    result = box.activate(raw_env=exported)
    assert result.returncode == 0 and "Office pair activated" in result.stdout, result.stderr
    assert not marker.exists() and box.selection()["jax_platform_revision"] == "b" * 40


@requires_sudo
def test_rollback_does_not_attest_the_release_it_abandons(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    manifest = box.releases["b"].path / "pair-manifest.json"
    manifest.write_text(manifest.read_text(encoding="utf-8") + " ", encoding="utf-8")
    forward = box.activate()
    assert forward.returncode == 1 and "unexpected manifest digest" in forward.stderr
    _assert_rollback_completed(box, box.activate(extra=["--rollback"], timer_active=False))


@requires_sudo
def test_a_rollback_whose_command_line_names_another_release_is_refused_before_stopping_anything(box):
    # Without step 4 the rollback is bound by the journal alone: the command line must repeat its target.
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    box.reset_calls()
    result = box.activate(extra=["--rollback"], release="c")
    assert result.returncode == 1 and "the journal belongs to another release" in result.stderr
    assert box.calls() == [] and box.journal()["state"] == "DDL_STARTED"


@requires_sudo
def test_a_rollback_with_both_journals_present_refuses_and_leaves_them(box):
    # No step of the activator writes both names at once: with both there, nobody can say which is current.
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    box.reset_calls()
    journal = box.root / "activation-journal.json"
    _rollbacking(box).write_bytes(journal.read_bytes())
    result = box.activate(extra=["--rollback"])
    assert result.returncode == 1 and "both exist" in result.stderr
    assert box.calls() == [] and journal.exists() and _rollbacking(box).exists()


# The mail timer across runs: the run that stops it is not always the run that finishes.

@requires_sudo
def test_the_run_that_finishes_an_interrupted_activation_puts_back_the_timer_its_first_run_stopped(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    assert not (box.state / "axioma-office-delivery.timer.active").exists()
    assert box.activate(timer_active=False).returncode == 0
    assert (box.state / "axioma-office-delivery.timer.active").exists()
    assert not (box.root / "activation-timer.was-active").exists()


@requires_sudo
def test_a_timer_that_was_not_active_is_not_switched_on_by_an_activation_interrupted_or_not(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1", timer_active=False).returncode == 1
    result = box.activate(timer_active=False)
    assert result.returncode == 0, result.stderr
    assert not (box.state / "axioma-office-delivery.timer.active").exists()
    assert not (box.root / "activation-timer.was-active").exists()


@requires_sudo
def test_a_signal_inside_the_second_window_leaves_the_journal_in_its_place_and_a_repeat_completes(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    # With the API silent the window stays open for the whole health deadline of its start.
    rollback = subprocess.Popen(box.command(extra=["--rollback"], timer_active=False, JAX_OFFICE_PAIR_TEST_HEALTH_DOWN="1"),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 20
        while not box.started("axioma-office-backend.service"):
            assert rollback.poll() is None and time.monotonic() < deadline, "the rollback never opened its second window"
            time.sleep(0.05)
        # Inside the window, and only there, the journal is set aside: it is what lets the launcher start the previous API.
        assert _rollbacking(box).exists() and not box.journal_exists()
        rollback.send_signal(signal.SIGTERM)
        _, error = rollback.communicate(timeout=30)
    finally:
        if rollback.poll() is None:
            rollback.kill()
            rollback.communicate(timeout=30)
    assert rollback.returncode != 0, error
    assert box.journal()["state"] == "DDL_STARTED" and not _rollbacking(box).exists()
    box.reset_calls()
    _assert_rollback_completed(box, box.activate(extra=["--rollback"], timer_active=False))


@requires_sudo
def test_a_pre_ddl_rollback_whose_previous_api_does_not_answer_says_that_no_rerun_of_this_script_repairs_it(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_KILL_AT="after_publish").returncode != 0
    result = box.activate(extra=["--rollback"], JAX_OFFICE_PAIR_TEST_SWITCH_PID="1", timer_active=False)
    assert result.returncode == 1 and "web service did not become healthy" in result.stderr
    # Its journal is gone and the previous release is selected: neither rerun of this script starts anything.
    assert "the previous release is selected again and no journal remains: finish by hand from the runbook" in result.stderr
    assert "--rollback" not in result.stderr and "RECOVERY_REQUIRED" not in result.stderr
    assert not box.journal_exists() and box.selection()["jax_platform_revision"] == "a" * 40


# Final review wave: the rollback in the two forms the runbook and its prose allow.  Every
# rollback above went with --skip-workers, which is how a rollback refused for its missing
# wheelhouse (exit 2, before the lock and before stopping anything) stayed out of every test.

WORKER_INSTALLERS = ("install-invitation-worker-release.sh", "install-office-delivery-runtime.sh")


def _assert_rollback_ran_no_worker_installer(box: Box) -> None:
    assert not any(call[0].endswith(WORKER_INSTALLERS) for call in box.calls())


@requires_sudo
def test_rollback_as_the_runbook_writes_it_with_the_wheelhouse_and_without_skip_workers_completes(box):
    wheelhouse = box.work / "wheelhouse"
    wheelhouse.mkdir()
    activated = box.activate(skip_workers=False, extra=["--worker-wheelhouse", str(wheelhouse)],
                             JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1")
    assert activated.returncode == 1 and box.journal()["state"] == "DDL_STARTED"
    box.reset_calls()
    # Point 7 of the runbook: the same command, with --rollback.
    result = box.activate(skip_workers=False, extra=["--worker-wheelhouse", str(wheelhouse), "--rollback"], timer_active=False)
    _assert_rollback_completed(box, result)
    _assert_rollback_ran_no_worker_installer(box)


@requires_sudo
def test_rollback_without_the_wheelhouse_flag_is_accepted_and_reads_no_wheelhouse(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    box.reset_calls()
    # Neither --skip-workers nor --worker-wheelhouse: a rollback never installs a worker, so
    # it must not be refused for the wheelhouse a forward activation would need.
    result = box.activate(skip_workers=False, extra=["--rollback"], timer_active=False)
    _assert_rollback_completed(box, result)
    _assert_rollback_ran_no_worker_installer(box)


# The activator asks the installer of the worker release, in step 1, whether it would build:
# its --check is read-only, so what it refuses costs nothing a rerun has to undo.


def _worker_release_calls(box: Box) -> list[list[str]]:
    """Every call of the worker release installer, its check included, in order."""
    return [call for call in box.calls() if call[0] == str(box.worker_release)]


def _worker_check_call(box: Box, wheelhouse: Path) -> list[str]:
    """The call the activator owes the installer: the arguments of step 12 behind --check."""
    return [str(box.worker_release), "--check", "--release", str(box.root.resolve() / "axioma-office-dedicated-delivery"),
            "--revision", "b" * 40, "--wheelhouse", str(wheelhouse),
            "--lock", str(box.source / "ops" / "virtualoffice" / "worker-requirements.lock")]


@requires_sudo
def test_the_worker_installer_is_checked_before_anything_is_stopped(box):
    wheelhouse = box.work / "wheelhouse"
    wheelhouse.mkdir()
    result = box.activate(skip_workers=False, extra=["--worker-wheelhouse", str(wheelhouse)])
    assert result.returncode == 0, result.stderr
    calls = box.calls()
    check = _position(calls, "install-invitation-worker-release.sh", "--check")
    expected = _worker_check_call(box, wheelhouse)
    assert calls[check] == expected
    # Nothing that changes a unit comes before it, and the build at step 12 repeats its arguments.
    assert not any(call[0] == str(box.systemctl) and call[1] != "show" for call in calls[:check])
    install = _position(calls, "install-invitation-worker-release.sh", "--release")
    assert _position(calls, "/systemctl", "stop") < install
    assert calls[install] == expected[:1] + expected[2:]


@requires_sudo
def test_a_refused_worker_check_stops_nothing(box):
    wheelhouse = box.work / "wheelhouse"
    wheelhouse.mkdir()
    result = box.activate(skip_workers=False, extra=["--worker-wheelhouse", str(wheelhouse)],
                          JAX_OFFICE_PAIR_TEST_WORKER_CHECK_REFUSED="1")
    assert result.returncode == 2
    # The installer's cause, then the line of the activator; and the check is the only call anything recorded.
    assert result.stderr.splitlines()[-2:] == ["simulated worker check refusal",
                                               "invitation worker check refused; nothing was stopped by this run"]
    assert box.calls() == [_worker_check_call(box, wheelhouse)]
    assert not box.stopped_anything() and not box.journal_exists()
    assert box.selection()["jax_platform_revision"] == "a" * 40


@requires_sudo
def test_the_worker_check_is_skipped_for_a_rollback_and_without_workers(box):
    wheelhouse = box.work / "wheelhouse"
    wheelhouse.mkdir()
    assert box.activate(skip_workers=False, extra=["--worker-wheelhouse", str(wheelhouse)],
                        JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    # The rollback of the runbook: the same command with --rollback, wheelhouse and all.  It never
    # reaches step 12, so nothing is asked of the installer it would not run.
    box.reset_calls()
    result = box.activate(skip_workers=False, extra=["--worker-wheelhouse", str(wheelhouse), "--rollback"], timer_active=False)
    _assert_rollback_completed(box, result)
    _assert_rollback_ran_no_worker_installer(box)
    # A forward activation that installs no worker has no build to ask about either.
    box.reset_calls()
    assert box.activate(extra=["--worker-wheelhouse", str(wheelhouse)]).returncode == 0
    assert _worker_release_calls(box) == []


# Final review wave, T4-1 and T4-2: the two refusals that came without a protocol or came too late.
# take_file_lock used to exit by itself, so a runtime lock not taken after the stop printed one
# line and no recovery line; and a resume whose selection a rollback had set back went on to stop,
# upgrade and start, because step 8 never publishes again.


@requires_sudo
def test_a_runtime_lock_held_by_another_process_once_everything_is_stopped_refuses_with_the_recovery_protocol(box):
    # The launcher of every release lends each process it starts a shared hold on the runtime
    # lock for as long as that process lives: one that outlives the stop of its unit holds it here.
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    lock = box.root / ".runtime.lock"
    assert lock.exists()
    held, release = box.work / "runtime-lock-held", box.work / "runtime-lock-release"
    holder = subprocess.Popen(["sudo", "-n", "flock", "-s", str(lock), "/bin/bash", "-c",
                               f'touch "{held}"; while [[ ! -e "{release}" ]]; do sleep 0.05; done'],
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 20
        while not held.exists():
            assert holder.poll() is None and time.monotonic() < deadline, "the holder never took the runtime lock"
            time.sleep(0.05)
        box.reset_calls()
        refused = box.activate(JAX_OFFICE_PAIR_TEST_LOCK_SECONDS="1", timer_active=False)
    finally:
        release.touch()
        _, holder_error = holder.communicate(timeout=30)
    assert holder.returncode == 0, holder_error
    # The stop of this run came first; the refusal is the second lock's: cause, recovery line, way back.
    assert refused.returncode == 1
    assert refused.stderr.splitlines()[-3:] == [
        "runtime lock timeout: a process started by the launcher of a release of this pair holds it",
        "RECOVERY_REQUIRED: Office migration may have modified the database; rerun the same command to resume or pass --rollback",
        "the Office services are stopped; rerun this command or pass --rollback",
    ]
    assert _verbs(box)[-1] == "reset-failed axioma-office-migrate.service"
    assert not any(call[0].endswith("axioma-office-base-install") for call in box.calls())
    assert not box.started("axioma-office-migrate.service") and not box.started("axioma-office-backend.service")
    assert box.journal()["state"] == "DDL_STARTED" and box.selection()["jax_platform_revision"] == "b" * 40
    # The way back the lines name: with the holder gone, the same command resumes.
    box.reset_calls()
    resumed = box.activate(timer_active=False)
    assert resumed.returncode == 0, resumed.stderr
    assert not box.journal_exists() and box.selection()["jax_platform_revision"] == "b" * 40


@requires_sudo
def test_a_runtime_lock_that_is_not_safe_once_everything_is_stopped_refuses_with_the_recovery_protocol(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    # The lock is root's: only root can make it unsafe, as a wrong mode left behind would.
    changed = subprocess.run(["sudo", "-n", "chmod", "0600", str(box.root / ".runtime.lock")], capture_output=True, text=True, check=False)
    assert changed.returncode == 0, changed.stderr
    box.reset_calls()
    refused = box.activate(timer_active=False)
    assert refused.returncode == 1
    assert refused.stderr.splitlines()[-3:] == [
        "unsafe runtime lock: root:root with mode 644 and not a symlink is required",
        "RECOVERY_REQUIRED: Office migration may have modified the database; rerun the same command to resume or pass --rollback",
        "the Office services are stopped; rerun this command or pass --rollback",
    ]
    assert _verbs(box)[-1] == "reset-failed axioma-office-migrate.service" and box.journal()["state"] == "DDL_STARTED"
    assert not any(call[0].endswith("axioma-office-base-install") for call in box.calls())
    repaired = subprocess.run(["sudo", "-n", "chmod", "0644", str(box.root / ".runtime.lock")], capture_output=True, text=True, check=False)
    assert repaired.returncode == 0, repaired.stderr
    box.reset_calls()
    assert box.activate(timer_active=False).returncode == 0 and not box.journal_exists()


def _activation_whose_rollback_set_the_previous_selection_back(box: Box) -> None:
    """DDL_STARTED journal in place, previous release selected again: a rollback failed after
    restoring the selection and printed RESTORE_REQUIRED (its first window)."""
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    refused = box.activate(extra=["--rollback"], JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1", timer_active=False)
    assert refused.returncode == 1 and "RESTORE_REQUIRED" in refused.stderr
    assert box.selection()["jax_platform_revision"] == "a" * 40 and box.journal()["state"] == "DDL_STARTED"
    assert os.readlink(box.root / "current") == f"releases/{box.releases['a'].path.name}"


@requires_sudo
def test_a_resume_whose_selection_names_the_previous_release_is_refused_before_stopping_anything(box):
    # The operator reruns the forward command after a rollback printed RESTORE_REQUIRED.
    _activation_whose_rollback_set_the_previous_selection_back(box)
    box.reset_calls()
    resumed = box.activate(timer_active=False)
    assert resumed.returncode == 1
    assert resumed.stderr.splitlines()[-2:] == [
        f"the selection names {box.releases['a'].path.resolve()} and not the release the journal says was published: "
        f"{(box.root / 'releases' / box.releases['b'].path.name).resolve()}",
        RESUME_LINE,
    ]
    # Nothing was stopped, upgraded or started; the journal stays where the rollback needs it.
    assert box.calls() == [] and box.journal()["state"] == "DDL_STARTED"
    assert box.selection()["jax_platform_revision"] == "a" * 40
    # The way back the line names: the same rollback completes (here the dump was never needed).
    box.reset_calls()
    _assert_rollback_completed(box, box.activate(extra=["--rollback"], timer_active=False))


@requires_sudo
def test_a_resume_whose_selection_is_invalid_is_refused_before_stopping_anything_and_the_rollback_repairs_it(box):
    _activation_whose_rollback_set_the_previous_selection_back(box)
    selection = box.root / "platform-pair-selection.json"
    selection.unlink()
    selection.write_text("{\n", encoding="utf-8")
    box.reset_calls()
    resumed = box.activate(timer_active=False)
    assert resumed.returncode == 1
    assert resumed.stderr.splitlines()[-2:] == [
        "Office pair selection is invalid",
        RESUME_LINE,
    ]
    assert box.calls() == [] and box.journal()["state"] == "DDL_STARTED"
    box.reset_calls()
    _assert_rollback_completed(box, box.activate(extra=["--rollback"], timer_active=False))


# Item 10 of the final wave: every refusal of a resume names the way back, and a lock that
# cannot be opened follows the protocol like one that cannot be taken.

# The one line of every refused resume: the activation that was interrupted had already
# stopped the Office, and the same command refuses again the same way.
RESUME_LINE = ("the Office services were stopped by the activation that was interrupted and its journal remains; "
               "this command refuses again the same way, so the way back is the same command with --rollback")
ANOTHER_DIGEST = "the journal was started with another predecessor digest: pass the manifest digest of the release that was active before it"
REFUSING_ATTESTOR = "#!/usr/bin/python3\nimport sys\nsys.stderr.write('pair artifact readiness: simulated refusal\\n')\nsys.exit(1)\n"


def _root(*command: str) -> None:
    """Run one command as root against the disposable tree; anything else is refused by name."""
    done = subprocess.run(["sudo", "-n", *command], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


@requires_sudo
def test_a_resume_whose_reviewed_release_changed_its_digest_is_refused_before_stopping_anything_and_names_the_way_back(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    manifest = box.releases["b"].path / "pair-manifest.json"
    manifest.write_text(manifest.read_text(encoding="utf-8") + " ", encoding="utf-8")
    box.reset_calls()
    resumed = box.activate(timer_active=False)
    assert resumed.returncode == 1
    assert resumed.stderr.splitlines()[-2:] == ["unexpected manifest digest", RESUME_LINE]
    assert box.calls() == [] and box.journal()["state"] == "DDL_STARTED"
    assert box.selection()["jax_platform_revision"] == "b" * 40
    box.reset_calls()
    _assert_rollback_completed(box, box.activate(extra=["--rollback"], timer_active=False))


@requires_sudo
def test_a_resume_whose_release_the_attester_refuses_is_refused_before_stopping_anything_and_names_the_way_back(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    _script(box.root / "libexec" / "pair_artifact_readiness.py", REFUSING_ATTESTOR)
    box.reset_calls()
    resumed = box.activate(timer_active=False)
    assert resumed.returncode == 1
    # The attester's own line passes unfiltered; the line of the resume comes after it.
    assert resumed.stderr.splitlines()[-2:] == ["pair artifact readiness: simulated refusal", RESUME_LINE]
    assert box.calls() == [] and box.journal()["state"] == "DDL_STARTED"
    box.reset_calls()
    _assert_rollback_completed(box, box.activate(extra=["--rollback"], timer_active=False))


@requires_sudo
def test_a_resume_with_another_predecessor_digest_is_refused_before_stopping_anything_and_names_the_way_back_at_either_journal_state(box):
    # The command line repeats the digest of the release that was active before; another one
    # refuses the run.  The journal is written by step 8 only, after the stop of step 6: at
    # either state the Office was already stopped by the interrupted activation, so the refusal
    # names the way back before the durable mark too.
    assert box.activate(JAX_OFFICE_PAIR_TEST_KILL_AT="after_publish").returncode != 0
    assert box.journal()["state"] == "PRE_DDL"
    box.reset_calls()
    refused = box.activate(extra=["--previous-manifest-sha256", "f" * 64], timer_active=False)
    assert refused.returncode == 1
    assert refused.stderr.splitlines()[-2:] == [ANOTHER_DIGEST, RESUME_LINE]
    assert box.calls() == [] and box.journal()["state"] == "PRE_DDL"
    # The right digest resumes that activation up to its migration, which fails as before.
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1", timer_active=False).returncode == 1
    assert box.journal()["state"] == "DDL_STARTED"
    box.reset_calls()
    refused = box.activate(extra=["--previous-manifest-sha256", "f" * 64], timer_active=False)
    assert refused.returncode == 1
    assert refused.stderr.splitlines()[-2:] == [ANOTHER_DIGEST, RESUME_LINE]
    assert box.calls() == [] and box.journal()["state"] == "DDL_STARTED"
    # The way back the line names: the rollback, with the digest the journal was started with.
    box.reset_calls()
    _assert_rollback_completed(box, box.activate(extra=["--rollback"], timer_active=False))


# Item 12 of the final wave: step 4 runs with the journal at PRE_DDL too, and the Office was
# stopped by the activation that was interrupted at either state.  Every refusal of a command
# that finds a journal of this release and is not the rollback names the way back; a rollback,
# which is that way, keeps the cause alone.


@requires_sudo
def test_with_a_journal_at_pre_ddl_a_reviewed_release_that_changed_its_digest_is_refused_names_the_way_back_and_the_command_finishes_once_restored(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_KILL_AT="after_publish").returncode != 0
    assert box.journal()["state"] == "PRE_DDL"
    manifest = box.releases["b"].path / "pair-manifest.json"
    reviewed = manifest.read_text(encoding="utf-8")
    manifest.write_text(reviewed + " ", encoding="utf-8")
    box.reset_calls()
    refused = box.activate(timer_active=False)
    assert refused.returncode == 1
    assert refused.stderr.splitlines()[-2:] == ["unexpected manifest digest", RESUME_LINE]
    assert box.calls() == [] and box.journal()["state"] == "PRE_DDL"
    # The manifest as reviewed again: the same command finishes that activation.
    manifest.write_text(reviewed, encoding="utf-8")
    box.reset_calls()
    finished = box.activate(timer_active=False)
    assert finished.returncode == 0, finished.stderr
    assert not box.journal_exists()


@requires_sudo
def test_with_a_journal_at_pre_ddl_a_refusing_attester_is_refused_names_the_way_back_and_the_command_finishes_once_it_answers(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_KILL_AT="after_publish").returncode != 0
    assert box.journal()["state"] == "PRE_DDL"
    attestor = box.root / "libexec" / "pair_artifact_readiness.py"
    _script(attestor, REFUSING_ATTESTOR)
    box.reset_calls()
    refused = box.activate(timer_active=False)
    assert refused.returncode == 1
    # The attester's own line passes unfiltered; the line of the way back comes after it.
    assert refused.stderr.splitlines()[-2:] == ["pair artifact readiness: simulated refusal", RESUME_LINE]
    assert box.calls() == [] and box.journal()["state"] == "PRE_DDL"
    # The attestor answers again: the same command finishes that activation.
    _script(attestor, ATTESTOR)
    box.reset_calls()
    finished = box.activate(timer_active=False)
    assert finished.returncode == 0, finished.stderr
    assert not box.journal_exists()


@requires_sudo
def test_a_rollback_with_another_predecessor_digest_is_refused_before_stopping_anything_and_keeps_the_cause_alone(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    box.reset_calls()
    refused = box.activate(extra=["--rollback", "--previous-manifest-sha256", "f" * 64], timer_active=False)
    assert refused.returncode == 1
    # The rollback is the way back itself: the cause alone says which digest to pass.
    assert refused.stderr.splitlines()[-1] == ANOTHER_DIGEST and RESUME_LINE not in refused.stderr
    assert box.calls() == [] and box.journal()["state"] == "DDL_STARTED"


@requires_sudo
def test_an_activation_lock_that_cannot_be_opened_refuses_with_the_protocol_of_a_run_that_stopped_nothing(box):
    # A directory of root with the right mode passes the owner and mode check and cannot be
    # opened for writing, like a lock on a read-only pair root: the shell's exec would die there.
    lock = box.root / ".activation.lock"
    _root("install", "-d", "-o", "root", "-g", "root", "-m", "0644", str(lock))
    try:
        refused = box.activate()
    finally:
        _root("rmdir", str(lock))
    assert refused.returncode == 1
    assert refused.stderr.splitlines()[-2:] == [
        "activation lock could not be opened for writing",
        "nothing was stopped by this run; rerun this command once the lock can be taken",
    ]
    assert box.calls() == [] and not box.journal_exists()
    assert box.selection()["jax_platform_revision"] == "a" * 40
    # With the lock path back to what the script creates, the same command activates.
    assert box.activate().returncode == 0


@requires_sudo
def test_a_runtime_lock_that_cannot_be_opened_once_everything_is_stopped_refuses_with_the_recovery_protocol(box):
    assert box.activate(JAX_OFFICE_PAIR_TEST_MIGRATION_FAILS="1").returncode == 1
    lock = box.root / ".runtime.lock"
    _root("rm", "-f", str(lock))
    _root("install", "-d", "-o", "root", "-g", "root", "-m", "0644", str(lock))
    box.reset_calls()
    try:
        refused = box.activate(timer_active=False)
    finally:
        _root("rmdir", str(lock))
    assert refused.returncode == 1
    assert refused.stderr.splitlines()[-3:] == [
        "runtime lock could not be opened for writing",
        "RECOVERY_REQUIRED: Office migration may have modified the database; rerun the same command to resume or pass --rollback",
        "the Office services are stopped; rerun this command or pass --rollback",
    ]
    assert _verbs(box)[-1] == "reset-failed axioma-office-migrate.service" and box.journal()["state"] == "DDL_STARTED"
    assert not any(call[0].endswith("axioma-office-base-install") for call in box.calls())
    # The way back the lines name: with the lock path repaired, the same command resumes.
    box.reset_calls()
    assert box.activate(timer_active=False).returncode == 0 and not box.journal_exists()
