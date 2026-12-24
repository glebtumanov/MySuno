#!/bin/bash
# ACE Music V1 Flash inside WSL2: vLLM + Triton environment and INT8 language model weights (idempotent).
# Started by setup.ps1 -FlashWsl, which installs gcc and python3-dev first (Triton compiles its kernels here).
# Usage: setup_flash_wsl.sh <model revision>
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOME_DIR="$HOME/mysuno-flash"
REVISION="$1"
mkdir -p "$HOME_DIR/dl" "$HOME_DIR/models" "$HOME_DIR/cache"
cd "$HOME_DIR"

if [ ! -x uv ]; then   # from the PyPI wheel, checksum verified
    read -r URL SHA < <(python3 -I - <<'P'
import json, urllib.request
d = json.load(urllib.request.urlopen("https://pypi.org/pypi/uv/json", timeout=30))
print(next(u["url"] + " " + u["digests"]["sha256"] for u in d["urls"] if "manylinux" in u["filename"] and "x86_64" in u["filename"]))
P
)
    curl -fsSL -o dl/uv.whl "$URL"
    echo "$SHA  dl/uv.whl" | sha256sum -c -
    python3 -I -c "import zipfile; z = zipfile.ZipFile('dl/uv.whl'); open('uv', 'wb').write(z.read(next(n for n in z.namelist() if n.endswith('/uv'))))"
    chmod +x uv
fi
[ -x .venv/bin/python ] || ./uv venv --python /usr/bin/python3 .venv
./uv pip install --python .venv/bin/python --only-binary :all: -r <(tr -d '\r' < "$ROOT/requirements/flash-wsl.lock")

python3 -I - "$REVISION" <<'P'
import hashlib, json, os, subprocess, sys, urllib.request
base, repo, rev = "https://huggingface.co", "ACE-Music/ACE-Music-V1-Flash", sys.argv[1]
def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 24):
            h.update(chunk)
    return h.hexdigest()
for f in json.load(urllib.request.urlopen(f"{base}/api/models/{repo}/tree/{rev}/lm-int8?recursive=true", timeout=30)):
    if f["type"] != "file":
        continue
    path, want = "models/" + f["path"], (f.get("lfs") or {}).get("oid")
    good = lambda: os.path.isfile(path) and os.path.getsize(path) == f["size"] and (not want or digest(path) == want)
    if not good():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        subprocess.run(["curl", "-fsSL", "--retry", "5", "-o", path, f"{base}/{repo}/resolve/{rev}/{f['path']}"], check=True)
        if not good():
            raise SystemExit(f"{path}: checksum mismatch")
print("weights are ready")
P

.venv/bin/python -c "import torch, vllm, triton, fla; assert torch.cuda.is_available(), 'CUDA is not visible in WSL2'"
# MySuno looks for this file: without it Flash runs in Windows
printf '{"distro": "%s", "home": "%s"}\n' "$WSL_DISTRO_NAME" "$HOME_DIR" > "$ROOT/vendor/ACE-Music-V1-Flash/wsl.json"
echo "Flash for WSL2 is ready: $HOME_DIR"
