# MySuno bootstrap (idempotent, no admin rights needed).
# Usage:  powershell -ExecutionPolicy Bypass -File setup.ps1 [-SkipModels] [-FlashWsl] [-Notes]
#   Installs Python, the libraries, ACE Music V1 Flash and its weights: ~15 GB of downloads.
#   The weights are under the ACE Music v1 Flash Community License: read licenses\ACE-Music-v1-Flash-LICENSE.txt.
#   -SkipModels  install everything except the weights.
#   -FlashWsl    also run Flash in WSL2 (vLLM + Triton, about twice as fast; ~7 GB of downloads). Needs
#                WSL2 with Ubuntu 24.04:  wsl --install -d Ubuntu-24.04  (as administrator, then restart).
#   -Notes       also install SheetSage2, which writes down the notes of a recording (~6 GB of downloads). Needs the same
#                WSL2. Its weights are under CC BY-NC 4.0: non-commercial use only.
# Re-running it after an update brings the libraries to the versions in requirements\*.lock.
param([switch]$SkipModels, [switch]$FlashWsl, [switch]$Notes)
$ErrorActionPreference = "Stop"
$Root     = $PSScriptRoot
$PyHome   = Join-Path $Root "python"
$FlashDir = Join-Path $Root "vendor\ACE-Music-V1-Flash"
# Upstream sources and weights are pinned: these are the revisions MySuno was tested with.
$FlashCommit = "afebd8e1a46378b3cf661849b1fb47bd37fe2d14"
$FlashModel  = "24af681c6be59f85cca8213a898de2e0b854ea04"
$NotesModels = [ordered]@{ "SheetSage2"       = "fc5537d158e6045d5f45b3410c831fce638ca4c1"
                           "MERT-v2-FullSong" = "ef3b0e441d17b9f6ecd3b031d8d6d2d8f25fc683" }
$Distro = "Ubuntu-24.04"

function Get-Source($Repo, $Commit, $Target) {   # zip from GitHub; git is not required
    $vendor = Join-Path $Root "vendor"
    New-Item -ItemType Directory -Force $vendor | Out-Null
    $zip = Join-Path $vendor "source.zip"
    Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/$Repo/archive/$Commit.zip" -OutFile $zip
    Expand-Archive -Path $zip -DestinationPath $vendor -Force
    Rename-Item (Join-Path $vendor "$(($Repo -split '/')[1])-$Commit") (Split-Path $Target -Leaf)
    Remove-Item $zip
}

function Install-Environment($Dir, $Lock) {   # exact set of packages from requirements\*.lock
    $py = Join-Path $Dir ".venv\Scripts\python.exe"
    if (-not (Test-Path $py)) {
        uv venv --python "$PyHome\python.exe" (Join-Path $Dir ".venv")
        if ($LASTEXITCODE -ne 0) { throw "uv venv failed" }
    }
    uv pip sync --python $py --index-strategy unsafe-best-match (Join-Path $Root "requirements\$Lock")
    if ($LASTEXITCODE -ne 0) { throw "installing requirements\$Lock failed" }
}

function Assert-Wsl {
    $env:WSL_UTF8 = "1"
    if (-not ((wsl.exe -l -q) -contains $Distro)) { throw "WSL2 with $Distro is missing. Run as administrator: wsl --install -d $Distro" }
}

function Invoke-WslScript($Name, $Arguments) {   # scripts\*.sh
    $unix = (wsl.exe -d $Distro --exec wslpath -a ($Root -replace '\\', '/')).Trim()
    wsl.exe -d $Distro --exec bash "$unix/scripts/$Name" @Arguments
    if ($LASTEXITCODE -ne 0) { throw "scripts\$Name failed in WSL2" }
}

function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}

# 1. Signed CPython 3.12 from python.org.
#    NOT the uv-managed python-build-standalone: Windows Smart App Control blocks its unsigned binaries.
if (-not (Test-Path "$PyHome\python.exe")) {
    Write-Host "[1/6] Installing Python 3.12 into $PyHome ..."
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements --disable-interactivity `
        --override "/quiet InstallAllUsers=0 TargetDir=$PyHome Include_launcher=0 PrependPath=0 Include_test=0 Include_doc=0 Shortcuts=0 AssociateFiles=0"
    if (-not (Test-Path "$PyHome\python.exe")) { throw "Python install failed" }
} else { Write-Host "[1/6] Python already installed." }

# 2. uv
Refresh-Path
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "[2/6] Installing uv ..."
    winget install -e --id astral-sh.uv --accept-package-agreements --accept-source-agreements --disable-interactivity
    Refresh-Path
} else { Write-Host "[2/6] uv already installed." }

# Keep uv cache inside the project (the Claude desktop app virtualizes AppData writes).
$env:UV_CACHE_DIR = Join-Path $Root ".uv\cache"
$env:UV_LINK_MODE = "copy"
$env:UV_PYTHON_DOWNLOADS = "never"

# 3. MySuno environment: exact versions from requirements\main.lock
Write-Host "[3/6] Installing MySuno libraries (first run downloads ~3 GB) ..."
Install-Environment $Root "main.lock"

# 4. ACE Music V1 Flash: sources and its own environment (it needs transformers 5)
Write-Host "[4/6] Installing ACE Music V1 Flash (most libraries are reused from step 3) ..."
if (-not (Test-Path "$FlashDir\pyproject.toml")) { Get-Source "ACE-Music/ACE-Music-V1-Flash" $FlashCommit $FlashDir }
Install-Environment $FlashDir "flash.lock"

if (-not $SkipModels) {
    # 5. Flash weights. python -c, not hf.exe: Smart App Control may block unsigned console launchers
    Write-Host "The model is ACE Music v1 Flash by ACE Music (https://acemusic.ai). By downloading it you accept its license:"
    Write-Host "  licenses\ACE-Music-v1-Flash-LICENSE.txt  (free for personal use; do not imitate real singers without their consent)"
    Write-Host "[5/6] Downloading Flash weights (~10 GB, resumable) ..."
    $code = "import sys; from huggingface_hub import snapshot_download as d; " +
            "d('ACE-Music/ACE-Music-V1-Flash', revision=sys.argv[1], local_dir=sys.argv[2], " +
            "allow_patterns=['config.json', 'LICENSE*', 'lm/*', 'dit/*', 'decoder/*'])"
    & "$FlashDir\.venv\Scripts\python.exe" -c $code $FlashModel "$FlashDir\models"
    if ($LASTEXITCODE -ne 0) { throw "Flash model download failed (is Hugging Face reachable? try a VPN)" }

    # 6. Translator and Whisper: MySuno works without them, so a failure here is not fatal
    Write-Host "[6/6] Downloading helper models (~2 GB, resumable) ..."
    Push-Location $Root
    try {
        $env:PYTHONIOENCODING = "utf-8"
        & "$Root\.venv\Scripts\python.exe" -m mysuno.download
        if ($LASTEXITCODE -ne 0) { Write-Warning "Some helper models were not downloaded. Run setup.ps1 again later." }
    } finally { Pop-Location }
} else { Write-Host "[5/6], [6/6] Skipped model downloads." }

# Optional: the same Flash in WSL2, where vLLM and Triton are available
if ($FlashWsl) {
    if (-not (Test-Path "$FlashDir\models\dit\weights.safetensors")) { throw "Flash weights are missing. Run setup.ps1 without -SkipModels" }
    Assert-Wsl
    Write-Host "[FlashWsl] Installing a C compiler in $Distro (Triton builds its kernels with it) ..."
    wsl.exe -d $Distro -u root --exec sh -c "apt-get update -q && DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends gcc libc6-dev python3-dev curl"
    if ($LASTEXITCODE -ne 0) { throw "installing gcc in $Distro failed" }
    Write-Host "[FlashWsl] Installing vLLM, Triton and the INT8 language model ..."
    Invoke-WslScript "setup_flash_wsl.sh" @($FlashModel)
}

# Optional: SheetSage2 for the "take notes from a file" field
if ($Notes) {
    Assert-Wsl
    if (-not $SkipModels) {
        Write-Host "SheetSage2 and MERT-v2-FullSong by M-A-P (https://huggingface.co/m-a-p) are under CC BY-NC 4.0."
        Write-Host "By downloading them you accept this license: non-commercial use only."
        Write-Host "[Notes] Downloading SheetSage2 weights (~2.8 GB, resumable) ..."
        $code = "import sys; from huggingface_hub import snapshot_download as d; " +
                "d('m-a-p/' + sys.argv[1], revision=sys.argv[2], local_dir=sys.argv[3], " +
                "allow_patterns=['*.json', '*.py', 'model.safetensors', 'LICENSE', '*.md', 'requirements.txt'], " +
                "ignore_patterns=['*/*', 'benchmark*'])"
        foreach ($model in $NotesModels.Keys) {
            & "$Root\.venv\Scripts\python.exe" -c $code $model $NotesModels[$model] "$Root\data\sheetsage2\$model"
            if ($LASTEXITCODE -ne 0) { throw "$model download failed (is Hugging Face reachable? try a VPN)" }
        }
    }
    Write-Host "[Notes] Installing SheetSage2 libraries in $Distro (~3 GB) ..."
    Invoke-WslScript "setup_notes_wsl.sh" @()
}

Write-Host "`nDone. Start the app with run.bat"
