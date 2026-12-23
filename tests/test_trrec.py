"""The stream report: a clean recording must be quiet, and every planted fault must be named."""
import importlib.util, json, os, shutil, struct, sys, tempfile, time, unittest, contextlib, io
here = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("trrec", here + "/../pc/games/trrec.py")
R = importlib.util.module_from_spec(spec)
spec.loader.exec_module(R)
T0 = 1_790_000_000.0
N = 60


def make(d, fault=""):
    us = lambda s: int((T0 + s) * 1e6)
    ev = [(0, dict(type="start", kind="game", src="host")), (1, dict(type="connected", src="host")), (1.5, dict(type="launch", appid="7", joined=0, ok=1, src="host")),
          (10, dict(type="game", src="steam", msg={"type": "game-started"})), (N, dict(type="stop", why="viewer lost" if fault == "lost" else "exit", src="host"))]
    if fault == "never":
        ev.pop(3)
    json_lines = [json.dumps({"t": us(s), **e}) for s, e in ev]
    open(d + "/events.jsonl", "w").write("\n".join(json_lines) + "\n")
    with open(d + "/video.idx", "w") as f:
        for i in range(N * 60):
            s = i / 60
            if fault == "capture" and 30 <= s < 33 and i % 3:
                continue
            f.write("%d,%d,%d,%d,%d,4.0,1,%d\n" % (us(s), 60000, i == 0, 1280, 720 if fault == "size" else 800, int(fault == "repeats" and 30 <= s < 33 and i % 3 == 0)))
    with open(d + "/audio.idx", "w") as f:
        for i in range(N * 50):
            if not (fault == "sound" and 30 <= i / 50 < 30.6):
                f.write("%d,300\n" % us(i / 50))
    with open(d + "/input.bin", "wb") as f:
        for i in range(N * 250):
            s = i / 250
            if fault == "pad" and 30 <= s < 30.7:
                continue
            r = bytearray(64)
            struct.pack_into("<I", r, 4, i)
            if fault == "stuck" and 12 < s < 59:
                r[8] |= 128
            elif i % 250 < 20:
                r[8] |= 32
            f.write(struct.pack("<Q", us(s)) + r)
    with open(d + "/viewer.jsonl", "w") as f:
        for i in range(1, N):
            hit = i == 30
            o = {"type": "rec", "t": int((T0 + i) * 1000) - 5000, "k": "s", "conn": "disconnected" if fault == "net" and 30 <= i < 34 else "connected", "vis": 1, "rtt": 60 if fault == "rtt" and hit else 3,
                 "show": {"n": 60, "max": 400 if fault == "stall" and hit else 20, "slow": [], "missed": 0},
                 "v": {"recv": 60, "dec": 60, "drop": 0, "freezeMs": 0, "lost": 50 if fault == "loss" and hit else 0, "nack": 0, "pli": 0, "decMs": 15 if fault == "decode" and hit else 2, "bufMs": 9, "w": 1280, "h": 800},
                 "a": {"lost": 0, "concealed": 9000 if fault == "gapsound" and hit else 0, "samples": 48000}}
            f.write("%d %s\n" % (us(i + 0.004), json.dumps(o)))
        if fault == "mark":
            f.write("%d %s\n" % (us(30), json.dumps({"type": "rec", "t": int((T0 + 30) * 1000) - 5000, "k": "mark", "text": ""})))
        log = [[int((T0 + 20) * 1000) - 5000, "deckpad: connect timed out"]] if fault == "log" else [[int((T0 + 20) * 1000) - 5000, "volume 100% on 1 audio stream(s)"]]
        if fault == "decknet":
            log = [[int((T0 + 20) * 1000) - 5000, "[sys]kernel: wlo1: deauthenticated from 02:00:00:00:00:00 (Reason: 7)"]]
        f.write("%d %s\n" % (us(21), json.dumps({"type": "rec", "t": int((T0 + 21) * 1000) - 5000, "k": "deck", "deck": {"wifi_dbm": -45}, "log": log})))
    head = "t,cpu,core_max,mhz,cpu_c,mem_free,swap_used,psi_mem,psi_io,game_cpu,game_rss,appid,profile,path,gpu,enc,vram,vram_total,gpu_mhz,gpu_w,gpu_c,throttle"
    with open(d + "/host.csv", "w") as f:
        f.write(head + "\n")
        for i in range(N + (15 if fault != "short" else 0)):
            left = "7" if i < N or fault == "left" else ""
            f.write(f"{T0 + i},20,50,4500,60,8000,0,0,0,100,2000,{left},{'power-saver' if fault == 'saver' else 'performance'},direct,{99 if fault == 'gpu' and 30 <= i < 34 else 50},10,3000,8192,1800,100,{88 if fault == 'heat' and i > 30 else 60},0\n")
    with open(d + "/Game_2026-01-01_00-00-00.csv", "w") as f:
        f.write("os,cpu\nx,y\nfps,frametime,cpu_load,elapsed\n")
        t = 0.0
        while t < N - 10:
            x = 33.3 if fault == "gpu" and 20 <= t < 24 else 120.0 if fault == "hitch" and 20 <= t < 20.01 else 16.6
            t += x / 1000
            f.write("%.1f,%.3f,10,%d\n" % (1000 / x, x, t * 1e9))
    open(d + "/host.log", "w").write(f"{T0 + 5:.6f} mypc tailremote[1]: [tailremote] steam: app 7 install state 1\n" + (f"{T0 + 31:.6f} mypc tailremote[1]: Frame encode failed\n" if fault == "hostlog" else ""))
    open(d + "/closed", "w").close()
    if fault.startswith("official"):  # its host gives no lists of pictures and sound: only what the Deck received
        os.remove(d + "/video.idx"), os.remove(d + "/audio.idx")
        slow = fault == "official slow"
        x = [q.split(" ", 1) for q in open(d + "/viewer.jsonl").read().splitlines()]
        for i, (t, o) in enumerate(x):
            o = json.loads(o)
            if o["k"] == "s":
                o["v"].update(kbps=9500, recv=30 if slow and 30 <= i < 34 else 60)
            x[i] = f"{t} {json.dumps(o)}"
        open(d + "/viewer.jsonl", "w").write("\n".join(x) + "\n")
    if fault in ("fatal", "fatalend", "errors"):
        g = d + "/../src-" + os.path.basename(d) + "/AppData/Local/Game/Saved/Logs"
        os.makedirs(g)
        line = lambda s, m: time.strftime("[%Y.%m.%d-%H.%M.%S:000]", time.gmtime(T0 + s)) + "[  1]" + m + "\n"
        at = {"fatal": 30, "fatalend": N + 1, "errors": 0}[fault]
        open(g + "/Game.log", "w").write(line(12, "LogInit: Display: fine") + line(20, "LogNet: Error: no answer 17") + line(21, "LogNet: Error: no answer 18") + "-AUTH_PASSWORD=abcdef123456 -x\n" + (line(at, "LogWindows: Error: Fatal error!") if at else ""))
        open(g + "/Game-backup-2026.01.01.log", "w").write("Fatal error! of the last session\n")
        R.trgamelogs.collect(d, {(d + "/../src-" + os.path.basename(d), 9)}, {}, 0)
        shutil.rmtree(d + "/../src-" + os.path.basename(d))


class Report(unittest.TestCase):
    def run_one(self, fault=""):
        d = tempfile.mkdtemp()
        try:
            make(d, fault)
            real = R.subprocess.run
            # the fake file's age is not the recording's
            R.subprocess.run = lambda c, **k: type("P", (), {"stdout": str(T0 + 10 + 0.0166)})() if c[0] == "stat" else real(c, **k)
            try:
                rec = R.Rec(d)
            finally:
                R.subprocess.run = real
            t = R.table(rec)
            s, p = R.summary(rec, t), R.analyse(rec, t)
            R.report(rec, t, s, p, "none")
            return [x for x in p if x[2] > 1], open(d + "/report.md").read()
        finally:
            shutil.rmtree(d)

    def test_clean(self):
        p, text = self.run_one()
        self.assertEqual(p, [])
        self.assertIn(": OK", text.splitlines()[0])
        self.assertIn("60.2 fps", text)

    def test_faults(self):
        for fault, kind, at in (("capture", "host stream", 30), ("repeats", "host stream", 30), ("sound", "sound", 30), ("pad", "controls", 30), ("stuck", "controls", 12), ("net", "network", 30), ("rtt", "network", 30),
                                ("stall", "Deck picture", 30), ("loss", "network", 30), ("decode", "Deck decode", 30), ("gapsound", "sound", 30), ("mark", "MARKED", 15), ("log", "log deck", 20),
                                ("gpu", "game fps", 30), ("heat", "heat", 31), ("saver", "power", 0), ("size", "picture size", 13), ("lost", "end", N), ("left", "end", N), ("never", "launch", 1.5), ("hostlog", "log host", 31), ("decknet", "log deck-sys", 20), ("fatal", "log Game.log", 30)):
            with self.subTest(fault):
                p, text = self.run_one(fault)
                self.assertTrue([x for x in p if x[3] == kind and abs(x[0] - at) <= 1.6], (fault, p))
                self.assertLessEqual(len(p), 2, (fault, p))
        self.assertIn("graphics card full", self.run_one("gpu")[1])

    def test_official(self):
        p, text = self.run_one("official")
        self.assertEqual(p, [])
        self.assertIn("1280x800, 60.0 received and 60.0 shown a second, 9.5 Mb/s", text)
        self.assertNotIn("None", next(x for x in text.splitlines() if x.startswith("- Stream")))
        p, text = self.run_one("official slow")
        self.assertEqual([x[3] for x in p], ["stream"], p)

    def test_game_logs(self):
        for fault in ("errors", "fatalend"):  # plain errors, and a crash that Exit caused, are only information
            p, text = self.run_one(fault)
            self.assertEqual(p, [], fault)
            self.assertIn("no answer 17 (2 times)", text)
            self.assertNotIn("last session", text)

    def test_collect(self):
        d = tempfile.mkdtemp()
        try:
            up = d + "/up/AppData"
            for f, b in (("Local/G/Saved/Logs/G.log", b"-AUTH_PASSWORD=abcdef123456 token: qwertyuiop ok=1\n"), ("Local/G/Saved/webcache_1/Logs/x.log", b"no"), ("Local/G/Saved/Crashes/U-1/UEMinidump.dmp", b"MDMP"),
                         ("Local/G/Saved/Crashes/U-1/CrashContext.runtime-xml", b"<x>why</x>"), ("LocalLow/C/G/Player.log", b"x" * (6 << 20)), ("Local/G/save.sav", b"no")):
                os.makedirs(os.path.dirname(f"{up}/{f}"), exist_ok=True)
                open(f"{up}/{f}", "wb").write(b)
            os.makedirs(up + "/Local/Old/Logs")
            open(up + "/Local/Old/Logs/old.log", "w").write("old")
            os.utime(up + "/Local/Old/Logs/old.log", (1, 1))
            grow = d + "/console-linux.txt"
            open(grow, "w").write("before\nafter\n")
            os.makedirs(d + "/rec")
            R.trgamelogs.collect(d + "/rec", {(up, 9)}, {grow: 7}, time.time() - 60)
            ix = json.load(open(d + "/rec/gamelogs/index.json"))
            got = {f["file"]: open(d + "/rec/gamelogs/" + f["file"]).read() for f in ix["files"]}
            self.assertEqual(set(got), {"G.log", "CrashContext.runtime-xml", "Player.log", "steam-console-linux.txt"})
            self.assertEqual(got["steam-console-linux.txt"], "after\n")
            self.assertNotIn("abcdef", got["G.log"])
            self.assertNotIn("qwerty", got["G.log"])
            self.assertIn("ok=1", got["G.log"])
            self.assertLess(len(got["Player.log"]), 4 << 20 | 100)
            self.assertEqual({c["what"] for c in ix["crashes"]}, {"memory dump", "crash report"})
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
