"""Finding the PC and setting the Deck up, without a Deck: python3 tests/test_backend.py"""
import json, os, stat, sys, tempfile, types, unittest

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

NET = "tail1234.ts.net"
ME = {"UserID": 1, "DNSName": f"deck.{NET}."}


def peer(name, user=1, net=NET, online=True, os_="linux", **kw):
    return {"HostName": name, "DNSName": f"{name}.{net}.", "UserID": user, "Online": online, "OS": os_, **kw}


class Base(unittest.TestCase):
    def setUp(self):
        if os.path.exists(M.HOST_CFG):
            os.unlink(M.HOST_CFG)
        M._host_label = ""
        self.peers, self.says, self.problem = [], {}, ""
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
        self.assertEqual(self.search()[0], {"problem": "login", "hosts": []})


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


if __name__ == "__main__":
    unittest.main()
