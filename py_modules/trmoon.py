"""Moonlight as the stream, with Sunshine on the PC. TailRemote's viewer isn't used then: the library entry's
launcher starts Moonlight with the arguments written here, and games still go through the helper on the PC."""
import configparser, json, logging, os, re, signal, subprocess, time, urllib.request
import xml.etree.ElementTree as ET

import trhelper

LOG = logging.getLogger("tailremote-panel")
APP = "com.moonlight_stream.Moonlight"
PORT = 47989        # Sunshine's plain port, for what it says about itself; everything else is Moonlight's business
WEB_PORT = 47990    # Sunshine's own page on the PC, where the PIN goes
DESKTOP, BIG = "Desktop", "Steam Big Picture"  # Sunshine's own entries, there from the start
CONF = ".var/app/com.moonlight_stream.Moonlight/config/Moonlight Game Streaming Project/Moonlight.conf"

AROUND = ("bwrap", "flatpak-bwrap", "flatpak", "bash", "sh")
SIZES = {1440: (2560, 1440), 1080: (1920, 1080), 800: (1280, 800), 720: (1280, 720), 540: (960, 540), 360: (640, 360)}


def info(host, timeout=1.5):
    """What Sunshine says about itself at that address: {id, name}, or None."""
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://{host}:{PORT}/serverinfo", timeout=timeout) as r:
            x = ET.fromstring(r.read(100_000))
    except (OSError, ValueError, ET.ParseError):
        return None
    i = (x.findtext("uniqueid") or "").strip()
    return {"id": i, "name": (x.findtext("hostname") or "").strip()} if i else None


def lan_address(peer):
    """The PC's own address on this network, when Tailscale reaches it there directly; else ""."""
    ip = str((peer or {}).get("CurAddr") or "").rsplit(":", 1)[0]
    return ip if trhelper.private_ip(ip) and not ip.startswith("100.") else ""


def find(name, lan):
    """(address, what Sunshine says, whether it's on this network) or None. The home network's address is better than
    Tailscale's for the same PC: larger packets, and nothing is encrypted twice."""
    far = info(name) if name else None
    ip = lan()  # asked after Tailscale was used: only then does it know the direct address
    near = info(ip, 1.0) if ip else None
    if near and far and near["id"] == far["id"]:
        return ip, near, True
    return (name, far, trhelper.private_ip(name) and not name.startswith("100.")) if far else None


def paired(home, uid):
    """Whether Moonlight here has that PC's certificate; None when its settings can't be read."""
    c = configparser.RawConfigParser(strict=False, delimiters=("=",))
    c.optionxform = str
    try:
        with open(os.path.join(home, CONF), encoding="utf-8", errors="replace") as f:
            c.read_file(f)
    except FileNotFoundError:
        return False
    except (OSError, configparser.Error) as e:
        LOG.info("moonlight: settings %s", e)
        return None
    if not c.has_section("hosts"):
        return False
    h = dict(c.items("hosts"))
    for k, v in h.items():
        n, _, what = k.partition("\\")
        if what == "uuid" and v.strip('"').lower() == uid.lower():
            return "CERTIFICATE" in h.get(n + "\\srvcert", "")
    return False


def is_oled(path="/sys/class/dmi/id/product_name"):
    """The OLED Deck's screen does 90 Hz, the LCD one's 60."""
    try:
        with open(path) as f:
            return f.read().strip() == "Galileo"
    except OSError:
        return False


def settings(limits, near, oled):
    """(width, height, FPS, kb/s) for this Deck. Automatic: its own screen, and as much bandwidth as a picture of that
    size can use on the home network, or a careful amount away from it."""
    w, h = SIZES.get(limits.get("height"), (1280, 800))
    fps = limits.get("fps") or (90 if oled else 60)
    kbps = {1440: 60_000, 1080: 45_000}.get(h, 30_000)
    if fps > 60:
        kbps = kbps * 4 // 3
    if fps <= 30:
        kbps = kbps * 2 // 3
    if not near:
        kbps = min(kbps, 15_000)
    return w, h, fps, limits["mbps"] * 1000 if limits.get("mbps") else kbps


def stream_args(host, app, limits, near, oled, smooth=False, numbers=False):
    w, h, fps, kbps = settings(limits, near, oled)
    on = lambda name, yes: f"--{name}" if yes else f"--no-{name}"
    a = ["stream", host, app, "--resolution", f"{w}x{h}", "--fps", str(fps), "--bitrate", str(kbps),
         "--display-mode", "fullscreen", "--audio-config", "stereo", "--video-codec", "auto", "--video-decoder", "auto",
         # Gaming Mode's compositor shows whole pictures anyway: waiting here as well only adds delay.
         on("vsync", smooth), on("frame-pacing", smooth), "--no-hdr", "--no-yuv444", "--no-game-optimization",
         "--no-audio-on-host", "--multi-controller", "--keep-awake", "--quit-after", on("performance-overlay", numbers)]
    # Tailscale's packets are 1280 bytes at most; larger ones would each be sent as two.
    return a if near else a + ["--packet-size", "1024"]


class Runner:
    """Moonlight as the launcher runs it. args: what the next start uses; now: a copy the launcher makes while it runs,
    so that a Moonlight opened by something else is never taken for this one."""
    def __init__(self, home, runtime):
        self.home = home
        self.args = os.path.join(home, ".config/tailremote/moonlight.args")
        self.log = os.path.join(home, ".local/state/tailremote/moonlight.log")
        self.now = os.path.join(runtime, "tailremote-moonlight.args")

    def write(self, args):
        """None: the launcher starts TailRemote again."""
        if args is None:
            if os.path.exists(self.args):
                os.unlink(self.args)
            return
        if any("\n" in a for a in args):
            raise ValueError("argument")
        os.makedirs(os.path.dirname(self.args), exist_ok=True)
        with open(self.args + ".new", "w") as f:
            f.write("".join(a + "\n" for a in args))
        os.replace(self.args + ".new", self.args)

    def running(self):
        """(process id, its arguments), or (0, [])."""
        try:
            with open(self.now) as f:
                want = f.read().splitlines()
        except OSError:
            return 0, []
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    a = [x.decode("utf-8", "replace") for x in f.read().split(b"\0")[:-1]]
            except OSError:
                continue
            # Moonlight itself, not the launcher's and the sandbox's programs around it, which end in the same words
            if want and a[-len(want):] == want and os.path.basename(a[0]) not in AROUND:
                return int(pid), want
        return 0, []

    def streaming(self):
        """Moonlight's log says that everything, the controllers last, is connected."""
        try:
            with open(self.log, encoding="utf-8", errors="replace") as f:
                t = f.read(2_000_000)
        except OSError:
            return False
        return "Starting input stream..." in t and "Input stream start failed" not in t

    def stop(self, wait=8.0):
        """Ends it as its own quit does, so that Sunshine is told. A second signal would cut that short."""
        pid, _ = self.running()
        if not pid:
            return False
        try:
            os.kill(pid, signal.SIGTERM)
            end = time.monotonic() + wait
            while time.monotonic() < end:
                if self.running()[0] != pid:
                    return True
                time.sleep(0.2)
            LOG.info("moonlight: it didn't end by itself")
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        return True


def volume(pct, env):
    """Moonlight's level on this Deck (PipeWire). Above 100% its peaks would be cut off."""
    out = subprocess.run(["pactl", "-f", "json", "list", "sink-inputs"], capture_output=True, env=env, timeout=5).stdout
    ids = [str(i["index"]) for i in json.loads(out or b"[]") if re.search("moonlight", json.dumps(i.get("properties") or {}), re.I)]
    for i in ids:
        subprocess.run(["pactl", "set-sink-input-volume", i, f"{max(0, min(100, int(pct)))}%"], env=env, timeout=5)
    return len(ids)
