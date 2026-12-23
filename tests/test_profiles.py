"""Deck settings: every file must come back byte for byte, and in-game changes must be kept for the Deck."""
import base64, gzip, importlib.util, json, os, struct, sys, tempfile, unittest
here = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("trprofile", here + "/../pc/games/trprofile.py")
T = importlib.util.module_from_spec(spec)
spec.loader.exec_module(T)
REAL = json.load(open(here + "/../pc/games/profiles.json"))["games"]
INI = b";x\r\n[A]\r\nX=1\r\nN=1\r\nN=2\r\nQ=3\r\n\r\n[B]\r\nY=2\r\n"
REG = b'WINE REGISTRY Version 2\n\n[Software\\\\M\\\\G] 17\n#time=1\n"W"=dword:00000a00\n"S"=hex:31,\\\n  32\n\n[Z] 1\n"W"="x"\n'
BLK = b'q:t="custom"\n\nvideo{\n  resolution:t="2560 x 1440"\n  vsync:b=no\n}\n\ngraphics{\n  ssaa:r=1\n}\n'
GD = bytes(b ^ 11 for b in base64.urlsafe_b64encode(gzip.compress(b"<d><k>gv_1</k><s>1</s><k>fps</k><r>60</r></d>", mtime=0)))
GOD = struct.pack("<IIII", 0, 27, 2, 4)[:12] + struct.pack("<II", 4, 5) + b"win_x\0\0\0" + struct.pack("<II", 1, 0)


class Formats(unittest.TestCase):
    def check(self, fmt, raw, key, new):
        d = T.FMT[fmt](raw)
        old = d.get(key)
        d.put(key, new)
        self.assertEqual(T.FMT[fmt](d.data()).get(key), new)
        d.put(key, old)
        self.assertEqual(d.data(), raw)

    def test_round_trip(self):
        self.check("ini", INI, "A|X", "9")
        self.check("reg", REG, "Software\\\\M\\\\G|W", "dword:00000500")
        self.check("blk", BLK, "video.resolution:t", '"1280 x 800"')
        self.check("json", b'{"a" : {"Vsync":1,"FPS":240}}', "FPS", "60")
        self.check("entries", b'[{"key": "r", "boolValue": false, "stringValue": "a"},{"key": "s", "boolValue": true, "stringValue": "b"}]', "s.stringValue", '"c"')
        self.check("roblox", b'<int name="FramerateCap">200</int>', "FramerateCap", "60")
        self.check("geodash", GD, "fps", "120")
        self.check("godot", GOD, "win_x", "true")
        plain = b'{"ScreenMode" : {"__type" : "int","value" : 1},"Name" : {"__type" : "string","value" : "a b"}}'
        d = T.Es3.__new__(T.Es3)
        self.check("es3", bytes(range(16)) + d.aes("-e", bytes(range(16)), plain), "ScreenMode", "3")

    def test_added_line_goes_away(self):
        for fmt, raw, key in (("ini", INI, "A|New"), ("reg", REG, "Software\\\\M\\\\G|New"), ("blk", BLK, "video.new:b")):
            d = T.FMT[fmt](raw)
            d.put(key, "1")
            self.assertEqual(T.FMT[fmt](d.data()).get(key), "1")
            d.put(key, None)
            self.assertEqual(d.data(), raw)

    def test_repeated_names_are_left_alone(self):
        self.assertNotIn("A|N", T.Ini(INI).keys())


class Whole(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        T.STATE, T.OWN, T.ON, T.CONF = self.t + "/s", self.t + "/o", self.t + "/on", self.t
        open(T.ON, "w").close()
        self.f = self.t + "/g.ini"
        with open(self.f, "wb") as f:
            f.write(INI)
        game = {"name": "G", "ids": ["7"], "ignore": "Y", "files": [{"path": self.f, "fmt": "ini", "all": True, "set": {"A|X": "5", "A|Q": "4", "A|Add": "1"}, "fixed": ["A|X"]}]}
        T.games = lambda: {"7": game}
        T.running = lambda *a: 0

    def read(self):
        with open(self.f, "rb") as f:
            return f.read()

    def edit(self, a, b):
        new = self.read().replace(a, b)
        with open(self.f, "wb") as f:
            f.write(new)

    def test_untouched(self):
        T.apply("7")
        self.assertIn(b"X=5", self.read())
        T.restore("7")
        self.assertEqual(self.read(), INI)
        self.assertEqual(T.own("7"), {})

    def test_twice_and_after_a_crash(self):
        T.apply("7")
        T.apply("7")
        T.restore()
        self.assertEqual(self.read(), INI)

    def test_player_changes(self):
        T.apply("7")
        self.edit(b"X=5", b"X=6")            # size: the profile decides
        self.edit(b"Q=4", b"Q=2")            # a setting of the profile
        self.edit(b"Y=2", b"Y=3\r\nNew=8")   # Y is ignored bookkeeping, New is a new setting
        T.restore("7")
        self.assertEqual(T.own("7"), {"0": {"A|Q": "2", "B|New": "8"}})
        self.assertEqual(self.read(), INI.replace(b"Y=2", b"Y=3"))
        T.apply("7")
        self.assertIn(b"Q=2", self.read())
        self.assertIn(b"New=8", self.read())

    def test_whole_screen(self):
        raw = INI.replace(b"Q=3", b"Q=3\r\nResX=2560\r\nFullscreenMode=1")
        with open(self.f, "wb") as f:
            f.write(raw)
        T.games()["7"]["files"][0]["set"].update({"A|ResX": "1280", "A|FullscreenMode": "2"})
        T.apply("7", True)
        self.assertIn(b"ResX=2560\r\nFullscreenMode=1", self.read())
        self.assertIn(b"Q=4", self.read())
        self.edit(b"ResX=2560", b"ResX=800")  # changed in the game while streaming: the PC gets its own back
        T.restore("7")
        self.assertEqual(self.read(), raw)
        self.assertEqual(T.own("7"), {})

    def test_whole_screen_leaves_only_quality(self):
        left = [k.split("|")[-1] for g in REAL.values() for f in g["files"] for k in f["set"] if not T.PICTURE.search(k)]
        self.assertFalse([k for k in left if any(w in k.lower() for w in ("size", "window", "width", "height", "mode_h"))], left)
        self.assertTrue({"FrameRateLimit", "sg.ShadowQuality", "video.vsync:b", "video.fpsLimit:i", "CustomFPS", "FramerateCap"} <= set(left), left)

    def test_cloud_put_the_old_file_back(self):
        T.apply("7")
        with open(self.f, "wb") as f:
            f.write(INI)
        T.restore("7")
        self.assertEqual(T.own("7"), {})
        self.assertEqual(self.read(), INI)


if __name__ == "__main__":
    unittest.main()
