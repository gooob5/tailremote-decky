# Adds/updates the "TailRemote" non-Steam shortcut and its artwork.
# Usage: python3 -I add_shortcut.py <userdata/ID/config dir> <art dir>
import os, sys, shutil, struct, zlib, time
CFG, ART = sys.argv[1], sys.argv[2]
NAME = "TailRemote"
EXE = '"%s"' % os.path.expanduser("~/.local/bin/tailremote")
START = '"%s/"' % os.path.expanduser("~/.local/bin")

def rd(b, i):
    d = {}
    while True:
        t = b[i]; i += 1
        if t == 8: return d, i
        j = b.index(b"\0", i); k = b[i:j].decode("utf-8", "replace"); i = j + 1
        if t == 0: d[k], i = rd(b, i)
        elif t == 1: j = b.index(b"\0", i); d[k] = b[i:j].decode("utf-8", "replace"); i = j + 1
        elif t == 2: d[k] = ("i", struct.unpack_from("<I", b, i)[0]); i += 4
        else: raise ValueError(f"type {t}")

def wr(d):
    o = b""
    for k, v in d.items():
        kk = k.encode() + b"\0"
        if isinstance(v, dict): o += b"\x00" + kk + wr(v)
        elif isinstance(v, tuple): o += b"\x02" + kk + struct.pack("<I", v[1] & 0xFFFFFFFF)
        else: o += b"\x01" + kk + str(v).encode() + b"\0"
    return o + b"\x08"

path = os.path.join(CFG, "shortcuts.vdf")
data = {"shortcuts": {}}
if os.path.exists(path):
    raw = open(path, "rb").read()
    shutil.copy2(path, path + f".bak-{int(time.time())}")
    data, _ = rd(raw, 0)
sc = data.setdefault("shortcuts", {})
appid = (zlib.crc32((EXE + NAME).encode()) & 0xFFFFFFFF) | 0x80000000
icon = os.path.join(CFG, "grid", f"{appid}_icon.png")
entry = {
    "appid": ("i", appid), "AppName": NAME, "Exe": EXE, "StartDir": START,
    "icon": icon, "ShortcutPath": "", "LaunchOptions": "", "IsHidden": ("i", 0),
    "AllowDesktopConfig": ("i", 1), "AllowOverlay": ("i", 1), "OpenVR": ("i", 0),
    "Devkit": ("i", 0), "DevkitGameID": "", "DevkitOverrideAppID": ("i", 0),
    "LastPlayTime": ("i", 0), "FlatpakAppID": "", "tags": {},
}
key = next((k for k, v in sc.items() if v.get("AppName", v.get("appname")) == NAME), None)
if key is None:
    key = str(max([int(k) for k in sc] + [-1]) + 1)
else:
    entry["LastPlayTime"] = sc[key].get("LastPlayTime", ("i", 0)); entry["tags"] = sc[key].get("tags", {})
sc[key] = entry
open(path, "wb").write(b"\x00shortcuts\x00" + wr(sc) + b"\x08")
assert rd(open(path, "rb").read(), 0)[0]["shortcuts"][key]["AppName"] == NAME
g = os.path.join(CFG, "grid"); os.makedirs(g, exist_ok=True)
for src, dst in [("grid_p.png", f"{appid}p.png"), ("grid_wide.png", f"{appid}.png"),
                 ("hero.png", f"{appid}_hero.png"), ("logo.png", f"{appid}_logo.png"),
                 ("icon.png", f"{appid}_icon.png")]:
    d = os.path.join(g, dst)
    if os.path.islink(d): os.unlink(d)
    shutil.copyfile(os.path.join(ART, src), d)
open(os.path.join(g, f"{appid}.json"), "w").write(
    '{"nVersion":1,"logoPosition":{"pinnedPosition":"CenterCenter","nWidthPct":50,"nHeightPct":50}}')
print(f"TailRemote shortcut #{key}, appid {appid}, {len(sc)} shortcuts total")
