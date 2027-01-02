#!/usr/bin/env bash
# Builds out/TailRemote.zip, as Decky Loader installs it, with install-deck.sh and checksums beside it.
# Run pc/build.sh first to have the PC's helper in the checksums too.
set -euo pipefail
cd "$(dirname "$0")"
[ -f dist/index.js ] || { echo "build first: npm run build" >&2; exit 1; }
python3 - <<'P'
import os, zipfile
files = ["main.py", "plugin.json", "package.json", "LICENSE", "README.md", "dist/index.js", "py_modules/trhelper.py", "py_modules/trupdate.py"]
for d, dirs, names in os.walk("client"):
    dirs[:] = sorted(x for x in dirs if x != "__pycache__")
    files += [os.path.join(d, n) for n in sorted(names) if ".bak" not in n]
os.makedirs("out", exist_ok=True)
with zipfile.ZipFile("out/TailRemote.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for f in files:
        i = zipfile.ZipInfo("TailRemote/" + f, (2026, 1, 1, 0, 0, 0))
        i.compress_type = zipfile.ZIP_DEFLATED
        i.external_attr = (0o755 if f == "client/tailremote" else 0o644) << 16
        z.writestr(i, open(f, "rb").read())
print("\n".join(files))
P
cp install-deck.sh out/
rm -f out/SHA256SUMS.txt
(cd out && sha256sum -- * > SHA256SUMS.txt && cat SHA256SUMS.txt)
