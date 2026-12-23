"""The game's own logs and crash reports, copied into a stream's recording when it ends (used by trrec.py).

DIR/gamelogs/: the logs the game wrote during the recording, and what Steam's own logs got in that time (Steam's
console-linux.txt has what Proton games print). index.json lists them with their crash reports. Memory dumps stay where
they are, only their place is noted: they can be big and hold anything. Sign-in codes are blanked."""
import calendar, glob, json, os, re, time

EACH, HEAD, TOTAL = 4 << 20, 256 << 10, 24 << 20  # of a long log: its start and its end
SKIP = re.compile(r"/(webcache[^/]*|[^/]*cache|shared_proto_db|leveldb|Extension[^/]*|Sync Data|IndexedDB|Local Storage|GfeSDK|"
                  r"node_modules|CrashReportClient|NVIDIA Corporation|Microsoft|d3d[^/]*)/", re.I)
NAME = re.compile(r"(\.(log|clog)(\.txt)?|log\.txt|_log[^/]*\.txt|/(logs?|crash[^/]*|sober_logs)/(.+/)?[^/]+\.(txt|log|xml|runtime-xml|json))$", re.I)
OLD = re.compile(r"(-backup-|-prev\.log|/\d+\.log$)", re.I)
DUMP = re.compile(r"\.(dmp|mdmp|core)$", re.I)
SECRET = re.compile(rb"""(?i)((?:auth_?password|password|passwd|token|secret|ticket|exchange_?code|api_?key|authorization|cookie|session_?id)["']?\s*[=:]\s*["']?(?:bearer\s+|eg1~)?)[^\s"'&,;)]{4,}""")
FATAL = re.compile(r"Fatal error[!:]|Unhandled exception|EXCEPTION_ACCESS_VIOLATION|Crash!!!|segmentation fault|SIGSEGV|"
                   r"device (was )?(lost|removed|hung)|DEVICE_(LOST|REMOVED|HUNG)|out of (video )?memory|OutOfMemory|"
                   r"Assertion failed|Obtained \d+ stack frames|wine: Unhandled|VK_ERROR_", re.I)
ERROR = re.compile(r"\b(error|exception|failed to|failure)\b", re.I)
CALM = re.compile(r"\b(0|no) (errors?|failures?)|error ?(code)?[:=] ?0\b|errors?: 0|LogConsoleManager|Display: |"
                  r"cannot be preloaded|Failed to initialize CPU power|breakpad exception handler|failed to be recorded earlier", re.I)
UE = re.compile(r"^\[(\d{4})\.(\d\d)\.(\d\d)-(\d\d)\.(\d\d)\.(\d\d):(\d{3})\]")      # UTC
LOCAL = re.compile(r"^\W{0,2}(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)")                  # Steam and many others
STEAM = ("console-linux.txt", "gameprocess_log.txt", "compat_log.txt", "cloud_log.txt")
APPORT = "/var/log/apport.log"


def steam_logs():
    return os.path.realpath(os.path.expanduser("~/.steam/steam")) + "/logs/"


def places(pid):
    """Where a running game keeps its files, from its environment."""
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            env = dict(x.split("=", 1) for x in f.read().decode("utf-8", "replace").split("\0") if "=" in x)
    except OSError:
        return set()
    out = set()
    for k in ("STEAM_COMPAT_DATA_PATH", "WINEPREFIX"):
        p = env.get(k, "").rstrip("/")
        if p:
            p += "" if os.path.isdir(p + "/drive_c") else "/pfx"
            for u in glob.glob(glob.escape(p) + "/drive_c/users/*"):
                if not os.path.islink(u):
                    out |= {(u + "/AppData", 9), (u + "/Documents", 7)}
    p = env.get("STEAM_COMPAT_INSTALL_PATH", "")
    if p.count("/") > 3:
        out.add((p, 4))
    return out


def native_places():
    h = os.path.expanduser("~")
    return {(h + "/.config/unity3d", 4), (h + "/.local/share/godot/app_userdata", 4), (h + "/.var/app/org.vinegarhq.Sober/data/sober", 5)}


def marks():
    """How long the logs that only grow are when the recording starts."""
    out = {}
    for p in [steam_logs() + n for n in STEAM] + [APPORT]:
        try:
            out[p] = os.path.getsize(p)
        except OSError:
            pass
    return out


def clean(b):
    return SECRET.sub(rb"\1(blanked)", b)


def part(p, start=0):
    with open(p, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        start = start if start <= size else 0  # it was begun anew
        f.seek(start)
        if size - start <= EACH:
            return f.read(EACH)
        a = f.read(HEAD)
        f.seek(size - (EACH - HEAD))
        return a + b"\n... (%d MB left out) ...\n" % ((size - start - EACH) >> 20) + f.read(EACH - HEAD)


def walk(root, depth, since, stop):
    base = root.rstrip("/").count("/")
    for d, dirs, files in os.walk(root):
        if time.time() > stop:
            return
        dirs[:] = [x for x in dirs if not SKIP.search(f"{d}/{x}/")] if d.count("/") - base < depth else []
        for n in files:
            p = f"{d}/{n}"
            if (NAME.search(p) or DUMP.search(p)) and not SKIP.search(p):
                try:
                    s = os.stat(p)
                except OSError:
                    continue
                if s.st_mtime >= since and s.st_size:
                    yield p, s


def collect(d, roots, sizes, start):
    out, crashes, total = [], [], 0
    g = d + "/gamelogs"
    os.makedirs(g, exist_ok=True)

    def keep(name, data, src):
        nonlocal total
        data = clean(data)
        if not data.strip() or total + len(data) > TOTAL:
            return
        total += len(data)
        k, (stem, ext) = 1, os.path.splitext(re.sub(r"[^\w.\-]+", "_", name))
        name = stem + ext
        while os.path.exists(f"{g}/{name}"):
            k += 1
            name = f"{stem}-{k}{ext}"
        with open(f"{g}/{name}", "wb") as f:
            f.write(data)
        out.append({"file": name, "from": src, "bytes": len(data)})

    seen, stop = set(), time.time() + 20
    found = {}
    for root, depth in sorted(roots):
        for p, s in walk(root, depth, start - 2, stop):
            found[p] = s
    for p, s in sorted(found.items(), key=lambda x: -x[1].st_mtime):
        r = os.path.realpath(p)
        if r in seen:
            continue
        seen.add(r)
        if DUMP.search(p):
            crashes.append({"t": s.st_mtime, "what": "memory dump", "path": p, "bytes": s.st_size})
            continue
        if OLD.search(p):
            continue  # the session before, moved aside when this one began
        if re.search(r"/crash(es|dumps?|reports?)/", p, re.I):
            crashes.append({"t": s.st_mtime, "what": "crash report", "path": p, "bytes": s.st_size})
        try:
            keep(os.path.basename(p), part(p), p)
        except OSError:
            pass
    for p, n in sizes.items():
        try:
            if p != APPORT:
                keep("steam-" + os.path.basename(p), part(p, n), p)
                continue
            for l in part(p, n).decode("utf-8", "replace").splitlines():
                m = re.search(r"\) (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+: (.*crashed.*|.*called for.*signal.*)", l)
                if m:
                    crashes.append({"t": time.mktime(time.strptime(m[1], "%Y-%m-%d %H:%M:%S")), "what": "a program crashed on the PC", "path": m[2]})
        except (OSError, ValueError):
            pass
    json.dump({"files": out, "crashes": crashes}, open(g + "/index.json", "w"), indent=1)


def when(l):
    m = UE.match(l)
    if m:
        x = [int(v) for v in m.groups()]
        return calendar.timegm((*x[:6], 0, 0, 0)) + x[6] / 1000
    m = LOCAL.match(l)
    if m:
        try:
            return time.mktime(time.strptime(m[1] + m[2], "%Y-%m-%d%H:%M:%S"))
        except ValueError:
            pass
    return None


def read(d, t0):
    """(files, crashes, lines): lines are the errors, (seconds or None, file, fatal, text)."""
    try:
        ix = json.load(open(d + "/gamelogs/index.json"))
    except (OSError, ValueError):
        return [], [], []
    lines = []
    for f in ix["files"]:
        last = None
        f["errors"] = 0
        try:
            with open(f"{d}/gamelogs/{f['file']}", encoding="utf-8", errors="replace") as h:
                for l in h:
                    t = when(l)
                    last = t if t is not None else last
                    bad = FATAL.search(l)
                    if (bad or ERROR.search(l)) and not CALM.search(l):
                        f["errors"] += 1
                        lines.append((None if last is None else last - t0, f["file"], bool(bad), l.strip()[:300]))
        except OSError:
            pass
    for c in ix["crashes"]:
        c["s"] = c["t"] - t0
    return ix["files"], ix["crashes"], lines
