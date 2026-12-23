#!/usr/bin/python3
"""Deck settings for games streamed to the Steam Deck. The PC's own settings come back when the game ends.

  trprofile.py list                 games with Deck settings, and whether they are in use now
  trprofile.py show APPID           what is changed, with this PC's values
  trprofile.py apply APPID [screen] put the Deck settings in (the host does this before it starts a game);
                                    screen: the whole screen is streamed, so size, window and upscaling stay as they are
  trprofile.py watch APPID          wait for the game to end, then restore (started by the host)
  trprofile.py restore [APPID]      put this PC's settings back now (every game that isn't running)
  trprofile.py forget APPID         drop what was changed in the game while streaming
  trprofile.py on|off               use Deck settings at all (off until switched on)

Only single settings are changed, never whole files: some games keep progress in the same file. What is changed in
the game while streaming is kept for the next stream (~/.config/tailremote/profiles/APPID.json), except size, window
and frame rate. Games: profiles.json. Copies of every file before each change: ~/.local/state/tailremote/profiles/."""
import base64, fcntl, glob, gzip, hashlib, json, os, re, shutil, struct, subprocess, sys, time

CONF = os.path.expanduser("~/.config/tailremote")
STATE = os.path.expanduser("~/.local/state/tailremote/profiles")
OWN = CONF + "/profiles"
ON = CONF + "/profiles-on"
PICTURE = re.compile(r"resolution|screenmanager|fullscreen|screenmode|borderless|windowed|\|Res[XY]$|^video\.mode|antialiasing_(mode|upscaling)|dlss|upscal", re.I)


def rd(p, d=""):
    try:
        with open(p, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except OSError:
        return d


def wr(p, data):
    """All or nothing, with the old file's mode; a link stays a link."""
    p = os.path.realpath(p)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    t = p + ".trtmp"
    with open(t, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8", "surrogateescape"))
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(p):
        shutil.copymode(p, t)
    os.replace(t, p)


# ---- file formats: each turns bytes into something with get(key), put(key, text or None), keys(), data()

class Lines:
    """A text file whose settings are single lines; everything else stays untouched."""
    def __init__(self, raw):
        s = raw.decode("utf-8", "surrogateescape")
        self.nl = "\r\n" if "\r\n" in s else "\n"
        self.l = s.split(self.nl)
        self.at, self.end, self.double = {}, {}, set()
        self.scan()

    def seen(self, key, i, value):
        if key in self.at:
            self.double.add(key)
        else:
            self.at[key] = (i, value)

    def keys(self):
        return [k for k in self.at if k not in self.double]

    def get(self, k):
        return self.at[k][1] if k in self.at else None

    def put(self, k, v):
        if k in self.at:
            i = self.at[k][0]
            self.l[i:i + 1] = [] if v is None else [self.line(k, v, self.l[i])]
        elif v is not None:
            self.add(k, v)
        self.at, self.end, self.double = {}, {}, set()
        self.scan()

    def data(self):
        return self.nl.join(self.l).encode("utf-8", "surrogateescape")


class Ini(Lines):
    """key: Section|Name"""
    def scan(self):
        sec = ""
        for i, l in enumerate(self.l):
            m = re.match(r"\[(.*)\]\s*$", l)
            if m:
                sec = m[1]
            elif "=" in l and l[:1] not in ";#":
                k, v = l.split("=", 1)
                self.seen(sec + "|" + k.strip(), i, v)
            if l.strip():
                self.end[sec] = i

    def line(self, k, v, old):
        return old.split("=", 1)[0] + "=" + v

    def add(self, k, v):
        s, n = k.split("|", 1)
        if s in self.end:
            self.l.insert(self.end[s] + 1, n + "=" + v)
        else:
            self.l += ["[" + s + "]", n + "=" + v, ""]


class Reg(Lines):
    """Wine's user.reg. key: Software\\\\Maker\\\\Game|Name, value as written there (dword:00000500, "text")."""
    def scan(self):
        sec = ""
        for i, l in enumerate(self.l):
            m = re.match(r"\[(.*?)\]( \d+)?\s*$", l)
            if m:
                sec = m[1]
            m = re.match(r'"((?:[^"\\]|\\.)*)"=(.*)$', l)
            if m and not l.endswith("\\"):
                self.seen(sec + "|" + m[1], i, m[2])
            if l.strip():
                self.end[sec] = i

    def line(self, k, v, old):
        return '"%s"=%s' % (k.split("|", 1)[1], v)

    def add(self, k, v):
        s = k.split("|", 1)[0]
        if s in self.end:
            self.l.insert(self.end[s] + 1, self.line(k, v, ""))
        else:
            self.l += ["[%s] %d" % (s, time.time()), self.line(k, v, ""), ""]


class Blk(Lines):
    """War Thunder's config.blk. key: block.name:type"""
    def scan(self):
        path = []
        for i, l in enumerate(self.l):
            t = l.strip()
            m = re.match(r"([\w.-]+)\s*\{$", t)
            if m:
                path.append(m[1])
            elif t == "}":
                self.end[".".join(path)] = i - 1
                path = path[:-1]
            else:
                m = re.match(r"([\w.-]+:\w+)\s*=\s*(.*)$", t)
                if m:
                    self.seen(".".join(path + [m[1]]), i, m[2])
        self.end[""] = 0

    def line(self, k, v, old):
        return re.match(r"\s*", old)[0] + k.rsplit(".", 1)[-1] + "=" + v

    def add(self, k, v):
        b, n = k.rsplit(".", 1) if "." in k else ("", k)
        if b in self.end:
            self.l.insert(self.end[b] + 1, ("  " if b else "") + n + "=" + v)
        else:
            self.l += [b + "{", "  " + n + "=" + v, "}", ""]


class Pairs:
    """Any text where settings can be found by a pattern with (before)(value)."""
    pat = r'("%s"\s*:\s*)(-?[\d.]+|"[^"]*"|true|false)'
    allkeys = r'"(\w+)"\s*:\s*(?:-?[\d.]+|"[^"]*"|true|false)'

    def __init__(self, raw):
        self.s = raw.decode("utf-8", "surrogateescape")

    def find(self, k):
        return re.search(self.pat % re.escape(k), self.s)

    def keys(self):
        k = re.findall(self.allkeys, self.s)
        return [x for x in dict.fromkeys(k) if k.count(x) == 1]

    def get(self, k):
        m = self.find(k)
        return m[2] if m else None

    def put(self, k, v):
        m = self.find(k)
        if m and v is not None:
            self.s = self.s[:m.start(2)] + v + self.s[m.end(2):]

    def data(self):
        return self.s.encode("utf-8", "surrogateescape")


class Roblox(Pairs):
    pat = r'(<\w+ name="%s">)([^<]*)'
    allkeys = r'<\w+ name="(\w+)">[^<]*</'


class Entries(Pairs):
    """A list of {"key": name, field: value...}. key: name.field"""
    def find(self, k):
        n, f = k.rsplit(".", 1)
        return re.search(r'("key"\s*:\s*"%s"[^}]*?"%s"\s*:\s*)(-?[\d.]+|"[^"]*"|true|false)' % (re.escape(n), re.escape(f)), self.s)

    def keys(self):
        return [n + "." + f for n in re.findall(r'"key"\s*:\s*"(\w+)"', self.s) for f in ("boolValue", "floatValue", "index", "stringValue")]


class GeoDash(Pairs):
    """Geometry Dash's save: xor 11, base64, gzip."""
    pat = r"(<k>%s</k><\w>)([^<]*)"
    allkeys = r"<k>(\w+)</k><[sir]>"

    def __init__(self, raw):
        self.tail = raw[len(raw.rstrip(b"\x0b")):]
        t = bytes(b ^ 11 for b in raw).rstrip(b"\0")
        self.s = gzip.decompress(base64.urlsafe_b64decode(t + b"=" * (-len(t) % 4))).decode("utf-8", "surrogateescape")

    def data(self):
        z = base64.urlsafe_b64encode(gzip.compress(self.s.encode("utf-8", "surrogateescape"), mtime=0))
        return bytes(b ^ 11 for b in z)


class Es3(Pairs):
    """Easy Save 3, encrypted (Lethal Company). key: Name. Only the value changes; the file stays the same length or so."""
    pat = r'("%s"\s*:\s*\{[^{}]*?"value"\s*:\s*)(-?[\d.]+|"[^"]*"|true|false)'
    allkeys = r'"(\w+)"\s*:\s*\{[^{}]*?"value"\s*:\s*(?:-?[\d.]+|"[^"]*"|true|false)'
    word = b"lcslime14a5"

    def aes(self, way, iv, b):
        k = hashlib.pbkdf2_hmac("sha1", self.word, iv, 100, 16)
        p = subprocess.run(["openssl", "enc", way, "-aes-128-cbc", "-K", k.hex(), "-iv", iv.hex()], input=b, capture_output=True)
        if p.returncode:
            raise ValueError("not readable with the known key")
        return p.stdout

    def __init__(self, raw):
        self.iv = raw[:16]
        super().__init__(self.aes("-d", self.iv, raw[16:]))

    def data(self):
        return self.iv + self.aes("-e", self.iv, super().data())


class Godot:
    """A Godot store_var file: yes/no values by name."""
    def __init__(self, raw):
        self.b = bytearray(raw)

    def pos(self, k):
        n = k.encode()
        i = self.b.find(struct.pack("<II", 4, len(n)) + n)
        i += 8 + (len(n) + 3) // 4 * 4 if i >= 0 else 0
        return i if i > 0 and struct.unpack_from("<I", self.b, i)[0] == 1 else None

    def keys(self):
        return []

    def get(self, k):
        p = self.pos(k)
        return None if p is None else "true" if self.b[p + 4] else "false"

    def put(self, k, v):
        p = self.pos(k)
        if p is not None and v is not None:
            self.b[p + 4] = v == "true"

    def data(self):
        return bytes(self.b)


FMT = {"ini": Ini, "reg": Reg, "blk": Blk, "json": Pairs, "entries": Entries, "roblox": Roblox, "es3": Es3, "geodash": GeoDash, "godot": Godot}


# ---- games

def games():
    out = {}
    for p in (os.path.join(os.path.dirname(os.path.realpath(__file__)), "profiles.json"), CONF + "/profiles.json"):
        try:
            out.update(json.loads(rd(p, "{}")).get("games", {}))
        except ValueError as e:
            print(f"{p}: {e}")
    return out


def find(appid):
    for k, g in games().items():
        if appid == k or appid in [str(x) for x in g.get("ids", [])] or (appid.isdigit() and int(appid) > 0xffffffff and str(int(appid) >> 32) in [str(x) for x in g.get("ids", [])]):
            return k, g
    return None, None


def libs():
    r = os.path.expanduser("~/.steam/steam")
    return list(dict.fromkeys(os.path.realpath(x) for x in [r] + re.findall(r'"path"\s+"([^"]+)"', rd(r + "/steamapps/libraryfolders.vdf"))))


def path_of(key, p):
    for lib in libs():
        c = f"{lib}/steamapps/compatdata/{key}/pfx"
        q = p.replace("{user}", c + "/drive_c/users/steamuser").replace("{pfx}", c).replace("{common}", lib + "/steamapps/common")
        q = os.path.expanduser(q)
        if os.path.exists(q):
            return q
    return None


def running(key, g):
    """Processes of this game (its Wine server too: that writes the registry when it ends)."""
    ids = {key.encode()} | {str(x).encode() for x in g.get("ids", [])}
    n = 0
    for d in glob.glob("/proc/[0-9]*"):
        try:
            with open(d + "/environ", "rb") as f:
                m = re.search(rb"(?:^|\0)SteamGameId=(\d+)", f.read())
        except OSError:
            continue
        if m and (m[1] in ids or str(int(m[1]) >> 32).encode() in ids):
            n += 1
    return n


def own(key):
    try:
        return json.loads(rd(f"{OWN}/{key}.json", "{}"))
    except ValueError:
        return {}


def load(p, fmt):
    with open(p, "rb") as f:
        return FMT[fmt](f.read())


def lock():
    os.makedirs(STATE, exist_ok=True)
    f = open(STATE + "/lock", "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def apply(appid, screen=False):
    key, g = find(appid)
    if not g:
        return print(f"no settings for {appid}")
    if not os.path.exists(ON):
        return print("Deck settings are switched off")
    if running(key, g):
        return print(f"{g['name']} is still running, its settings stay")
    with lock():
        if os.path.exists(f"{STATE}/{key}.json"):
            put_back(key, g)
        st, n, mine = {"nonce": time.time(), "files": []}, 0, own(key)
        keep = f"{STATE}/{key}-{time.strftime('%Y%m%d-%H%M%S')}"
        plan = []
        for i, f in enumerate(g["files"]):
            p = path_of(key, f["path"])
            if not p:
                print(f"{g['name']}: {f['path'].split('/')[-1]} isn't there yet: start the game once")
                continue
            try:
                doc = load(p, f["fmt"])
            except Exception as e:
                print(f"{g['name']}: can't read {os.path.basename(p)}: {type(e).__name__} {e}")
                continue
            want = {**f["set"], **{k: v for k, v in mine.get(str(i), {}).items() if k not in f.get("fixed", [])}}
            pc = {k: doc.get(k) for k in want}  # what's left out below comes back too, if it's changed in the game
            if screen:
                want = {k: v for k, v in want.items() if not PICTURE.search(k)}
            for k, v in want.items():
                doc.put(k, v)
            back = {k: doc.get(k) for k in want}
            odd = [k for k in want if back[k] != want[k]]
            if odd:
                print(f"{g['name']}: not in {os.path.basename(p)}: {', '.join(odd)}")
            os.makedirs(keep, exist_ok=True)
            shutil.copy2(p, f"{keep}/{i}-{os.path.basename(p)}")
            st["files"].append({"i": i, "path": p, "fmt": f["fmt"], "pc": pc, "applied": {k: v for k, v in back.items() if v is not None},
                                "all": {k: doc.get(k) for k in doc.keys()} if f.get("all") else {}})
            plan.append((p, doc.data()))
            n += sum(1 for k in want if pc[k] != back[k])
        if not plan:
            return
        wr(f"{STATE}/{key}.json", json.dumps(st, indent=1))  # first: whatever happens next can be undone
        for p, b in plan:
            wr(p, b)
        old = sorted(glob.glob(f"{STATE}/{key}-2*"))[:-20]
        for o in old:
            shutil.rmtree(o)
    print(f"{g['name']}: Deck settings applied ({n} changed)" + (f", {sum(map(len, mine.values()))} of them your own" if mine else ""))


def put_back(key, g):
    """PC values back into the files as they are now; what the player changed goes into the Deck's settings."""
    sp = f"{STATE}/{key}.json"
    try:
        st = json.loads(rd(sp))
    except ValueError:
        return print(f"{key}: nothing to restore")
    mine, new, bad = own(key), [], 0
    for f in st["files"]:
        fixed = g["files"][f["i"]].get("fixed", []) if f["i"] < len(g["files"]) else []
        skip = re.compile(g.get("ignore", "$^") )
        try:
            doc = load(f["path"], f["fmt"])
            now = {k: doc.get(k) for k in f["applied"]}
            # Steam Cloud or the game put the old file back: nobody changed anything.
            swapped = len(now) > 1 and all(now[k] == f["pc"].get(k) for k in now)
            for k, v in now.items():
                if v != f["applied"][k] and v is not None and k not in fixed and not swapped:
                    mine.setdefault(str(f["i"]), {})[k] = v
                    new.append(k)
            for k in dict.fromkeys(list(f["all"]) + doc.keys()) if f["all"] else ():
                v, was = doc.get(k), f["all"].get(k)
                if k not in f["applied"] and k not in f["pc"] and v is not None and v != was and not skip.search(k):
                    mine.setdefault(str(f["i"]), {})[k] = v
                    new.append(k)
                    f["pc"][k] = was
            for k, v in f["pc"].items():
                doc.put(k, v)
            left = [k for k, v in f["pc"].items() if doc.get(k) != v]
            wr(f["path"], doc.data())
            if left:
                print(f"{g['name']}: could not restore {', '.join(left)}")
        except Exception as e:
            bad += 1
            print(f"{g['name']}: failed to restore {f['path']}: {type(e).__name__} {e}")
    if new:
        os.makedirs(OWN, exist_ok=True)
        wr(f"{OWN}/{key}.json", json.dumps(mine, indent=1))
        print(f"{g['name']}: kept for the Deck what you changed: " + ", ".join(k.split("|")[-1] for k in new[:12]))
    if bad:
        os.replace(sp, sp + ".failed")
        return print(f"{g['name']}: copies from before are in {STATE}")
    os.unlink(sp)
    print(f"{g['name']}: PC settings restored")


def restore(appid=None):
    for sp in glob.glob(STATE + "/*.json"):
        key = os.path.basename(sp)[:-5]
        g = games().get(key)
        if not g or (appid and find(appid)[0] != key):
            continue
        with lock():
            if running(key, g):
                print(f"{g['name']} is running; its settings are restored when it ends")
                left = True
            else:
                left = False
                if os.path.exists(sp):
                    put_back(key, g)
        if left and not appid:
            if os.fork() == 0:
                os.setsid()
                watch(key)
                os._exit(0)


def watch(appid):
    key, g = find(appid)
    sp = f"{STATE}/{key}.json"
    try:
        nonce = json.loads(rd(sp))["nonce"]
    except (ValueError, KeyError):
        return
    t0, seen, gone = time.time(), False, 0
    while True:
        time.sleep(2)
        try:
            if json.loads(rd(sp))["nonce"] != nonce:
                return  # a newer launch looks after it
        except (ValueError, KeyError):
            return
        if running(key, g):
            seen, gone = True, 0
        elif seen:
            gone += 1
            if gone >= 2:
                break
        elif time.time() - t0 > 1800:
            break  # it never started
    with lock():
        if os.path.exists(sp) and not running(key, g):
            put_back(key, g)


def main(a):
    c = a[0] if a else ""
    if c in ("apply", "watch", "show", "forget") and len(a) < 2:
        c = ""
    if c == "apply":
        apply(a[1], "screen" in a[2:])
    elif c == "watch":
        watch(a[1])
    elif c == "restore":
        restore(a[1] if len(a) > 1 else None)
    elif c == "on":
        os.makedirs(CONF, exist_ok=True)
        open(ON, "w").close()
    elif c == "off":
        if os.path.exists(ON):
            os.unlink(ON)
    elif c == "forget":
        k = find(a[1])[0]
        if k and os.path.exists(f"{OWN}/{k}.json"):
            os.unlink(f"{OWN}/{k}.json")
    elif c == "list":
        for k, g in games().items():
            print(f"{k:22s} {g['name']:26s} {'IN USE' if os.path.exists(f'{STATE}/{k}.json') else ''} {'own changes' if own(k) else ''}")
        if not os.path.exists(ON):
            print("Deck settings are switched off (trprofile.py on)")
    elif c == "show":
        k, g = find(a[1])
        for i, f in enumerate(g["files"] if g else []):
            p = path_of(k, f["path"])
            doc = load(p, f["fmt"]) if p else None
            print(p or f["path"] + " (not there)")
            for x, v in {**f["set"], **own(k).get(str(i), {})}.items():
                print(f"  {x.split('|')[-1]:45s} PC {doc and doc.get(x)}   Deck {v}")
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
