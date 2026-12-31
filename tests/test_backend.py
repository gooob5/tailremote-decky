"""Finding the PC and setting the Deck up, without a Deck: python3 tests/test_backend.py"""
import shutil, asyncio, json, os, stat, struct, subprocess, sys, tempfile, threading, time, types, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
TMP = tempfile.mkdtemp(prefix="tr-test-")
decky = types.ModuleType("decky")
decky.DECKY_PLUGIN_SETTINGS_DIR = TMP + "/settings"
decky.DECKY_PLUGIN_LOG_DIR = TMP
decky.DECKY_PLUGIN_RUNTIME_DIR = TMP + "/run"
decky.DECKY_PLUGIN_DIR = ROOT
decky.DECKY_USER_HOME = TMP + "/home"
sys.modules["decky"] = decky
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True
import main as M
import trhelper as T

NET = "tail1234.ts.net"
ME = {"UserID": 1, "DNSName": f"deck.{NET}."}


def peer(name, user=1, net=NET, online=True, os_="linux", **kw):
    return {"HostName": name, "DNSName": f"{name}.{net}.", "UserID": user, "Online": online, "OS": os_, **kw}


class Base(unittest.TestCase):
    def setUp(self):
        if os.path.exists(M.HOST_CFG):
            os.unlink(M.HOST_CFG)
        M._host_label = ""
        self.peers, self.says, self.problem, self.near = [], {}, "", []
        T.discover = lambda wait=0: self.near
        M._ts_status = lambda: ({"Self": ME, "MagicDNSSuffix": NET, "Peer": {str(i): p for i, p in enumerate(self.peers)}}, self.problem)
        M._probe = lambda p: ({"dns": M._dns(p), "name": p["HostName"].upper(), "platform": "linux", "controller": True, **self.says[p["HostName"]]}
                              if p["HostName"] in self.says else None)

    def search(self):
        r = M._find_hosts()
        return r, M._choose_host(r["hosts"])


class Find(Base):
    def test_only_one(self):
        self.peers = [peer("nas"), peer("gamer"), peer("phone", os_="iOS")]
        self.says = {"gamer": {"steam": True}, "phone": {"steam": True}}
        r, ok = self.search()
        c = M._host_cfg()
        self.assertTrue(ok)
        self.assertEqual((c["name"], c["dns"], c["label"], c["steam"], c["auto"]), ("gamer", f"gamer.{NET}", "GAMER", True, True))
        self.assertEqual(len(r["hosts"]), 1)
        self.assertEqual(M._host_dns(), f"gamer.{NET}")

    def test_games_before_desktop(self):
        self.peers = [peer("mac", os_="macOS"), peer("gamer")]
        self.says = {"mac": {"steam": False}, "gamer": {"steam": True}}
        self.assertTrue(self.search()[1])
        self.assertEqual(M._host_cfg()["name"], "gamer")

    def test_better_one_later(self):
        self.peers = [peer("mac", os_="macOS")]
        self.says = {"mac": {"steam": False}}
        self.search()
        self.assertEqual(M._host_cfg()["name"], "mac")
        self.peers.append(peer("gamer"))
        self.says["gamer"] = {"steam": True}
        self.search()
        self.assertEqual(M._host_cfg()["name"], "gamer")

    def test_several_asks_unless_steam_names_one(self):
        self.peers = [peer("one"), peer("two")]
        self.says = {"one": {"steam": True}, "two": {"steam": True}}
        self.assertFalse(self.search()[1])
        self.assertEqual(M._host_cfg()["name"], "")
        M._host_label = "Two"
        self.assertTrue(self.search()[1])
        self.assertEqual(M._host_cfg()["name"], "two")

    def test_stream_without_a_pc_says_what_to_do(self):
        play = lambda: asyncio.run(M.Plugin().play("400"))
        self.assertIn("No PC with TailRemote", play()["why"])
        self.peers, self.says = [peer("one"), peer("two")], {"one": {"steam": True}, "two": {"steam": True}}
        self.assertIn("Choose your PC", play()["why"])

    def test_never_a_shared_machine(self):
        self.peers = [peer("friend", user=2), peer("other", net="tail9.ts.net")]
        self.says = {"friend": {"steam": True}, "other": {"steam": True}}
        r, ok = self.search()
        self.assertFalse(ok)
        self.assertEqual(M._host_cfg()["name"], "")
        self.assertEqual([h["mine"] for h in r["hosts"]], [False, False])

    def test_users_choice_stays(self):
        self.peers = [peer("one"), peer("two")]
        self.says = {"one": {"steam": True}, "two": {"steam": True}}
        M._use_host(next(h for h in M._find_hosts()["hosts"] if h["name"] == "ONE"), False)
        del self.says["one"]  # asleep now
        self.assertTrue(self.search()[1])
        self.assertEqual(M._host_cfg()["name"], "one")

    def test_older_settings_gain_the_address(self):
        M._save_host_cfg(name="gamer", mac="01:02:03:04:05:06", record=True)
        self.peers, self.says = [peer("gamer"), peer("two")], {"gamer": {"steam": True}, "two": {"steam": True}}
        self.assertTrue(self.search()[1])
        c = M._host_cfg()
        self.assertEqual((c["dns"], c["mac"], c["record"], c["auto"]), (f"gamer.{NET}", "01:02:03:04:05:06", True, False))

    def test_other_pc_other_wake_address(self):
        M._save_host_cfg(name="one", mac="01:02:03:04:05:06")
        self.peers, self.says = [peer("two")], {"two": {"steam": True}}
        M._use_host(M._find_hosts()["hosts"][0], False)
        self.assertEqual(M._host_cfg()["mac"], "")

    def test_tailscale_problem(self):
        self.problem = "login"
        self.assertEqual(self.search()[0], {"problem": "login", "tailscale": "login", "hosts": []})


class SetUp(Base):
    def test_a_files(self):
        self.assertGreater(M._copy_client(), 5)
        self.assertEqual(M._copy_client(), 0)
        self.assertTrue(os.stat(M.LAUNCHER).st_mode & stat.S_IXUSR)
        with open(M.SHARE + "/picker.py", "a") as f:
            f.write("# old\n")
        self.assertEqual(M._copy_client(), 1)

    def test_chrome(self):
        calls, has = [], [False]

        def flatpak(*a, timeout=0):
            calls.append(a[0])
            if a[0] == "install":
                has[0] = self.net
            return types.SimpleNamespace(returncode=0 if a[0] != "info" or has[0] else 1, stdout="", stderr="no network")
        M._flatpak = flatpak
        self.net = False
        self.assertIn("couldn't be installed", M._setup())
        self.assertEqual(M._setup_step, "")
        self.net = True
        self.assertEqual(M._setup(), "")
        self.assertEqual(calls[-1], "override")
        calls.clear()
        self.assertEqual(M._setup(), "")
        self.assertNotIn("install", calls)


class FakePC(BaseHTTPRequestHandler):
    """The official TailRemote's Direct Network, or its helper, as far as the plugin asks."""
    protocol_version = "HTTP/1.1"
    log_message = lambda self, *a: None

    def answer(self, code, j, cookie=""):
        b = json.dumps(j).encode()
        self.send_response(code)
        if cookie:
            self.send_header("Set-Cookie", cookie + "; Path=/; HttpOnly; SameSite=Strict")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        pc = self.server.pc
        if self.path == "/api/status":
            if self.headers.get("Cookie") != pc["cookie"]:
                return self.answer(401, {"error": "x"})
            return self.answer(200, {"name": "GAMER", "platform": "windows", "lan": [{"mac": "00:11:22:33:44:55", "ip": "10.0.0.9"}, {"mac": "AA:bb:22:33:44:55", "ip": "127.0.0.1"}]})
        if self.headers.get("X-TailRemote-Deck") != "1" or self.headers.get("Authorization") != "TailRemote ABC123":
            return self.answer(401, {"error": "wrong code"})
        if self.path == "/v1/status":
            return self.answer(200, {"helper": "1", "steam": True, "controllers": "xbox", "game": {"running": "", "app": ""}})
        if self.path == "/v1/input":
            self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: tailremote-deck\r\n\r\nR\x07\x02" + struct.pack("<HHH", 1000, 2000, 300) + b"H\x40" + b"\xeb" * 64)
            while len(pc["got"]) < pc["cut"]:
                h = self.rfile.read(2)
                if len(h) < 2:
                    break
                pc["got"].append((h[:1], self.rfile.read(h[1])))
            self.close_connection = True

    def do_POST(self):
        pc = self.server.pc
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        if self.path == "/api/auth":
            pc["signed"] += 1
            new = pc["cookie"].startswith("tr_sess=")
            ok = body.get("method") == "code" and body.get("code") == "ABC123" if new else body.get("token") == "ABC123"
            if self.headers.get("Origin") != "http://" + self.headers["Host"]:
                return self.answer(403, {})
            return self.answer(200, {"ok": True}, pc["cookie"]) if ok else self.answer(401, {})
        pc["posts"].append((self.path, body))
        self.answer(pc["reply"][0], pc["reply"][1])


class Direct(Base):
    COOKIE = "tr_sess=" + "5e" * 32  # since TailRemote 2.6.0

    def setUp(self):
        super().setUp()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakePC)
        self.srv.pc = self.pc = {"got": [], "cut": 1000, "posts": [], "reply": (200, {"ok": True}), "cookie": self.COOKIE, "signed": 0}
        T._sessions.clear()
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port, T.HELPER_PORT = self.srv.server_port, self.srv.server_port
        T.Helper.__init__.__defaults__ = ("", self.port)
        self.private, T.private_ip = T.private_ip, lambda s: s == "127.0.0.1" or self.private(s)
        M.HOST = M._Host()

    def tearDown(self):
        T.private_ip = self.private
        M.HOST.close_link()
        self.srv.shutdown()
        self.srv.server_close()

    def use(self, code, ip="127.0.0.1", port=0):
        return asyncio.run(M.Plugin().use_direct(code, ip, port or self.port))

    def test_code(self):
        self.assertTrue(self.use("abc-l23".replace("l", "1"))["ok"])
        c = M._host_cfg()
        self.assertEqual((c["dns"], c["label"], c["steam"], c["mac"]), ("direct:GAMER", "GAMER", True, "aa:bb:22:33:44:55"))
        self.assertEqual(stat.S_IMODE(os.stat(M.DIRECT_FILE).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(M.HOST_CFG).st_mode), 0o600)
        self.assertEqual(M._host_dns(), "direct:GAMER")
        self.assertTrue(M._host_online())
        self.assertIn("take that code", self.use("ZZZZZZ")["why"])
        self.assertIn("6 letters", self.use("!")["why"])
        self.assertFalse(self.use("ABC123", "8.8.8.8")["ok"])
        self.assertTrue(self.use(f"http://127.0.0.1:{self.port}/t/ABC123", "", 1)["ok"])

    def test_the_session_is_kept_and_renewed(self):
        ask = lambda code="ABC123": T.direct_status("127.0.0.1", self.port, code)
        self.assertEqual((ask()["name"], ask()["name"], self.pc["signed"]), ("GAMER", "GAMER", 1))
        if self.COOKIE.startswith("tr_sess="):
            self.pc["cookie"] = "tr_sess=" + "0f" * 32  # TailRemote was restarted
            self.assertEqual((ask()["name"], self.pc["signed"]), ("GAMER", 2))
        self.assertEqual(ask("WRONG2"), "code")

    def test_picker_and_leaving(self):
        self.use("ABC123")
        r = subprocess.run([sys.executable, "-c", "import sys,json;sys.path.insert(0,sys.argv[1]);import picker;picker.DIRECT=sys.argv[2];picker.tailnet=lambda:{'error':'no','hosts':[]};"
                            "picker.helper=lambda *a:True;print(json.dumps(picker.scan()))", os.path.join(ROOT, "client"), M.DIRECT_FILE], capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        j = json.loads(r.stdout)
        self.assertEqual((j["hosts"][0]["dns"], j["hosts"][0]["url"], j["hosts"][0]["bigpicture"], "error" in j), ("direct:GAMER", f"http://127.0.0.1:{self.port}/t/ABC123", True, False))
        asyncio.run(M.Plugin().set_host("other", ""))
        self.assertFalse(os.path.exists(M.DIRECT_FILE))
        self.assertIsNone(M._host_cfg()["direct"])

    def test_found_on_the_network(self):
        self.near = [{"name": "GAMER", "os": "Windows", "ip": "127.0.0.1", "port": self.port}]
        r, ok = self.search()
        self.assertEqual((r["hosts"][0]["code"], ok, M._host_cfg()["name"]), (True, False, ""))  # never chosen without its code
        r = asyncio.run(M.Plugin().use_host("direct:GAMER"))
        self.assertEqual((r["ok"], r["code"], r["port"]), (False, True, self.port))
        self.use("ABC123")
        cfg = M._host_cfg()["direct"]
        M._save_host_cfg(direct={**cfg, "ip": "127.0.0.2"})  # it had another address before
        r, ok = self.search()
        self.assertEqual((M._host_cfg()["direct"]["ip"], ok, [h["code"] for h in r["hosts"]]), ("127.0.0.1", True, [False]))

    def test_official_over_tailscale(self):
        self.peers, self.says = [peer("gamer")], {"gamer": {"steam": True, "mac": "00:11:22:33:44:55"}}
        self.near = [{"name": "GAMER", "os": "Windows", "ip": "127.0.0.1", "port": self.port}]
        r, ok = self.search()
        c = M._host_cfg()
        self.assertEqual((len(r["hosts"]), ok, c["direct"], c["mac"]), (1, True, None, "00:11:22:33:44:55"))

    def test_launch(self):
        self.use("ABC123")
        said = []
        M._eval = lambda ws, js: said.append(js) or 1
        M.HOST.settle()
        self.assertTrue(M.HOST.helper)
        self.assertEqual(M.HOST.launch("ws", "10", True), (True, ""))
        self.assertEqual(self.pc["posts"], [("/v1/launch", {"app": "10", "force": True, "fps": 0, "screen": "1"})])
        self.pc["reply"] = (409, {"error": "busy", "game": {"running": "20"}})
        self.assertTrue(M.HOST.launch("ws", "10", False)[0])
        self.assertIn('"running": "20"', said[-1])
        self.pc["reply"] = (409, {"error": "Steam isn't installed on the PC"})
        self.assertEqual(M.HOST.launch("ws", "10", False), (False, "Steam isn't installed on the PC"))
        M.HOST.helper = None
        self.assertIn("Helper", M.HOST.launch("ws", "10", False)[1])

    def test_extras(self):
        self.use("ABC123")
        M.HOST.settle()
        h, asked, mics, same, says = M.HOST.helper, [], [], [False], []
        M._eval = lambda ws, js: "DP-1" if "location" in js else says.append(js) or 1
        h.screen = lambda name="", w=0, h=0: asked.append(name) or ("1280x720", "", same[0])
        M.trhelper.Mic, was = lambda *a: mics.append(1) or types.SimpleNamespace(close=lambda: mics.append(0)), M.trhelper.Mic
        try:
            h.info.update(microphone=True, screenSize=True)
            M._save_host_cfg(screen="match", mic=True)
            M.HOST.extras("ws")
            self.assertEqual((asked, mics), ([], []))  # not before the controls are connected: their end puts it back
            up = threading.Event()
            up.set()
            M.HOST.link = types.SimpleNamespace(up=up, ups=1, close=lambda: None)
            M.HOST.extras("ws")
            M.HOST.extras("ws")
            self.assertEqual((asked, mics, len(says)), (["DP-1"], [1], 1))
            M.HOST.link.ups, same[0] = 2, True  # a short break: the PC still has the size
            M.HOST.extras("ws")
            M.HOST.extras("ws")
            self.assertEqual((asked, len(says)), (["DP-1"] * 2, 1))
            M.HOST.link.ups, same[0] = 3, False  # after sleep the PC had put its screens back
            M.HOST.extras("ws")
            M.HOST.extras("ws")
            self.assertEqual((asked, len(says)), (["DP-1"] * 3, 2))
            M._save_host_cfg(mic=False)
            M.HOST.extras("ws")
            self.assertEqual(mics, [1, 0])
            M.HOST.close_link()
            self.wait(lambda: asked == ["DP-1"] * 3 + [""])
            M._save_host_cfg(screen="same")
        finally:
            M.trhelper.Mic = was

    def wait(self, f):
        for _ in range(300):
            if f():
                return
            time.sleep(0.01)
        self.fail("waited in vain")

    def test_link(self):
        hap, rum = [], []
        l = T.Link(T.Helper("127.0.0.1", "ABC123"), hap.append, lambda *a: rum.append(a))
        self.wait(lambda: l.up.is_set() and hap and rum)
        self.assertEqual((rum[0], hap[0]), ((2, 1000, 2000, 300), b"\xeb" * 64))
        l.send(b"M", b"\x01")
        l.send(b"I", b"i" * 128)
        self.wait(lambda: len(self.pc["got"]) >= 2)
        self.pc["cut"] = 0  # the PC drops it; what was said is said again
        l.send(b"P", T.pad_message(1, (1, 0, 0, 0, 0, 0, 0)))
        self.wait(lambda: len(rum) > 1)
        self.pc["cut"], self.pc["got"][:] = 1000, []
        self.wait(lambda: [k for k, _ in self.pc["got"]][:2] == [b"M", b"I"])
        l.close()
        self.assertFalse(l.send(b"P", b""))


class DirectBefore260(Direct):
    COOKIE = "tr_direct=ABC123"  # as Windows named it; the code itself


class Parts(unittest.TestCase):
    def test_page_scripts(self):
        """What goes into the viewer page is whole, and JavaScript where node is there to say so."""
        for js in (T.SHIM % '{"back": ""}', T.RECORDER, M.TASKHOOK, M.STATS, M.OVERLAY % "true", M.GAIN % 1.5):
            self.assertNotIn("%(", js)
            if shutil.which("node"):
                r = subprocess.run(["node", "--check", "-"], input=js, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr[:400])

    def test_codes(self):
        self.assertEqual(T.clean_code(" ab-co iL "), ("ABC011", "", 0))
        self.assertEqual(T.clean_code("http://192.168.1.5:7444/t/ABC123"), ("ABC123", "192.168.1.5", 7444))
        self.assertEqual(T.clean_code("192.168.1.5:7444/?token=longer-token1"), ("longer-token1", "192.168.1.5", 7444))
        for bad in ("", "a", "x y;z\n!", "é" * 6, "A" * 65):
            self.assertEqual(T.clean_code(bad)[0], "", bad)

    def test_private(self):
        for ip, ok in (("192.168.1.2", 1), ("10.1.1.1", 1), ("172.16.0.1", 1), ("172.32.0.1", 0), ("100.101.1.2", 1), ("100.128.0.1", 0), ("100.63.0.1", 0), ("8.8.8.8", 0), ("192.168.1.300", 0), ("evil.example", 0), ("127.0.0.1", 0)):
            self.assertEqual(T.private_ip(ip), bool(ok), ip)

    def test_mdns(self):
        svc = T._name(T.SERVICE)
        txt = b"".join(bytes([len(x)]) + x for x in (b"name=PC", b"os=Linux", b"port=7444", b"scheme=http", b"flag"))
        ptr = b"\x02PC\xc0\x0c"
        pkt = struct.pack(">6H", 0, 0x8400, 0, 2, 0, 0) + svc + struct.pack(">HHIH", 12, 1, 9, len(ptr)) + ptr
        pkt += b"\x02PC\xc0\x0c" + struct.pack(">HHIH", 16, 1, 9, len(txt)) + txt
        d = T.mdns_parse(pkt)
        self.assertEqual(T.found_host(d[0], "192.168.1.5"), {"name": "PC", "os": "Linux", "ip": "192.168.1.5", "port": 7444})
        self.assertIsNone(T.found_host({**d[0], "url": "https://x", "scheme": ""}, "192.168.1.5"))
        self.assertIsNone(T.found_host(d[0], "8.8.8.8"))
        for i in range(len(pkt)):  # damaged ones are left alone
            T.mdns_parse(pkt[:i])
            T.mdns_parse(pkt[:i] + b"\xc0\x0c" + pkt[i:])
        self.assertEqual(T.mdns_parse(struct.pack(">6H", 0, 0, 0, 5, 0, 0) + b"\xc0\x0c" * 9), [])

    def test_pad_message(self):
        b = T.pad_message(3, (1 << 16 | 1, -32768, 40000, 0, 5, 300, 7))
        self.assertEqual((len(b), b[0], struct.unpack("<I4hBB", b[1:])), (15, 3, (1 << 16 | 1, -32768, 32767, 0, 5, 255, 7)))


class DeckButtons(unittest.TestCase):
    def report(self, at=None, bit=0):
        r = bytearray(64)
        r[:3], r[8], r[48] = b"\x01\x00\t", 0x80, 7  # A held, the stick moved
        if at:
            r[at] |= bit
        return bytes(r)

    def test_the_deck_keeps_its_buttons_and_menus(self):
        plain = self.report()
        self.assertEqual(M._for_pc(plain, False, False), plain)
        for r, menu in ((self.report(9, 0x20), False), (self.report(14, 0x04), False), (plain, True)):
            out = M._for_pc(r, menu, False)
            self.assertEqual((len(out), out[:8], out[8:]), (64, r[:8], bytes(56)))
        self.assertEqual(M._for_pc(plain, False, True)[9], 0x20)  # the plugin's own "PC's Steam menu"


class Page(unittest.TestCase):
    """The stream's page: found cheaply, and only one thing at a time acts on it."""
    def browser(self):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                b = b'[{"type":"page","url":"http://127.0.0.1:1/"}]'
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def log_message(self, *a):
                pass
        s = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        return s

    def test_known_port_first(self):
        a, b, looked, was = self.browser(), self.browser(), [], M._find_ports
        M._find_ports = lambda: looked.append(1) or [b.server_port]
        try:
            M._port = a.server_port
            self.assertEqual((len(M._pages()), looked), (1, []))  # no look through the processes
            a.shutdown()
            a.server_close()
            self.assertEqual((len(M._pages()), looked, M._port), (1, [1], b.server_port))
        finally:
            M._find_ports, M._port = was, None
            b.shutdown()
            b.server_close()

    def test_arguments(self):
        want = ["/opt/chrome", "--user-data-dir=/home/a b/tailremote-profile", "--remote-debugging-port=9333"]
        self.assertEqual(M._args("\0".join(want).encode() + b"\0"), want)
        self.assertEqual(M._args(" ".join(want).encode() + b"\0"), want)  # as Chrome rewrites it

    def test_asked_once(self):
        asked, was = [], (M._probe, M._host_dns, M.trhelper.Helper)
        M._probe = lambda p: asked.append(1) or time.sleep(0.05)
        M._host_dns = lambda: "gamer.x.ts.net"
        M.trhelper.Helper = lambda *a: types.SimpleNamespace(status=lambda: None)
        try:
            h = M._Host()
            ts = [threading.Thread(target=h.settle) for _ in range(5)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(asked, [1])
        finally:
            M._probe, M._host_dns, M.trhelper.Helper = was

    def test_connect_ends_with_the_next_launch(self):
        async def go():
            for end in (lambda p: p.play("x"), lambda p: p.command("leave")):
                p = M.Plugin()
                t = p._pad_task = asyncio.create_task(asyncio.sleep(60))
                await end(p)
                await asyncio.sleep(0)
                self.assertTrue(t.cancelled())
        was, M._pages = M._pages, lambda: []
        try:
            asyncio.run(go())
        finally:
            M._pages = was


if __name__ == "__main__":
    unittest.main()
