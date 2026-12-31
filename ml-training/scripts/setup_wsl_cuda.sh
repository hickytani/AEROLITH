#!/usr/bin/env bash
set -euo pipefail

# Creates an isolated Linux/WSL training environment. Does not alter the host
# application's Python environment or install/update NVIDIA drivers.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VENV="${AEROLITH_TRAINING_VENV:-$HOME/aerolith-training-venv}"
PYTHON="${AEROLITH_TRAINING_PYTHON:-python3}"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "Python is not available: $PYTHON" >&2
  exit 2
fi
if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if (3, 11) <= sys.version_info[:2] < (3, 13) else 1)'; then
  echo "Training requires Python 3.11 or 3.12." >&2
  exit 2
fi
if ! command -v nvidia-smi >/dev/null 2>&1; then
  echo "No NVIDIA WSL CUDA device is exposed; no packages were installed." >&2
  exit 2
fi
if ! "$PYTHON" -c 'import pathlib,sysconfig; raise SystemExit(0 if (pathlib.Path(sysconfig.get_path("include"))/"Python.h").is_file() else 1)'; then
  echo "Python.h is missing; install the matching distro development headers (Ubuntu: sudo apt install python3.12-dev)." >&2
  exit 2
fi

if [[ ! -x "$VENV/bin/python" ]]; then
  "$PYTHON" -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --upgrade pip
"$VENV/bin/pip" install torch==2.6.0 --index-url https://download.pytorch.org/whl/cu124
"$VENV/bin/pip" install numpy==2.2.4 accelerate==1.6.0 datasets==3.5.0 peft==0.15.2 \
  transformers==4.51.3 trl==0.15.2 bitsandbytes==0.45.5

"$VENV/bin/python" - <<'PY'
import torch
import bitsandbytes as bnb
from bitsandbytes.nn import Linear4bit

if not torch.cuda.is_available():
    raise SystemExit("PyTorch installed, but CUDA tensor execution is unavailable")
if not torch.cuda.is_bf16_supported():
    raise SystemExit("This pinned configuration expects BF16 support on the detected GPU")
x = torch.randn((256, 256), device="cuda", dtype=torch.bfloat16)
torch.cuda.synchronize()
layer = Linear4bit(256, 128, compute_dtype=torch.bfloat16).to("cuda")
y = layer(x)
torch.cuda.synchronize()
print({"torch": torch.__version__, "cuda": torch.version.cuda,
       "device": torch.cuda.get_device_name(),
       "capability": torch.cuda.get_device_capability(),
       "bitsandbytes": bnb.__version__, "quantized_op_shape": tuple(y.shape),
       "allocated_mib": round(torch.cuda.max_memory_allocated() / 1048576, 1),
       "reserved_mib": round(torch.cuda.max_memory_reserved() / 1048576, 1)})
PY

echo "Environment ready at $VENV; run training from $ROOT using this venv's Python."
