#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_DIR="${ROOT}/runs/cutout_1_1_green_white_v2"
LOG_DIR="${ROOT}/logs"
mkdir -p "${RUN_DIR}" "${LOG_DIR}"

python - <<'PY'
import json
import shutil
import torch

print(json.dumps({
    "torch": torch.__version__,
    "cuda_build": torch.version.cuda,
    "cuda_available": torch.cuda.is_available(),
    "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
    "free_disk_gib": round(shutil.disk_usage(".").free / (1024 ** 3), 2),
}, ensure_ascii=False))
if not torch.cuda.is_available():
    raise SystemExit("CUDA is required. Select a PyTorch CUDA image in DSW.")
PY

python -m pip install -r "${ROOT}/requirements.txt"

python "${ROOT}/verify_checkpoint.py" \
  --checkpoint "${ROOT}/checkpoints/cutout_1_1_best.pt" \
  --backward

python "${ROOT}/train_refiner.py" \
  --data-root "${ROOT}" \
  --manifest "${ROOT}/data/manifest.csv" \
  --model-dir "${ROOT}/models/BiRefNet_HR-matting" \
  --init-checkpoint "${ROOT}/checkpoints/cutout_1_1_best.pt" \
  --output-dir "${RUN_DIR}" \
  --resume auto \
  --epochs 24 \
  --batch-size 4 \
  --grad-accum 2 \
  --num-workers 4 \
  --cache-batch-size 1 \
  --lr-min 1e-5 \
  --lr-max 1.5e-4 \
  --max-hours 8 \
  2>&1 | tee "${LOG_DIR}/cutout_1_1_train.log"

echo "Training process ended. Download runs/ and stop the DSW instance now."
