#!/usr/bin/env bash
set -euo pipefail

PORT="${DEMO_PORT:-7860}"
BASE="http://127.0.0.1:${PORT}"

echo "=== HEALTH ==="
curl -fsS "${BASE}/api/health" | python -m json.tool
echo "=== TRAINING ==="
curl -fsS "${BASE}/api/training" | python -m json.tool
