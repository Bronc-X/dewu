#!/usr/bin/env bash
set -euo pipefail

APP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PACKAGE_ROOT="$(cd "${APP_ROOT}/.." && pwd)"
LOG_DIR="${APP_ROOT}/logs"
PORT="${DEMO_PORT:-7860}"
mkdir -p "${LOG_DIR}"

python - <<'PY'
import json
import torch

print(json.dumps({
    "torch": torch.__version__,
    "cuda_build": torch.version.cuda,
    "cuda_available": torch.cuda.is_available(),
    "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
}, ensure_ascii=False))
if not torch.cuda.is_available():
    raise SystemExit("CUDA is required for the live Cutout 1.1 demo.")
PY

python -m pip install -r "${APP_ROOT}/requirements.txt"

cd "${PACKAGE_ROOT}"
exec python -m uvicorn demo_app.server:app \
  --host 0.0.0.0 \
  --port "${PORT}" \
  2>&1 | tee "${LOG_DIR}/demo_server.log"
