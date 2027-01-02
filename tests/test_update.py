"""The plugin's own updates, without GitHub: python3 tests/test_update.py"""
import hashlib, io, json, os, sys, tempfile, unittest, zipfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "py_modules"))
sys.dont_write_bytecode = True
import trupdate as U


def plugin(version="1.1.0", main=None, name="TailRemote", extra=(), skip=""):
    files = {"plugin.json": json.dumps({"name": name}), "package.json": json.dumps({"version": version}),
             "main.py": f'import os\nVERSION = "{main or version}"\n', "dist/index.js": "1"}
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for k, v in files.items():
            if k != skip:
                z.writestr("TailRemote/" + k, v)
        for k in extra:
            z.writestr(k, "x")
    return b.getvalue()


class Updates(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = t.name
        self.u = self.updater()
        self.release("v1.1.0", plugin())

    def updater(self, version="1.0.0"):
        u = U.Updater(version, self.tmp, self.tmp + "/run", self.tmp + "/settings/update.json", lambda: None)
        u._get = self.get
        return u

    def release(self, tag, data, **asset):
        self.data, self.asked = data, []
        self.json = {"tag_name": tag, "assets": [{"name": "TailRemote.zip", "digest": "sha256:" + hashlib.sha256(data).hexdigest(), **asset}]}

    def get(self, url, limit):
        self.asked.append(url)
        if url == U.API:
            return json.dumps(self.json).encode()
        self.assertEqual(url, U.FILE % self.json["tag_name"])
        return self.data

    def sha(self, path):
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    def test_newer(self):
        r = self.u.look()
        self.assertEqual((r["latest"], r["why"]), ("1.1.0", ""))
        self.assertEqual(self.sha(r["path"]), r["sha"])
        self.u.look()
        self.assertEqual(len(self.asked), 2)  # not asked again until it's time
        self.u.look(True)
        self.assertEqual(len(self.asked), 3)  # asked, but not downloaded twice

    def test_same_or_older(self):
        for v in ("1.1.0", "1.10.0"):
            r = self.updater(v).look()
            self.assertEqual((r["path"], r["why"]), ("", ""))

    def test_not_ready_then_ready(self):
        ready, self.json["assets"] = self.json["assets"], []
        self.assertIn("isn't ready", self.u.look()["why"])
        self.json["assets"] = ready
        self.u.next = 0
        self.assertTrue(self.u.look()["path"])

    def test_bad_files(self):
        good = plugin()
        for data, asset in ((good, {"digest": "sha256:" + "0" * 64}), (good, {"digest": None}), (b"no zip", {}), (plugin("1.2.0"), {}),
                            (plugin(main="1.0.0"), {}), (plugin(name="Other"), {}), (plugin(skip="dist/index.js"), {}),
                            (plugin(extra=["TailRemote/../../x"]), {}), (plugin(extra=["Other/x"]), {})):
            self.release("v1.1.0", data, **asset)
            r = self.updater().look()
            self.assertEqual(r["path"], "")
            self.assertTrue(r["why"])

    def test_off(self):
        self.u.save(auto=False)
        self.assertEqual(self.u.look()["path"], "")
        self.assertEqual(self.asked, [])
        self.assertTrue(self.u.look(True)["path"])  # by hand it still works

    def test_gives_up(self):
        for _ in range(U.TRIES):
            self.u = self.updater()  # each try restarts the plugin
            self.assertTrue(self.u.look()["path"])
            self.u.begin("1.1.0")
        self.assertEqual(self.updater().look()["path"], "")
        self.assertTrue(self.updater().look(True)["path"])
        self.release("v1.2.0", plugin("1.2.0"))
        self.assertTrue(self.updater().look()["path"])


if __name__ == "__main__":
    unittest.main()
