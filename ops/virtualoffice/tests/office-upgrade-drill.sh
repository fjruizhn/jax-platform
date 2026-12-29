#!/bin/bash -p
# Root-only entry point of the Office upgrade rehearsal.  The logic lives in
# office-upgrade-drill.py beside this file; the launcher checks and delegates.
# The privileged mode keeps the shell from importing the caller's exported
# functions and from reading its BASH_ENV.
set -euo pipefail
if [[ ${EUID} -ne 0 ]]; then
  echo 'drill refused: root required' >&2
  exit 2
fi
if ! command -v docker >/dev/null 2>&1; then
  echo 'drill refused: docker is not in PATH' >&2
  exit 77
fi
exec /usr/bin/python3 -I "$(dirname -- "$0")/office-upgrade-drill.py" "$@"
