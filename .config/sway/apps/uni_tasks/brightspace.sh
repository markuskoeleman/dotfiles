#!/usr/bin/env bash
set -euo pipefail

: "${BRIGHTSPACE_ICS_URL:?BRIGHTSPACE_ICS_URL is not set}"
SCRIPT_DIR="$(dirname "$(readlink -f "$0")")"

# Cover the entire download, snapshot and write cycle, including manual runs.
umask 077
lock_dir="${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}/uni-tasks-$UID}"
if [[ -z "${XDG_RUNTIME_DIR:-}" ]]; then
    mkdir -p -- "$lock_dir"
    [[ -O "$lock_dir" && ! -L "$lock_dir" ]] || exit 1
fi
exec 9>>"$lock_dir/brightspace.lock"
flock -n 9 || { echo "Brightspace sync already running" >&2; exit 1; }

stamp="$lock_dir/brightspace.last-success"
if [[ ${1:-} == --auto-sync ]]; then
    shift
    if [[ -f "$stamp" ]]; then
        age=$(( EPOCHSECONDS - $(stat -c %Y "$stamp") ))
        if (( age >= 0 && age < 3600 )); then
            if [[ ${1:-} == --json ]]; then
                echo '{"summary":"Synced within the last hour","recent":true}'
            else
                echo "Synced within the last hour"
            fi
            exit 0
        fi
    fi
fi

ICS_FILE="$(mktemp)"
trap 'rm -f "$ICS_FILE"' EXIT
curl --fail --silent --show-error --location --connect-timeout 10 --max-time 60 \
    --output "$ICS_FILE" --url "$BRIGHTSPACE_ICS_URL"

python3 "$SCRIPT_DIR/brightspaceICS.py" "$ICS_FILE" "$@"
touch "$stamp"
