#!/usr/bin/env bash
# exit 0 ran, 1 failed, 3 lock held, 75 remote down (retry next hour)
log_row() { echo "$(date -u +%FT%TZ) $1" >> "${LOG:-/tmp/nightly.log}"; }
[ -f "${STATE:-/tmp}/pause" ] && { log_row "paused"; exit 0; }
mkdir "${STATE:-/tmp}/lock" 2>/dev/null || { log_row "lock_held"; exit 3; }
curl -sf "${REMOTE:-http://localhost:9}" >/dev/null || { log_row "remote_down"; exit 75; }
python3 -m app.executor || { log_row "run_failed"; exit 1; }
log_row "ran"; exit 0
