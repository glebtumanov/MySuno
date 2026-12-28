#!/bin/bash
# SheetSage2 environment inside WSL2, for taking notes from recordings (idempotent). Started by setup.ps1 -Notes,
# which downloads the weights to data/sheetsage2. Nothing here needs root.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOME_DIR="$HOME/sheetsage2"
mkdir -p "$HOME_DIR" "$ROOT/data/sheetsage2"
cd "$HOME_DIR"

. "$ROOT/scripts/wsl_uv.sh"
# numpy 1.24, which the model needs, has no wheels for the Python 3.12 of Ubuntu 24.04: uv downloads 3.11
[ -x .venv/bin/python ] || ./uv venv --python 3.11 .venv
# pretty-midi is published only as sources (pure Python)
./uv pip sync --python .venv/bin/python --only-binary :all: --no-binary pretty-midi <(tr -d '\r' < "$ROOT/requirements/notes-wsl.lock")

.venv/bin/python -c "import torch, torchaudio, transformers, mir_eval, pretty_midi; assert torch.cuda.is_available(), 'CUDA is not visible in WSL2'"
# MySuno looks for this file: without it notes are taken only from .abc and from songs that carry them
printf '{"distro": "%s", "home": "%s"}\n' "$WSL_DISTRO_NAME" "$HOME_DIR" > "$ROOT/data/sheetsage2/wsl.json"
echo "SheetSage2 is ready: $HOME_DIR"
