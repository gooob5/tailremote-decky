"""Moonlight as the stream: the real launcher and backend, with stand-ins for Moonlight, Sunshine and the helper.
python3 tests/test_moon.py"""
import asyncio, os, subprocess, sys, threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_backend import M, ROOT, T, TMP  # noqa: E402  the plugin with a stand-in for Decky
import trmoon as Y  # noqa: E402

HOME, RUN, BIN = TMP + "/home", TMP + "/xdg", TMP + "/bin"
UID = "0A1B2C3D-0000-1111-2222-333344445555"
XML = f"<?xml version='1.0'?><root status_code='200'><hostname>GAMER</hostname><uniqueid>{UID}</uniqueid></root>"
FAKE = """import signal, sys, time
def bye(*_):
    open(%r, "a").write("term\\n"); sys.exit(0)
signal.signal(signal.SIGTERM, bye)
time.sleep(0.3)
print("00:00:01 - SDL Info (0): Starting input stream...", file=sys.stderr, flush=True)
time.sleep(60)
""" % (TMP + "/ended")


class Sunshine(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        b = XML.encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


class PC:
    """The helper on the PC."""
    def __init__(self):
        self.info, self.calls, self.running, self.reply, self.state = {"helper": "1"}, [], "", (200, {"ok": True}), {}

    def launch(self, app, force, fps=0, screen=""):
        self.calls.append(("launch", app, force, fps))
        self.state = {"app": app, "state": "launching", "onScreen": False}
        return self.reply

    def game(self):
        return self.state

    def close(self, force=False):
        self.calls.append(("close", force))
        return True

    def bigpicture(self, on, screen=""):
        self.calls.append(("big", on))
        return True


def pair(uid=UID, cert='"@ByteArray(-----BEGIN CERTIFICATE-----\\nabc)"'):
    p = os.path.join(HOME, Y.CONF)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(f"[General]\nlatestsupportedversion-v2=1%2E2\n\n[hosts]\n1\\hostname=GAMER\n1\\srvcert={cert}\n1\\uuid={uid}\nsize=1\n")


class Parts(unittest.TestCase):
    def args(self, near=True, oled=False, **lim):
        a = Y.stream_args("pc", "Desktop", {"fps": 0, "mbps": 0, "height": 0, **lim}, near, oled)
        return a, lambda k: a[a.index(k) + 1]

    def test_settings_follow_the_deck_and_the_network(self):
        a, v = self.args()
        self.assertEqual((a[:3], v("--resolution"), v("--fps"), v("--bitrate")), (["stream", "pc", "Desktop"], "1280x800", "60", "30000"))
        self.assertIn("--no-vsync", a)
        self.assertNotIn("--packet-size", a)
        self.assertEqual([self.args(oled=True)[1](k) for k in ("--fps", "--bitrate")], ["90", "40000"])
        a, v = self.args(near=False, oled=True)
        self.assertEqual((v("--bitrate"), v("--packet-size")), ("15000", "1024"))
        _, v = self.args(near=False, fps=30, mbps=20, height=1080)
        self.assertEqual((v("--resolution"), v("--fps"), v("--bitrate")), ("1920x1080", "30", "20000"))

    def test_home_address_only_for_the_same_pc(self):
        says = {"pc.ts.net": {"id": "A"}, "192.168.1.5": {"id": "A"}, "192.168.1.6": {"id": "B"}}
        with mock.patch.object(Y, "info", lambda h, t=0: says.get(h)):
            self.assertEqual(Y.find("pc.ts.net", lambda: "192.168.1.5"), ("192.168.1.5", {"id": "A"}, True))
            for other in ("192.168.1.6", "192.168.1.7", ""):
                self.assertEqual(Y.find("pc.ts.net", lambda: other), ("pc.ts.net", {"id": "A"}, False))
            self.assertIsNone(Y.find("gone", lambda: "192.168.1.5"))
        self.assertEqual(Y.lan_address({"CurAddr": "192.168.1.5:41641"}), "192.168.1.5")
        for addr in ("8.8.8.8:41641", "", "[fe80::1]:41641"):
            self.assertEqual(Y.lan_address({"CurAddr": addr}), "")

    def test_paired(self):
        self.assertIs(Y.paired(TMP + "/nobody", UID), False)
        pair()
        self.assertIs(Y.paired(HOME, UID.lower()), True)
        self.assertIs(Y.paired(HOME, "other"), False)
        pair(cert="@ByteArray()")
        self.assertIs(Y.paired(HOME, UID), False)


class Stream(unittest.TestCase):
    """The library entry's own launcher, started as Steam does."""
    @classmethod
    def setUpClass(cls):
        os.makedirs(BIN, exist_ok=True)
        os.makedirs(RUN, exist_ok=True)
        with open(BIN + "/fake.py", "w") as f:
            f.write(FAKE)
        with open(BIN + "/flatpak", "w") as f:  # as flatpak: programs around it that have the same words
            f.write(f'#!/bin/bash\nshift 3\n"{sys.executable}" "{BIN}/fake.py" "$@" & c=$!\ntrap "kill $c" TERM\nwait $c\nwait $c\n')
        os.chmod(BIN + "/flatpak", 0o755)
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Sunshine)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        pair()
        self.pc, self.proc = PC(), None
        for p in (mock.patch.object(Y, "PORT", self.srv.server_port), mock.patch.object(M, "MOON", Y.Runner(HOME, RUN)), mock.patch.object(M, "_has_moonlight", lambda: True),
                  mock.patch.object(M, "_pages", lambda: []), mock.patch.object(M, "_ts_status", lambda: ({}, "")), mock.patch.object(M.Plugin, "_helper_now", lambda s: self.pc),
                  mock.patch.object(M.HOST, "open_link", lambda: None), mock.patch.object(M.HOST, "extras", lambda ws: None), mock.patch.object(Y, "volume", lambda *a: 1)):
            p.start()
            self.addCleanup(p.stop)
        M._save_host_cfg(name="127.0.0.1", dns="127.0.0.1", engine="moonlight", direct=None, stream={})
        if os.path.exists(TMP + "/ended"):
            os.unlink(TMP + "/ended")
        self.p = M.Plugin()

    def tearDown(self):
        M.MOON.stop()
        if self.proc:
            self.proc.wait(5)
        M._save_host_cfg(engine="tailremote", name="", dns="")
        M.HOST.app, M.HOST.helper, M.HOST.big = "", None, False

    def args(self):
        with open(M.MOON.args) as f:
            return f.read().splitlines()

    def shortcut(self):
        self.proc = subprocess.Popen([ROOT + "/client/tailremote"], env={**os.environ, "HOME": HOME, "XDG_RUNTIME_DIR": RUN, "PATH": BIN + ":" + os.environ["PATH"]})

    async def begin(self, **art):
        r = await self.p.prepare("game")
        self.assertEqual(r, {"ok": True, "why": ""})
        self.shortcut()
        return asyncio.create_task(self.p.play("400", {"name": "Portal", **art}))

    async def until(self, ok, wait=8):
        end = time.monotonic() + wait
        while not ok():
            self.assertLess(time.monotonic(), end, "too slow")
            await asyncio.sleep(0.05)

    def test_a_game_from_the_button_to_its_end(self):
        async def run():
            t = await self.begin()
            await self.until(lambda: self.pc.calls)
            self.assertEqual(self.pc.calls, [("launch", "400", False, 60)])
            st = await self.p.status()
            self.assertEqual((st["page"], st["connected"], st["gameRunning"]), ("viewer", True, False))
            self.pc.state.update(state="running", onScreen=True)
            self.assertEqual(await asyncio.wait_for(t, 5), {"ok": True, "why": "game running"})
            self.assertEqual((await self.p.status())["gameRunning"], True)
            loop = asyncio.create_task(self.p._moon_loop())
            self.pc.state["state"] = "ended"
            await self.until(lambda: not M.MOON.running()[0], 12)
            loop.cancel()
            self.assertEqual((await self.p.status())["page"], "none")
        asyncio.run(run())
        self.assertEqual(self.proc.wait(5), 0)
        with open(TMP + "/ended") as f:
            self.assertEqual(f.read(), "term\n")  # once: a second signal would cut its goodbye short
        self.assertFalse(os.path.exists(M.MOON.now))

    def test_exit_game_closes_it_on_the_pc(self):
        async def run():
            t = await self.begin()
            await self.until(lambda: self.pc.calls)
            self.pc.state.update(state="running", onScreen=True)
            await t
            self.assertTrue(await self.p.command("closeGame"))
            self.assertIn(("close", False), self.pc.calls)
            self.assertFalse(M.MOON.running()[0])
        asyncio.run(run())

    def test_another_game_runs(self):
        async def run():
            self.pc.reply = (409, {"error": "busy", "game": {"running": "620"}})
            r = await (await self.begin())
            self.assertEqual((r["why"], r["running"]), ("busy", "620"))
            self.pc.reply = (200, {})
            t = asyncio.create_task(self.p.play("400", {"name": "Portal", "force": True}))
            await self.until(lambda: len(self.pc.calls) == 2)
            self.pc.state.update(state="running", onScreen=True)
            self.assertTrue((await t)["ok"])
            self.assertEqual(self.pc.calls[1], ("launch", "400", True, 60))
        asyncio.run(run())

    def test_steams_question_is_asked_on_the_deck(self):
        async def run():
            t = await self.begin()
            await self.until(lambda: self.pc.calls)
            self.pc.state.update(step={"task": "ShowEula", "waiting": True}, prompt={"request": "ShowEula", "actionId": 7})
            await self.until(lambda: self.p._prompt)
            self.assertEqual((await self.p.prompt_get())["request"], "ShowEula")
            self.pc.state.update(step={"task": "Cancelled"}, prompt=None)
            self.assertEqual((await t)["why"], "cancelled")
            self.assertFalse(M.MOON.running()[0])
        asyncio.run(run())

    def test_moonlight_closed_by_hand(self):
        async def run():
            t = await self.begin()
            await self.until(lambda: self.pc.calls)
            M.MOON.stop()
            r = await asyncio.wait_for(t, 8)
            self.assertIn("Moonlight closed", r["why"])
        asyncio.run(run())

    def test_leaving_while_it_connects(self):
        async def run():
            t = await self.begin()
            await self.until(lambda: M.MOON.running()[0])
            await self.p.command("exit")
            self.assertEqual((await asyncio.wait_for(t, 5))["why"], "left")
            self.assertEqual(self.pc.calls, [])
        asyncio.run(run())

    def test_what_is_missing_is_said(self):
        why = lambda: asyncio.run(self.p.prepare("game"))["why"]
        pair(uid="someone else")
        self.assertIn("isn't paired", why())
        pair()
        with mock.patch.object(M.Plugin, "_helper_now", lambda s: None):
            self.assertEqual(why(), M.NO_HELPER)
            self.assertTrue(asyncio.run(self.p.prepare("big"))["ok"])
            self.assertIn(Y.BIG, self.args())
        with mock.patch.object(M, "_has_moonlight", lambda: False):
            self.assertIn("isn't installed", why())
        with mock.patch.object(Y, "info", lambda *a: None), mock.patch.object(M, "_host_online", lambda: False):
            self.assertIn("asleep or off", why())

    def test_pairing(self):
        async def run():
            pair(uid="someone else")
            r = await self.p.moon_pair()
            self.assertRegex(r["pin"], r"^\d{4}$")
            self.shortcut()
            await self.until(lambda: M.MOON.running()[0])
            self.assertEqual(M.MOON.running()[1], ["pair", "127.0.0.1", "--pin", r["pin"]])
            self.assertEqual((await self.p.status())["page"], "picker")
            loop = asyncio.create_task(self.p._moon_loop())
            await asyncio.sleep(0.5)
            pair()
            await self.until(lambda: not self.p._moon_pin, 12)
            loop.cancel()
            self.assertEqual(self.args()[0], "stream")
        asyncio.run(run())

    def test_back_to_tailremote(self):
        self.assertEqual(asyncio.run(self.p.engine("moonlight"))["paired"], True)
        self.assertTrue(os.path.exists(M.MOON.args))
        self.assertEqual(asyncio.run(self.p.engine("tailremote"))["engine"], "tailremote")
        self.assertFalse(os.path.exists(M.MOON.args))  # the launcher starts the picker again


if __name__ == "__main__":
    unittest.main()
