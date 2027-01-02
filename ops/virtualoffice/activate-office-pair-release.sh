#!/bin/bash -p
# Root-only, recoverable upgrade of the already adopted Office pair and its rollback.
# Twin of ops/migration/activate-platform-pair-release.sh: transaction() is duplicated
# on purpose, because the classic is JAX's production activation path and this plan does not touch it.
#
# The interpreter is absolute so that a hostile caller PATH cannot keep the script
# from starting; PATH is then fixed and the loader and shell startup variables are
# dropped before any child runs.  The privileged mode keeps this shell from importing
# the caller's exported functions and from reading its BASH_ENV.  OP 531.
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
RESUME_LINE='the Office services were stopped by the activation that was interrupted and its journal remains; this command refuses again the same way, so the way back is the same command with --rollback'
TIMER_WARNING='WARNING: delivery timer left disabled; rerun enable-office-delivery-timer.sh after fixing its preflight'
LOCK_WAIT=30
STAGE_DIR=
# The failure protocol in force (a function name) and the state the journal had when
# this run found it; both are set again as the run goes on.  Until the stop gate a
# failure has stopped nothing; from it on, a failure leaves the Office stopped.
FAIL=nothing_stopped_fail
journal_state=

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
# A rollback sets its journal aside only in the two windows in which the launcher has
# to start something of the previous release; there it lives under this fixed name.
ROLLBACKING=$ROOT/activation-journal.rollbacking.json
# Written before a run stops a delivery timer that was active and removed once a run
# has put that timer back: the run that finishes an interrupted activation finds the
# timer already stopped by the run it finishes.
TIMER_MARK=$ROOT/activation-timer.was-active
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
    ''|after_selection|after_current|after_publish|during_previous_migration) KILL_AT=${JAX_OFFICE_PAIR_TEST_KILL_AT:-} ;;
    *) echo 'test kill point rejected' >&2; exit 2 ;;
  esac
  # Only a test run may wait less than the operator's half minute for a busy lock.
  if [[ -n ${JAX_OFFICE_PAIR_TEST_LOCK_SECONDS:-} ]]; then
    [[ ${JAX_OFFICE_PAIR_TEST_LOCK_SECONDS} =~ ^[0-9]+([.][0-9]+)?$ ]] || { echo 'test lock wait rejected' >&2; exit 2; }
    LOCK_WAIT=$JAX_OFFICE_PAIR_TEST_LOCK_SECONDS
  fi
fi

# 1. Everything this script executes or reads must be there, root's, and of the
# audited mode, before anything is stopped.  The installer of each tool checks
# its own inputs again.
[[ -d $SOURCE && ! -L $SOURCE ]] || { echo 'source repository is absent or a symlink' >&2; exit 2; }
# The wheelhouse serves step 12 only, which a rollback never reaches: refusing a rollback
# for it (exit 2, before the lock and before stopping anything) left the operator of a stopped
# Office without the way back the runbook names.
if [[ $rollback == 0 && $skip_workers == 0 ]]; then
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

# The API is probed where the runtime environment says it listens.  Its lines get the
# launcher's rule (office-pair-exec.py): a line that assigns nothing, a key that is not
# a name and a key assigned twice are refused here, before anything is stopped, instead
# of when a release first tries to start.  Which keys the launcher admits stays its
# own decision; nothing else of the file is read here.
BIND= PORT=
read -r BIND PORT < <("$PY" -Es - "$RUNTIME_ENV" <<'PY'
import ipaddress, re, sys
from pathlib import Path
values = {}
for number, line in enumerate(Path(sys.argv[1]).read_text(encoding='utf-8').splitlines(), 1):
    if not line or line.startswith('#'):
        continue
    if '=' not in line:
        raise SystemExit(f'the runtime environment has a line without an assignment: line {number}')
    key, value = line.split('=', 1)
    if not re.fullmatch(r'[A-Z][A-Z0-9_]*', key):
        raise SystemExit(f'the runtime environment has a key that is not a name: line {number}')
    if key in values:
        raise SystemExit(f'the runtime environment assigns {key} twice')
    values[key] = value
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
# The installer of the worker release checks its inputs, the build user and the origin before
# anything is stopped, asking the build user itself what only that user can lose on the way:
# the wheelhouse, and an interpreter whose standard library it can load.  A refusal here costs
# a rerun, not an Office at a standstill; what step 12 can still lose afterwards -- the origin
# answering again, the disk, pip -- ends in RECOVERY_REQUIRED like any other step.  It runs
# once require_tool has made sure the installer is root's and of the audited mode.  Only a
# run that reaches step 12 asks: a rollback never does, and --skip-workers skips it.
if [[ $rollback == 0 && $skip_workers == 0 ]]; then
  "$WORKER_DIR/install-invitation-worker-release.sh" --check --release "$DELIVERY_ROOT" --revision "$REVISION" --wheelhouse "$WHEELHOUSE" --lock "$WORKER_LOCK" 1>&2 || { echo 'invitation worker check refused; nothing was stopped by this run' >&2; exit 2; }
fi

on_exit() {
  local status=$?
  [[ -z $STAGE_DIR ]] || rm -rf -- "$STAGE_DIR"
  # Death inside a window of a rollback found the journal set aside: back to its place.
  if [[ $rollback == 1 && -e $ROLLBACKING && ! -e $JOURNAL ]]; then
    transaction window-back "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" || mv -f -- "$ROLLBACKING" "$JOURNAL"
  fi
  return "$status"
}
trap on_exit EXIT
trap 'exit 1' HUP INT TERM

# Failure protocol.  A refusal before anything is stopped prints its cause, with the
# recovery line when a journal at DDL_STARTED exists.  From the stop gate on FAIL names
# the function that reports a failure: the cause, the recovery line if the journal of
# this activation is at DDL_STARTED, and the way back, which is a rollback only while
# a journal exists.  Before it FAIL is nothing_stopped_fail, which only the locks use:
# a run that stopped nothing must not speak of stopped services.
# A run that finds a journal of this release and is not the rollback is the exception: the
# Office was already stopped by the activation that was interrupted, at PRE_DDL as much as
# at DDL_STARTED, so every refusal of such a run before the stop gate ends with RESUME_LINE
# instead, which names the way back.  The recovery line would send the operator to rerun a
# command that refuses again the same way.
recovery_required() { echo "$1" >&2; echo "$RECOVERY_LINE" >&2; exit 1; }
resume_refused() { echo "$RESUME_LINE" >&2; exit 1; }
nothing_stopped_fail() {
  echo "$1" >&2
  echo 'nothing was stopped by this run; rerun this command once the lock can be taken' >&2
  exit 1
}
services_down_fail() {
  echo "$1" >&2
  [[ $journal_state != DDL_STARTED ]] || echo "$RECOVERY_LINE" >&2
  if [[ -e $JOURNAL || -e $ROLLBACKING ]]; then
    echo 'the Office services are stopped; rerun this command or pass --rollback' >&2
  else
    echo 'the Office services are stopped; rerun this command' >&2
  fi
  exit 1
}
# The one failure with the services down that no rerun of this script repairs: a
# PRE_DDL rollback recovered the previous selection and dropped its journal.
after_recover_fail() {
  echo "$1" >&2
  echo 'the Office services are stopped, the previous release is selected again and no journal remains: finish by hand from the runbook' >&2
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
# The value lands in a variable, not in a command substitution, so that a manager
# that does not answer ends the run from this shell, with the protocol in force.
unit_property() {  # $1 property, $2 unit; the value is left in $property_value
  property_value=$("$SYSTEMCTL" show --value --property="$1" "$2") || "$FAIL" "cannot read $1 of $2"
}
read_unit() {  # $1 unit
  unit_property ActiveState "$1"; state=$property_value
  unit_property SubState "$1"; sub=$property_value
  unit_property MainPID "$1"
  # A timer has no process of its own and the manager answers an empty MainPID: that is
  # the reading of the 0 of a stopped service.  Any other unit keeps the answer as read.
  if [[ $1 == *.timer ]]; then pid=${property_value:-0}; else pid=$property_value; fi
  unit_property Result "$1"; result=$property_value
}
# A stop the manager refuses is not a stop, whatever the unit reports next.
require_stopped() {  # $1 unit, $2 its ActiveState before the stop
  local unit=$1 before=$2 state sub pid result
  read_unit "$unit"
  if [[ $state == failed || $result != success ]]; then
    # A unit that had already failed keeps that state and result across a stop
    # until it is reset, so the failure predates this stop.  A unit that was
    # running a moment ago had to stop cleanly; its failure is not reset here.
    [[ $before != active ]] || "$FAIL" "service did not stop cleanly: $unit"
    "$SYSTEMCTL" reset-failed "$unit" || :
    read_unit "$unit"
  fi
  [[ $state == inactive && $sub == dead && $pid == 0 && $result == success ]] || "$FAIL" "service did not stop cleanly: $unit"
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
start_and_verify() {  # $1 release that must answer, $2 its manifest digest
  local probe_pid code deadline
  "$SYSTEMCTL" start "$BACKEND_UNIT" || :
  deadline=$((SECONDS + 10))
  while :; do
    web_service_effective || "$FAIL" 'web service did not become healthy'
    probe_pid=$pid
    code=$(probe "http://$BIND:$PORT/api/apariencia") || code=000
    # The PID is read again around every probe: a restart in between answers for another process.
    web_service_effective || "$FAIL" 'web service did not become healthy'
    [[ $pid == "$probe_pid" ]] || "$FAIL" 'web service did not become healthy'
    if [[ $code != 200 ]]; then
      (( SECONDS < deadline )) || "$FAIL" 'web service did not become healthy'
      sleep 1
      continue
    fi
    probe_pid=$pid
    code=$(probe "http://$BIND:$PORT/api/virtual-office/session") || code=000
    web_service_effective || "$FAIL" 'web service did not become healthy'
    [[ $pid == "$probe_pid" ]] || "$FAIL" 'web service did not become healthy'
    [[ $code == 401 ]] || "$FAIL" 'Office session endpoint is not served by the selected release'
    break
  done
  "$PY" -Es - "$ROOT" "$SELECTION" "$1" "$2" "$pid" <<'PY' || "$FAIL" 'the web process does not belong to the selected release'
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
    # The record of the stop goes only once the timer is back; until then the next
    # activation tries again.
    if "$TIMER_SCRIPT" --source "$SOURCE" --revision "$1" 1>&2; then
      rm -f -- "$TIMER_MARK"
    else
      echo "$TIMER_WARNING" >&2
    fi
  fi
}
receipt_of_revision() {  # newest pre-upgrade receipt of this revision, if any
  # Directory names start with their UTC time, so glob order is chronological.  Every
  # fresh activation takes its own dump before this revision touches the database, and
  # a resume never repeats it, so the newest receipt of a revision is always the one of
  # the activation being run.  Right before it the previous release was serving on
  # exactly that base.  After a rollback and a new attempt an older receipt is a base
  # that lost everything written in between: never the one to return to.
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
  sync -f "$SNAPSHOTS" || return 1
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

# transaction() is the classic's, and these are its only differences: the journal
# and the selection name the installed destination under ROOT/releases, never the
# reviewed source that --release carries; restore-previous writes the saved selection
# back and leaves the journal in place; window-open and window-back move a journal at
# DDL_STARTED to activation-journal.rollbacking.json and back, the only moments of a
# rollback at which the launcher may start the previous release; set-aside keeps the
# journal of a finished rollback as a record instead of dropping it.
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
elif action == 'window-open':
    # The rollback is about to let the launcher start the previous release.
    if checked_journal()['state'] != 'DDL_STARTED': raise SystemExit('only a DDL_STARTED journal opens a window of a rollback')
    rolling = journal.with_name('activation-journal.rollbacking.json')
    if rolling.exists(): raise SystemExit('the rollback journal already exists')
    os.replace(journal, rolling); sync_dir(root)
elif action == 'window-back':
    # The window is over, or death found the journal set aside.
    rolling = journal.with_name('activation-journal.rollbacking.json')
    if not rolling.exists(): raise SystemExit('the rollback journal is missing')
    if journal.exists(): raise SystemExit('the activation journal is already in its place')
    os.replace(rolling, journal); sync_dir(root)
elif action == 'complete':
    journal.unlink(); sync_dir(root)
else: raise SystemExit(2)
PY
}

# 2. One activation at a time per pair root: the lock is exclusive, like the classic's.
take_file_lock() {  # $1 path, $2 mode, $3 fd, $4 the word "exclusive", $5 description, $6 who else holds it
  # Both locks are exclusive, like the classic's.  The word is written at every call:
  # this script has no shared lock, and none can slip in unnoticed.
  [[ $4 == exclusive ]] || { echo 'internal error: only an exclusive lock is taken' >&2; exit 1; }
  # Every refusal reports through the protocol in force.  Taken after the stop, a lock
  # that is not taken leaves the Office stopped: exiting here by itself printed one line
  # and neither the recovery line nor the way back.
  if [[ ! -e $1 && ! -L $1 ]]; then /usr/bin/install -o root -g root -m "$2" /dev/null "$1" || "$FAIL" "$5 lock could not be created"; fi
  [[ ! -L $1 && $(stat -c '%U:%G:%a' "$1") == "root:root:$2" ]] || "$FAIL" "unsafe $5 lock: root:root with mode $2 and not a symlink is required"
  # The descriptor is opened first where a failure cannot end this script: an exec whose
  # redirection fails (a read-only pair root) leaves a non-interactive shell with one line
  # of its own.  The shell keeps naming the system error; the protocol adds the rest.
  { : >> "$1"; } || "$FAIL" "$5 lock could not be opened for writing"
  eval "exec $3>>\"\$1\""
  /usr/bin/flock -x -w "$LOCK_WAIT" "$3" || "$FAIL" "$5 lock timeout: $6 holds it"
}
# Only this script takes the activation lock: whoever holds it is a run that is still going.
take_file_lock "$ROOT/.activation.lock" 644 9 exclusive activation 'another activation of this pair'

# 3. The journal decides whether this is a fresh activation, a resume or a rollback.
# A rollback that died inside one of its windows left the journal under the rollback
# name: the rollback takes it back and goes on; a forward activation refuses it here,
# before any tool runs.  This script never writes both names at once.
if [[ -e $ROLLBACKING ]]; then
  if [[ $rollback == 0 ]]; then
    echo 'a rollback was interrupted; rerun with --rollback' >&2
    exit 1
  fi
  if [[ -e $JOURNAL ]]; then
    echo 'the activation journal and the rollback journal both exist; inspect them by hand' >&2
    exit 1
  fi
  transaction window-back "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" || { echo 'the interrupted rollback could not take its journal back' >&2; exit 1; }
fi
journal_state=$(transaction inspect "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED") || { echo 'the activation journal cannot be read' >&2; exit 1; }
# A journal exists only from step 8 on, after the stop: whenever one remains, the
# Office was stopped by the interrupted activation, at PRE_DDL as much as at
# DDL_STARTED, and --rollback is the way back from either.
interrupted=0
if [[ -n $journal_state && $rollback == 0 ]]; then
  interrupted=1
fi
case $journal_state in
  OTHER:*)
    if [[ $rollback == 1 ]]; then
      echo 'the journal belongs to another release: pass --rollback with the --revision, --expected-jax-sha and --expected-manifest-sha256 of the activation being rolled back' >&2
    elif [[ $journal_state == OTHER:DDL_STARTED ]]; then
      recovery_required 'another release is mid-activation and its migration may have been committed'
    else
      echo 'an activation of another release was interrupted before its migration; rerun that release or pass --rollback with it' >&2
    fi
    exit 1 ;;
  PRE_DDL|DDL_STARTED)
    # Like every refusal of a run that finds a journal of this release (interrupted, above),
    # this one names the way back at either state; a rollback keeps the cause alone.
    journal_predecessor_is || {
      [[ $interrupted == 1 ]] || exit 1
      resume_refused
    } ;;
esac
if [[ $rollback == 1 && -z $journal_state ]]; then
  echo 'nothing to roll back'
  exit 0
fi
resume=0
if [[ $rollback == 0 && $journal_state == DDL_STARTED ]]; then
  resume=1
  # A resume never publishes again (step 8): the selection was published before the
  # migration started, and the only thing that sets it back is the rollback's
  # restore-previous.  With another pair selected, going on stopped the Office and
  # upgraded the helpers, to then start a release the launcher refuses while the journal
  # names another.  Refused here, before anything is stopped.  The rollback needs
  # neither the tree of the release it abandons nor its selection.
  resume_target=$(/usr/bin/realpath -e -- "$TARGET") || {
    echo "the release the journal names is not in place: $TARGET" >&2
    resume_refused
  }
  if ! resume_line=$(current_pair); then resume_refused; fi
  read -r resume_selected _ resume_digest <<<"$resume_line"
  if [[ $resume_selected != "$resume_target" || $resume_digest != "$EXPECTED" ]]; then
    echo "the selection names $resume_selected and not the release the journal says was published: $resume_target" >&2
    resume_refused
  fi
fi

# 4. The reviewed release, still exactly as digested on the command line.  A rollback
# does not come here: its journal already fixes the installed destination and its
# digest, the command line had to repeat both in step 3, and an attestation that
# fails for the release being abandoned must not hold the rollback back.
release_refused() {  # $1 cause; empty when the attester's own stderr has said it
  [[ -z ${1-} ]] || echo "$1" >&2
  # A fresh activation has stopped nothing; a run that finds a journal of this release,
  # at PRE_DDL as much as at DDL_STARTED, finds the Office already stopped.
  [[ $interrupted == 1 ]] || exit 1
  resume_refused
}
if [[ $rollback == 0 ]]; then
  releases_real=$(/usr/bin/realpath -e -- "$SOURCE_ROOT") || release_refused 'release root unavailable'
  [[ ! -L $RELEASE ]] || release_refused 'unsafe release'
  release_real=$(/usr/bin/realpath -e -- "$RELEASE") || release_refused 'unsafe release'
  [[ $release_real == "$releases_real/"* && $release_real != "$releases_real" && -d $release_real ]] || release_refused 'unsafe release'
  RELEASE=$release_real
  [[ $(manifest_digest "$RELEASE") == "$EXPECTED" ]] || release_refused 'unexpected manifest digest'
  "$PY" -Es "$HELPER" "$RELEASE" "$REVISION" "$JAX" || release_refused
fi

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
# active would start a migration in the middle of this window.  From here on a
# failure leaves the Office stopped until a rerun or a rollback.
FAIL=services_down_fail
timer_was_active=0
unit_property ActiveState "$TIMER_UNIT"
before=$property_value
if [[ $before == active ]]; then
  # Recorded before the stop, so that no death in between forgets it.
  [[ -e $TIMER_MARK ]] || : > "$TIMER_MARK"
  timer_was_active=1
elif [[ -e $TIMER_MARK ]]; then
  timer_was_active=1
fi
"$SYSTEMCTL" stop "$TIMER_UNIT" || "$FAIL" "service did not stop cleanly: $TIMER_UNIT"
require_stopped "$TIMER_UNIT" "$before"
unit_property ActiveState "$DELIVERY_UNIT"
before=$property_value
if [[ $before != inactive && $before != failed ]]; then
  "$SYSTEMCTL" stop "$DELIVERY_UNIT" || "$FAIL" "service did not stop cleanly: $DELIVERY_UNIT"
  require_stopped "$DELIVERY_UNIT" "$before"
fi
for unit in "$BACKEND_UNIT" "$MIGRATE_UNIT"; do
  unit_property ActiveState "$unit"
  before=$property_value
  "$SYSTEMCTL" stop "$unit" || "$FAIL" "service did not stop cleanly: $unit"
  require_stopped "$unit" "$before"
done

# 7. With everything stopped the runtime lock is exclusive: no launcher of the
# previous release can start while the selection is being repaired.  The launcher
# lends every process it starts a shared hold for as long as that process lives.
take_file_lock "$ROOT/.runtime.lock" 644 8 exclusive runtime 'a process started by the launcher of a release of this pair'
if [[ $journal_state == PRE_DDL ]]; then
  transaction recover "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" || "$FAIL" 'the interrupted activation could not be recovered'
  current_line=$(current_pair) || "$FAIL" 'the recovered Office pair selection is invalid'
  read -r previous previous_revision previous_digest <<<"$current_line"
  [[ $previous_digest == "$PREVIOUS" ]] || "$FAIL" 'the recovered predecessor is not the release named by --previous-manifest-sha256'
fi

# The two windows of a rollback.  With the journal present the launcher starts
# nothing, because the journal names the release being abandoned; the previous
# migrator and the previous API can only start while it is set aside, under the
# rollback name, and it is back in its place before this script goes on.
in_window() {  # $1 = what to run while the journal is set aside
  # Errexit is suspended inside "$1" (the caller tests its result): the checks of
  # "$1" report through the protocol in force, which exits, and the exit trap puts
  # the journal back; anything else that fails there returns to the caller.
  local status=0
  transaction window-open "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" || return 1
  "$1" || status=$?
  transaction window-back "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" || status=1
  return "$status"
}
rollback_reseal() {  # first window: the previous migrator seals the schema for the previous release
  if ! "$SYSTEMCTL" stop "$MIGRATE_UNIT"; then
    window_failure="service did not stop cleanly: $MIGRATE_UNIT"
    return 1
  fi
  "$SYSTEMCTL" start "$MIGRATE_UNIT" || :
  if [[ $KILL_AT == during_previous_migration ]]; then kill -9 $$; fi
  if ! migration_clean; then
    window_failure=migration
    return 1
  fi
}
rollback_serve() {  # second window: the previous API starts and must answer
  start_and_verify "$previous" "$previous_digest"
}

if [[ $rollback == 1 ]]; then
  if [[ $journal_state == PRE_DDL ]]; then
    # Nothing was migrated: the previous selection is back, only the services are missing.
    exec 8>&-
    FAIL=after_recover_fail
    start_and_verify "$previous" "$previous_digest"
    refit_timer "$previous_revision"
    echo "Office pair rolled back to $previous"
    exit 0
  fi
  # The previous release is selected again while the journal still names the new one.
  # Every step below repeats safely, and every exit before the end leaves the journal
  # in activation-journal.json: the operator repeats this command, after restoring the
  # pre-upgrade dump when the line said so.
  transaction restore-previous "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" || "$FAIL" 'the previous selection could not be restored'
  current_line=$(current_pair) || "$FAIL" 'the previous Office pair selection is invalid'
  read -r previous previous_revision previous_digest <<<"$current_line"
  [[ $previous_digest == "$PREVIOUS" ]] || "$FAIL" 'the journal does not lead to the release named by --previous-manifest-sha256'
  helpers_saved=0
  if [[ -f $(snapshot_of "$previous_digest") ]]; then
    snapshot_ok "$previous_digest" || restore_required 'the helper snapshot of the previous release fails its digest'
    helpers_saved=1
  else
    echo 'no helper snapshot was taken: the base runtime was never replaced, nothing to restore' >&2
  fi
  exec 8>&-
  window_failure=
  if ! in_window rollback_reseal; then
    if [[ $window_failure == migration ]]; then restore_required 'migration service did not complete cleanly'; fi
    "$FAIL" "${window_failure:-the previous migrator could not be run}"
  fi
  if [[ $helpers_saved == 1 ]]; then
    restore_helpers "$previous_digest" || restore_required 'the helper snapshot could not be restored'
    "$SYSTEMCTL" daemon-reload || "$FAIL" 'the unit manager could not reload the restored units'
  fi
  "$PROVISIONER" --env "$DEPLOYMENT_ENV" --state-root "$STATE_ROOT" --admin-transport "$ADMIN_TRANSPORT" --skip-os-identities --measured-grantee-host "$MEASURED_HOST" 1>&2 || restore_required 'the previous provisioner refused the migrated privileges'
  restore_previous_worker || "$FAIL" 'the previous worker release could not be restored'
  in_window rollback_serve || "$FAIL" 'the previous release could not be started'
  refit_timer "$previous_revision"
  # Last, with the timer back: only now may the launcher start the previous release.
  transaction set-aside "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" "$(date -u +%Y%m%dT%H%M%SZ)" || "$FAIL" 'the journal could not be set aside'
  echo "Office pair rolled back to $previous"
  exit 0
fi

# 8. Journal, selection, then the durable mark that a migration may start.  A
# rerun at DDL_STARTED resumes after it without publishing again.
journal_step() { transaction "$@" || "$FAIL" 'the activation journal could not be written'; }
if [[ $journal_state != DDL_STARTED ]]; then
  journal_step prepare "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED"
  journal_step publish "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" "$KILL_AT"
  if [[ $KILL_AT == after_publish ]]; then kill -9 $$; fi
  journal_step ddl "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED"
  journal_state=DDL_STARTED
fi
exec 8>&-

# 9. The helpers and units of the new revision.  Those of the previous one are
# recorded first, under the digest of the release that was active before, so
# that only the rollback of this activation can restore them.  The installer's
# own stderr passes unfiltered; a failure here leaves the journal at
# DDL_STARTED, so the same command resumes and --rollback undoes it.
if [[ $resume == 0 || ! -f $(snapshot_of "$PREVIOUS") ]]; then
  /usr/bin/install -d -o root -g root -m 0700 "$SNAPSHOTS"
  save_helpers "$PREVIOUS" || "$FAIL" 'the installed helpers could not be recorded before their upgrade'
fi
# The exit status is caught before it is lost; the line that names it comes first.
base_status=0
"$BASE_INSTALL" --source "$SOURCE" --revision "$REVISION" --phase upgrade 1>&2 || base_status=$?
if (( base_status != 0 )); then "$FAIL" "base runtime upgrade failed: phase=upgrade revision=$REVISION exit=$base_status"; fi

# 10. The migration of the new revision: the oneshot unit is run once and must
# end active/exited with success; the migrator's own guard decides what is left.
"$SYSTEMCTL" start "$MIGRATE_UNIT" || :
migration_clean || "$FAIL" 'migration service did not complete cleanly'

# 11. Privileges of the migrated schema for the new runtime.
"$PROVISIONER" --env "$DEPLOYMENT_ENV" --state-root "$STATE_ROOT" --admin-transport "$ADMIN_TRANSPORT" --skip-os-identities --measured-grantee-host "$MEASURED_HOST" 1>&2 || "$FAIL" 'runtime DB provisioner failed'

# 12. The workers, from the same reviewed revision as the pair.
if [[ $skip_workers == 0 ]]; then
  "$WORKER_DIR/install-invitation-worker-release.sh" --release "$DELIVERY_ROOT" --revision "$REVISION" --wheelhouse "$WHEELHOUSE" --lock "$WORKER_LOCK" 1>&2 || "$FAIL" 'invitation worker release failed'
  "$WORKER_DIR/install-office-delivery-runtime.sh" --source "$SOURCE" --revision "$REVISION" 1>&2 || "$FAIL" 'delivery runtime failed'
fi

# 13. The API of the new release, proven by its process and its answers.
start_and_verify "$TARGET" "$EXPECTED"

# 14. The mail timer goes back last, with the delivery files of this revision.
refit_timer "$REVISION"

# 15. The journal is dropped only now; the receipt of the pre-upgrade dump names where to return.
transaction complete "$ROOT" "$SELECTION" "$JOURNAL" "$TARGET" "$EXPECTED" || "$FAIL" 'the journal could not be completed'
echo "Office pair activated $TARGET"
receipt=$(receipt_of_revision)
[[ -z $receipt ]] || echo "Office pre-upgrade backup receipt: $receipt"
