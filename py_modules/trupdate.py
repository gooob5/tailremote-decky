"""The plugin's own updates: finds the latest release on GitHub, downloads and checks it.

Decky Loader installs it (src/update.ts asks it to): the plugin's folder belongs to root. Decky removes the old
plugin before it unpacks the new one, so a file that isn't right must never get that far."""
import hashlib, io, json, logging, os, re, shutil, threading, time, urllib.request, zipfile

LOG = logging.getLogger("tailremote-panel")
REPO = "gooob5/tailremote-decky"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
FILE = f"https://github.com/{REPO}/releases/download/%s/TailRemote.zip"
NEED = ("plugin.json", "package.json", "main.py", "dist/index.js")
EVERY, AGAIN = 3 * 3600, 900  # seconds between looks, and after one that failed
TRIES = 3  # a version that doesn't take isn't installed over and over
BIG = 50_000_000


def number(v):
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(v))
    return tuple(map(int, m.groups())) if m else None


def check(data, version):
    """Raises unless this is the whole plugin, of this version."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        for n in names:
            if not n.startswith("TailRemote/") or ".." in n.split("/") or "\\" in n:
                raise ValueError(f"unexpected file {n[:80]}")
        if sum(i.file_size for i in z.infolist()) > BIG:
            raise ValueError("too big")
        missing = [n for n in NEED if "TailRemote/" + n not in names]
        if missing:
            raise ValueError(f"no {missing[0]} in it")
        if z.testzip():
            raise ValueError("damaged")
        if json.loads(z.read("TailRemote/plugin.json")).get("name") != "TailRemote":
            raise ValueError("another plugin")
        # main.py's is the version the next look compares with: a wrong one would update forever.
        m = re.search(rb'^VERSION = "([^"]+)"', z.read("TailRemote/main.py"), re.M)
        for v in (json.loads(z.read("TailRemote/package.json")).get("version"), m and m[1].decode()):
            if v != version:
                raise ValueError(f"it says version {v}, not {version}")


class Updater:
    def __init__(self, version, folder, run, cfg, ctx):
        self.version, self.folder, self.cfg, self.ctx = version, folder, cfg, ctx
        self.dir = os.path.join(run, "update")
        self.next = 0
        self.latest = self.path = self.sha = self.why = ""
        self.lock = threading.Lock()

    def settings(self):
        try:
            with open(self.cfg) as f:
                return {"auto": True, "version": "", "tries": 0, **json.load(f)}
        except Exception:
            return {"auto": True, "version": "", "tries": 0}

    def save(self, **kw):
        c = {**self.settings(), **kw}
        os.makedirs(os.path.dirname(self.cfg), exist_ok=True)
        with open(self.cfg + ".tmp", "w") as f:
            json.dump(c, f)
        os.replace(self.cfg + ".tmp", self.cfg)

    def clean(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _get(self, url, limit):
        r = urllib.request.Request(url, headers={"User-Agent": "tailremote-decky", "Accept": "application/vnd.github+json" if url == API else "*/*"})
        with urllib.request.urlopen(r, timeout=20, context=self.ctx()) as a:
            data = a.read(limit + 1)
        if len(data) > limit:
            raise ValueError("too big")
        return data

    def _look(self):
        j = json.loads(self._get(API, 2_000_000))
        tag = str(j.get("tag_name"))
        new = number(tag)
        if not new:
            raise ValueError(f"release {tag[:40]} has no version")
        version = "%d.%d.%d" % new
        if new <= number(self.version):
            self.latest, self.path = self.version, ""
            return
        if version == self.latest and self.path and os.path.exists(self.path):
            return
        self.path = ""
        # A release made on GitHub's website gets its files some minutes later.
        a = next((a for a in j.get("assets") or [] if a.get("name") == "TailRemote.zip" and a.get("state", "uploaded") == "uploaded"), None)
        sha = str((a or {}).get("digest") or "")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", sha):
            raise ValueError(f"{version} isn't ready on GitHub yet")
        sha = sha[7:]
        data = self._get(FILE % tag, BIG)
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError("the download is damaged")
        check(data, version)
        os.makedirs(self.dir, exist_ok=True)
        path = os.path.join(self.dir, "TailRemote.zip")
        with open(path + ".tmp", "wb") as f:
            f.write(data)
        os.replace(path + ".tmp", path)
        self.latest, self.path, self.sha = version, path, sha
        LOG.info("update: %s is ready to install", version)

    def look(self, now=False):
        """What to install, if anything. Asks GitHub only when it's time, or now."""
        with self.lock:
            c = self.settings()
            if (c["auto"] or now) and (now or time.time() >= self.next):
                try:
                    self._look()
                    self.why, self.next = "", time.time() + EVERY
                except Exception as e:
                    self.why, self.next = str(e)[:200] or type(e).__name__, time.time() + AGAIN
                    LOG.info("update: %s", self.why)
            out = {"auto": c["auto"], "version": self.version, "latest": self.latest, "why": self.why, "path": "", "sha": ""}
            worn = c["version"] == self.latest and c["tries"] >= TRIES
            if self.path and (now or (c["auto"] and not worn)):
                if shutil.disk_usage(self.folder).free < 2 * BIG:
                    out["why"] = "The Deck's storage is full"
                else:
                    out.update(path=self.path, sha=self.sha)
            return out

    def begin(self, version):
        """Counts a try, before Decky replaces the plugin."""
        c = self.settings()
        n = c["tries"] + 1 if c["version"] == version else 1
        self.save(version=version, tries=n)
        LOG.info("update: installing %s over %s, try %s", version, self.version, n)
