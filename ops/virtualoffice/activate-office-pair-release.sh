#!/bin/bash
# Root-only, recoverable upgrade of the already adopted Office pair and its rollback.
# Twin of ops/migration/activate-platform-pair-release.sh: transaction() is duplicated
# on purpose, because the classic is JAX's production activation path and this plan does not touch it.
#
# The interpreter is absolute so that a hostile caller PATH cannot keep the script
# from starting; PATH is then fixed and the loader and shell startup variables are
# dropped before any child runs.  OP 531.
set -euo pipefail
umask 077
PATH=/usr/sbin:/usr/bin:/sbin:/bin
unset LD_PRELOAD LD_LIBRARY_PATH LD_AUDIT LD_DEBUG BASH_ENV ENV CDPATH PYTHONPATH PYTHONHOME PYTHONSTARTUP PROMPT_COMMAND

PY=/usr/bin/python3
ROOT=/opt/axioma-office-pair
STATE_ROOT=/etc/axioma-office
SOURCE_ROOT=/opt/jax-platform-pair/releases
BACKUP_ROOT=/srv/jax-data/respaldo-oficina
DELIVERY_ROOT=/opt/axioma-office-dedicated-delivery
LIBEXEC=/usr/local/libexec
UNIT_DIR=/etc/systemd/system
SYSTEMCTL=/usr/bin/systemctl
HEALTH=/usr/bin/curl
BACKEND_UNIT=axioma-office-backend.service
MIGRATE_UNIT=axioma-office-migrate.service
TIMER_UNIT=axioma-office-delivery.timer
DELIVERY_UNIT=axioma-office-delivery.service
RECOVERY_LINE='RECOVERY_REQUIRED: Office migration may have modified the database; rerun the same command to resume or pass --rollback'
RESTORE_LINE='RESTORE_REQUIRED: the previous release cannot run on the migrated schema or privileges; restore the pre-upgrade dump (runbook section 5)'
TIMER_WARNING='WARNING: delivery timer left disabled; rerun enable-office-delivery-timer.sh after fixing its preflight'
LOCK_WAIT=30
STAGE_DIR=

usage() {
  echo 'usage: axioma-office-pair-activate --release RELEASE --source REPOSITORY --revision SHA --expected-jax-sha SHA --expected-manifest-sha256 SHA --previous-manifest-sha256 SHA --measured-grantee-host HOST [--worker-wheelhouse DIR] [--skip-workers] [--rollback]'
}

RELEASE= SOURCE= REVISION= JAX= EXPECTED= PREVIOUS= MEASURED_HOST= WHEELHOUSE= TEST_ROOT=
skip_workers=0 rollback=0
while [[ $# -gt 0 ]]; do
  option=$1
  case $option in
    --release|--source|--revision|--expected-jax-sha|--expected-manifest-sha256|--previous-manifest-sha256|--measured-grantee-host|--worker-wheelhouse|--root)
      [[ $# -ge 2 && -n ${2-} ]] || { echo "option $option requires a value" >&2; exit 2; }
      value=$2
      case $option in
        --release) RELEASE=$value ;;
        --source) SOURCE=$value ;;
        --revision) REVISION=$value ;;
        --expected-jax-sha) JAX=$value ;;
        --expected-manifest-sha256) EXPECTED=$value ;;
        --previous-manifest-sha256) PREVIOUS=$value ;;
        --measured-grantee-host) MEASURED_HOST=$value ;;
        --worker-wheelhouse) WHEELHOUSE=$value ;;
        --root) TEST_ROOT=$value ;;
      esac
      shift ;;
    --skip-workers) skip_workers=1 ;;
    --rollback) rollback=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $option" >&2; exit 2 ;;
  esac
  shift
done
if [[ $(/usr/bin/id -u) != 0 || ! ($REVISION =~ ^[0-9a-f]{40}$ && $JAX =~ ^[0-9a-f]{40}$ && $EXPECTED =~ ^[0-9a-f]{64}$ && $PREVIOUS =~ ^[0-9a-f]{64}$) || -z $RELEASE || -z $SOURCE || -z $MEASURED_HOST ]]; then
  echo 'root, a release, a source repository, both full revisions, both manifest digests and a measured DB grantee host required' >&2
  exit 2
fi
if [[ $rollback == 0 && $skip_workers == 0 && -z $WHEELHOUSE ]]; then
  echo '--worker-wheelhouse is required unless --skip-workers is passed' >&2
  exit 2
fi

# Test hooks exist only for a root run against a tree that really lives under
# /tmp; there every real path below hangs from that tree, and only the stand-ins
# the harness wrote are exempt from the root ownership checks.
TEST_MODE=0 KILL_AT=
if [[ -n $TEST_ROOT ]]; then
  tmp_real=$(/usr/bin/realpath -e -- /tmp)
  root_real=$(/usr/bin/realpath -e -- "$TEST_ROOT") || { echo 'test root rejected' >&2; exit 2; }
  if [[ ${JAX_OFFICE_PAIR_TEST_MODE:-} != 1 || ! -d $TEST_ROOT || $root_real != "$tmp_real/"* ]]; then
    echo 'test root rejected' >&2
    exit 2
  fi
  TEST_MODE=1 ROOT=$root_real
  STATE_ROOT=$ROOT/state SOURCE_ROOT=$ROOT/source-releases BACKUP_ROOT=$ROOT/respaldo-oficina
  DELIVERY_ROOT=$ROOT/axioma-office-dedicated-delivery LIBEXEC=$ROOT/usr-local-libexec UNIT_DIR=$ROOT/systemd-system
elif [[ ${JAX_OFFICE_PAIR_TEST_MODE:-} == 1 ]]; then
  echo 'test mode requires --root under /tmp' >&2
  exit 2
fi
SELECTION=$STATE_ROOT/platform-pair-selection.json
DEPLOYMENT_ENV=$STATE_ROOT/deployment.env
RUNTIME_ENV=$STATE_ROOT/runtime.env
if [[ $TEST_MODE == 1 ]]; then
  SELECTION=$ROOT/platform-pair-selection.json DEPLOYMENT_ENV=$ROOT/deployment.env RUNTIME_ENV=$ROOT/runtime.env
fi
JOURNAL=$ROOT/activation-journal.json
HELPER=$ROOT/libexec/pair_artifact_readiness.py
SNAPSHOTS=$ROOT/helper-snapshots
# The journal and the selection always name the installed destination, never the
# reviewed source: the launcher only accepts a release directly under ROOT/releases.
TARGET=$ROOT/releases/$REVISION-$JAX
WORKER_DIR=$SOURCE/ops/virtualoffice
TIMER_SCRIPT=$SOURCE/ops/virtualoffice/enable-office-delivery-timer.sh
WORKER_LOCK=$SOURCE/ops/virtualoffice/worker-requirements.lock
PROVISIONER=$LIBEXEC/axioma-office-db-runtime/provision-db-runtime.sh
ADMIN_TRANSPORT=$LIBEXEC/axioma-office-mariadb-admin
BASE_INSTALL=$LIBEXEC/axioma-office-base-install
PAIR_INSTALL=$LIBEXEC/axioma-office-pair-install
BACKUP=$LIBEXEC/axioma-office-db-backup
if [[ $TEST_MODE == 1 ]]; then
  for hook in JAX_OFFICE_PAIR_SYSTEMCTL_BIN JAX_OFFICE_PAIR_HEALTH_BIN; do
    [[ -n ${!hook:-} && -f ${!hook} && -x ${!hook} && ! -L ${!hook} ]] || { echo "test tool rejected: $hook" >&2; exit 2; }
  done
  SYSTEMCTL=$JAX_OFFICE_PAIR_SYSTEMCTL_BIN
  HEALTH=$JAX_OFFICE_PAIR_HEALTH_BIN
  [[ -z ${JAX_OFFICE_PAIR_PROVISIONER_BIN:-} ]] || PROVISIONER=$JAX_OFFICE_PAIR_PROVISIONER_BIN
  [[ -z ${JAX_OFFICE_PAIR_BACKUP_BIN:-} ]] || BACKUP=$JAX_OFFICE_PAIR_BACKUP_BIN
  [[ -z ${JAX_OFFICE_PAIR_BASE_INSTALL_BIN:-} ]] || BASE_INSTALL=$JAX_OFFICE_PAIR_BASE_INSTALL_BIN
  [[ -z ${JAX_OFFICE_PAIR_PAIR_INSTALL_BIN:-} ]] || PAIR_INSTALL=$JAX_OFFICE_PAIR_PAIR_INSTALL_BIN
  [[ -z ${JAX_OFFICE_PAIR_WORKER_INSTALL_DIR:-} ]] || WORKER_DIR=$JAX_OFFICE_PAIR_WORKER_INSTALL_DIR
  case ${JAX_OFFICE_PAIR_TEST_KILL_AT:-} in
    ''|after_selection|after_current|after_publish) KILL_AT=${JAX_OFFICE_PAIR_TEST_KILL_AT:-} ;;
    *) echo 'test kill point rejected' >&2; exit 2 ;;
  esac
fi

# 1. Everything this script executes or reads must be there, root's, and of the
# audited mode, before anything is stopped.  The installer of each tool checks
# its own inputs again.
[[ -d $SOURCE && ! -L $SOURCE ]] || { echo 'source repository is absent or a symlink' >&2; exit 2; }
if [[ $skip_workers == 0 ]]; then
  [[ -d $WHEELHOUSE && ! -L $WHEELHOUSE ]] || { echo 'worker wheelhouse is absent or a symlink' >&2; exit 2; }
fi
require_tool() {  # $1 path, $2 what, $3 script | env
  local mode
  [[ -f $1 && ! -L $1 ]] || { echo "$2 is absent or not a regular file: $1" >&2; exit 1; }
  mode=$(stat -c '%a' "$1")
  if [[ $3 == script ]]; then
    [[ -x $1 && ( $mode == 750 || $mode == 755 ) ]] || { echo "$2 must be executable and 0750 or 0755: $1" >&2; exit 1; }
  else
    [[ $mode == 600 ]] || { echo "$2 must be 0600: $1" >&2; exit 1; }
  fi
  if [[ $TEST_MODE != 1 ]]; then
    [[ $(stat -c '%U:%G' "$1") == root:root ]] || { echo "$2 is not root:root: $1" >&2; exit 1; }
  fi
}
require_tool "$PROVISIONER" 'runtime DB provisioner' script
require_tool "$BASE_INSTALL" 'base runtime installer' script
require_tool "$PAIR_INSTALL" 'pair installer' script
require_tool "$BACKUP" 'database backup' script
require_tool "$WORKER_DIR/install-invitation-worker-release.sh" 'invitation worker installer' script
require_tool "$WORKER_DIR/install-office-delivery-runtime.sh" 'delivery runtime installer' script
require_tool "$TIMER_SCRIPT" 'delivery timer script' script
require_tool "$DEPLOYMENT_ENV" 'deployment environment' env
require_tool "$RUNTIME_ENV" 'runtime environment' env
[[ -f $HELPER && ! -L $HELPER && ( $TEST_MODE == 1 || $(stat -c '%U:%G' "$HELPER") == root:root ) ]] || { echo 'pair attestor is absent or not root:root' >&2; exit 1; }

# The API is probed where the runtime environment says it listens; the launcher
# applies the same rule, and nothing else of that file is read.
BIND= PORT=
read -r BIND PORT < <("$PY" -Es - "$RUNTIME_ENV" <<'PY'
import ipaddress, sys
from pathlib import Path
values = {}
for line in Path(sys.argv[1]).read_text(encoding='utf-8').splitlines():
    if line and not line.startswith('#') and '=' in line:
        key, value = line.split('=', 1)
        values.setdefault(key, value)
try:
    address = ipaddress.ip_address(values['OFFICE_BACKEND_BIND'])
    port = int(values['OFFICE_BACKEND_PORT'])
    if address.version != 4 or not address.is_private or not 1024 <= port <= 65535:
        raise ValueError
except (KeyError, ValueError):
    raise SystemExit('the runtime environment must name a private IPv4 bind address and a port from 1024 to 65535')
print(address, port)
PY
) || { echo 'the Office runtime environment cannot be read' >&2; exit 1; }
[[ -n $BIND && -n $PORT ]] || { echo 'the Office runtime environment cannot be read' >&2; exit 1; }

trap '[[ -z $STAGE_DIR ]] || rm -rf -- "$STAGE_DIR"' EXIT
trap 'exit 1' HUP INT TERM

recovery_required() { echo "$1" >&2; echo "$RECOVERY_LINE" >&2; exit 1; }
# Every exit below that leaves the journal at DDL_STARTED prints the recovery line;
# the services stay as they are.
transaction_failed() { recovery_required "$1"; }
stopped_fail() {
  echo "$1" >&2
  echo 'the Office services are stopped; rerun this command or pass --rollback' >&2
  exit 1
}
list_receipts() {
  local receipts=() path
  for path in "$BACKUP_ROOT"/pre-upgrade/*/receipt.json; do
    if [[ -f $path ]]; then receipts+=("$path"); fi
  done
  if (( ${#receipts[@]} == 0 )); then
    echo 'no pre-upgrade backup receipt was found' >&2
    return 0
  fi
  # Directory names start with their UTC time, so glob order is chronological.
  printf '%s\n' "${receipts[@]}" | tail -n 3 | sed 's/^/pre-upgrade backup receipt: /' >&2
}
restore_required() {
  echo "$1" >&2
  echo "$RESTORE_LINE" >&2
  list_receipts
  exit 1
}
rollback_failed() {
  echo "$1" >&2
  echo 'the rollback stopped here: the previous release is selected but the Office services are down; finish by hand from the runbook' >&2
  exit 1
}
gate_fail() {  # inside the stop gate: a committed migration keeps its recovery line
  if [[ $journal_state == DDL_STARTED ]]; then recovery_required "$1"; fi
  stopped_fail "$1"
}

unit_property() {  # $1 property, $2 unit
  local value
  value=$("$SYSTEMCTL" show --value --property="$1" "$2") || { echo "cannot read $1 of $2" >&2; exit 1; }
  printf '%s\n' "$value"
}
read_unit() {  # $1 unit
  state=$(unit_property ActiveState "$1")
  sub=$(unit_property SubState "$1")
  pid=$(unit_property MainPID "$1")
  result=$(unit_property Result "$1")
}
# A stop the manager refuses is not a stop, whatever the unit reports next.
require_stopped() {  # $1 unit, $2 its ActiveState before the stop, $3 failure function
  local unit=$1 before=$2 fail=$3 state sub pid result
  read_unit "$unit"
  if [[ $state == failed || $result != success ]]; then
    # A unit that had already failed keeps that state and result across a stop
    # until it is reset, so the failure predates this stop.  A unit that was
    # running a moment ago had to stop cleanly; its failure is not reset here.
    [[ $before != active ]] || "$fail" "service did not stop cleanly: $unit"
    "$SYSTEMCTL" reset-failed "$unit" || :
    read_unit "$unit"
  fi
  [[ $state == inactive && $sub == dead && $pid == 0 && $result == success ]] || "$fail" "service did not stop cleanly: $unit"
}
web_service_effective() {  # the API unit must be running one main process, not restarting
  read_unit "$BACKEND_UNIT"
  [[ $state == active && $sub == running && $pid =~ ^[1-9][0-9]*$ && $result == success ]]
}
migration_clean() {  # the oneshot migrator must have ended active/exited with success
  read_unit "$MIGRATE_UNIT"
  [[ $state == active && $sub == exited && $pid == 0 && $result == success ]]
}
probe() { "$HEALTH" --silent --output /dev/null --write-out %{http_code} --max-time 1 "$1"; }
start_and_verify() {  # $1 release that must answer, $2 its manifest digest, $3 failure function
  local probe_pid code deadline
  "$SYSTEMCTL" start "$BACKEND_UNIT" || :
  deadline=$((SECONDS + 10))
  while :; do
    web_service_effective || "$3" 'web service did not become healthy'
    probe_pid=$pid
    code=$(probe "http://$BIND:$PORT/api/apariencia") || code=000
    # The PID is read again around every probe: a restart in between answers for another process.
    web_service_effective || "$3" 'web service did not become healthy'
    [[ $pid == "$probe_pid" ]] || "$3" 'web service did not become healthy'
    if [[ $code != 200 ]]; then
      (( SECONDS < deadline )) || "$3" 'web service did not become healthy'
      sleep 1
      continue
    fi
    probe_pid=$pid
    code=$(probe "http://$BIND:$PORT/api/virtual-office/session") || code=000
    web_service_effective || "$3" 'web service did not become healthy'
    [[ $pid == "$probe_pid" ]] || "$3" 'web service did not become healthy'
    [[ $code == 401 ]] || "$3" 'Office session endpoint is not served by the selected release'
    break
  done
  "$PY" -Es - "$ROOT" "$SELECTION" "$1" "$2" "$pid" <<'PY' || "$3" 'the web process does not belong to the selected release'
import hashlib, json, sys
from pathlib import Path
root, selection, release, expected, pid = sys.argv[1:6]
root, selection, release = Path(root), Path(selection), Path(release)
x = json.loads(selection.read_text(encoding='utf-8'))
release = release.resolve(strict=True)
if (root / 'current').resolve(strict=True) != release or Path(x['release']).resolve(strict=True) != release:
    raise SystemExit('selection/current mismatch after start')
if hashlib.sha256((release / 'pair-manifest.json').read_bytes()).hexdigest() != expected or x.get('manifest_sha256') != expected:
    raise SystemExit('unexpected post-start manifest')
try:
    environment = (Path('/proc') / pid / 'environ').read_bytes().split(b'\0')
except OSError as error:
    raise SystemExit(f'cannot read the environment of the web process {pid}') from error
if ('JAX_REPO_PATH=' + str(release / 'jax')).encode() not in environment:
    raise SystemExit('web process does not belong to selected release')
PY
}
refit_timer() {  # $1 = revision whose delivery units and files must be the installed ones
  if [[ $timer_was_active == 1 ]]; then
    "$TIMER_SCRIPT" --source "$SOURCE" --revision "$1" 1>&2 || echo "$TIMER_WARNING" >&2
  fi
}
receipt_of_revision() {  # newest pre-upgrade receipt of this revision, if any
  local receipt newest=
  for receipt in "$BACKUP_ROOT"/pre-upgrade/*-"${REVISION:0:8}"/receipt.json; do
    if [[ -f $receipt ]]; then newest=$receipt; fi
  done
  [[ -z $newest ]] || printf '%s\n' "$newest"
  return 0
}

# The helpers and units the installers of the upgrade replace are recorded under
# the digest of the release that was active before, and only that release's
# rollback uses them.  Restoring writes new inodes, never in place: this script is itself one
# of the files of the upgrade.  Files the new release adds and the previous one
# never had are left in place: the restored readiness does not look at them.
snapshot_of() { printf '%s/%s.tar' "$SNAPSHOTS" "$1"; }
snapshot_ok() {  # $1 digest naming the snapshot
  local snapshot; snapshot=$(snapshot_of "$1")
  [[ -f $snapshot && -f $snapshot.sha256 ]] || return 1
  (cd "$SNAPSHOTS" && sha256sum --check --status -- "$1.tar.sha256")
}
save_helpers() {  # $1 digest naming the snapshot
  local snapshot tree helpers units
  snapshot=$(snapshot_of "$1")
  helpers=("$LIBEXEC"/axioma-office-*)
  units=("$UNIT_DIR"/axioma-office-*)
  [[ -d ${helpers[0]} || -f ${helpers[0]} ]] && [[ -d $LIBEXEC/axioma-office-db-runtime && -d $ROOT/libexec ]] || {
    echo 'installed Office helpers are missing' >&2
    return 1
  }
  [[ -f ${units[0]} && -f $UNIT_DIR/axioma-office-backend.service && -f $UNIT_DIR/axioma-office-migrate.service ]] || {
    echo 'installed Office units are missing' >&2
    return 1
  }
  STAGE_DIR=$(mktemp -d "$SNAPSHOTS/.new.XXXXXXXX") || return 1
  tree=$STAGE_DIR/tree
  mkdir -p "$tree/usr/local/libexec" "$tree/etc/systemd/system" "$tree/opt/axioma-office-pair" || return 1
  cp -a "${helpers[@]}" "$tree/usr/local/libexec/" && cp -a "$ROOT/libexec" "$tree/opt/axioma-office-pair/libexec" \
    && cp -a "${units[@]}" "$tree/etc/systemd/system/" \
    && tar -cpf "$STAGE_DIR/snapshot.tar" -C "$tree" . || return 1
  printf '%s  %s.tar\n' "$(sha256sum "$STAGE_DIR/snapshot.tar" | cut -d' ' -f1)" "$1" > "$STAGE_DIR/snapshot.sha256" || return 1
  # The digest lands first: a snapshot that exists always has its digest beside it.
  mv -f "$STAGE_DIR/snapshot.sha256" "$snapshot.sha256" && mv -f "$STAGE_DIR/snapshot.tar" "$snapshot" || return 1
  sync -f "$SNAPSHOTS"
  rm -rf -- "$STAGE_DIR"
  STAGE_DIR=
}
restore_helpers() {  # $1 digest naming the snapshot
  local snapshot tree
  snapshot=$(snapshot_of "$1")
  snapshot_ok "$1" || return 1
  STAGE_DIR=$(mktemp -d "$SNAPSHOTS/.restore.XXXXXXXX") || return 1
  tar -xpf "$snapshot" -C "$STAGE_DIR" || return 1
  tree=$STAGE_DIR
  # Entry by entry, never a container of the system: each restored entry keeps
  # its recorded attributes, /usr/local/libexec and the unit directory keep
  # theirs.  --remove-destination gives every file a new inode, because this
  # script is itself one of them.
  find "$tree/usr/local/libexec" -mindepth 1 -maxdepth 1 -exec cp -a --remove-destination -t "$LIBEXEC/" {} + \
    && find "$tree/etc/systemd/system" -mindepth 1 -maxdepth 1 -exec cp -a --remove-destination -t "$UNIT_DIR/" {} + \
    && find "$tree/opt/axioma-office-pair/libexec" -mindepth 1 -maxdepth 1 -exec cp -a --remove-destination -t "$ROOT/libexec/" {} + || return 1
  rm -rf -- "$STAGE_DIR"
  STAGE_DIR=
}
restore_previous_worker() {
  local latest= candidate suffix installed
  for candidate in "$DELIVERY_ROOT".previous.*; do
    [[ -d $candidate && ! -L $candidate ]] || continue
    suffix=${candidate##*.}
    [[ $suffix =~ ^[0-9]+$ ]] || continue
    if [[ -z $latest || $suffix -gt ${latest##*.} ]]; then latest=$candidate; fi
  done
  [[ -n $latest ]] || return 0
  if [[ -e $DELIVERY_ROOT ]]; then
    [[ -d $DELIVERY_ROOT && ! -L $DELIVERY_ROOT ]] || { echo 'the delivery release path is not a directory' >&2; return 1; }
    installed=$("$PY" -Es -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("source_revision", ""))' "$DELIVERY_ROOT/release-manifest.json") || installed=
    # Only a worker release this activation installed is set aside; one it never touched stays.
    [[ $installed == "$REVISION" ]] || return 0
  fi
  mv -T "$DELIVERY_ROOT" "$DELIVERY_ROOT.rolled-back.$(date -u +%Y%m%dT%H%M%SZ)" || return 1
  mv -T "$latest" "$DELIVERY_ROOT"
}
manifest_digest() { sha256sum "$1/pair-manifest.json" | cut -d' ' -f1; }
# Prints the installed release, its platform revision and its manifest digest, after
# checking that the selection and the current link agree and match the manifest.
current_pair() {
  "$PY" -Es - "$ROOT" "$SELECTION" <<'PY'
import hashlib, json, sys
from pathlib import Path
root, selection = Path(sys.argv[1]), Path(sys.argv[2])
keys = {'release', 'jax_platform_revision', 'jax_revision', 'manifest_sha256'}
try:
    x = json.loads(selection.read_text(encoding='utf-8'))
    ok = isinstance(x, dict) and set(x) == keys and all(isinstance(x[k], str) for k in keys)
    release = Path(x['release']).resolve(strict=True)
    ok = ok and release.parent == (root / 'releases').resolve(strict=True) and (root / 'current').resolve(strict=True) == release
    digest = hashlib.sha256((release / 'pair-manifest.json').read_bytes()).hexdigest()
    ok = ok and digest == x['manifest_sha256']
except (OSError, ValueError, KeyError, TypeError):
    ok = False
if not ok:
    raise SystemExit('Office pair selection is invalid')
print(release, x['jax_platform_revision'], digest)
PY
}
check_lineage() {  # $1 release carrying release-lineage.json, $2 the installed predecessor
  "$PY" -Es - "$1/release-lineage.json" "$2/pair-manifest.json" <<'PY'
import json, sys
lineage = json.load(open(sys.argv[1], encoding='utf-8'))
previous = json.load(open(sys.argv[2], encoding='utf-8'))
if (not isinstance(lineage, dict) or lineage.get('schema') != 'axioma.pair-lineage/v1'
        or set(lineage) != {'schema', 'platform_predecessor', 'jax_predecessor'}
        or lineage['platform_predecessor'] != previous.get('jax_platform_revision')
        or lineage['jax_predecessor'] != previous.get('jax_revision')):
    raise SystemExit(1)
PY
}
journal_predecessor_is() {  # the journal must have been started with the predecessor digest on the command line
  "$PY" -Es - "$JOURNAL" "$PREVIOUS" <<'PY'
import base64, json, sys
journal = json.loads(open(sys.argv[1], encoding='utf-8').read())
previous = json.loads(base64.b64decode(journal['previous_selection_b64'], validate=True))
if not isinstance(previous, dict) or previous.get('manifest_sha256') != sys.argv[2]:
    raise SystemExit('the journal was started with another predecessor digest: pass the manifest digest of the release that was active before it')
PY
}

# All writes are atomic and fsync their file and parent directory. PRE_DDL can
# be restored after a crash; once DDL_STARTED is durable no automatic rollback
# is possible, because a migration may have committed.  The journal names the
# installed destination, has exactly the keys the launcher checks, and on a
# rollback is set aside, never dropped.
transaction() { "$PY" -Es - "$@" <<'PY'
import base64, hashlib, json, os, re, sys, tempfile
from pathlib import Path

action, root_s, selection_s, journal_s, target, digest = sys.argv[1:7]
extra = sys.argv[7] if len(sys.argv) > 7 else ''
root, selection, journal = Path(root_s), Path(selection_s), Path(journal_s)
KEYS = {'schema', 'state', 'previous_selection_b64', 'previous_current', 'target_release', 'target_manifest_sha256', 'target_selection_sha256'}

def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY); os.fsync(fd); os.close(fd)
def atomic(path, value):
    fd, temp_s = tempfile.mkstemp(prefix='.'+path.name+'.', dir=path.parent)
    temp = Path(temp_s)
    try:
        os.write(fd, value); os.fsync(fd)
        os.close(fd); fd = -1
        os.chown(temp, 0, 0); os.chmod(temp, 0o644); os.replace(temp, path)
    finally:
        if fd >= 0: os.close(fd)
        try: temp.unlink()
        except FileNotFoundError: pass
    sync_dir(path.parent)
def link(name, destination):
    path = root/name; slot = Path(tempfile.mkdtemp(prefix='.'+name+'.', dir=root)); temp = slot/'value'
    try:
        os.symlink(destination, temp); os.replace(temp, path)
    finally:
        try: temp.unlink()
        except FileNotFoundError: pass
        try: slot.rmdir()
        except OSError: pass
    sync_dir(root)
def pair():
    x = json.loads(selection.read_text())
    if set(x) != {'release', 'jax_platform_revision', 'jax_revision', 'manifest_sha256'}: raise SystemExit('invalid selection')
    release = Path(x['release']).resolve(strict=True); releases = (root/'releases').resolve(strict=True)
    current = (root/'current').resolve(strict=True)
    if release.parent != releases or current != release: raise SystemExit('selection/current mismatch')
    if hashlib.sha256((release/'pair-manifest.json').read_bytes()).hexdigest() != x['manifest_sha256']: raise SystemExit('selection digest mismatch')
    return x, release
def load_journal():
    data = json.loads(journal.read_text())
    if not isinstance(data, dict) or set(data) != KEYS or data.get('schema') != 'axioma.pair-activation/v1': raise SystemExit('invalid activation journal')
    if data['state'] not in ('PRE_DDL', 'DDL_STARTED'): raise SystemExit('invalid activation journal state')
    return data
def checked_journal():
    data = load_journal()
    if data['target_release'] != target or data['target_manifest_sha256'] != digest: raise SystemExit('journal target mismatch: ' + data['state'])
    return data
def target_selection():
    manifest = json.loads((Path(target)/'pair-manifest.json').read_text())
    return json.dumps({'release': target, 'jax_platform_revision': manifest['jax_platform_revision'], 'jax_revision': manifest['jax_revision'], 'manifest_sha256': digest}, separators=(',', ':')).encode()+b'\n'
def previous_pair(data):
    # The selection is the authoritative runtime input: derive the link from the
    # restored bytes instead of replaying a potentially stale relative link.
    previous_selection = base64.b64decode(data['previous_selection_b64'], validate=True)
    prior = json.loads(previous_selection)
    release = Path(prior['release']).resolve(strict=True)
    if release.parent != (root/'releases').resolve(strict=True) or data['previous_current'] != 'releases/'+release.name: raise SystemExit('invalid prior selection in activation journal')
    return previous_selection, release

if action == 'inspect':
    if journal.exists():
        data = load_journal()
        # Another release is mid-activation; with DDL_STARTED its migration may have been committed.
        print(data['state'] if data['target_release'] == target and data['target_manifest_sha256'] == digest else 'OTHER:'+data['state'])
elif action == 'recover':
    if not journal.exists(): raise SystemExit(0)
    data = checked_journal()
    if data['state'] == 'DDL_STARTED': raise SystemExit('RECOVERY_REQUIRED: migration may have modified the database')
    previous_selection, release = previous_pair(data)
    atomic(selection, previous_selection)
    link('current', 'releases/'+release.name)
    pair()
    journal.unlink(); sync_dir(root)
elif action == 'restore-previous':
    data = checked_journal()
    previous_selection, release = previous_pair(data)
    atomic(selection, previous_selection)
    link('current', 'releases/'+release.name)
    pair()
    # The journal stays: until it is set aside no Office process may start either release.
elif action == 'prepare':
    previous = selection.read_bytes(); x, current = pair()
    current = os.readlink(root/'current')
    data = {'schema': 'axioma.pair-activation/v1', 'state': 'PRE_DDL', 'previous_selection_b64': base64.b64encode(previous).decode(),
            'previous_current': current, 'target_release': target, 'target_manifest_sha256': digest, 'target_selection_sha256': hashlib.sha256(target_selection()).hexdigest()}
    atomic(journal, (json.dumps(data, sort_keys=True, separators=(',', ':'))+'\n').encode())
elif action == 'publish':
    atomic(selection, target_selection())
    if extra == 'after_selection': os.kill(os.getpid(), 9)
    link('current', 'releases/'+Path(target).name)
    pair()
    if extra == 'after_current': os.kill(os.getpid(), 9)
elif action == 'ddl':
    data = checked_journal(); x, current = pair()
    if hashlib.sha256(selection.read_bytes()).hexdigest() != data['target_selection_sha256']: raise SystemExit('target selection binding mismatch')
    data['state'] = 'DDL_STARTED'
    atomic(journal, (json.dumps(data, sort_keys=True, separators=(',', ':'))+'\n').encode())
elif action == 'set-aside':
    if not re.fullmatch(r'[0-9A-Za-z-]+', extra): raise SystemExit('invalid set-aside label')
    data = checked_journal()
    if data['state'] != 'DDL_STARTED': raise SystemExit('only a DDL_STARTED journal is set aside')
    aside = root/('activation-journal.rolled-back-'+extra+'.json'); serial = 1
    while aside.exists():
        aside = root/('activation-journal.rolled-back-'+extra+'-'+str(serial)+'.json'); serial += 1
    os.replace(journal, aside); sync_dir(root)
elif action == 'complete':
    journal.unlink(); sync_dir(root)
else: raise SystemExit(2)
PY
}

# 2. One activation at a time per pair root.
take_file_lock() {  # $1 path, $2 mode, $3 fd, $4 shared | exclusive, $5 description
  if [[ ! -e $1 && ! -L $1 ]]; then /usr/bin/install -o root -g root -m "$2" /dev/null "$1"; fi
  [[ ! -L $1 && $(stat -c '%U:%G:%a' "$1") == "root:root:$2" ]] || { echo "unsafe $5 lock" >&2; exit 1; }
  if [[ $4 == exclusive ]]; then
    eval "exec $3>>\"\$1\""
    /usr/bin/flock -x -w "$LOCK_WAIT" "$3" || { echo "$5 lock timeout" >&2; exit 1; }
  else
    eval "exec $3>>\"\$1\""
    /usr/bin/flock -s -w "$LOCK_WAIT" "$3" || { echo "$5 lock timeout" >&2; exit 1; }
  fi
}
take_file_lock "$ROOT/.activation.lock" 644 9 shared activation

# 3. The journal decides whether this is a fresh activation, a resume or a rollback.
journal_state=$(transaction inspect "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED") || { echo 'the activation journal cannot be read' >&2; exit 1; }
case $journal_state in
  OTHER:DDL_STARTED)
    recovery_required 'another release is mid-activation and its migration may have been committed' ;;
  OTHER:*)
    echo 'an activation of another release was interrupted before its migration; rerun that release or pass --rollback with it' >&2
    exit 1 ;;
  PRE_DDL|DDL_STARTED) journal_predecessor_is ;;
esac
if [[ $rollback == 1 && -z $journal_state ]]; then
  echo 'nothing to roll back'
  exit 0
fi
resume=0
if [[ $rollback == 0 && $journal_state == DDL_STARTED ]]; then resume=1; fi

# 4. The reviewed release, still exactly as digested on the command line.
releases_real=$(/usr/bin/realpath -e -- "$SOURCE_ROOT") || { echo 'release root unavailable' >&2; exit 1; }
[[ ! -L $RELEASE ]] || { echo 'unsafe release' >&2; exit 1; }
release_real=$(/usr/bin/realpath -e -- "$RELEASE") || { echo 'unsafe release' >&2; exit 1; }
[[ $release_real == "$releases_real/"* && $release_real != "$releases_real" && -d $release_real ]] || { echo 'unsafe release' >&2; exit 1; }
RELEASE=$release_real
[[ $(manifest_digest "$RELEASE") == "$EXPECTED" ]] || { echo 'unexpected manifest digest' >&2; exit 1; }
"$PY" -Es "$HELPER" "$RELEASE" "$REVISION" "$JAX" || exit 1

# 5. Fresh activation: everything that can refuse runs before anything is stopped.
if [[ $rollback == 0 && -z $journal_state ]]; then
  [[ -f $SELECTION && ! -L $SELECTION && ( $TEST_MODE == 1 || $(stat -c '%U:%G:%a' "$SELECTION") == root:root:644 ) ]] || { echo 'Office pair selection is absent or not root:root 0644' >&2; exit 1; }
  current_line=$(current_pair) || { echo 'nothing was stopped' >&2; exit 1; }
  read -r previous previous_revision previous_digest <<<"$current_line"
  # The same command run again after its success names the release it activated as predecessor.
  if [[ $previous == "$TARGET" && $previous_digest == "$EXPECTED" ]]; then
    echo "Office pair activated $TARGET"
    echo 'this release is already active: nothing to do' >&2
    exit 0
  fi
  [[ $previous_digest == "$PREVIOUS" ]] || { echo 'predecessor digest mismatch' >&2; exit 1; }
  check_lineage "$RELEASE" "$previous" || { echo 'release lineage does not descend from current pair' >&2; exit 1; }
  # The installer's own stderr passes unfiltered: a refusal to stage names the
  # cause it was chained from, which is the line the operator needs.  Its stdout
  # moves to stderr too: stdout carries only this script's own two lines.
  "$PAIR_INSTALL" --stage-only --source-release "$RELEASE" --expected-platform-sha "$REVISION" --expected-jax-sha "$JAX" --expected-manifest-sha256 "$EXPECTED" 1>&2 || {
    echo "pair installer refused to stage $TARGET" >&2
    exit 1
  }
  [[ $(manifest_digest "$TARGET") == "$EXPECTED" ]] || { echo 'staged pair manifest digest mismatch' >&2; exit 1; }
  backup_dir=$BACKUP_ROOT/pre-upgrade/$(date -u +%Y%m%dT%H%M%SZ)-${REVISION:0:8}
  /usr/bin/install -d -o root -g root -m 0700 "$backup_dir"
  "$BACKUP" --output-dir "$backup_dir" 1>&2 || { echo 'database backup refused; nothing was stopped' >&2; exit 1; }
fi

# 6. The mail timer first: its service requires the migrator, so leaving it
# active would start a migration in the middle of this window.
timer_was_active=0
before=$(unit_property ActiveState "$TIMER_UNIT")
if [[ $before == active ]]; then timer_was_active=1; fi
"$SYSTEMCTL" stop "$TIMER_UNIT" || gate_fail "service did not stop cleanly: $TIMER_UNIT"
require_stopped "$TIMER_UNIT" "$before" gate_fail
before=$(unit_property ActiveState "$DELIVERY_UNIT")
if [[ $before != inactive && $before != failed ]]; then
  "$SYSTEMCTL" stop "$DELIVERY_UNIT" || gate_fail "service did not stop cleanly: $DELIVERY_UNIT"
  require_stopped "$DELIVERY_UNIT" "$before" gate_fail
fi
for unit in "$BACKEND_UNIT" "$MIGRATE_UNIT"; do
  before=$(unit_property ActiveState "$unit")
  "$SYSTEMCTL" stop "$unit" || gate_fail "service did not stop cleanly: $unit"
  require_stopped "$unit" "$before" gate_fail
done

# 7. With everything stopped the runtime lock is exclusive: no launcher of the
# previous release can start while the selection is being repaired.
take_file_lock "$ROOT/.runtime.lock" 644 8 exclusive runtime
if [[ $journal_state == PRE_DDL ]]; then
  transaction recover "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" || stopped_fail 'the interrupted activation could not be recovered'
  current_line=$(current_pair) || stopped_fail 'the recovered Office pair selection is invalid'
  read -r previous previous_revision previous_digest <<<"$current_line"
  [[ $previous_digest == "$PREVIOUS" ]] || stopped_fail 'the recovered predecessor is not the release named by --previous-manifest-sha256'
fi

if [[ $rollback == 1 ]]; then
  if [[ $journal_state == PRE_DDL ]]; then
    # Nothing was migrated: the previous selection is back, only the services are missing.
    exec 8>&-
    start_and_verify "$previous" "$previous_digest" rollback_failed
    refit_timer "$previous_revision"
    echo "Office pair rolled back to $previous"
    exit 0
  fi
  # The previous release is selected again; the database keeps the migrated
  # schema, so the previous migrator, provisioner and helpers must accept it.
  transaction restore-previous "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" || stopped_fail 'the previous selection could not be restored'
  current_line=$(current_pair) || restore_required 'the previous Office pair selection is invalid'
  read -r previous previous_revision previous_digest <<<"$current_line"
  [[ $previous_digest == "$PREVIOUS" ]] || restore_required 'the journal does not lead to the release named by --previous-manifest-sha256'
  helpers_saved=0
  if [[ -f $(snapshot_of "$previous_digest") ]]; then
    snapshot_ok "$previous_digest" || restore_required 'the helper snapshot of the previous release fails its digest'
    helpers_saved=1
  else
    echo 'no helper snapshot was taken: the base runtime was never replaced, nothing to restore' >&2
  fi
  transaction set-aside "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" "$(date -u +%Y%m%dT%H%M%SZ)" || stopped_fail 'the journal could not be set aside'
  exec 8>&-
  "$SYSTEMCTL" stop "$MIGRATE_UNIT" || rollback_failed "service did not stop cleanly: $MIGRATE_UNIT"
  "$SYSTEMCTL" start "$MIGRATE_UNIT" || :
  migration_clean || restore_required 'migration service did not complete cleanly'
  if [[ $helpers_saved == 1 ]]; then
    restore_helpers "$previous_digest" || restore_required 'the helper snapshot could not be restored'
    "$SYSTEMCTL" daemon-reload || restore_required 'the unit manager could not reload the restored units'
  fi
  "$PROVISIONER" --env "$DEPLOYMENT_ENV" --state-root "$STATE_ROOT" --admin-transport "$ADMIN_TRANSPORT" --skip-os-identities --measured-grantee-host "$MEASURED_HOST" 1>&2 || restore_required 'the previous provisioner refused the migrated privileges'
  restore_previous_worker || rollback_failed 'the previous worker release could not be restored'
  start_and_verify "$previous" "$previous_digest" rollback_failed
  refit_timer "$previous_revision"
  echo "Office pair rolled back to $previous"
  exit 0
fi

# 8. Journal, selection, then the durable mark that a migration may start.  A
# rerun at DDL_STARTED resumes after it without publishing again.
journal_step() { transaction "$@" || stopped_fail 'the activation journal could not be written'; }
if [[ $journal_state != DDL_STARTED ]]; then
  journal_step prepare "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED"
  journal_step publish "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" "$KILL_AT"
  if [[ $KILL_AT == after_publish ]]; then kill -9 $$; fi
  journal_step ddl "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED"
fi
exec 8>&-

# 9. The helpers and units of the new revision.  Those of the previous one are
# recorded first, under the digest of the release that was active before, so
# that only the rollback of this activation can restore them.  The installer's
# own stderr passes unfiltered; a failure here leaves the journal at
# DDL_STARTED, so the same command resumes and --rollback undoes it.
if [[ $resume == 0 || ! -f $(snapshot_of "$PREVIOUS") ]]; then
  /usr/bin/install -d -o root -g root -m 0700 "$SNAPSHOTS"
  save_helpers "$PREVIOUS" || transaction_failed 'the installed helpers could not be recorded before their upgrade'
fi
"$BASE_INSTALL" --source "$SOURCE" --revision "$REVISION" --phase upgrade 1>&2 || transaction_failed 'base runtime upgrade failed'

# 10. The migration of the new revision: the oneshot unit is run once and must
# end active/exited with success; the migrator's own guard decides what is left.
"$SYSTEMCTL" start "$MIGRATE_UNIT" || :
migration_clean || transaction_failed 'migration service did not complete cleanly'

# 11. Privileges of the migrated schema for the new runtime.
"$PROVISIONER" --env "$DEPLOYMENT_ENV" --state-root "$STATE_ROOT" --admin-transport "$ADMIN_TRANSPORT" --skip-os-identities --measured-grantee-host "$MEASURED_HOST" 1>&2 || transaction_failed 'runtime DB provisioner failed'

# 12. The workers, from the same reviewed revision as the pair.
if [[ $skip_workers == 0 ]]; then
  "$WORKER_DIR/install-invitation-worker-release.sh" --release "$DELIVERY_ROOT" --revision "$REVISION" --wheelhouse "$WHEELHOUSE" --lock "$WORKER_LOCK" 1>&2 || transaction_failed 'invitation worker release failed'
  "$WORKER_DIR/install-office-delivery-runtime.sh" --source "$SOURCE" --revision "$REVISION" 1>&2 || transaction_failed 'delivery runtime failed'
fi

# 13. The API of the new release, proven by its process and its answers.
start_and_verify "$TARGET" "$EXPECTED" transaction_failed

# 14. The mail timer goes back last, with the delivery files of this revision.
refit_timer "$REVISION"

# 15. The journal is dropped only now; the receipt of the pre-upgrade dump names where to return.
transaction complete "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" || transaction_failed 'the journal could not be completed'
echo "Office pair activated $TARGET"
receipt=$(receipt_of_revision)
[[ -z $receipt ]] || echo "Office pre-upgrade backup receipt: $receipt"
``