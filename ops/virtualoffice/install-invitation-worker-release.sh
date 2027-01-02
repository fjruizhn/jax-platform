#!/usr/bin/env bash
# Build an immutable, root-owned runtime snapshot for the invitation timer.
# This intentionally never executes code from the mutable jaxsvc checkout.
set -euo pipefail
umask 022

ORIGIN=https://github.com/fjruizhn/jax-platform.git
REVISION=
RELEASE=/opt/axioma-office-invitation-worker
PYTHON=python3
WHEELHOUSE=
LOCK=
BUILD_USER=jaxbuild
CHECK_ONLY=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --origin) ORIGIN=${2:?}; shift ;;
    --revision) REVISION=${2:?}; shift ;;
    --release) RELEASE=${2:?}; shift ;;
    --python) PYTHON=${2:?}; shift ;;
    --wheelhouse) WHEELHOUSE=${2:?}; shift ;;
    --lock) LOCK=${2:?}; shift ;;
    --build-user) BUILD_USER=${2:?}; shift ;;
    --check) CHECK_ONLY=1 ;;
    -h|--help) echo 'usage: install-invitation-worker-release.sh --revision SHA --wheelhouse DIR --lock HASHED_LOCK [--origin URL] [--release DIR] [--python PYTHON] [--build-user USER] [--check]'; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

refuse() { echo "$1" >&2; exit "$2"; }

# Root reads a path whatever its mode and whoever owns it; the build user does not.
# What that user has to reach is asked of that user, before control is ceded to it.
as_build_user() { runuser -u "$BUILD_USER" -- "$@"; }

check_inputs() {
  [[ $(id -u) == 0 ]] || refuse 'must run as root' 1
  [[ $REVISION =~ ^[0-9a-f]{40}$ && -d $WHEELHOUSE && -f $LOCK ]] || refuse 'full revision, wheelhouse, and hashed lock are required' 2
  getent passwd "$BUILD_USER" >/dev/null || refuse 'unprivileged build user is absent' 2
}

check_release_path() {
  case "$RELEASE" in
    /opt/axioma-office-invitation-worker) timer=axioma-office-invitation-worker.timer; service=axioma-office-invitation-worker.service ;;
    /opt/axioma-office-dedicated-delivery) timer=axioma-office-delivery.timer; service=axioma-office-delivery.service ;;
    *) refuse 'unsafe release path' 2 ;;
  esac
}

check_wheelhouse_and_lock() {
  local path mode
  for path in "$WHEELHOUSE" "$LOCK"; do
    [[ ! -L $path && $(stat -c '%U:%G' "$path") == root:root ]] || refuse 'wheelhouse or lock ownership is unsafe' 1
    mode=$(stat -c '%a' "$path"); (( (8#$mode & 0022) == 0 )) || refuse 'wheelhouse or lock is writable' 1
  done
  [[ -d $WHEELHOUSE && -f $LOCK ]] || refuse 'wheelhouse or lock type is unsafe' 1
  while IFS= read -r -d '' path; do
    [[ ! -L $path && $(stat -c '%U:%G' "$path") == root:root ]] || refuse 'wheelhouse contains unsafe owner or symlink' 1
    mode=$(stat -c '%a' "$path"); (( (8#$mode & 0022) == 0 )) || refuse 'wheelhouse contains writable content' 1
    [[ -f $path || -d $path ]] || refuse 'wheelhouse contains special file' 1
  done < <(find "$WHEELHOUSE" -xdev -mindepth 1 -print0)
  grep -q -- '--hash=sha256:' "$LOCK" || refuse 'wheelhouse lock lacks SHA-256 hashes' 1
}

check_build_user_reaches_inputs() {
  local path
  while IFS= read -r -d '' path; do
    if [[ -d $path ]]; then
      as_build_user test -r "$path" -a -x "$path" || refuse "build user $BUILD_USER cannot enter the wheelhouse: $path" 1
    else
      as_build_user test -r "$path" || refuse "build user $BUILD_USER cannot read the wheelhouse: $path" 1
    fi
  done < <(find "$WHEELHOUSE" -xdev -print0)
  # The virtual environment is created from the standard library, and pip then runs as the build user,
  # which is asked for what only that user can lose on the way: ssl makes it load an extension module
  # and the OpenSSL libraries, which encodings, pure Python, never touches.
  "$PYTHON" -I -c 'import venv, ensurepip' >/dev/null 2>&1 || refuse "cannot create a virtual environment with $PYTHON" 1
  as_build_user "$PYTHON" -I -c 'import encodings, ssl' >/dev/null 2>&1 || refuse "build user $BUILD_USER cannot run $PYTHON or load its standard library" 1
}

require_units_stopped() {  # $1: what the run is about to do to the release
  if systemctl is-active --quiet "$timer" || systemctl is-active --quiet "$service"; then
    refuse "stop the worker timer and service before $1" 1
  fi
}

# The clone, the tree extracted from it and the reference tree are removed on any exit.
stage= trusted_repo= reference=
cleanup() { if [[ -n ${stage:-} && -d $stage ]]; then rm -rf "$stage"; fi; if [[ -n ${reference:-} && -d $reference ]]; then rm -rf "$reference"; fi; if [[ -n ${trusted_repo:-} && -d $trusted_repo ]]; then rm -rf "$trusted_repo"; fi; }
trap cleanup EXIT

fetch_revision() {
  git -C "$trusted_repo" init -q
  git -C "$trusted_repo" remote add origin "$ORIGIN"
  GIT_NO_REPLACE_OBJECTS=1 git -C "$trusted_repo" fetch --no-tags origin "$REVISION" || refuse "origin did not serve revision $REVISION" 1
  [[ -z $(git -C "$trusted_repo" replace -l) ]] || refuse 'trusted clone has replacement refs' 1
  [[ ! -e $trusted_repo/.git/objects/info/alternates ]] || refuse 'trusted clone has object alternates' 1
  GIT_NO_REPLACE_OBJECTS=1 git -C "$trusted_repo" fsck --strict --no-dangling
  [[ $(GIT_NO_REPLACE_OBJECTS=1 git -C "$trusted_repo" rev-parse FETCH_HEAD^{commit}) == "$REVISION" ]] || refuse 'fetched revision is not exact' 1
}

extract_revision() {  # $1: the directory the archived tree goes to
  GIT_NO_REPLACE_OBJECTS=1 git -C "$trusted_repo" archive --format=tar "$REVISION" | tar -x -C "$1"
}

check_release_links() {
  local unsafe_link=0 link
  while IFS= read -r -d '' link; do
    # CPython's Linux venv creates this one relative compatibility link even
    # with --copies.  It remains inside the root-owned snapshot.
    [[ $link == "$stage/backend/.venv/lib64" && $(readlink "$link") == lib ]] || unsafe_link=1
  done < <(find "$stage" -type l -print0)
  (( unsafe_link == 0 )) || refuse 'release symlink is forbidden' 1
}

check_archived_release() {
  [[ -f $stage/backend/requirements.txt && -f $stage/backend/constraints.txt ]] || refuse 'release lacks pinned backend dependencies' 1
  release_lock="$stage/ops/virtualoffice/worker-requirements.lock"
  [[ -f $release_lock ]] && cmp -s "$LOCK" "$release_lock" || refuse 'wheelhouse lock is not the audited revision lock' 1
  check_release_links
  # pip reads the archived lock as the build user: the extracted tree has to let that user through.
  chmod 0755 "$stage"
  as_build_user test -r "$release_lock" || refuse "build user $BUILD_USER cannot read the archived lock: $release_lock" 1
}

check_inputs
check_release_path
check_wheelhouse_and_lock
check_build_user_reaches_inputs
parent=$(dirname "$RELEASE")
if [[ $CHECK_ONLY == 0 ]]; then
  install -d -o root -g root -m 0755 "$parent"
fi
[[ ! -L $parent && ! -L $RELEASE ]] || refuse 'release path symlink is forbidden' 1
if [[ $CHECK_ONLY == 1 ]]; then
  stage=$(mktemp -d /var/tmp/axioma-office-worker-check.XXXXXX)
else
  require_units_stopped 'building its release'
  stage=$(mktemp -d "$parent/.axioma-office-invitation-worker.new.XXXXXX")
fi
trusted_repo=$(mktemp -d /var/tmp/axioma-office-worker-source.XXXXXX)
fetch_revision
extract_revision "$stage"
check_archived_release
if [[ $CHECK_ONLY == 1 ]]; then
  echo 'invitation worker release check passed'
  exit 0
fi
"$PYTHON" -I -m venv --copies "$stage/backend/.venv"
chmod 0755 "$stage" "$stage/backend"
chown -R "$BUILD_USER" "$stage/backend/.venv"
runuser -u "$BUILD_USER" -- "$stage/backend/.venv/bin/pip" install --only-binary=:all: --no-index --find-links "$WHEELHOUSE" --require-hashes --no-deps -r "$release_lock"
runuser -u "$BUILD_USER" -- "$stage/backend/.venv/bin/pip" check
lock_digest=$(sha256sum "$LOCK" | cut -d' ' -f1)
wheelhouse_digest=$(cd "$WHEELHOUSE" && find . -type f -printf '%P\n' | LC_ALL=C sort | while IFS= read -r wheel; do sha256sum "$wheel"; done | sha256sum | cut -d' ' -f1)
printf '{"schema":"axioma-office-invitation-worker-release/v1","source_revision":"%s","lock_sha256":"%s","wheelhouse_manifest_sha256":"%s"}\n' "$REVISION" "$lock_digest" "$wheelhouse_digest" > "$stage/release-manifest.json"
chown -R root:root "$stage"
find "$stage" -type d -exec chmod 0755 {} +
find "$stage" -type f -exec chmod 0644 {} +
chmod 0755 "$stage/backend/.venv/bin/python"
while IFS= read -r -d '' path; do
  [[ -L $path ]] && continue
  [[ $(stat -c '%U:%G' "$path") == root:root ]] || { echo 'release has nonroot content' >&2; exit 1; }
  mode=$(stat -c '%a' "$path")
  (( (8#$mode & 0022) == 0 )) || { echo "release has writable content: $path" >&2; exit 1; }
done < <(find "$stage" -xdev -print0)
reference=$(mktemp -d "$parent/.axioma-office-invitation-worker.reference.XXXXXX")
extract_revision "$reference"
diff -qr -x .venv -x release-manifest.json "$reference" "$stage" >/dev/null || { echo 'builder changed archived application bytes' >&2; exit 1; }
rm -rf "$reference"; reference=
check_release_links
require_units_stopped 'replacing its release'
if [[ -e $RELEASE ]]; then mv "$RELEASE" "${RELEASE}.previous.$(date +%s)"; fi
mv "$stage" "$RELEASE"
stage=
printf '%s\n' 'root-owned invitation worker release installed; verify readiness before enabling the timer'
