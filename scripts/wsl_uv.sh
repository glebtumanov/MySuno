# Puts uv into the current folder: from the PyPI wheel, checksum verified. Sourced by setup_flash_wsl.sh and setup_notes_wsl.sh.
if [ ! -x uv ]; then
    python3 -I - <<'P'
import hashlib, io, json, os, urllib.request, zipfile
d = json.load(urllib.request.urlopen("https://pypi.org/pypi/uv/json", timeout=30))
f = next(u for u in d["urls"] if "manylinux" in u["filename"] and "x86_64" in u["filename"])
wheel = urllib.request.urlopen(f["url"], timeout=60).read()
if hashlib.sha256(wheel).hexdigest() != f["digests"]["sha256"]:
    raise SystemExit("uv: checksum mismatch")
z = zipfile.ZipFile(io.BytesIO(wheel))
with open("uv.part", "wb") as out:
    out.write(z.read(next(n for n in z.namelist() if n.endswith("/uv"))))
os.chmod("uv.part", 0o755)
os.replace("uv.part", "uv")
P
fi
