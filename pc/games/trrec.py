#!/usr/bin/python3
"""TailRemote stream recordings: this PC's side while one runs, the report after it, and a reader.

  trrec.py list                     every recording, one line each
  trrec.py show   [REC]             the report (REC: latest, a number from the end, or part of its name)
  trrec.py rows   REC T0 T1         the second-by-second table between two times
  trrec.py inputs REC T0 T1         buttons, sticks, touches, keys
  trrec.py log    REC [T0 T1]       every log line of both machines on one clock
  trrec.py game   REC [WORDS]       the game's own logs: the files and their errors, or every line with WORDS (a regex)
  trrec.py frames REC T0 T1 [N]     one image with N pictures of the stream between two times
  trrec.py redo   REC               write the report again
Times are m:ss or seconds from the start of the recording. The host runs: trrec.py live DIR

Files of a recording: report.md, report.json, seconds.csv, overview.jpg, problem-*.jpg, mark-*.png, play.mkv (picture and
sound, its clock is the recording's), input.bin.gz, events.jsonl, viewer.jsonl (the Deck's own numbers),
host.csv, host.log, system.log, *.csv from MangoHud (every frame the game drew), gamelogs/ (see trgamelogs.py).
The Deck's system warnings and network messages come with its plugin's log lines, as deck-sys."""
import csv, glob, gzip, io, json, os, re, shutil, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
sys.dont_write_bytecode = True  # installed, this directory belongs to the package
import trgamelogs

ROOT = os.path.expanduser("~/.local/share/tailremote/rec")
KEEP_GB, KEEP_FREE_GB = 40, 40       # videos: oldest go first; reports stay
WANT = (1280, 800)                   # the Deck's screen
RAWB = {"R2": (8, 0), "L2": (8, 1), "R1": (8, 2), "L1": (8, 3), "Y": (8, 4), "B": (8, 5), "X": (8, 6), "A": (8, 7),
        "Up": (9, 0), "Right": (9, 1), "Left": (9, 2), "Down": (9, 3), "View": (9, 4), "Steam": (9, 5), "Menu": (9, 6),
        "L5": (9, 7), "R5": (10, 0), "LPadClick": (10, 1), "RPadClick": (10, 2), "LPadTouch": (10, 3),
        "RPadTouch": (10, 4), "L3": (10, 6), "R3": (11, 2), "L4": (13, 1), "R4": (13, 2), "QAM": (14, 2)}
AXES = {"LS": (48, 50), "RS": (52, 54), "LPad": (16, 18), "RPad": (20, 22)}
HARMLESS = re.compile(r"haptic report|frame limit|recording ended|controllers: (dis)?connected|install state|rec: |profile: .*(applied|restored|no settings)|error -19|adbusers", re.I)
BADLOG = re.compile(r"\b(error|errors|failed|failure|fail|timed? ?out|refused|fallback|can't|cannot|never|crash|segfault|"
                    r"Xid|oom|out of memory|killed process|not responding|reset|gone|lost|reconnecting|deauth\w*|disconnect\w*|beacon|dumped core)\b", re.I)
WIFI = re.compile(r"(deauth|disconnect|beacon|carrier|link (is )?(down|lost)|connection.{0,20}(lost|failed)|firmware|rtw_?88|wlo\d.*(fail|error|timed))", re.I)


def rd(p, d=""):
    try:
        with open(p, errors="replace") as f:
            return f.read()
    except OSError:
        return d


def ms(s):
    return "%d:%04.1f" % (s // 60, s % 60) if s >= 0 else "-" + ms(-s)


def secs(x):
    a = str(x).split(":")
    return float(a[0]) if len(a) == 1 else int(a[0]) * 60 + float(a[1])


# ---------------------------------------------------------------- this PC, while the stream runs

def game_pids():
    out = {}
    for d in glob.glob("/proc/[0-9]*"):
        try:
            with open(d + "/environ", "rb") as f:
                m = re.search(rb"(?:^|\0)SteamGameId=(\d+)", f.read())
            if m and m[1] != b"0":
                out[int(d[6:])] = m[1].decode()
        except OSError:
            pass
    return out


def tail_path():
    """How the Deck is reached: direct address or a relay."""
    try:
        d = json.loads(subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=4).stdout)
        a = [p for p in (d.get("Peer") or {}).values() if p.get("Active")]
        return "+".join("direct" if p.get("CurAddr") else "relay-" + str(p.get("Relay")) for p in a) or "none"
    except Exception:
        return ""


def live(d):
    os.nice(10)
    procs, start = [], time.time()
    roots, sizes, known = set(), trgamelogs.marks(), set()

    def bg(cmd, out):
        f = open(os.path.join(d, out), "w")
        procs.append(subprocess.Popen(cmd, stdout=f, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL))

    since = "@%d" % (start - 5)
    cap = os.path.join(os.path.dirname(os.path.realpath(__file__)), "trscreen.py")
    if os.path.exists(cap):
        screen = next((e.get("screen") for e in map(json.loads, rd(d + "/events.jsonl").splitlines()) if e.get("type") == "launch"), "")
        bg(["python3", cap, d, screen or ""], "screen.log")
    bg(["journalctl", "--user", "-f", "-q", "-o", "short-unix", "--since", since, "-u", "tailremote-host", "-u", "tailremote-deck-helper"], "host.log")
    bg(["journalctl", "-f", "-q", "-o", "short-unix", "--since", since, "-p", "warning"], "system.log")
    bg(["nvidia-smi", "--query-gpu=utilization.gpu,utilization.encoder,memory.used,memory.total,clocks.gr,power.draw,"
        "temperature.gpu,clocks_event_reasons.active", "--format=csv,noheader,nounits", "-lms", "1000"], "gpu.txt")
    info = {"start": start, "kernel": os.uname().release, "governor": rd("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference").strip(),
            "profile": subprocess.run(["powerprofilesctl", "get"], capture_output=True, text=True).stdout.strip(),
            "host": subprocess.run(["git", "-C", os.path.dirname(os.path.realpath(__file__)), "log", "-1", "--format=%h"], capture_output=True, text=True).stdout.strip()}
    json.dump(info, open(d + "/info.json", "w"))
    temps = [g + "/temp1_input" for g in glob.glob("/sys/class/hwmon/hwmon*") if rd(g + "/name").strip() == "k10temp"]
    out = open(d + "/host.csv", "w", buffering=1)
    out.write("t,cpu,core_max,mhz,cpu_c,mem_free,swap_used,psi_mem,psi_io,game_cpu,game_rss,appid,profile,path,"
              "gpu,enc,vram,vram_total,gpu_mhz,gpu_w,gpu_c,throttle\n")
    prev = pcpu = None
    pids, prof, path, tick, closed_at, tck = {}, info["profile"], "", 0, None, os.sysconf("SC_CLK_TCK")
    while True:
        now = time.time()
        if tick % 5 == 0:
            pids = game_pids()
            for p in set(pids) - known:
                roots |= trgamelogs.places(p)
            known = set(pids)
        if tick % 15 == 0:
            prof = subprocess.run(["powerprofilesctl", "get"], capture_output=True, text=True).stdout.strip()
            path = tail_path()
        st = [list(map(int, l.split()[1:9])) for l in rd("/proc/stat").splitlines() if re.match(r"cpu\d", l)]
        psi = [int(rd("/proc/pressure/" + x, "total=0 ").split("total=")[1].split()[0]) for x in ("memory", "io")]
        jif = rss = 0
        for p in pids:
            s = rd(f"/proc/{p}/stat")
            if s:
                a = s.rsplit(")", 1)[1].split()
                jif += int(a[11]) + int(a[12])
                rss += int(a[21]) * 4 // 1024
        if prev:
            use = []
            for a, b in zip(prev[0], st):
                x = [j - i for i, j in zip(a, b)]
                use.append(100 * (1 - (x[3] + x[4]) / (sum(x) or 1)))
            mem = {l.split(":")[0]: int(l.split()[1]) // 1024 for l in rd("/proc/meminfo").splitlines()}
            mhz = [int(rd(p, "0")) // 1000 for p in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")]
            g = (rd(d + "/gpu.txt").strip().splitlines() or [""])[-1].split(", ")
            dt = now - prev[2]
            out.write(",".join(str(x) for x in (
                f"{now:.2f}", round(sum(use) / len(use)), round(max(use)), max(mhz or [0]), int(rd(temps[0], "0")) // 1000 if temps else "",
                mem["MemAvailable"], mem["SwapTotal"] - mem["SwapFree"], round((psi[0] - prev[1][0]) / 1e4 / dt, 1), round((psi[1] - prev[1][1]) / 1e4 / dt, 1),
                round(100 * max(0, jif - (pcpu or jif)) / tck / dt), rss, next(iter(pids.values()), ""), prof, path,
                *(g if len(g) == 8 else [""] * 8))) + "\n")
        prev, pcpu, tick = (st, psi, now), jif, tick + 1
        if closed_at is None and os.path.exists(d + "/closed"):
            closed_at = now
        newest = max((os.path.getmtime(f) for f in (d + "/events.jsonl", d + "/input.bin", d + "/viewer.jsonl", d + "/video.idx") if os.path.exists(f)), default=start)
        if (closed_at and now - closed_at > 15) or now - newest > 90:  # 15 s: how the game and the settings ended
            break
        time.sleep(max(0.05, 1 - (time.time() - now)))
    for p in procs:
        p.terminate()
    for p in procs:
        try:
            p.wait(15)
        except subprocess.TimeoutExpired:
            p.kill()
    try:
        trgamelogs.collect(d, roots | trgamelogs.native_places(), sizes, start)
    except Exception as e:
        print("game logs: %s: %s" % (type(e).__name__, e), file=sys.stderr)
    finish(d)


# ---------------------------------------------------------------- reading a recording

def lines_unix(p):
    for l in rd(p).splitlines():
        m = re.match(r"(\d+\.\d+) \S+ (\S+?): (.*)", l)
        if m:
            yield float(m[1]), re.sub(r"\[\d+\]$", "", m[2]), m[3].replace("[tailremote] ", "")


class Rec:
    def __init__(self, d):
        import numpy as np
        self.d, self.np = d, np
        j = lambda f: d + "/" + f
        self.events = []
        for l in rd(j("events.jsonl")).splitlines():
            try:
                self.events.append(json.loads(l))
            except ValueError:
                pass
        ev0 = next((e for e in self.events if e.get("type") == "start"), None)
        self.t0 = ev0["t"] / 1e6 if ev0 else os.path.getmtime(d)
        self.kind = (ev0 or {}).get("kind", "game")
        for e in self.events:
            e["s"] = e["t"] / 1e6 - self.t0
        rows = [l.split(",") for l in rd(j("video.idx")).splitlines()]
        self.vid = np.array([[int(r[0]) / 1e6 - self.t0, int(r[1]), int(r[2]), int(r[3]), int(r[4]), float(r[5]), int(r[6]), int((r + [0])[7])] for r in rows if len(r) in (7, 8)] or np.zeros((0, 8)), dtype=float).reshape(-1, 8)
        self.aud = np.array([int(l.split(",")[0]) / 1e6 - self.t0 for l in rd(j("audio.idx")).splitlines() if l.count(",") == 1])
        self.viewer = []
        for l in rd(j("viewer.jsonl")).splitlines():
            try:
                a, b = l.split(" ", 1)
                self.viewer.append((int(a) / 1e6, json.loads(b)))
            except ValueError:
                pass
        # The Deck's clock against this PC's: the quickest line had next to no delay.
        self.off = min((a - o["t"] / 1000 for a, o in self.viewer if "t" in o), default=0.0)
        for i, (a, o) in enumerate(self.viewer):
            o["s"] = o.get("t", a * 1000) / 1000 + self.off - self.t0
        raw = b""
        if os.path.exists(j("input.bin.gz")):
            raw = gzip.open(j("input.bin.gz")).read()
        elif os.path.exists(j("input.bin")):
            raw = open(j("input.bin"), "rb").read()
        n = len(raw) // 72
        a = np.frombuffer(raw[:n * 72], dtype=[("t", "<u8"), ("r", "u1", 64)])
        self.pad_t = a["t"] / 1e6 - self.t0
        self.pad = a["r"]
        self.host = [r for r in csv.DictReader(io.StringIO(rd(j("host.csv")))) if r.get("throttle") is not None]
        for r in self.host:
            r["s"] = float(r["t"]) - self.t0
        self.hostlog = [(t - self.t0, "host", m) for t, u, m in lines_unix(j("host.log"))]
        self.syslog = [(t - self.t0, u, m) for t, u, m in lines_unix(j("system.log"))]
        self.decklog = sorted({(t / 1000 + self.off - self.t0, "deck", m) for _, o in self.viewer if o.get("k") == "deck" for t, m in o.get("log") or []})
        self.decklog = [(s, "deck-sys", m[5:]) if m.startswith("[sys]") else (s, u, m) for s, u, m in self.decklog]
        self.gfiles, self.gcrash, self.glines = trgamelogs.read(d, self.t0)
        # Every frame the game drew (MangoHud): its clock counts from the log's start.
        g = []
        for f in glob.glob(j("*_20??-*.csv")):
            if f.endswith("_summary.csv"):
                continue
            t = rd(f).splitlines()
            h = next((i for i, l in enumerate(t[:6]) if l.startswith("fps,")), None)
            if h is None or len(t) < h + 3:
                continue
            c = t[h].split(",")
            ie, it = c.index("elapsed"), c.index("frametime")
            # MangoHud sometimes gives a frame the time since boot; and other programs on the desktop log too.
            v = [(float(r[ie]) / 1e9, float(r[it])) for r in (l.split(",") for l in t[h + 1:]) if len(r) == len(c)]
            v = [(e, x) for i, (e, x) in enumerate(v) if i == 0 and x < 1000 or i and x < (e - v[i - 1][0]) * 1000 + 100]
            if len(v) < 60:
                continue
            try:
                birth = float(subprocess.run(["stat", "-c", "%.W", f], capture_output=True, text=True).stdout)
            except ValueError:
                birth = 0
            if v and len(v) > len(g):
                b = (birth or os.path.getmtime(f) - (v[-1][0] - v[0][0])) - v[0][0] - self.t0
                g = [(e + b, x) for e, x in v]
        self.game = np.array(g, dtype=float).reshape(-1, 2)
        if len(self.game) and self.game[0][0] < 0:  # the game was running before this stream
            self.game = self.game[self.game[:, 0] >= 0]
        self.end = max([self.events[-1]["s"] if self.events else 0] + [float(x[-1][0]) for x in (self.vid,) if len(x)])
        stop = next((e for e in reversed(self.events) if e.get("type") == "stop"), None)
        self.stop = stop["s"] if stop else self.end
        self.why = stop["why"] if stop else "the recording just stops (host ended or crashed)"
        self.appid = next((e["appid"] for e in reversed(self.events) if e.get("type") == "launch"), "") or next((r["appid"] for r in reversed(self.host) if r["appid"]), "")
        self.name = app_name(self.appid) if self.appid else ("Big Picture" if self.kind == "bigpicture" else "?")
        on = [e["s"] for e in self.events if e.get("type") == "game" and e["msg"].get("type") == "game-started"]
        ended = [e["s"] for e in self.events if e.get("type") == "game" and e["msg"].get("type") == "game-ended"]
        self.joined = any(e.get("joined") for e in self.events if e.get("type") == "launch")
        self.on = on[0] if on else None          # the game's own picture is on screen
        # Play is over when Exit is pressed, not when the game has finally closed.
        ended += [s - 0.3 for s, _, m in self.hostlog if "asked to close the game" in m]
        self.off_t = min([t for t in ended if self.on is not None and t > self.on] + [self.stop])
        self.launch = next((e["s"] for e in self.events if e.get("type") == "launch"), None)

    def playing(self, s):
        return self.on is not None and self.on + 3 <= s < self.off_t - 1


def app_name(a):
    a = str(a)
    if a.isdigit() and int(a) >> 32 and int(a) & 0xffffffff == 0x02000000:
        a = str(int(a) >> 32)  # Steam's long id of a game added by hand
    for r in (os.path.expanduser("~/.steam/steam"),):
        for lib in [r] + re.findall(r'"path"\s+"([^"]+)"', rd(r + "/steamapps/libraryfolders.vdf")):
            m = re.search(r'"name"\s+"([^"]+)"', rd(f"{lib}/steamapps/appmanifest_{a}.acf"))
            if m:
                return m[1]
    try:
        p = json.loads(rd(os.path.join(os.path.dirname(os.path.realpath(__file__)), "profiles.json"), "{}"))
        for g in p.get("games", {}).values():
            if a in [str(x) for x in g.get("ids", [])]:
                return g["name"]
    except ValueError:
        pass
    return "app " + a


def pad_state(r):
    b = {n for n, (y, i) in RAWB.items() if r[y] >> i & 1}
    ax = {}
    for n, (x, y) in AXES.items():
        v = [int.from_bytes(bytes(r[o:o + 2]), "little", signed=True) / 32767 for o in (x, y)]
        if max(map(abs, v)) > (0.15 if n in ("LS", "RS") else 0.02):
            ax[n] = tuple(round(k, 1) for k in v)
    return b, ax


def table(R):
    """One row a second: the whole chain from the game to the Deck's screen."""
    np = R.np
    n = int(R.end) + 1
    T = [dict(s=i) for i in range(n)]
    for x in T:
        x["phase"] = "play" if R.on is not None and R.on <= x["s"] < R.off_t else "launch" if R.on is None or x["s"] < R.on else "end"
        if R.kind == "bigpicture" and R.on is None:
            x["phase"] = "menu"

    def buckets(t):
        i = np.clip(t.astype(int), 0, n - 1)
        return np.searchsorted(i, np.arange(n)), np.searchsorted(i, np.arange(n), side="right")
    if len(R.game):
        a, b = buckets(R.game[:, 0])
        for i in range(n):
            f = R.game[a[i]:b[i], 1]
            if len(f):
                T[i].update(game_fps=len(f), game_max_ms=round(float(f.max()), 1), game_slow=int((f > 25).sum()))
    if len(R.vid):
        a, b = buckets(R.vid[:, 0])
        gap = np.diff(R.vid[:, 0], prepend=R.vid[0, 0]) * 1000
        for i in range(n):
            v = R.vid[a[i]:b[i]]
            T[i].update(sent=len(v), new=int((v[:, 7] == 0).sum()), mbps=round(float(v[:, 1].sum()) * 8 / 1e6, 1), sent_gap=round(float(gap[a[i]:b[i]].max()), 0) if len(v) else None,
                        enc_ms=round(float(v[:, 5].mean()), 1) if len(v) else None, size="%dx%d" % tuple(v[-1, 3:5]) if len(v) else "")
    if len(R.pad_t):
        a, b = buckets(R.pad_t)
        act = np.zeros(len(R.pad_t), bool)
        keep = [8, 9, 10, 11, 13, 14]
        act |= (R.pad[:, keep] & np.array([255, 255, 255, 255, 63, 255], dtype="u1")).any(axis=1)
        for x in (48, 50, 52, 54):
            act |= np.abs(R.pad[:, x:x + 2].copy().view("<i2")[:, 0].astype(int)) > 6000
        R.act = act
        gap = np.diff(R.pad_t, prepend=R.pad_t[0]) * 1000
        for i in range(n):
            T[i].update(reports=int(b[i] - a[i]), rep_gap=round(float(gap[a[i]:b[i]].max())) if b[i] > a[i] else None, active=int(act[a[i]:b[i]].any()))
    if len(R.aud):
        a, b = buckets(R.aud)
        for i in range(n):
            T[i]["snd"] = int(b[i] - a[i])
    for _, o in R.viewer:
        i = int(o["s"])
        if not 0 <= i < n:
            continue
        if o.get("k") == "s":
            v, a, sh = o.get("v") or {}, o.get("a") or {}, o.get("show") or {}
            T[i].update(shown=sh["n"] + sh.get("missed", 0) if "n" in sh else None, show_gap=sh.get("max"), recv=v.get("recv"), dec=v.get("dec"), drop=v.get("drop"), freeze=v.get("freezeMs"),
                        lost=v.get("lost"), nack=v.get("nack"), pli=v.get("pli"), rtt=o.get("rtt"), dec_ms=v.get("decMs"), buf_ms=v.get("bufMs"),
                        a_conceal=a.get("concealed"), conn=o.get("conn"), visible=o.get("vis"))
            if not len(R.vid) and v:  # the official host doesn't tell what it sent: what the Deck received
                T[i].update(mbps=round(v["kbps"] / 1000, 1) if v.get("kbps") is not None else None, size="%dx%d" % (v["w"], v["h"]) if v.get("w") else "")
        elif o.get("k") == "deck":
            for k in (i, i + 1):
                if k < n:
                    T[k].update({"d_" + a: b for a, b in (o.get("deck") or {}).items()})
    for r in R.host:
        i = int(r["s"])
        if 0 <= i < n:
            T[i].update({k: num(r[k]) for k in r if k not in ("t", "s")})
    return T


def num(x):
    try:
        f = float(x)
        return int(f) if f == int(f) else f
    except (TypeError, ValueError):
        return x


COLS = ("s phase game_fps game_max_ms game_slow new sent sent_gap enc_ms mbps size recv dec shown show_gap drop freeze lost nack pli rtt dec_ms buf_ms conn visible "
        "reports rep_gap active snd a_conceal gpu vram gpu_mhz gpu_w gpu_c enc throttle cpu core_max mhz cpu_c mem_free swap_used psi_mem psi_io game_cpu game_rss profile path appid "
        "d_wifi_dbm d_wifi_tx d_wifi_rx d_cpu_c d_gpu_c d_watt d_gpu d_bat d_ac d_load d_mem_free_mb").split()


def analyse(R, T, pictures=None):
    """Problems: (seconds, end, weight 3 bad / 2 look at it / 1 for information, kind, text)."""
    np, P = R.np, []
    add = lambda s, e, w, k, t: P.append([float(s), float(e), w, k, t])
    play = [x for x in T if R.playing(x["s"]) or x["phase"] == "menu"]

    def spans(cond, rows=None, join=3):
        out = []
        for x in rows if rows is not None else play:
            if cond(x):
                if out and x["s"] - out[-1][1] <= join:
                    out[-1][1] = x["s"]
                    out[-1][2].append(x)
                else:
                    out.append([x["s"], x["s"], [x]])
        return out

    def why(rows):
        """What the PC was doing when the game was slow."""
        g = lambda k: [x[k] for x in rows if isinstance(x.get(k), (int, float))]
        w = []
        if g("gpu") and max(g("gpu")) >= 96: w.append("graphics card full (%d%%)" % max(g("gpu")))
        if g("vram") and max(g("vram")) > 7700: w.append("video memory full (%d MB)" % max(g("vram")))
        if g("core_max") and max(g("core_max")) >= 97: w.append("one CPU core full")
        if g("psi_io") and max(g("psi_io")) > 15: w.append("waiting for the disk")
        if g("psi_mem") and max(g("psi_mem")) > 5: w.append("short of memory")
        return ", ".join(w) or "PC not busy: loading or shader compile in the game"

    # --- did it start
    if R.launch is not None and R.on is None and R.kind == "game":
        last = [e["msg"] for e in R.events if e.get("type") == "game"]
        add(R.launch, R.stop, 3, "launch", "the game never appeared; last word from Steam: %s" % (json.dumps(last[-1])[:200] if last else "nothing"))
    if R.on is not None and R.launch is not None and not R.joined and R.on - R.launch > 60:
        add(R.launch, R.on, 2, "launch", "took %d s" % (R.on - R.launch))
    # --- the game itself
    if len(R.game):
        for a, b, r in spans(lambda x: x.get("game_fps") is not None and x["game_fps"] < 57):
            low = min(x["game_fps"] for x in r)
            add(a, b + 1, 3 if low < 45 and b - a >= 2 else 2, "game fps", "game down to %d fps, longest frame %.0f ms; %s" % (low, max(x["game_max_ms"] for x in r), why(r)))
        for a, b, r in spans(lambda x: x.get("game_fps", 0) >= 57 and x.get("game_max_ms", 0) > 50, join=1):
            add(a, b + 1, 1, "hitch", "one frame took %.0f ms; %s" % (max(x["game_max_ms"] for x in r), why(r)))
    elif play and R.kind == "game" and R.appid:
        add(0, 0, 1, "no frame times", "MangoHud isn't in this game: only the stream's frame rate is known")
    # --- capture and encoder: game fine, stream not
    for a, b, r in spans(lambda x: x.get("new") is not None and x["new"] < 54 and x.get("game_fps", 0) >= 57 and (x["mbps"] or 0) > 3):  # less: a still menu
        low = min(x["new"] for x in r)
        add(a, b + 1, 3 if low < 40 else 2, "host stream", "game at %d fps but only %d new pictures a second (capture, or the game repeating itself: loading, a still screen) (%d s like this)" % (max(x["game_fps"] for x in r), low, len(r)))
    for a, b, r in spans(lambda x: (x.get("enc_ms") or 0) > 12):
        add(a, b + 1, 2, "encoder", "encoding took %.0f ms a picture" % max(x["enc_ms"] for x in r))
    if len(R.vid) and (R.vid[:, 6] == 0).any():
        add(R.vid[R.vid[:, 6] == 0][0, 0], R.end, 1, "recorder", "%d pictures missing in the recording only (disk too slow)" % int((R.vid[:, 6] == 0).sum()))
    # --- network
    for a, b, r in spans(lambda x: (x.get("lost") or 0) > 0 or (x.get("nack") or 0) > 5):
        n = sum(max(0, x.get("lost") or 0) for x in r)
        sig = [x["d_wifi_dbm"] for x in r if x.get("d_wifi_dbm")]
        add(a, b + 1, 2 if n > 20 else 1, "network", "%d packets lost, %d asked again%s" % (n, sum(x.get("nack") or 0 for x in r), ", Wi-Fi %d dBm" % min(sig) if sig else ""))
    for a, b, r in spans(lambda x: (x.get("rtt") or 0) > 35):
        add(a, b + 1, 2, "network", "answer time up to %d ms" % max(x["rtt"] for x in r))
    for a, b, r in spans(lambda x: x.get("conn") not in (None, "connected"), rows=[x for x in T if x["s"] > 3 and x["s"] < R.stop - 2]):
        add(a, b + 1, 3, "network", "connection %s" % r[0]["conn"])
    if any("relay" in str(x.get("path")) and "direct" not in str(x.get("path")) for x in play):
        add(0, 0, 2, "network", "went through a Tailscale relay instead of directly")
    # --- the Deck's screen
    if not len(R.vid):  # single seconds of the Deck's counter swing by 10
        near = lambda s: [x["recv"] for x in T[max(0, s - 2):s + 3] if x.get("recv") is not None and x.get("visible")]
        for a, b, r in spans(lambda x: R.playing(x["s"]) and len(near(x["s"])) == 5 and sum(near(x["s"])) < 45 * 5):
            add(a, b + 1, 2, "stream", "only %d pictures a second reached the Deck" % min(sum(near(x["s"])) / 5 for x in r))
    for a, b, r in spans(lambda x: x.get("shown") is not None and x.get("visible") and (x.get("show_gap") or 0) > 70 and (x.get("sent") or 0) >= 54):
        add(a, b + 1, 3 if max(x["show_gap"] for x in r) > 250 else 2, "Deck picture", "picture stood still for %d ms on the Deck though the PC sent enough (%d dropped)" % (max(x["show_gap"] for x in r), sum(x.get("drop") or 0 for x in r)))
    for a, b, r in spans(lambda x: x.get("shown") is not None and x.get("visible") and x["shown"] < 54 and (x.get("sent") or 0) >= 57 and (x.get("show_gap") or 0) <= 70):
        add(a, b + 1, 2, "Deck picture", "only %d pictures a second shown of %d sent" % (min(x["shown"] for x in r), max(x["sent"] for x in r)))
    for a, b, r in spans(lambda x: (x.get("dec_ms") or 0) > 9):
        add(a, b + 1, 2, "Deck decode", "decoding took %.0f ms a picture" % max(x["dec_ms"] for x in r))
    # --- sound
    for a, b, r in spans(lambda x: (x.get("a_conceal") or 0) > 1900):
        add(a, b + 1, 2, "sound", "%.0f ms of sound missing on the Deck" % (sum(x.get("a_conceal") or 0 for x in r) / 48))
    if len(R.aud) > 2:
        g = np.diff(R.aud) * 1000
        for i in np.where(g > 120)[0][:20]:
            if R.playing(R.aud[i]):
                add(R.aud[i], R.aud[i + 1], 2, "sound", "PC sent no sound for %d ms" % g[i])
    # --- controls
    if len(R.pad_t) > 10:
        g = np.diff(R.pad_t) * 1000
        for i in np.where(g > 150)[0][:20]:
            if R.playing(R.pad_t[i]):
                add(R.pad_t[i], R.pad_t[i + 1], 3 if g[i] > 500 else 2, "controls", "no controller reports for %d ms" % g[i])
        seq = R.pad[:, 4:8].copy().view("<u4")[:, 0].astype(np.int64)
        miss = int(np.clip(np.diff(seq) - 1, 0, 1000)[np.diff(seq) > 0].sum())
        if miss > len(seq) * 0.05:
            add(0, 0, 1, "controls", "%.0f%% of the Deck's controller reports did not arrive" % (100 * miss / (miss + len(seq))))
        for n, (y, i) in RAWB.items():
            if n.endswith("Touch"):
                continue
            on = (R.pad[:, y] >> i & 1).astype(bool)
            e = np.flatnonzero(np.diff(np.concatenate([[0], on.view("i1"), [0]])))
            for a, b in zip(e[::2], e[1::2]):
                if R.pad_t[min(b, len(on) - 1)] - R.pad_t[a] > 45:
                    add(R.pad_t[a], R.pad_t[min(b, len(on) - 1)], 2, "controls", "%s held for %d s: stuck?" % (n, R.pad_t[min(b, len(on) - 1)] - R.pad_t[a]))
        if not (R.pad[0, 8:12].any()) and R.playing((R.on or 0) + 5) and R.pad_t[-1] < R.off_t - 5:
            add(R.pad_t[-1], R.off_t, 3, "controls", "the controller stopped %d s before the end" % (R.off_t - R.pad_t[-1]))
    elif R.on is not None:
        add(0, 0, 3, "controls", "no controller reports at all")
    # --- size, heat, memory, power
    size = [(x["s"], x["size"]) for x in play if x.get("size")]
    if size:
        big = max({s for _, s in size}, key=[s for _, s in size].count)
        if big != "%dx%d" % WANT:
            add(size[0][0], size[0][0], 1 if R.joined or R.kind == "bigpicture" or not len(R.vid) else 2, "picture size", "streamed at %s, the Deck's screen is %dx%d%s" % (big, *WANT, " (game was started on the PC)" if R.joined else ""))
    for a, b, r in spans(lambda x: (x.get("gpu_c") or 0) >= 83 or (x.get("cpu_c") or 0) >= 90):
        add(a, b + 1, 2, "heat", "PC: graphics %s C, CPU %s C" % (max(x.get("gpu_c") or 0 for x in r), max(x.get("cpu_c") or 0 for x in r)))
    for a, b, r in spans(lambda x: (x.get("d_cpu_c") or 0) >= 92 or (x.get("d_gpu_c") or 0) >= 92):
        add(a, b + 1, 2, "heat", "Deck at %d C" % max(max(x.get("d_cpu_c") or 0, x.get("d_gpu_c") or 0) for x in r))
    for a, b, r in spans(lambda x: isinstance(x.get("mem_free"), (int, float)) and x["mem_free"] < 700, join=20):
        add(a, b + 1, 2, "memory", "only %d MB free on the PC" % min(x["mem_free"] for x in r))
    if play and any(x.get("profile") == "power-saver" for x in play):
        add(0, 0, 2, "power", "the PC was in power-saver: the CPU runs without boost")
    # --- pictures (black, frozen) and sound level, once the video has been looked at
    for s, e, w, k, t in pictures or []:
        add(s, e, w, k, t)
    # --- logs
    seen = {}
    for s, src, m in R.hostlog + R.decklog + R.syslog:
        if s < -2 or HARMLESS.search(m) or not BADLOG.search(m):
            continue
        key = re.sub(r"[0-9a-f]{4,}|\d+", "#", m)[:90]
        seen.setdefault((src, key), []).append((s, m))
    for (src, _), v in seen.items():
        ours = src in ("host", "deck")
        w = 2 if ours or re.search(r"Xid|oom|segfault|killed process", v[0][1], re.I) or src == "deck-sys" and WIFI.search(v[0][1]) else 1
        add(v[0][0], v[-1][0], w, "log " + src, v[0][1][:170] + (" (%d times)" % len(v) if len(v) > 1 else ""))
    # --- the game's own logs
    # Closing a game from outside can look like a crash in its log: only what came before that is serious.
    for c in R.gcrash:
        if c["s"] > -2:
            game = c["what"] != "a program crashed on the PC"
            add(c["s"], c["s"], (3 if game else 2) if c["s"] < R.off_t - 1 else 1, "crash", "%s: %s" % (c["what"], c["path"]))
    seen = {}
    for s, f, fatal, m in R.glines:
        if s is None or s > -2:
            seen.setdefault((f, fatal, re.sub(r"[0-9a-fx]{4,}|\d+", "#", trgamelogs.UE.sub("", m))[:80]), []).append((s, m))
    for fatal, most in ((True, 4), (False, 4)):
        q = sorted((k for k in seen if k[1] == fatal), key=lambda k: -len(seen[k]))
        for k in q[:most]:
            v = seen[k]
            at = next((s for s, _ in v if s is not None), None)
            w = 1 if not fatal or at is not None and at >= R.off_t - 1 else 2
            add(at or 0, at or 0, w, "log " + k[0], v[0][1][:170] + (" (%d times)" % len(v) if len(v) > 1 else "") + ("" if at is not None else " (time unknown)"))
    # --- how it ended
    if R.why in ("viewer lost",) or R.why.startswith("the recording"):
        add(R.stop, R.stop, 2, "end", "the stream did not end normally: " + R.why)
    if R.why == "exit" and R.kind == "game" and not R.joined and R.host:
        left = [r for r in R.host if r["s"] > R.stop + 12 and r["appid"]]
        if left:
            add(R.stop, R.stop + 12, 2, "end", "the game was still running 12 s after Exit")
    # --- the user's own marks come first
    for _, o in R.viewer:
        if o.get("k") == "mark":
            add(max(0, o["s"] - 15), o["s"] + 2, 4, "MARKED", "you pressed Mark a problem" + (": " + o["text"] if o.get("text") else ""))
        elif o.get("k") == "page" and o.get("what") in ("error", "rejection"):
            add(o["s"], o["s"], 2, "stream page", o.get("text", "")[:170])
    # The same trouble at the same time is one line; many of one kind become one line with a count.
    P.sort(key=lambda p: (-p[2], p[0]))
    out, by = [], {}
    for p in P:
        q = by.get((p[2], p[3]))
        if q is not None and not p[3].startswith(("MARKED", "log")):
            q[5].append(p[0])
        else:
            q = p + [[p[0]]]
            by[(p[2], p[3])] = q
            out.append(q)
    return out


def summary(R, T):
    np = R.np
    g = lambda k, rows: [x[k] for x in rows if isinstance(x.get(k), (int, float))]
    play = [x for x in T if R.playing(x["s"]) or x["phase"] == "menu"]
    avg = lambda v: round(sum(v) / len(v), 1) if v else None
    S = {"name": R.name, "appid": R.appid, "kind": R.kind, "joined": R.joined, "start": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(R.t0)), "secs": round(R.stop),
         "launch_s": round(R.on - R.launch, 1) if R.on is not None and R.launch is not None else None, "end": R.why}
    f = R.game[(R.game[:, 0] >= (R.on or 0) + 3) & (R.game[:, 0] < R.off_t - 1), 1] if len(R.game) else []
    if len(f) > 60:
        w = np.sort(f)[::-1]
        S["game"] = {"fps": round(1000 / float(f.mean()), 1), "low1": round(1000 / float(w[:max(1, len(w) // 100)].mean()), 1), "low01": round(1000 / float(w[:max(1, len(w) // 1000)].mean()), 1),
                     "over20ms": round(100 * float((f > 20).mean()), 2), "over33ms": int((f > 33.4).sum()), "max_ms": round(float(f.max()), 1)}
    S["stream"] = {"size": next((x["size"] for x in reversed(play) if x.get("size")), ""), "new": avg(g("new", play)), "sent": avg(g("sent", play)), "recv": avg(g("recv", play)), "shown": avg(g("shown", play)), "mbps": avg(g("mbps", play)),
                   "rtt": avg(g("rtt", play)), "lost": sum(g("lost", play)), "drop": sum(g("drop", play)), "dec_ms": avg(g("dec_ms", play)), "buf_ms": avg(g("buf_ms", play))}
    S["pc"] = {"gpu_avg": avg(g("gpu", play)), "gpu_max": max(g("gpu", play), default=None), "vram_max": max(g("vram", play), default=None), "gpu_c": max(g("gpu_c", play), default=None),
               "core_avg": avg(g("core_max", play)), "cpu_c": max(g("cpu_c", play), default=None), "mem_free_min": min(g("mem_free", play), default=None), "power": next((x["profile"] for x in play if x.get("profile")), "")}
    S["deck"] = {"wifi_dbm": min(g("d_wifi_dbm", play), default=None), "temp": max(g("d_gpu_c", play), default=None), "watt": avg(g("d_watt", play)), "battery": next((x["d_bat"] for x in reversed(play) if x.get("d_bat")), None)}
    if len(R.pad_t):
        S["inputs"] = {"reports_s": round(len(R.pad_t) / max(1, R.pad_t[-1] - R.pad_t[0])), "active_s": sum(g("active", play))}
    return S


def report(R, T, S, P, video):
    v = "BAD" if any(p[2] == 3 for p in P) else "MARKED" if any(p[2] == 4 for p in P) else "LOOK" if any(p[2] == 2 for p in P) else "OK"
    if any(p[2] == 4 for p in P) and v == "BAD":
        v = "BAD, MARKED"
    S["verdict"] = v
    o = ["# %s: %s" % (S["name"], v), "", "%s, %s, %s%s, ended: %s" % (S["start"], ms(S["secs"]), S["kind"], ", joined a running game" if S["joined"] else "", S["end"]), ""]
    if S.get("launch_s"):
        o.append("- Launch: %.0f s from asking Steam to the game's first picture" % S["launch_s"])
    if "game" in S:
        o.append("- Game: {fps} fps, slowest 1% {low1}, slowest 0.1% {low01}, {over20ms}% of frames over 20 ms, {over33ms} over 33 ms, worst {max_ms} ms".format(**S["game"]))
    o.append(("- Stream: {size}, " + ("{recv} received" if S["stream"]["sent"] is None else "{new} new pictures, {sent} sent") + " and {shown} shown a second, {mbps} Mb/s, answer {rtt} ms, lost {lost}, dropped {drop}, decode {dec_ms} ms, buffer {buf_ms} ms").format(**S["stream"]))
    o.append("- PC: graphics {gpu_avg}% (max {gpu_max}), video memory max {vram_max} MB, {gpu_c} C, busiest core {core_avg}%, CPU {cpu_c} C, memory free min {mem_free_min} MB, {power}".format(**S["pc"]))
    o.append("- Deck: Wi-Fi {wifi_dbm} dBm, {temp} C, {watt} W, battery {battery}%".format(**S["deck"]))
    if "inputs" in S:
        o.append("- Controls: {reports_s} reports a second, used in {active_s} seconds".format(**S["inputs"]))
    o += ["", "## Problems (worst first)", ""]
    names = {4: "MARK", 3: "BAD", 2: "look", 1: "info"}
    for i, p in enumerate([p for p in P if p[2] > 1][:25], 1):
        span = ms(p[0]) + ("-" + ms(p[1]) if p[1] - p[0] > 1.5 else "")
        more = " | also at " + ", ".join(ms(t) for t in p[5][1:9]) + (" and %d more" % (len(p[5]) - 9) if len(p[5]) > 9 else "") if len(p[5]) > 1 else ""
        o.append("%d. [%s] %s **%s**: %s%s%s" % (i, names[p[2]], span, p[3], p[4], more, " (problem-%d.jpg)" % p[6] if len(p) > 6 else ""))
    if not any(p[2] > 1 for p in P):
        o.append("None found.")
    info = [p for p in P if p[2] == 1][:20]
    if info:
        o += ["", "For information:"] + ["- %s %s: %s%s" % (ms(p[0]), p[3], p[4], " (%d times)" % len(p[5]) if len(p[5]) > 1 else "") for p in info]
    o += ["", "## What happened", ""]
    for s, m in story(R):
        o.append("- %s %s" % (ms(s), m))
    if R.gfiles:
        o += ["", "## The game's own logs (gamelogs/)", ""]
        o += ["- %s: %s KB, %d error lines" % (f["file"], max(1, f["bytes"] >> 10), f["errors"]) for f in R.gfiles]
    o += ["", "## Every 10 seconds", "", "time | game fps (worst ms) | new | sent | shown (gap ms) | rtt | lost | gpu % | vram | cores | input", "-|-|-|-|-|-|-|-|-|-|-"]
    step = 10 if len(T) <= 900 else 60
    A = lambda r, k, fn: (lambda q: fn(q) if q else "")([x[k] for x in r if isinstance(x.get(k), (int, float))])
    for i in range(0, len(T), step):
        r = T[i:i + step]
        o.append("%s %s | %s (%s) | %s | %s | %s (%s) | %s | %s | %s | %s | %s | %s" % (ms(i).split(".")[0], r[0]["phase"], A(r, "game_fps", min), A(r, "game_max_ms", max), A(r, "new", min), A(r, "sent", min), A(r, "shown", min), A(r, "show_gap", max),
                 A(r, "rtt", max), A(r, "lost", sum), A(r, "gpu", max), A(r, "vram", max), A(r, "core_max", max), "yes" if A(r, "active", max) else ""))
    pads = [m for _, m in pad_events(R)]
    if pads:
        c = {}
        for m in pads:
            if m.startswith("pad") and m.split(" ", 1)[1][0] == "+":
                c[m.split()[0]] = c.get(m.split()[0], 0) + 1
        o.append("- Connected controllers: " + (", ".join("%s %d presses" % x for x in sorted(c.items())) or "no presses")
                 + "; player 1 changed hands %d times%s" % (sum(m.startswith("player 1") for m in pads), ", two players" if any("second player" in m for m in pads) else ""))
    o += ["", "Video: " + video, "Read more: trrec.py rows|inputs|log|game|frames %s T0 T1" % os.path.basename(R.d), ""]
    open(R.d + "/report.md", "w").write("\n".join(o))
    json.dump({"summary": S, "problems": P}, open(R.d + "/report.json", "w"), indent=1)


def story(R):
    out = [(e["s"], {"connected": "Deck connected", "disconnected": "connection ended", "stream-size": "picture %sx%s" % (e.get("w"), e.get("h")), "stop": "recording ended: " + str(e.get("why")),
                     "launch": "asked Steam to start %s%s" % (R.name, " (already running)" if e.get("joined") else "")}[e["type"]])
           for e in R.events if e.get("type") in ("connected", "disconnected", "stream-size", "stop", "launch")]
    last = None
    for e in R.events:
        if e.get("type") != "game":
            continue
        m = e["msg"]
        k = m.get("state") or m.get("type")
        k = "Steam: " + (m.get("task") or (m.get("action") or {}).get("task") or k) if m.get("state") in ("task", "steam") else k
        if k != last and k != "Steam: steam":
            out.append((e["s"], k))
            last = k
    out += [(s, m) for s, _, m in R.hostlog if s > -2 and re.search(r"profile: |streaming window|FALLBACK|closed by itself|asked to close", m)]
    out += [(o["s"], "you marked a problem") for _, o in R.viewer if o.get("k") == "mark"]
    return sorted(out)[:60]


# ---------------------------------------------------------------- the video

def run(cmd, **kw):
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, **kw)


def make_video(R):
    """Timestamps stay the recording's clock, so any second can be looked up; the raw file is then dropped."""
    d = R.d
    if not os.path.exists(d + "/play.mkv") and os.path.exists(d + "/screen.mkv") and not len(R.vid):
        # This PC's own capture (trscreen.py), moved onto the recording's clock.
        at = float(rd(d + "/screen.start", "0")) - R.t0
        if run(["nice", "ffmpeg", "-y", "-v", "error", "-i", d + "/screen.mkv", "-c", "copy", "-output_ts_offset", "%.3f" % max(0.0, at), d + "/play.tmp.mkv"]).returncode == 0:
            os.replace(d + "/play.tmp.mkv", d + "/play.mkv")
            os.unlink(d + "/screen.mkv")
    if os.path.exists(d + "/play.mkv") or not os.path.exists(d + "/video.ts") or not len(R.vid):
        return os.path.exists(d + "/play.mkv")
    w, h = WANT
    snd = ["-itsoffset", "%.3f" % R.aud[0], "-i", d + "/audio.ogg", "-map", "0:v", "-map", "1:a", "-c:a", "copy"] if len(R.aud) else ["-map", "0:v"]
    vf = f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:-1:-1"
    for hw in (["-hwaccel", "cuda"], []):
        enc = ["-c:v", "hevc_nvenc", "-preset", "p4", "-cq", "27", "-b:v", "0"] if hw else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "25"]
        p = run(["nice", "ffmpeg", "-y", "-v", "error", "-copyts", *hw, "-i", d + "/video.ts", *snd, "-vf", vf, "-fps_mode", "passthrough", *enc, "-g", "60", "-bf", "0", d + "/play.tmp.mkv"], text=True)
        n = run(["ffprobe", "-v", "error", "-select_streams", "v", "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", d + "/play.tmp.mkv"], text=True).stdout.strip().strip(",")
        if n.isdigit() and int(n) >= len(R.vid) * 0.97 - 5:
            os.replace(d + "/play.tmp.mkv", d + "/play.mkv")
            os.unlink(d + "/video.ts")
            return True
        open(d + "/video-error.txt", "a").write("%s of %d pictures\n%s\n" % (n, len(R.vid), p.stderr[-2000:]))
    return False


def look(R, T):
    """Black and still pictures, sound level: what no counter shows."""
    np, out = R.np, []
    if not os.path.exists(R.d + "/play.mkv"):
        return out
    W, H, F = 160, 100, 2
    raw = run(["nice", "ffmpeg", "-v", "error", "-hwaccel", "cuda", "-i", R.d + "/play.mkv", "-an", "-vf", f"fps={F}:start_time=0,scale={W}:{H}:flags=area,format=gray", "-f", "rawvideo", "-"]).stdout
    v = np.frombuffer(raw[:len(raw) // (W * H) * W * H], "u1").reshape(-1, H, W).astype("i2")
    if len(v) > 2:
        mean, sd = v.mean((1, 2)), v.std((1, 2))
        diff = np.concatenate([[99], np.abs(np.diff(v, axis=0)).mean((1, 2))])
        # A few moving things on a still picture count as moving.
        moved = np.concatenate([[1], (np.abs(np.diff(v, axis=0)) > 12).mean((1, 2))])

        def spans(mask, least, kind, w, text):
            e = np.flatnonzero(np.diff(np.concatenate([[0], mask.astype("i1"), [0]])))
            for a, b in zip(e[::2], e[1::2]):
                s, t = a / F, b / F
                if t - s >= least and R.playing(s + 0.5):
                    out.append([s, t, w if R.playing(t + 1) else 1, kind, text % (t - s)])
        spans((mean < 6) & (sd < 4), 1.5, "black", 2, "black picture for %.1f s")
        used = np.array([bool(int(i / F) < len(T) and T[int(i / F)].get("active")) for i in range(len(v))])
        spans((diff < 0.15) & (moved < 0.0005) & (mean >= 6) & used, 4, "still picture", 2, "picture did not change for %.0f s while buttons were pressed")
    if len(R.aud):
        a = np.frombuffer(run(["nice", "ffmpeg", "-v", "error", "-i", R.d + "/audio.ogg", "-ac", "1", "-ar", "8000", "-f", "f32le", "-"]).stdout, "<f4")
        n = len(a) // 8000
        if n > 5:
            x = np.abs(a[:n * 8000].reshape(n, 8000))
            s0 = int(R.aud[0])
            quiet = x.max(1) < 0.0005
            inplay = np.array([R.playing(i + s0) for i in range(n)])
            if inplay.sum() > 15 and quiet[inplay].all():
                out.append([R.on, R.off_t, 2 if inplay.sum() > 60 else 1, "sound", "no sound at all from the PC (a silent menu?)"])
            else:
                e = np.flatnonzero(np.diff(np.concatenate([[0], (quiet & inplay).astype("i1"), [0]])))
                out += [[p + s0, q + s0, 1, "sound", "silent for %d s" % (q - p)] for p, q in zip(e[::2], e[1::2]) if q - p >= 10]
            clip = (x > 0.999).sum(1)
            if clip.sum() > 400:
                out.append([int(clip.argmax()) + s0, int(clip.argmax()) + s0 + 1, 2, "sound", "distorted: %d samples at full level" % clip.sum()])
    return out


def sheet(R, times, out, cols=4, width=480, title=""):
    from PIL import Image, ImageDraw, ImageFont
    f, tiles = ImageFont.load_default(size=18), []
    for t in times:
        t = min(max(0.0, t), R.end)
        p = run(["ffmpeg", "-v", "error", "-ss", "%.3f" % t, "-i", R.d + "/play.mkv", "-frames:v", "1", "-vf", "scale=%d:-1" % width, "-f", "image2pipe", "-c:v", "png", "-"]).stdout
        im = Image.open(io.BytesIO(p)).convert("RGB") if p else Image.new("RGB", (width, width * 5 // 8), (90, 0, 90))
        g = ImageDraw.Draw(im)
        g.rectangle((0, 0, 92, 24), fill=(0, 0, 0))
        g.text((4, 2), ms(t), fill=(255, 255, 0), font=f)
        tiles.append(im)
    if not tiles:
        return
    h, rows = max(i.height for i in tiles), (len(tiles) + cols - 1) // cols
    top = 28 if title else 0
    o = Image.new("RGB", (cols * width, rows * h + top), (30, 30, 30))
    if title:
        ImageDraw.Draw(o).text((6, 4), title, fill=(255, 255, 255), font=f)
    for i, im in enumerate(tiles):
        o.paste(im, (i % cols * width, i // cols * h + top))
    o.save(out, quality=85)


# ---------------------------------------------------------------- after the stream

def finish(d, wait=True):
    R = Rec(d)
    if R.why == "switched off" or (R.stop < 4 and not len(R.vid)):
        shutil.rmtree(d)
        return
    T = table(R)
    with open(d + "/seconds.csv", "w") as f:
        w = csv.DictWriter(f, COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(T)
    old = json.loads(rd(d + "/pictures.json", "null"))
    S = summary(R, T)
    report(R, T, S, analyse(R, T, old), "play.mkv" if os.path.exists(d + "/play.mkv") else "not made yet: waits until no game runs")
    index()
    # The rest uses the graphics card and the disk: never while somebody plays.
    t = time.time()
    while wait and time.time() - t < 6 * 3600 and (game_pids() or busy(d)):
        time.sleep(20)
    os.system("ionice -c3 -p %d" % os.getpid())
    if os.path.exists(d + "/input.bin"):
        with open(d + "/input.bin", "rb") as a, gzip.open(d + "/input.bin.gz", "wb", 6) as b:
            shutil.copyfileobj(a, b)
        os.unlink(d + "/input.bin")
    ok = make_video(R)
    pics = look(R, T) if ok else None
    if pics is not None:
        json.dump(pics, open(d + "/pictures.json", "w"), default=float)
    P = analyse(R, T, pics)
    for f in glob.glob(d + "/problem-*.jpg"):
        os.unlink(f)
    if ok:
        k = 0
        for p in [p for p in P if p[2] > 1 and p[1] > 0 and not p[3].startswith("log")][:8]:
            k += 1
            a, b = max(0, p[0] - 1), max(p[1], p[0] + 2)
            sheet(R, [a + (b - a) * i / 7 for i in range(8)], d + "/problem-%d.jpg" % k, title="%s: %s" % (p[3], p[4]))
            p.append(k)
        last = min(R.off_t + 2, R.vid[-1, 0] - 0.1) if len(R.vid) else max(0.0, R.off_t - 1)
        sheet(R, [last * (i + 0.5) / 20 for i in range(20)], d + "/overview.jpg", cols=5, width=384)
        # A full screenshot of each moment marked on the Deck.
        for n, at in enumerate((o["s"] for _, o in R.viewer if o.get("k") == "mark"), 1):
            run(["ffmpeg", "-y", "-v", "error", "-ss", "%.3f" % max(0.0, at - 0.5), "-i", d + "/play.mkv", "-frames:v", "1", d + "/mark-%d.png" % n])
    report(R, T, S, P, "play.mkv" if ok else "could not be made, see video-error.txt" if os.path.exists(d + "/video-error.txt") else "none")
    index()
    prune()


def busy(d):
    """Another stream is being recorded now."""
    return any(x != d and not os.path.exists(x + "/closed") and time.time() - os.path.getmtime(x + "/viewer.jsonl") < 60
               for x in recs() if os.path.exists(x + "/viewer.jsonl"))


def recs():
    return sorted(x for x in glob.glob(ROOT + "/2*") if os.path.isdir(x))


def index():
    o = []
    for x in recs():
        try:
            s = json.load(open(x + "/report.json"))["summary"]
        except (OSError, ValueError):
            o.append(os.path.basename(x) + "  (no report)")
            continue
        g, p = s.get("game") or {}, s["pc"]
        o.append("%s  %-11s %-26s %7s  game %s fps, 1%% low %s | shown %s | gpu %s%% max %s | %s | ended %s" % (os.path.basename(x), s.get("verdict", ""), s["name"][:26], ms(s["secs"]).split(".")[0], g.get("fps", "?"), g.get("low1", "?"),
                 s["stream"]["shown"], p["gpu_avg"], p["gpu_max"], s["stream"]["size"], s["end"]))
    with open(ROOT + "/INDEX.txt", "w") as f:
        f.write("\n".join(o) + "\n")
    return o


def prune():
    big = [(x, sum(os.path.getsize(f) for f in glob.glob(x + "/play.mkv") + glob.glob(x + "/video.ts") + glob.glob(x + "/screen.mkv"))) for x in recs()]
    total = sum(b for _, b in big)
    for x, b in big[:-1]:  # the newest always stays
        if b and (total > KEEP_GB << 30 or shutil.disk_usage(ROOT).free < KEEP_FREE_GB << 30):
            for f in glob.glob(x + "/play.mkv") + glob.glob(x + "/video.ts") + glob.glob(x + "/screen.mkv"):
                os.unlink(f)
            total -= b


# ---------------------------------------------------------------- reader

def pick(a):
    r = recs()
    if not r:
        sys.exit("no recordings in " + ROOT)
    if a in ("", "latest"):
        return r[-1]
    if a.isdigit() and int(a) < 1000:
        return r[-1 - int(a)]
    m = [x for x in r if a in os.path.basename(x)]
    return m[-1] if m else sys.exit("no recording " + a)


PADB = "A B X Y LB RB LT RT Back Start LS-click RS-click Up Down Left Right Guide".split()


def pad_events(R):
    """The controllers connected to the viewer: (s, what) of every press and of who plays as player 1."""
    out, last, sticks = [], {}, {}
    for e in R.events:
        ty, n = e.get("type"), "pad%s " % e.get("pad", "")
        if e["src"] == "pads":
            for i, name in enumerate(PADB):
                if (e["b"] ^ last.get(n, 0)) >> i & 1:
                    out.append((e["s"], n + ("+" if e["b"] >> i & 1 else "-") + name))
            last[n] = e["b"]
            for k, name in ((0, "LS"), (2, "RS")):
                q, p = [round(v / 32767, 1) for v in e["a"][k:k + 2]], sticks.get(n + name, [0, 0])
                if max(abs(p[0] - q[0]), abs(p[1] - q[1])) >= 0.4 or (max(map(abs, q)) < 0.15) != (p == [0, 0]):
                    q = q if max(map(abs, q)) >= 0.15 else [0, 0]
                    out.append((e["s"], n + name + (" %+.1f,%+.1f" % tuple(q) if any(q) else " centre")))
                    sticks[n + name] = q
        elif e["src"] != "input":
            continue
        elif ty == "pad-here":
            out.append((e["s"], n + "in use"))
        elif ty == "pad-gone":
            out.append((e["s"], n + "gone"))
            last.pop(n, None)
        elif ty == "rumble":
            out.append((e["s"], n + "rumble %.2f/%.2f" % (e["strong"], e["weak"])))
        elif ty == "player1":
            out.append((e["s"], "player 1 is the %s%s" % (e["who"], ", the other one is a second player" if e["two"] else "")))
    return out


def show_inputs(R, a, b):
    out, prev, pax = [x for x in pad_events(R) if a <= x[0] <= b], None, {}
    np = R.np
    for i in np.flatnonzero((R.pad_t >= a) & (R.pad_t <= b)):
        bt, ax = pad_state(R.pad[i])
        t = R.pad_t[i]
        if prev is not None:
            out += [(t, "+" + n) for n in sorted(bt - prev)] + [(t, "-" + n) for n in sorted(prev - bt)]
        elif bt:
            out.append((t, "held: " + " ".join(sorted(bt))))
        for n in set(ax) | set(pax):  # a stick again only when it moved a good deal
            p, q = pax.get(n, (0, 0)), ax.get(n, (0, 0))
            if max(abs(p[0] - q[0]), abs(p[1] - q[1])) >= 0.4 or (q == (0, 0)) != (p == (0, 0)):
                out.append((t, "%s %+.1f,%+.1f" % (n, *q) if q != (0, 0) else n + " centre"))
                pax[n] = q
        prev = bt
    for e in R.events:
        if e["src"] == "input" and a <= e["s"] <= b and e["type"] in ("mouse", "key"):
            out.append((e["s"], ("+" if e["down"] else "-") + ("touch/mouse %s at %.2f,%.2f" % (e["button"], e["x"], e["y"]) if e["type"] == "mouse" else "key " + e["key"])))
    for t, m in sorted(out):
        print("%s  %s" % (ms(t), m))


def main(a):
    if not a or a[0] in ("-h", "--help", "help"):
        return print(__doc__)
    c = a[0]
    if c == "live":
        return live(a[1])
    if c == "list":
        return print("\n".join(index()) if recs() else "no recordings yet")
    d = pick(a[1] if len(a) > 1 else "")
    if c == "show":
        return print(d + "\n\n" + rd(d + "/report.md", "no report yet"))
    if c == "redo":
        finish(d, wait=False)
        return print(rd(d + "/report.md"))
    if c == "game":
        R = Rec(d)
        if len(a) < 3:
            for f in R.gfiles:
                print("%s  %d bytes, %d error lines, from %s" % (f["file"], f["bytes"], f["errors"], f["from"]))
            for x in R.gcrash:
                print("CRASH %s %s %s" % (ms(x["s"]), x["what"], x["path"]))
            for s, f, fatal, m in R.glines[:200]:
                print("%s %s%s: %s" % ("-" if s is None else ms(s), f, " FATAL" if fatal else "", m))
            return None if R.gfiles else print("no game logs in this recording")
        for f in R.gfiles:
            for i, l in enumerate(rd(d + "/gamelogs/" + f["file"]).splitlines(), 1):
                if re.search(a[2], l, re.I):
                    print("%s:%d %s" % (f["file"], i, l[:300]))
        return
    t = [secs(x) for x in a[2:4]]
    if c == "rows":
        rows = [r for r in csv.DictReader(open(d + "/seconds.csv")) if t[0] <= float(r["s"]) <= t[1]]
        cols = [k for k in COLS if any(r[k] for r in rows)]
        const = [k for k in cols if k != "s" and len({r[k] for r in rows}) == 1]
        if const:
            print("the same in every row: " + ", ".join("%s=%s" % (k, rows[0][k]) for k in const))
        cols = [k for k in cols if k not in const]
        print(" ".join(cols))
        for r in rows:
            print(" ".join(r[k] or "-" for k in cols))
        return
    R = Rec(d)
    if c == "inputs":
        return show_inputs(R, *t)
    if c == "log":
        a0, b0 = t if len(t) == 2 else (-1e9, 1e9)
        for s, src, m in sorted(R.hostlog + R.decklog + R.syslog):
            if a0 <= s <= b0:
                print("%s %-6s %s" % (ms(s), src[:12], m[:240]))
        return
    if c == "frames":
        n = int(a[4]) if len(a) > 4 else 12
        o = d + "/frames-%d-%d.jpg" % tuple(t)
        sheet(R, [t[0] + (t[1] - t[0]) * i / max(1, n - 1) for i in range(n)], o)
        return print(o)
    print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
