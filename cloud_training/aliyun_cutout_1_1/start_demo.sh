#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${DEMO_PORT:-7860}"
LOG_DIR="${ROOT}/demo_app/logs"
PID_FILE="${LOG_DIR}/demo.pid"
RUN_CHECKPOINT="${ROOT}/runs/cutout_1_1_green_white_v2/best.pt"
BASELINE_CHECKPOINT="${ROOT}/checkpoints/cutout_1_1_best.pt"
mkdir -p "${LOG_DIR}"

if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
  echo "Demo is already running on port ${PORT}."
  curl -fsS "http://127.0.0.1:${PORT}/api/health"
  echo
  exit 0
fi

if [[ -f "${RUN_CHECKPOINT}" ]]; then
  export CUTOUT_CHECKPOINT="${RUN_CHECKPOINT}"
  CHECKPOINT_SOURCE="cloud_run_best"
else
  export CUTOUT_CHECKPOINT="${BASELINE_CHECKPOINT}"
  CHECKPOINT_SOURCE="baseline_verified"
fi

nohup bash "${ROOT}/demo_app/run_demo.sh" \
  > "${LOG_DIR}/demo_launcher.log" \
  2>&1 &
echo "$!" > "${PID_FILE}"

for _ in $(seq 1 90); do
  if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
    python - "${CHECKPOINT_SOURCE}" "${CUTOUT_CHECKPOINT}" "${PORT}" <<'PY'
import json
import sys

print(json.dumps({
    "ok": True,
    "checkpoint_source": sys.argv[1],
    "checkpoint": sys.argv[2],
    "port": int(sys.argv[3]),
}, ensure_ascii=False))
PY
    curl -fsS "http://127.0.0.1:${PORT}/api/health"
    echo
    exit 0
  fi
  sleep 2
done

echo "Demo failed to become healthy. Inspect ${LOG_DIR}/demo_launcher.log" >&2
exit 1
