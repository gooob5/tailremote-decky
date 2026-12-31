import asyncio, base64, collections, concurrent.futures, fcntl, glob, json, os, secrets, shutil, socket, struct, subprocess, threading, time, urllib.request
import re
import decky
import logging, logging.handlers

import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "py_modules"))
import trhelper, trmoon
LOG = logging.getLogger("tailremote-panel")
try:
    _h = logging.handlers.RotatingFileHandler(os.path.join(decky.DECKY_PLUGIN_LOG_DIR, "tailremote-panel.log"), maxBytes=1_000_000, backupCount=5)
    _h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    LOG.addHandler(_h)
    LOG.setLevel(logging.INFO)
except Exception:
    pass

# Texts name the host PC by this token; it's filled in with the host's name when shown or logged.
HOST_TOKEN = "@HOST"
_host_label = ""  # Steam's name for the host, from the frontend

def host_label():
    return _host_label or _host_cfg().get("label") or "your PC"

def fill(text):
    return str(text).replace(HOST_TOKEN, host_label())

class _HostName(logging.Filter):
    def filter(self, record):
        record.msg = fill(record.msg)
        return True

LOG.addFilter(_HostName())


class _RecLog(logging.Handler):
    """The latest log lines, waiting to go into the PC's recording of the stream."""
    def __init__(self):
        super().__init__()
        self.lines = collections.deque(maxlen=900)

    def emit(self, record):
        try:
            self.lines.append((int(record.created * 1000), record.getMessage()[:400]))
        except Exception:
            pass


REC_LOG = _RecLog()
LOG.addHandler(REC_LOG)


class _DeckJournal:
    """The Deck's own system warnings and network messages while a stream runs, for the recording. The Deck keeps
    them for about an hour only."""
    NET = ["_SYSTEMD_UNIT=%s.service" % u for u in ("NetworkManager", "wpa_supplicant", "iwd", "tailscaled")]
    LINE = re.compile(r"(\d+\.\d+) \S+ (.+?)(?:\[\d+\])?: (.*)")
    KERNEL = re.compile(r"wlan|wlo|wlp|rtw|ath1|cfg80211|mac80211|nvme|mmc|amdgpu|thrott|usb .*(disconnect|error)|hid|oom|hung|error|fail", re.I)
    TAIL = re.compile(r"linkchange|link change|rebind|derp-\d+.*(clos|connect|err)|no recent|timed? ?out|offline|unreachable|error", re.I)
    QUIET = re.compile(r"input-remapper|pam_systemd|Existing logind session|SEND_OBJECT_MESSAGE|Microsoft X-Box 360 pad", re.I)

    def __init__(self):
        self.procs, self.last = [], {}

    def start(self):
        self.stop()
        env = {k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH"}
        base = ["journalctl", "-f", "-q", "-o", "short-unix", "--since", "@%d" % (time.time() - 180)]
        for args in (["-p", "warning"], [x for u in self.NET for x in (u, "+")] + ["_TRANSPORT=kernel"]):
            try:
                p = subprocess.Popen(base + args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env, text=True, errors="replace")
            except OSError as e:
                LOG.info("journal: %s", e)
                return
            self.procs.append(p)
            threading.Thread(target=self._read, args=(p, args[0] != "-p"), daemon=True).start()

    def _read(self, p, net):
        for l in p.stdout:
            m = self.LINE.match(l)
            if not m or self.QUIET.search(l):
                continue
            who, text = m[2], m[3]
            if net and (who == "kernel" and not self.KERNEL.search(text) or who == "tailscaled" and not self.TAIL.search(text)):
                continue
            key, t = (who, re.sub(r"\d+", "#", text)[:80]), float(m[1])
            if 0 <= t - self.last.get(key, 0) < 5:
                continue  # the same again: once in 5 s is enough
            self.last[key] = t
            if len(self.last) > 500:
                self.last.clear()
            REC_LOG.lines.append((int(t * 1000), ("[sys]%s: %s" % (who, text))[:400]))

    def stop(self):
        for p in self.procs:
            try:
                p.terminate()
                p.wait(2)
            except Exception:
                pass
        self.procs, self.last = [], {}


DECK_JOURNAL = _DeckJournal()


def _first(pattern):
    for f in glob.glob(pattern):
        try:
            return int(open(f).read().split()[0])
        except Exception:
            pass
    return None


def _hwmon(name, item):
    for d in glob.glob("/sys/class/hwmon/hwmon*"):
        try:
            if open(d + "/name").read().strip() == name:
                return int(open(f"{d}/{item}").read())
        except Exception:
            pass
    return None


def _sensors():
    """This Deck's side of a stream problem: Wi-Fi, battery, heat, load."""
    o = {"cpu_c": _hwmon("k10temp", "temp1_input"), "gpu_c": _hwmon("amdgpu", "temp1_input"),
         "watt": _hwmon("amdgpu", "power1_average"), "gpu": _first("/sys/class/drm/card*/device/gpu_busy_percent"),
         "bat": _first("/sys/class/power_supply/BAT*/capacity"), "ac": _first("/sys/class/power_supply/AC*/online")}
    for k in ("cpu_c", "gpu_c"):
        o[k] = o[k] and o[k] // 1000
    o["watt"] = o["watt"] and round(o["watt"] / 1e6, 1)
    try:
        o["load"] = float(open("/proc/loadavg").read().split()[0])
        mem = dict(x.split(":") for x in open("/proc/meminfo").read().splitlines())
        o["mem_free_mb"] = int(mem["MemAvailable"].split()[0]) // 1024
    except Exception:
        pass
    try:
        dev = next(os.path.basename(os.path.dirname(d)) for d in glob.glob("/sys/class/net/*/wireless"))
        t = subprocess.run(["iw", "dev", dev, "link"], capture_output=True, text=True, timeout=2).stdout
        for k, rx in (("wifi_dbm", r"signal: (-?\d+)"), ("wifi_mhz", r"freq: (\d+)"), ("wifi_tx", r"tx bitrate: ([\d.]+)"), ("wifi_rx", r"rx bitrate: ([\d.]+)")):
            m = re.search(rx, t)
            if m:
                o[k] = float(m[1])
    except Exception:
        pass
    return o

def _ctx():
    import ssl
    for f in ("/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/certs/ca-certificates.crt", "/etc/ssl/cert.pem"):
        if os.path.exists(f):
            return ssl.create_default_context(cafile=f)
    return ssl.create_default_context()

STATE = os.path.join(decky.DECKY_USER_HOME, ".local/state/tailremote/dbg.port")
_port = None

def _candidate_ports():
    """TailRemote's browser debug port: the last one that answered, then the launcher's state file, then any browser
    started with --remote-debugging-port (DevToolsActivePort for port 0), Steam's own excluded. One at a time:
    looking through every process is only for when the known port doesn't answer."""
    known = _port
    if known:
        yield known
    for p in _find_ports():
        if p != known:
            yield p

def _args(cmdline):
    """A process's arguments. Chrome sometimes writes its own again as one text, with spaces between them."""
    args = [a.decode("utf-8", "replace") for a in cmdline.split(b"\0") if a]
    return re.split(r" (?=--)", args[0]) if len(args) == 1 else args

def _find_ports():
    ports, preferred = [], []
    try:
        ports.append(int(open(STATE).read().strip()))
    except Exception:
        pass
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                args = _args(f.read())
        except Exception:
            continue
        if not args or "steamwebhelper" in args[0] or any("steamwebhelper" in a for a in args[:2]):
            continue
        dbg = [a.split("=", 1)[1] for a in args if a.startswith("--remote-debugging-port=")]
        if not dbg:
            continue
        found = []
        if dbg[0].isdigit() and int(dbg[0]) > 0:
            found.append(int(dbg[0]))
        else:
            for ud in [a.split("=", 1)[1] for a in args if a.startswith("--user-data-dir=")]:
                try:
                    found.append(int(open(os.path.join(ud, "DevToolsActivePort")).readline().strip()))
                except Exception:
                    pass
        (preferred if any("tailremote" in a.lower() for a in args) else ports).extend(found)
    out = []
    for p in preferred + ports:
        if p and p != 8080 and p not in out:
            out.append(p)
    return out

def _pages():
    global _port
    for port in _candidate_ports():
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=1.5) as r:
                pages = [t for t in json.load(r) if t.get("type") == "page"]
            if _port != port:
                LOG.info("cdp: TailRemote browser on port %s", port)
                _port = port
            return pages
        except Exception:
            continue
    return []

def _find(pages, viewer):
    for t in pages:
        local = t.get("url", "").startswith("http://127.0.0.1")
        if viewer != local and t.get("webSocketDebuggerUrl"):
            return t
    return None

def _mask(msg, mask):
    m = int.from_bytes((mask * (len(msg) // 4 + 1))[:len(msg)], "big")
    return (int.from_bytes(msg, "big") ^ m).to_bytes(len(msg), "big") if msg else b""

def _ws_open(ws_url):
    """A connection to a page of the browser: (socket, what came after the greeting)."""
    hostport, path = ws_url.split("://", 1)[1].split("/", 1)
    host, port = hostport.rsplit(":", 1)
    s = socket.create_connection((host, int(port)), timeout=5)
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall((f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        data = b""
        while b"\r\n\r\n" not in data:
            d = s.recv(4096)
            if not d:
                raise OSError("closed")
            data += d
        head, data = data.split(b"\r\n\r\n", 1)
        if b" 101" not in head.split(b"\r\n", 1)[0]:
            raise OSError("no websocket upgrade")
        return s, data
    except BaseException:
        s.close()
        raise

def _ws_send(s, msg):
    n = len(msg)
    if n < 126:
        hdr = bytes([0x81, 0x80 | n])
    elif n < 65536:
        hdr = bytes([0x81, 0x80 | 126]) + struct.pack(">H", n)
    else:
        hdr = bytes([0x81, 0x80 | 127]) + struct.pack(">Q", n)
    mask = os.urandom(4)
    s.sendall(hdr + mask + _mask(msg, mask))

def _eval(ws_url, expr):
    s, data = _ws_open(ws_url)
    try:
        msg = json.dumps({"id": 1, "method": "Runtime.evaluate",
                          "params": {"expression": fill(expr), "returnByValue": True, "awaitPromise": True}}).encode()
        _ws_send(s, msg)

        def need(k):
            nonlocal data
            while len(data) < k:
                d = s.recv(65536)
                if not d:
                    raise OSError("closed")
                data += d

        while True:
            need(2)
            ln, off = data[1] & 0x7F, 2
            if ln == 126:
                need(4); ln, off = struct.unpack(">H", data[2:4])[0], 4
            elif ln == 127:
                need(10); ln, off = struct.unpack(">Q", data[2:10])[0], 10
            need(off + ln)
            op, payload, data = data[0] & 0x0F, data[off:off + ln], data[off + ln:]
            if op == 1:
                m = json.loads(payload)
                if m.get("id") == 1:
                    return m.get("result", {}).get("result", {}).get("value")
    finally:
        s.close()

# ---------- Steam Deck controller passthrough, as Remote Play ----------
# The Deck's controller reaches the PC as a Steam Deck controller (Steam Input layouts, gyro,
# trackpads, back buttons): its raw 64-byte reports are read here and handed to the stream page,
# which sends them on; the PC replays them on a virtual Steam Deck controller. The page's own
# gamepad copy of the controller is hidden meanwhile, so the PC doesn't get the input twice.
# While the raw controller is passed through, the Deck's own Steam Input layout still moves this
# Deck's pointer with the trackpads. That mouse input is dropped (the PC gets the trackpads from the
# controller itself); what's left is the touchscreen, which the viewer maps to the PC's screen.
# A trackpad press is also sent as a mouse click: right pad = left button, left pad = right button.
DECKPAD_JS = r"""(()=>{if(!window.trPanel||!trPanel.send)return 0;window.__trPadOn=1;
let st=document.getElementById('tr-padcss');if(!st){st=document.createElement('style');st.id='tr-padcss';st.textContent='#stage,#stage *{cursor:none!important}';document.head.appendChild(st)}
if(window.__trPad){window.__trPadUp();return 1}
const deck=p=>!!p&&(/28de/i.test(p.id)||/steam/i.test(p.id)),g=navigator.getGamepads.bind(navigator);
navigator.getGamepads=()=>[...g()].map(p=>window.__trPadOn&&deck(p)?null:p);
let pad=-1e9,drop=-1e9,clicks=0;const held=new Set();
const click=want=>{for(const [bit,button] of [[1,0],[2,2]])if((want^clicks)&bit)trPanel.send({type:'pointer',action:'button',button,down:!!(want&bit)});clicks=want};
const b=new Uint8Array(64);window.__trPad=h=>{for(let i=0;i<64;i++)b[i]=parseInt(h.substr(i*2,2),16);
if(b[10]&30)pad=performance.now();click((b[10]&4?1:0)|(b[10]&2?2:0));trPanel.send({type:'steamdeck',data:b});const q=window.__trHaptics;return q&&q.length?q.splice(0).map(h=>'TRH:'+h+';').join(''):''};
window.__trPadRelease=()=>click(0);window.__trPadTouch=()=>{pad=performance.now()};
const f=e=>{if(!window.__trPadOn||!e.isTrusted)return;const t=performance.now(),type=e.type,fromPad=t-pad<200||t-drop<80;
if(type==='pointerdown'||type==='pointerup'){e.stopImmediatePropagation();return}
if(type==='mouseup'&&held.delete(e.button))return;
if(fromPad){drop=t;e.stopImmediatePropagation();e.preventDefault();return}
if(type==='mousedown')held.add(e.button)};
for(const t of ['pointerrawupdate','pointermove','pointerdown','pointerup','mousemove','mousedown','mouseup','click','auxclick','wheel','contextmenu'])window.addEventListener(t,f,{capture:true,passive:false});
let up=false,shown='';window.__trPadUp=()=>{up=false;shown=''};
const tick=()=>{if(!window.__trPadOn)return;const c=!!(trPanel.status?trPanel.status():{connected:true}).connected;
up=c;
const gb=document.getElementById('gameButton');if(gb&&gb.getAttribute('aria-pressed')==='true')gb.click();
if(!c)return;const m=performance.getEntriesByType('resource').map(r=>(r.name.match(/\/api\/sessions\/([^\/?]+)/)||[])[1]).filter(Boolean).pop();
if(m&&m!==shown){shown=m;fetch('/api/sessions/'+m+'/stream',{method:'POST',headers:{'Content-Type':'application/json'},body:'{"showCursor":true}'}).catch(()=>{shown=''})}};
tick();setInterval(tick,1000);return 2})()"""
DECKPAD_OFF = "window.__trPad&&(window.__trPadRelease(),window.__trPadOn=0,document.getElementById('tr-padcss')?.remove(),window.trPanel&&trPanel.send({type:'steamdeck-off'}))"


_HAPTICS = [0]  # rumble and trackpad reports played on this Deck


def _feature(fd, data):
    """Send a 64-byte feature report to the Deck controller."""
    buf = bytearray(65)
    buf[1:1 + len(data)] = bytes(data)
    fcntl.ioctl(fd, 0xC0000000 | (65 << 16) | (0x48 << 8) | 0x06, buf)


def _query(fd, cmd):
    """A controller query (attributes, serial): the 64-byte reply in hex, "" when it can't be read."""
    try:
        for _ in range(3):
            _feature(fd, cmd)
            buf = bytearray(65)
            fcntl.ioctl(fd, 0xC0000000 | (65 << 16) | (0x48 << 8) | 0x07, buf)
            if buf[1] == cmd[0]:
                return bytes(buf[1:]).hex()
    except OSError:
        pass
    return ""


def _imu(fd, on):
    """The Deck sends zeros for the gyro until it's asked to: SDL's setting 48 (IMU mode),
    raw accelerometer and raw gyro."""
    try:
        _feature(fd, [0x87, 3, 48, 0x18 if on else 0, 0])
    except OSError as e:
        LOG.info("deckpad: gyro %s", e)


def _deck_hidraw():
    """The Deck controller's raw (vendor) interface: 28DE:1205, report descriptor 06 FF FF."""
    for d in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            ue = open(d + "/device/uevent").read().upper()
            desc = open(d + "/device/report_descriptor", "rb").read(3)
        except OSError:
            continue
        if "000028DE:00001205" in ue and desc == b"\x06\xff\xff":
            return "/dev/" + os.path.basename(d)
    return None

def _for_pc(r, menu, guide):
    """One report of the Deck's controls, as the PC may see it. The Steam and ... buttons are the Deck's:
    while one is held, or a menu of the Deck's is open, the PC gets a controller nobody touches."""
    if menu or r[9] & 0x20 or r[14] & 0x04:
        r = r[:8] + bytes(len(r) - 8)
    if guide:  # "Steam menu on the PC" in the plugin
        r = r[:9] + bytes([r[9] | 0x20]) + r[10:]
    return r


class _DeckPad:
    def __init__(self):
        self.stop = None

    def running(self):
        return self.stop is not None and not self.stop.is_set()

    def start(self, ws_url):
        import threading
        if self.running():
            return
        h = HOST.helper
        if not (h and h.info.get("controllers")):
            return  # nothing on the PC to take it; the pointer and the touchscreen work as they are
        dev = _deck_hidraw()
        if not dev or not os.access(dev, os.R_OK):
            LOG.info("deckpad: no readable Steam Deck controller (%s)", dev)
            return
        ids = []
        try:
            fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
            try:
                ids = [_query(fd, [0x83]), _query(fd, [0xae, 0x15, 0x01])]
            finally:
                os.close(fd)
        except OSError as e:
            LOG.info("deckpad: ids %s", e)
        # With a whole Deck controller on the PC, its Steam moves the pointer from the trackpads;
        # with an Xbox one the trackpads stay this Deck's mouse.
        whole = h.info.get("controllers") == "deck"
        if whole:
            _eval(ws_url, DECKPAD_JS)
        HOST.open_link()
        if len(ids) == 2 and all(re.fullmatch("[0-9a-f]{128}", str(x)) for x in ids):
            HOST.link.send(b"I", bytes.fromhex(ids[0] + ids[1]))
        self.stop = threading.Event()
        threading.Thread(target=self._run_link, args=(dev, ws_url, self.stop, HOST.link, whole), daemon=True).start()
        LOG.info("deckpad: this Deck's controls go to the helper on the PC, as %s", "a Steam Deck" if whole else "an Xbox controller")

    def end(self, ws_url=None):
        if not self.running():
            return
        self.stop.set()
        if ws_url:
            try:
                _eval(ws_url, DECKPAD_OFF)
            except Exception:
                pass
        LOG.info("deckpad: stopped")

    guide_until = 0.0
    deck_menu = False  # a menu of the Deck's own is open

    @classmethod
    def _run_link(cls, dev, ws_url, stop, link, whole):
        """The Deck's reports to the helper. Holding View + Menu ends the stream, as in the picker's hint."""
        import select
        page, touched, held, imu_at = None, 0.0, 0.0, 0.0
        try:
            fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
        except OSError as e:
            LOG.info("deckpad: open %s", e)
            stop.set()
            return

        def haptic(b):
            _feature(fd, b)
            _HAPTICS[0] += 1
            if _HAPTICS[0] == 1 or _HAPTICS[0] % 500 == 0:
                LOG.info("haptics: %d report(s) played (last 0x%02x)", _HAPTICS[0], b[0])
        link.on_haptic = haptic
        try:
            while not stop.is_set() and not link.stop.is_set():
                now = time.monotonic()
                if whole and now - imu_at > 3:
                    imu_at = now
                    _imu(fd, True)
                if not select.select([fd], [], [], 0.5)[0]:
                    continue
                r = os.read(fd, 64)
                if len(r) != 64 or r[:3] != b"\x01\x00\t":
                    continue
                link.send(b"D", _for_pc(r, cls.deck_menu, now < cls.guide_until))
                if r[9] & 0x50 == 0x50:
                    held = held or now
                    if now - held > 1.2:
                        held = now + 5
                        HOST.leave = True
                else:
                    held = 0.0
                if whole and r[10] & 30 and now - touched > 0.05:
                    touched = now
                    try:
                        if not page:
                            page = _ws_open(ws_url)[0]
                            page.settimeout(None)
                        _ws_send(page, b'{"id":1,"method":"Runtime.evaluate","params":{"expression":"window.__trPadTouch&&__trPadTouch()"}}')
                        page.setblocking(False)
                        try:
                            page.recv(65536)
                        except BlockingIOError:
                            pass
                        page.setblocking(True)
                    except Exception:
                        page = None
                        v = _find(_pages(), True)
                        if v:
                            ws_url = v["webSocketDebuggerUrl"]
        except OSError as e:
            LOG.info("deckpad: %s", e)
        finally:
            stop.set()
            link.on_haptic = None
            if whole:
                _imu(fd, False)
            os.close(fd)
            if page:
                page.close()

DECKPAD = _DeckPad()

# ---------- any other controller, as this Deck's Steam sees it ----------
# Steam on the Deck already knows how to read every kind of controller, and gives each one a virtual
# Xbox pad ("Microsoft X-Box 360 pad N", 28DE:11FF) with the player's Steam Input layout applied. Those
# pads are read here and handed to the stream page as ordinary gamepads; a game's rumble goes back the
# same way, and Steam plays it on the real controller. The browser's own view of the same controller
# (which only knows some makes) is hidden meanwhile, so nothing is sent twice. Which virtual pad belongs
# to which controller comes from Steam (pads(), from the frontend): Steam renumbers them as they are used.
_PAD_KEYS = {0x130: 0, 0x131: 1, 0x133: 2, 0x134: 3, 0x136: 4, 0x137: 5, 0x13a: 8, 0x13b: 9, 0x13d: 10, 0x13e: 11,
             0x220: 12, 0x221: 13, 0x222: 14, 0x223: 15, 0x13c: 16}  # evdev -> the browser's standard layout
_PAD_AXES = {0: 0, 1: 1, 3: 2, 4: 3, 2: 4, 5: 5}  # x y rx ry lt rt
_PAD_MODES = ("auto", "one", "two")

class _Pad:
    """One virtual pad of Steam's: its state as the browser's standard gamepad has it, and its motors."""
    def __init__(self, path):
        import threading
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        self.path, self.effect, self.lock = path, -1, threading.Lock()
        try:
            self.sync()
        except OSError:
            os.close(self.fd)
            raise

    def sync(self):
        """Everything as it is right now (when it's opened, and when the kernel dropped events)."""
        keys = bytearray(96)
        fcntl.ioctl(self.fd, 0x80604518, keys)
        self.bits = sum(1 << b for k, b in _PAD_KEYS.items() if keys[k >> 3] >> (k & 7) & 1)
        self.axes, self.hat = [0] * 6, [0, 0]
        for c in (*_PAD_AXES, 16, 17):
            a = bytearray(24)
            fcntl.ioctl(self.fd, 0x80184540 + c, a)
            self.event(3, c, struct.unpack_from("<i", a)[0])

    def event(self, kind, code, v):
        if kind == 1 and code in _PAD_KEYS:
            b = 1 << _PAD_KEYS[code]
            self.bits = self.bits | b if v else self.bits & ~b
        elif kind == 3 and code in _PAD_AXES:
            self.axes[_PAD_AXES[code]] = v
        elif kind == 3 and code in (16, 17):
            self.hat[code - 16] = v

    def read(self):
        """Take in what is waiting: every state with other buttons than the one before, and the newest.
        OSError when the pad is gone."""
        out, was = [], self.state()
        while True:
            try:
                d = os.read(self.fd, 24 * 64)
            except BlockingIOError:
                now = self.state()
                return out if out and out[-1] == now else [*out, now]
            if not d:
                raise OSError("gone")
            for _, _, kind, code, v in struct.iter_unpack("<qqHHi", d):
                if kind == 0 and code == 3:
                    self.sync()
                elif kind == 0:
                    now = self.state()
                    if now[0] != was[0]:
                        out.append(now)
                    was = now
                else:
                    self.event(kind, code, v)

    def state(self):
        x, y = self.hat
        lt, rt = self.axes[4:]
        b = self.bits | (y < 0) << 12 | (y > 0) << 13 | (x < 0) << 14 | (x > 0) << 15 | (lt > 30) << 6 | (rt > 30) << 7
        return (int(b), *self.axes)

    def used(self):
        return bool(self.bits or self.hat[0] or self.hat[1] or max(self.axes[4:]) > 60 or max(map(abs, self.axes[:4])) > 12000)

    def rumble(self, strong, weak, ms):
        with self.lock:
            if self.fd < 0 or (self.effect < 0 and not (strong or weak)):
                return
            if strong or weak:
                e = bytearray(struct.pack("<HhHHHHH2xHH28x", 0x50, self.effect, 0, 0, 0, min(ms, 0x7fff), 0, strong, weak))
                fcntl.ioctl(self.fd, 0x40304580, e)
                self.effect = struct.unpack_from("<h", e, 2)[0]
            os.write(self.fd, struct.pack("<qqHHi", 0, 0, 0x15, self.effect, 1 if strong or weak else 0))

    def close(self):
        try:
            self.rumble(0, 0, 0)
        except OSError:
            pass
        with self.lock:
            os.close(self.fd)
            self.fd = -1

PAD_FILE = os.path.join(decky.DECKY_USER_HOME, ".local/share/Steam/config/virtualgamepadinfo.txt")

def _steam_pads():
    """Steam's virtual pads: {number: input device}."""
    out = {}
    for d in glob.glob("/sys/class/input/event*/device"):
        try:
            with open(d + "/name") as f:
                m = re.fullmatch(r"Microsoft X-Box 360 pad (\d+)", f.read().strip())
            if m:
                with open(d + "/id/vendor") as f:
                    if f.read().strip() == "28de":
                        out[int(m[1])] = "/dev/input/" + d.split("/")[-2]
        except OSError:
            continue
    return out

def _pad_file(text):
    """Whose each virtual pad is: Steam writes this for the games, the moment it renumbers. (The list its
    own pages have is late, and stays wrong at times.) The Deck's own pad is left out."""
    out = []
    for n, body in re.findall(r"^\[slot (\d+)\]\n(.*?)(?=^\[slot |\Z)", text, re.S | re.M):
        v = dict(l.split("=", 1) for l in body.splitlines() if "=" in l)
        try:
            vid, pid = int(v["VID"], 16), int(v["PID"], 16)
        except (KeyError, ValueError):
            continue
        if (vid, pid) != (0x28de, 0x1205):
            out.append({"n": int(n), "key": v.get("handle") or f"{vid:x}:{pid:x}:{n}", "vid": vid, "pid": pid,
                        "id": "%04x%04x" % (vid, pid), "name": v.get("name") or "Controller"})
    return out

PAD_SETTLE = 0.05  # Steam renumbers its pads at a controller's first press, and its file says so about then

class _Pads:
    def __init__(self):
        # From the frontend, for when Steam's file isn't there: [{i: controller, n: virtual pad, id, name}]
        self.stop, self.want = None, []
        self.file, self.devs, self.looked, self.now, self.ids = None, {}, 0.0, [], {}
        self.rumbles = 0
        self.open = {}
        # Controllers touched during this stream. One that's only switched on isn't a player: the first
        # one used is, as Steam itself has it.
        self.used = set()

    def running(self):
        return self.stop is not None and not self.stop.is_set()

    def rumble(self, i, strong, weak, ms):
        """A game's rumble for one of them, from the helper."""
        p = self.open.get(i)
        if p:
            p.rumble(strong, weak, ms)
            if strong or weak:
                self.rumbles += 1
                if self.rumbles == 1 or self.rumbles % 500 == 0:
                    LOG.info("pads: %d rumble(s) played", self.rumbles)

    def wanted(self, again=False):
        """The controllers there are now, each with a number that stays its own, and its input device."""
        try:
            t = os.stat(PAD_FILE).st_mtime_ns
        except OSError:
            t = None
        m = time.monotonic()
        if t == self.file and not again and m - self.looked < 0.25:
            return self.now
        self.looked, self.devs = m, _steam_pads()
        try:
            with open(PAD_FILE) as f:
                text = f.read()
            if not text:
                return self.now  # just being written
            have = _pad_file(text)
        except (OSError, ValueError):
            have = [{**w, "key": str(w["i"])} for w in self.want]
        self.file = t
        have = [w for w in have if w["n"] in self.devs]  # one that's gone can stay in the file
        keys = {w["key"] for w in have}
        self.ids = {k: i for k, i in self.ids.items() if k in keys}
        for w in have:
            if w["key"] not in self.ids:
                self.ids[w["key"]] = next(i for i in range(16) if i not in self.ids.values())
        now = [{**w, "i": self.ids[w["key"]], "dev": self.devs[w["n"]]} for w in have]
        if [(w["key"], w["n"]) for w in now] != [(w["key"], w["n"]) for w in self.now]:
            LOG.info("pads: %s", ", ".join(f"{w['i']}: {w['name']} {w['id']} (Steam's pad {w['n']})" for w in now) or "no other controller")
        self.now = now
        return now

    def start(self, ws_url):
        import threading
        if self.running():
            return
        if not (HOST.helper and HOST.helper.info.get("controllers")):
            return
        self.used = set()
        self.stop = threading.Event()
        threading.Thread(target=self._run_link, args=(HOST.open_link(), self.stop), daemon=True).start()

    def _run_link(self, link, stop):
        """The controllers to the helper on the PC, for as long as its connection is wanted."""
        while not stop.is_set() and not link.stop.is_set():
            if not link.up.wait(0.5):
                continue
            try:
                self._stream(stop, link)
            except Exception as e:
                LOG.info("pads: %s; again", e)
            stop.wait(0.3)
        stop.set()

    def end(self):
        if self.running():
            self.stop.set()

    def _stream(self, stop, link):
        """Until the connection ends: Steam's virtual pads to the helper."""
        import select
        self.open = {}
        pads, told, look = self.open, None, 0.0
        sent = {}
        waiting = {}  # controller: [since, its states]: a first press, until it's certain whose it is
        sure = set()  # controllers Steam has just renumbered: no need to wait again
        later = {}    # controller: when such a press ends

        there = set()

        def put(i, st):
            there.add(i)
            link.send(b"P", trhelper.pad_message(i, st))

        def tell_list(have, mode):
            for i in there - set(have):
                link.send(b"X", bytes([i]))
            there.intersection_update(have)
            link.send(b"M", bytes([_PAD_MODES.index(mode)]))
            for i in have:
                if i not in there:
                    put(i, (0, 0, 0, 0, 0, 0, 0))

        def use(want, i):
            self.used.add((i, want[i]["id"]))
            LOG.info("pads: %s is in use", want[i]["name"])

        def announce(want):
            """Tell the page which controllers there are, when that changed."""
            nonlocal told
            here = [i for i in want if i in pads or (told and i in told[0])]
            have = [i for i in here if (i, want[i]["id"]) in self.used]
            tell = (have, _pad_players())
            if tell != told:
                told = tell
                tell_list(*tell)

        try:
            while not stop.is_set() and link.up.is_set():
                now = time.monotonic()
                want = {w["i"]: w for w in self.wanted()}
                moved = {}
                for i in [i for i, p in pads.items() if i not in want or (p.n, p.path) != (want[i]["n"], want[i]["dev"])]:
                    p = pads.pop(i)
                    p.close()
                    later.pop(i, None)
                    if i in waiting:
                        moved[p.n] = waiting.pop(i)
                    sent.pop(i, None)
                    sure.discard(i)
                    if i in want:
                        sure.add(i)
                        put(i, (0, 0, 0, 0, 0, 0, 0))  # renumbered: nothing stays held meanwhile
                        look = 0
                for i, w in want.items():
                    if w["n"] in moved and (i, w["id"]) not in self.used:
                        waiting[i] = [0, moved[w["n"]][1]]  # that press was this controller's
                if set(want) - set(pads) and now - look > 0.1:
                    look = now
                    for i in set(want) - set(pads):
                        dev = want[i]["dev"]
                        try:
                            pads[i] = _Pad(dev)
                            pads[i].n = want[i]["n"]
                        except OSError as e:
                            LOG.info("pads: %s: %s", dev, e)
                self.used = {u for u in self.used if u[0] in want and want[u[0]]["id"] == u[1]}
                for i, p in pads.items():
                    if (i, want[i]["id"]) not in self.used and p.used():
                        waiting.setdefault(i, [0 if i in sure else now, [p.state()]])
                for i in [i for i, (t, _) in waiting.items() if now - t > PAD_SETTLE and i in pads]:
                    use(want, i)
                announce(want)
                for i in [i for i in waiting if i in told[0]]:
                    states, now_on = waiting.pop(i)[1], pads[i].state()
                    press = now_on if now_on[0] else next((st for st in reversed(states) if st[0]), None)
                    if press:
                        # Steam keeps a part of a first press to itself, and it can be over already:
                        # it lasts long enough for a game to see it.
                        put(i, press)
                        later[i] = now + 0.06
                if not pads:
                    stop.wait(0.2)
                    continue
                # The rumble comes back with the answers, so the page is asked at least every 15 ms.
                ready = select.select([p.fd for p in pads.values()], [], [], 0.015)[0]
                for i, p in list(pads.items()):
                    states = [p.state()]
                    if p.fd in ready:
                        try:
                            states = p.read()
                        except OSError:
                            pads.pop(i).close()
                            self.looked = 0.0
                            for x in (sent, waiting, later):
                                x.pop(i, None)
                            put(i, (0, 0, 0, 0, 0, 0, 0))
                            continue
                    if i not in told[0]:
                        if i in waiting:
                            waiting[i][1] += states[:8]
                        elif any(st[0] for st in states):
                            waiting[i] = [0 if i in sure else now, states]
                        continue
                    if later.get(i, 0) > now:
                        if not states[-1][0]:
                            continue
                    else:
                        later.pop(i, None)
                    for st in states:
                        if st != sent.get(i) or not ready:
                            sent[i] = st
                            put(i, st)
                if ready:
                    time.sleep(0.002)  # at most 500 a second, the newest state each time
        finally:
            for p in pads.values():
                p.close()
            if link.up.is_set():
                try:
                    tell_list([], "auto")
                except OSError:
                    pass

PADS = _Pads()

def _pad_players():
    """Whose the first player is when the Deck's own controls and another controller are both there."""
    global _pad_mode
    if _pad_mode is None:
        m = _host_cfg().get("pad_players")
        _pad_mode = m if m in _PAD_MODES else "auto"
    return _pad_mode

_pad_mode = None


# The Deck's stream limits go with the picker's link, so they hold from the first frame.
LIMITS = """(() => { if (typeof items === 'undefined') return false; for (const x of items) if (x.url) {
 x.url = x.url.replace(/([?&])limits=[^&]*&?/, '$1').replace(/[?&]$/, ''); x.url += (x.url.includes('?') ? '&' : '?') + 'limits=%s'; }
 return true; })()"""

def _limits():
    """The saved stream limits (0 = Automatic), as TailRemote's viewer accepts them."""
    s = _host_cfg().get("stream")
    s = s if isinstance(s, dict) else {}
    ok = {"fps": (30, 60, 90) if _moon_on() else (30, 60), "mbps": range(1, 51), "height": (360, 540, 720, 800, 1080, 1440)}
    return {k: s[k] if type(s.get(k)) is int and s[k] in v else 0 for k, v in ok.items()}

async def _send_limits(ws):
    v = _limits()
    return await asyncio.to_thread(_eval, ws, LIMITS % f"{v['fps']},{v['mbps']},{v['height']}")

# Chooses the PC in the picker's list: by its Tailscale address when that's known, else by the name it shows.
# %s: the address, and whether to open Big Picture's entry.
PICK = """(() => { if (typeof items === 'undefined' || typeof go !== 'function') return false;
 const dns = %s, tag = %s ? '#bp' : ''; let i = dns ? items.findIndex((x) => x.key === dns + tag) : -1;
 if (!dns) i = items.findIndex((x) => x.url && String(x.key).endsWith('#bp') === !!tag &&
  String(x.title || '').trim().toLowerCase().startsWith('@HOST'.toLowerCase()));
 if (i < 0) return false; sel = i; go(); return true; })()"""

# Big Picture's entry without steam=1: the PC's Steam stays as it is, the stream keeps
# mode=game&res=deck (a display at the Deck's size and refresh rate).
PICK_GAME = """(() => { if (typeof items === 'undefined' || typeof go !== 'function') return false;
 const dns = %s, bp = (x) => String(x.key || '').endsWith('#bp');
 let i = dns ? items.findIndex((x) => x.key === dns + '#bp') : items.findIndex((x) => bp(x) && String(x.key || '').toLowerCase().startsWith('@HOST'.toLowerCase()));
 if (i < 0 && !dns) i = items.findIndex(bp); if (i < 0) return false;
 const it = items[i]; it.url = it.url.replace(/([?&])steam=[^&]*&?/, '$1').replace(/[?&]$/, '');
 sel = i; go(); return true; })()"""

# Where the picked entry leads, and what a page that isn't the viewer yet looks like (no query: it can hold a token).
PICKED_URL = """(() => { const it = typeof items === 'undefined' ? null : items[sel]; if (!it || !it.url) return '';
 return it.url + (rparam ? (it.url.includes('?') ? '&' : '?') + rparam + '=' + encodeURIComponent(location.origin + '/') : ''); })()"""
PAGE_STATE = """JSON.stringify([location.origin, document.readyState, document.title.slice(0, 60), !!window.trPanel,
 ((document.getElementById('main-message') || document.getElementById('connectionSub') || {}).innerText || '').slice(0, 160),
 (((typeof loadTimeDataRaw === 'undefined' ? {} : loadTimeDataRaw) || {}).errorCode || '')])"""

class _Arrival:
    """After the pick: makes sure the page really gets from the picker to the viewer. A page load can
    die on the way (Chrome drops loads when a network changes) and nothing on the page tries again."""
    def __init__(self, url=""):
        self.url, self.stage, self.since, self.tries, self.done = url, None, time.monotonic(), 0, False

    async def check(self, p, v, st):
        if self.done or not (p or v):
            return
        if v and st.get("connected"):
            self.done = True
            if self.tries:
                LOG.info("arrive: connected after %s more tries", self.tries)
            return
        stage = ("viewer" if "connected" in st else "blank") if v else "picker"
        if stage != self.stage:
            self.stage, self.since = stage, time.monotonic()
        # Loading takes about a second; connecting has the viewer's own retries, so it gets far longer.
        wait = (45 if stage == "viewer" else 7) + 5 * min(self.tries, 4)
        if time.monotonic() - self.since < wait:
            return
        ws = (v or p)["webSocketDebuggerUrl"]
        try:
            state = await asyncio.to_thread(_eval, ws, PAGE_STATE)
        except Exception as e:
            state = f"no answer: {e}"
        self.tries, self.since = self.tries + 1, time.monotonic()
        LOG.info("arrive: still at the %s page after %s s, loading again (%s): %s", stage, wait, self.tries, state)
        try:
            js = f"(setTimeout(() => {{ location.href = {json.dumps(self.url)}; }}, 0), 1)" if self.url and stage != "viewer" \
                else "(setTimeout(() => location.reload(), 0), 1)"
            await asyncio.to_thread(_eval, ws, js)
        except Exception as e:
            LOG.info("arrive: %s", e)

async def _picked_url(ws):
    try:
        return str(await asyncio.to_thread(_eval, ws, PICKED_URL) or "")
    except Exception:
        return ""  # the page is already on its way

SHORTCUT = 0  # the TailRemote shortcut's app id on this Deck, from the frontend (host())
BACKUP = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "shortcut-art")

def _grid_dirs():
    out = []
    for g in glob.glob(os.path.join(decky.DECKY_USER_HOME, ".local/share/Steam/userdata/*/config/grid")) + \
             glob.glob(os.path.join(decky.DECKY_USER_HOME, ".steam/steam/userdata/*/config/grid")):
        r = os.path.realpath(g)
        if r not in [os.path.realpath(x) for x in out]:
            out.append(g)
    return out

def _vdf(b, i=0):
    out = {}
    while i < len(b):
        t = b[i]; i += 1
        if t == 8:
            return out, i
        j = b.index(0, i); k = b[i:j].decode("utf-8", "replace"); i = j + 1
        if t == 0:
            out[k], i = _vdf(b, i)
        elif t == 1:
            j = b.index(0, i); out[k] = b[i:j].decode("utf-8", "replace"); i = j + 1
        elif t == 2:
            out[k] = struct.unpack("<i", b[i:i + 4])[0]; i += 4
        elif t == 7:
            i += 8
        else:
            raise ValueError(f"vdf type {t}")
    return out, i

def _shortcut_icon():
    """The shortcut's own icon path from shortcuts.vdf, or None if it can't be read."""
    for f in glob.glob(os.path.join(decky.DECKY_USER_HOME, ".local/share/Steam/userdata/*/config/shortcuts.vdf")):
        try:
            data, _ = _vdf(open(f, "rb").read())
            for e in (data.get("shortcuts") or {}).values():
                low = {k.lower(): v for k, v in e.items()}
                if isinstance(low.get("appid"), int) and low["appid"] & 0xFFFFFFFF == SHORTCUT:
                    return str(low.get("icon", ""))
        except Exception as e:
            LOG.info("art: shortcuts.vdf %s", e)
    return None

# "Starting launch..." cover drawn over TailRemote's pages, like Steam's own launch screen.
COVER = r"""(a)=>{const d=document.createElement('div');d.id='tr-launch';
d.style.cssText='position:fixed;inset:0;z-index:2147483647;background:#0e141b center/cover no-repeat;display:flex;align-items:center;justify-content:center;font-family:"Motiva Sans","Noto Sans",Arial,sans-serif;color:#fff;transition:opacity .5s';
if(a.hero)d.style.backgroundImage='url('+a.hero+')';
d.innerHTML='<div style="position:absolute;inset:0;background:rgba(10,16,24,.5)"></div><div style="position:relative;display:flex;flex-direction:column;align-items:center;width:100%;margin-top:4vh"><img id=trl style="max-width:34%;max-height:24vh;object-fit:contain"><div id=trn style="font-size:44px;font-weight:700;letter-spacing:1px"></div><div style="width:72%;height:2px;background:rgba(255,255,255,.6);margin:5vh 0 9vh"></div><div style="display:flex;align-items:center;gap:14px;font-size:22px;font-weight:500;text-shadow:0 1px 3px #000"><div class=trs></div><span id=trt>Starting launch...</span></div><div id=trbar style="display:none;width:40%;height:6px;margin-top:3vh;background:rgba(255,255,255,.25);border-radius:3px"><div id=trfill style="height:100%;width:0;background:#1a9fff;border-radius:3px"></div></div></div><style>.trs{width:20px;height:20px;border-radius:50%;border:3px dotted #fff;animation:trsp 1.1s linear infinite}@keyframes trsp{to{transform:rotate(360deg)}}</style>';
const i=d.querySelector('#trl');if(a.logo){i.src=a.logo}else{i.remove();d.querySelector('#trn').textContent=a.name||''}
(document.body||document.documentElement).appendChild(d);return 2}"""
UNCOVER = "(()=>{const d=document.getElementById('tr-launch');if(d){d.style.opacity='0';setTimeout(()=>d.remove(),600)}const v=document.getElementById('screen');if(v)v.volume=window.__trb&&window.__trb.c.state==='running'?0:1;return 1})()"
UNCOVER_QUIET = "(()=>{const d=document.getElementById('tr-launch');if(d){d.style.opacity='0';setTimeout(()=>d.remove(),600)}return 1})()"
# Big Picture's start-up sound plays while the cover is up: keep the stream quiet until then.
MUTE = "(()=>{const v=document.getElementById('screen');if(v)v.volume=0;return 1})()"
SETTEXT = "(()=>{const t=document.getElementById('trt');if(t)t.textContent=%s;const p=%d,b=document.getElementById('trbar'),f=document.getElementById('trfill');if(b){b.style.display=p<0?'none':'block';if(f)f.style.width=Math.max(0,p)+'%%'}return 1})()"
BANNER = "(()=>{let b=document.getElementById('tr-banner');if(!b){b=document.createElement('div');b.id='tr-banner';b.style.cssText='position:fixed;left:50%%;top:16px;transform:translateX(-50%%);z-index:2147483647;background:rgba(14,20,27,.92);color:#fff;font:500 18px Motiva Sans,Arial,sans-serif;padding:12px 18px;border-radius:6px;max-width:80%%;text-align:center;pointer-events:none';document.body.appendChild(b);setTimeout(()=>b.remove(),20000)}b.textContent=%s;return 1})()"
# The PC's mix can be quieter than Steam Remote Play's: the PC boosts the stream's sound by the
# gain the quick menu sets, before encoding, so the Deck adds no delay. Drops any old
# in-page boost and restores the page's volume.
GAIN = "(()=>{const t=window.__trg;if(t){try{t.c.close()}catch(e){}window.__trg=null}const v=document.getElementById('screen');if(v)v.volume=1;if(window.trPanel&&trPanel.setGain)trPanel.setGain(%s);return 'ok'})()"
# Remote Play parity: keep the PC's launch steps (Steam's console log), busy and lock notices,
# and a copy of the stream's WebRTC stats, as the viewer gets them.
TASKHOOK = r"""window.__trExitHook||(window.__trExitHook=1,window.addEventListener('beforeunload',()=>{if(!window.__trKeep&&window.trPanel&&trPanel.status().app)trPanel.closeGame()})),window.__trTaskHook2?1:(window.__trTaskHook2=1,window.addEventListener('tailremote-game-state',e=>{const d=e.detail||{};if(d.state==='task')window.__trTask=d;else if(d.state==='busy')window.__trBusy=d;else if(d.state==='steam')window.__trSteam=d;else if(['not-installed','downloading','installed','shaders','launching','not-started'].includes(d.state))window.__trGS=d}),
(()=>{const P=RTCPeerConnection.prototype,g=P.getStats;if(P.__trWrap)return;P.__trWrap=1;P.getStats=function(...a){const r=g.apply(this,a);if(!a.length&&r&&r.then)r.then(x=>{const o={t:Date.now()};x.forEach(v=>{if(v.type==='inbound-rtp'&&v.kind==='video')o.v=v;else if(v.type==='inbound-rtp'&&v.kind==='audio')o.a=v;else if(v.type==='candidate-pair'&&v.nominated&&v.state==='succeeded')o.p=v;else if(v.type==='codec')(o.c=o.c||{})[v.id]=v.mimeType});window.__trStatsPrev=window.__trStats;window.__trStats=o}).catch(()=>{});return r}})(),
// Every picture this Deck's screen really showed: what arrives can be more than that, or come in bursts.
(()=>{const v=document.getElementById('screen');if(!v||!v.requestVideoFrameCallback)return;const q=window.__trShown=[],f=now=>{q.push(now);if(q.length>600)q.splice(0,300);v.requestVideoFrameCallback(f)};v.requestVideoFrameCallback(f)})(),2)"""
STATUS = "window.trPanel ? Object.assign(trPanel.status(), {task: window.__trTask || null, busy: window.__trBusy || null, prompt: window.__trPrompt || null, steam: window.__trSteam || null, gs2: window.__trGS || null, canAnswer: !!trPanel.send}) : null"
def _launch_id(appid, art):
    """the PC's id for the game: a non-Steam game is launched by its 64-bit game id; the Deck's own
    non-Steam entry uses the PC's game of the same name (art['target'])."""
    t = str(art.get("target") or "")
    if t.startswith("n") and t[1:].isdigit():
        return t[1:]  # an app the PC starts itself (native-apps on the PC)
    if t.isdigit():
        return str(int(t) << 32 | 0x02000000)
    return str(int(appid) << 32 | 0x02000000) if art.get("shortcut") else appid


FRESH = "window.__trTask = null, window.__trBusy = null, window.__trPrompt = null, window.__trSteam = null, window.__trGS = null"
# Steam's question on the PC, with its details (EULAs, launch options), from a host with trsteam.py.
PROMPTHOOK = "window.__trPromptHook?1:(window.__trPromptHook=1,window.addEventListener('tailremote-game-state',e=>{const d=e.detail||{};if(d.state==='prompt')window.__trPrompt=d}),2)"
# Questions the Steam Deck answers in its own Remote Play dialogs; others show the PC's screen.
VERSION = "1.25.0"
NATIVE = ("ShowEula", "ShowLaunchOption", "SynchronizingCloud")
# A question Steam on the PC is waiting on: fades after 7 s, as it lies over the top of the question.
ASK = "(()=>{let b=document.getElementById('tr-ask');if(!b){b=document.createElement('div');b.id='tr-ask';b.style.cssText='position:fixed;left:50%%;top:14px;transform:translateX(-50%%);z-index:2147483647;background:rgba(14,20,27,.94);color:#fff;font:500 17px Motiva Sans,Arial,sans-serif;padding:12px 18px;border-radius:6px;max-width:84%%;text-align:center;pointer-events:none;box-shadow:0 4px 18px rgba(0,0,0,.5);border-left:4px solid #1a9fff';document.body.appendChild(b)}b.textContent=%s;b.style.transition='opacity .6s';b.style.opacity=1;clearTimeout(b.__t);b.__t=setTimeout(()=>{b.style.opacity=0},7000);return 1})()"
ASKOFF = "(()=>{const b=document.getElementById('tr-ask');if(b)b.remove();return 1})()"
# Steam's own launch-step wording (Deck steamui LaunchApp_Action_*).
STEPS = {"UpdatingAppInfo": "Checking configuration", "ShowEula": "Showing EULA", "DownloadingDepots": "Downloading content",
         "DownloadingWorkshop": "Downloading workshop", "UpdatingDRM": "Updating executable", "GettingLegacyKey": "Updating product key",
         "RunningInstallScript": "Running install script",  # ProcessingInstallScript passes on every launch; Steam shows nothing for it
         "CheckShaderDepotManifest": "Checking shaders", "SynchronizingControllerConfig": "Syncing controller settings",
         "SynchronizingControllerConfiguration": "Syncing controller settings", "ShowInterstitials": "Steam on @HOST is showing a notice",
         "Completed": "Starting the game",
         "ConnectingToSteam": "Connecting to Steam", "SynchronizingCloud": "Synchronizing cloud", "VerifyingFiles": "Verifying executable",
         "CreatingProcess": "Launching executable", "WaitingGameWindow": "Launching executable", "DelayLaunch": "Delaying launch",
         "ProcessingShaderCache": "Processing Vulkan shaders"}
def _gb(n):
    return f"{n / 1e9:.1f} GB" if n >= 1e8 else f"{n / 1e6:.0f} MB"
def _steam_text(ss, name):
    """Text for Steam's own view of the launch on the PC (trsteam.py status), or None when there's
    nothing beyond the launch step to say. Display status: 1 launching, 4 running, 11 ready (seen);
    the rest from Steam's client list."""
    ds = ss.get("ds")
    dl = ss.get("dl") if isinstance(ss.get("dl"), dict) else {}
    done = dl.get("bytes_downloaded") or dl.get("bytes_processed") or 0
    total = dl.get("bytes_to_download") or dl.get("bytes_to_process") or 0
    try:
        done, total = float(done), float(total)
    except Exception:
        done, total = 0.0, 0.0
    pct = int(done * 100 / total) if total else -1
    size = f" ({_gb(done)} of {_gb(total)})" if total else ""
    if ds in (6, 20):
        return (f"Updating {name} on @HOST... {pct}%{size}" if pct >= 0 else f"Updating {name} on @HOST..."), pct
    if ds in (7, 24, 3):
        return (f"Downloading {name} on @HOST... {pct}%{size}" if pct >= 0 else f"Downloading {name} on @HOST..."), pct
    if ds in (18, 22):
        return f"The update for {name} is paused on @HOST", pct
    if ds in (19, 23):
        return f"The update for {name} is queued on @HOST, behind other downloads", -1
    if ds == 5:
        return "Verifying files on @HOST...", -1
    if ds == 8:
        return "Syncing cloud saves on @HOST...", -1
    return None
def _ask_text(task, name):
    if task == "HostLocked":
        return "@HOST is locked. Unlock it on screen to keep going."
    if task == "ShowEula":
        return f"{name} has a license agreement (EULA) on @HOST. Accept it on screen to start the game."
    if task == "ShowLaunchOption":
        return "Select Launch Option on screen to start the game."
    if task in ("SynchronizingCloud", "ShowCloudConflict"):
        return "Cloud Conflict: pick which save to keep on screen."
    return "Steam on @HOST is waiting on you. Answer it on screen, and the game starts after."
# Connection lost / reconnecting, in Steam's look (the viewer's own card, restyled).
RESKIN = r"""document.getElementById('tr-reskin')?1:(()=>{const s=document.createElement('style');s.id='tr-reskin';
s.textContent='body:has(#tr-launch) #connection,body:has(#tr-launch) #tr-banner,body:has(#tr-launch) #tr-ask,body:has(#tr-ask) #tr-banner,body:has(#connection:not([hidden])) #tr-banner{display:none!important}#connection{background:rgba(10,14,20,.72)!important;backdrop-filter:none!important}#connection .connectionCard{background:#23262e!important;border-radius:4px!important;box-shadow:0 8px 32px rgba(0,0,0,.6)!important;font-family:"Motiva Sans",Arial,sans-serif!important;color:#dcdedf!important;min-width:420px}#connection .connectionBrand,#copyForAI,#dataSaverButton,#fallbackH264Button,#addVirtualButton,#switchDirection,#keepDirection{display:none!important}#connection button{background:#3d4450!important;color:#fff!important;border:0!important;border-radius:2px!important;padding:10px 22px!important;font:500 15px Motiva Sans,Arial,sans-serif!important}#connection button:focus,#connection button:hover{background:#1a9fff!important}#trExitBtn{margin-left:10px}';
(document.head||document.documentElement).appendChild(s);
let live=false,lostAt=0,tm=0;
const fix=()=>{const c=document.getElementById('connection'),t=document.getElementById('connectionTitle');if(!c||!t)return;
 const st=window.trPanel?trPanel.status():{};if(st.connected&&c.hidden){live=true;lostAt=0;clearInterval(tm);tm=0;return}
 if(c.hidden||!live)return;
 const failed=c.classList.contains('failed');
 const want=failed?'Lost connection to @HOST':'Reconnecting to @HOST...';if(t.textContent!==want)t.textContent=want;
 let x=document.getElementById('trExitBtn');if(!x){const r=document.getElementById('reconnect');if(r&&r.parentElement){x=document.createElement('button');x.id='trExitBtn';x.textContent='Exit';x.onclick=()=>window.trPanel&&trPanel.exit();r.parentElement.appendChild(x)}}
 if(x&&x.hidden!==!failed)x.hidden=!failed;
 if(failed&&!lostAt){lostAt=Date.now();let n=20;const sub=document.getElementById('connectionSub');
  clearInterval(tm);tm=setInterval(()=>{if(!c.classList.contains('failed')){clearInterval(tm);tm=0;lostAt=0;return}n--;if(sub){sub.hidden=false;sub.textContent='Returning to your library in '+n+' s'}if(n<=0){clearInterval(tm);window.trPanel&&trPanel.exit()}},1000)}};
setInterval(fix,300);return 2})()"""
# Stream stats for the quick menu (Remote Play's performance numbers), from the copied WebRTC stats.
STATS = r"""(()=>{const a=window.__trStats,b=window.__trStatsPrev;if(!a||!a.v)return null;const v=a.v,o={};
o.res=v.frameWidth?v.frameWidth+'x'+v.frameHeight:'';o.fps=Math.round(v.framesPerSecond||0);
if(window.__trShown&&!document.hidden){const n=performance.now();o.fps=Math.round(window.__trShown.filter(t=>t>n-2000).length/2)}
if(b&&b.v&&a.t>b.t){const dt=(v.timestamp-b.v.timestamp)/1000;if(dt>0){o.mbps=+(((v.bytesReceived-b.v.bytesReceived)*8/dt/1e6).toFixed(1));
const dr=v.packetsReceived-b.v.packetsReceived,dl=Math.max(0,v.packetsLost-b.v.packetsLost);o.loss=dr+dl>0?+(dl*100/(dr+dl)).toFixed(1):0;
const df=v.framesDecoded-b.v.framesDecoded;if(df>0)o.decode=+((v.totalDecodeTime-b.v.totalDecodeTime)*1000/df).toFixed(1);
const de=v.jitterBufferEmittedCount-b.v.jitterBufferEmittedCount;if(de>0)o.buffer=Math.round((v.jitterBufferDelay-b.v.jitterBufferDelay)*1000/de)}}
if(a.p&&a.p.currentRoundTripTime!=null)o.rtt=Math.round(a.p.currentRoundTripTime*1000);
o.codec=a.c&&v.codecId&&a.c[v.codecId]?a.c[v.codecId].split('/')[1]:'';o.dropped=v.framesDropped||0;return o})()"""
# Remote Play's on-screen performance numbers: a small corner readout, toggled from the quick menu.
OVERLAY = r"""((on)=>{let d=document.getElementById('tr-perf');if(!on){if(d)d.remove();clearInterval(window.__trPerfT);return 0}
if(!d){d=document.createElement('div');d.id='tr-perf';d.style.cssText='position:fixed;left:8px;top:8px;z-index:2147483646;background:rgba(0,0,0,.55);color:#e5e5e5;font:500 12px/1.35 "Motiva Sans",monospace;padding:6px 9px;border-radius:3px;pointer-events:none;white-space:pre';document.body.appendChild(d)}
clearInterval(window.__trPerfT);window.__trPerfT=setInterval(()=>{const o=(%s);if(!o){d.textContent='Waiting for stream...';return}
d.textContent=[o.res+'  '+o.fps+' FPS  '+(o.codec||'').toUpperCase(),'Bitrate '+(o.mbps??'-')+' Mb/s  Loss '+(o.loss??'-')+'%%%%','Latency '+(o.rtt??'-')+' ms  Decode '+(o.decode??'-')+' ms  Buffer '+(o.buffer??'-')+' ms'].join('\n')},1000);return 1})(%%s)""" % STATS
PEEK = "(()=>{const c=document.getElementById('connection'),t=document.getElementById('connectionTitle'),a=document.getElementById('tr-ask'),p=document.getElementById('tr-perf');return {conn:c?!c.hidden:null,failed:c?c.classList.contains('failed'):null,title:t?t.textContent:'',ask:a?a.textContent:'',perf:p?p.textContent:'',cover:!!document.getElementById('tr-launch'),reskin:!!document.getElementById('tr-reskin'),hook:!!window.__trTaskHook,task:window.__trTask||null}})()"
# Launched from Steam's library: hide TailRemote's own controls, as Remote Play shows none.
STEAMUI = "document.getElementById('tr-steamui')?1:(()=>{const s=document.createElement('style');s.id='tr-steamui';s.textContent='#toolbar,#revealBar,#statsHud,#mouseDock,#dockKeyboard,#keyBar,#transferStack,#dropDock{display:none!important}';(document.head||document.documentElement).appendChild(s);return 2})()"

# The host PC: its Tailscale name, the name shown on the Deck, and its network card's address
# for Wake-on-LAN. Empty fields are learned: the name from Steam, the address while it's online.
HOST_CFG = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "host.json")
# dns: its full Tailscale address; auto: the plugin found it, nobody chose it; steam: it can start games
# (None: not known). All three are filled in by the search below.
# Games and controllers go through the helper that runs beside TailRemote on the PC.
# direct: reached on the home network without Tailscale: {ip, port, code}. dns is then "direct:" and its name.
HOST_DEFAULT = {"name": "", "label": "", "mac": "", "dns": "", "auto": False, "steam": None, "direct": None, "screen": "same", "window": True, "mic": False,
                "engine": "tailremote", "smooth": False}  # engine: what streams, tailremote or moonlight

def _host_cfg():
    try:
        with open(HOST_CFG) as f:
            return {**HOST_DEFAULT, **json.load(f)}
    except Exception:
        return dict(HOST_DEFAULT)

def _save_host_cfg(**kw):
    cfg = {**_host_cfg(), **kw}
    try:
        os.makedirs(os.path.dirname(HOST_CFG), exist_ok=True)
        with open(HOST_CFG + ".tmp", "w", opener=lambda p, fl: os.open(p, fl, 0o600)) as f:
            json.dump(cfg, f)
        os.replace(HOST_CFG + ".tmp", HOST_CFG)
    except Exception as e:
        LOG.info("host settings: %s", e)
    return cfg

def _host_name():
    """The host's Tailscale name: set by the user, or Steam's name for it."""
    return (_host_cfg()["name"] or host_label()).strip().lower()

def _tailscale():
    for t in (shutil.which("tailscale"), "/usr/bin/tailscale", "/usr/local/bin/tailscale", "/opt/tailscale/tailscale",
              os.path.join(decky.DECKY_USER_HOME, ".local/bin/tailscale"), "/var/lib/extensions/tailscale/usr/bin/tailscale"):
        if t and os.access(t, os.X_OK):
            return t
    return None

def _run_env():
    """The environment for the Deck's own programs: Decky's bundled libraries must not reach them."""
    env = {k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "LD_PRELOAD")}
    env.update(HOME=decky.DECKY_USER_HOME, XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}",
               DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{os.getuid()}/bus")
    return env

def _ts_status():
    """Tailscale's view of the network, and what's wrong with it: "" (fine), missing, login or stopped."""
    ts = _tailscale()
    if not ts:
        return {}, "missing"
    try:
        j = json.loads(subprocess.run([ts, "status", "--json"], capture_output=True, timeout=5, env=_run_env()).stdout or b"{}")
    except Exception as e:
        LOG.info("tailscale: status %s", e)
        return {}, "stopped"
    return j, {"Running": "", "NeedsLogin": "login", "NeedsMachineAuth": "login"}.get(j.get("BackendState"), "stopped")

HOST_PORT = 7443

def _probe(peer):
    """What TailRemote says about itself on that machine, or None if it isn't there."""
    dns = _dns(peer)
    try:
        with urllib.request.urlopen(f"https://{dns}:{HOST_PORT}/api/status", timeout=3, context=_ctx()) as r:
            j = json.loads(r.read(200_000))
    except Exception:
        return None
    if not isinstance(j, dict) or not j.get("platform"):
        return None
    return _host_info(j, dns, str(peer.get("HostName") or dns.split(".")[0]), trhelper.Helper(dns))

def _host_info(j, dns, name, helper):
    """A PC as the panel lists it: TailRemote's own status, and what the helper beside it can do."""
    says = helper.status() or {}
    return {"dns": dns, "name": str(j.get("name") or name)[:40], "platform": str(j["platform"])[:20], "helper": bool(says),
            "steam": says.get("steam") is True, "controller": bool(says.get("controllers")),
            "mac": _lan_mac(j)}

def _lan_mac(j, ip=""):
    """Its network card's address, from its own status: for Wake-on-LAN."""
    lan = [x for x in j.get("lan") or [] if isinstance(x, dict) and re.fullmatch(r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", str(x.get("mac")))]
    lan = [x for x in lan if x.get("ip") == ip] or lan
    return lan[0]["mac"].lower() if lan else ""

def _probe_direct(d, name=""):
    """The same for a PC on the home network, with its code. "code": it doesn't take the code."""
    j = trhelper.direct_status(d["ip"], d["port"], d["code"])
    if not isinstance(j, dict):
        return j
    h = _host_info(j, "", name or d["ip"], trhelper.Helper(d["ip"], d["code"]))
    h["dns"] = "direct:" + h["name"]
    return {**h, "mac": _lan_mac(j, d["ip"]), "direct": d}

def _find_direct():
    """PCs on the home network that offer Direct Network; the chosen one with what it says."""
    cfg = _host_cfg()
    d, near = cfg["direct"], trhelper.discover()
    out, mine = [], "direct:" + cfg["label"]
    for n in near:
        if d and cfg["dns"] == "direct:" + n["name"] and (n["ip"], n["port"]) != (d["ip"], d["port"]):
            moved = {**d, "ip": n["ip"], "port": n["port"]}
            if isinstance(_probe_direct(moved, n["name"]), dict):  # its address changed; the code proves it's the same PC
                LOG.info("host: @HOST has a new address on the home network")
                _save_host_cfg(direct=moved)
                _write_direct()
                d = moved
        if cfg["dns"] != "direct:" + n["name"]:
            out.append({"dns": "direct:" + n["name"], "name": n["name"], "platform": n["os"].lower(), "helper": False, "steam": False,
                        "controller": False, "mine": False, "code": True, "ip": n["ip"], "port": n["port"]})
    if d and cfg["dns"].startswith("direct:"):
        h = _probe_direct(d, cfg["label"])
        if isinstance(h, dict):
            out.insert(0, {**h, "dns": cfg["dns"], "mine": False, "code": False})
    return out

DIRECT_FILE = os.path.join(decky.DECKY_USER_HOME, ".config/tailremote/direct.json")

def _write_direct():
    """The chosen Direct Network PC, for the picker (which runs on its own)."""
    cfg = _host_cfg()
    d = cfg["direct"]
    try:
        if not d:
            if os.path.exists(DIRECT_FILE):
                os.unlink(DIRECT_FILE)
            return
        os.makedirs(os.path.dirname(DIRECT_FILE), exist_ok=True)
        with open(DIRECT_FILE + ".tmp", "w", opener=lambda p, fl: os.open(p, fl, 0o600)) as f:
            json.dump([{**d, "key": cfg["dns"], "name": cfg["label"], "steam": bool(cfg["steam"])}], f)
        os.replace(DIRECT_FILE + ".tmp", DIRECT_FILE)
    except OSError as e:
        LOG.info("host: picker's list %s", e)

def _find_hosts():
    """Every machine in the user's Tailscale network that runs TailRemote. mine: theirs, not one that
    somebody shares with them; only those are ever chosen without asking."""
    with concurrent.futures.ThreadPoolExecutor(1) as ex:
        near = ex.submit(_find_direct)
        r = _find_tailnet()
        try:
            direct = near.result()
        except Exception as e:
            LOG.info("home network: %s", e)
            direct = []
    names = {h["name"].lower() for h in r["hosts"]}
    direct = [h for h in direct if not h["code"] or h["name"].lower() not in names]  # better over Tailscale
    return {"problem": "" if direct else r["problem"], "tailscale": r["problem"], "hosts": r["hosts"] + direct}

def _find_tailnet():
    j, problem = _ts_status()
    if problem:
        return {"problem": problem, "hosts": []}
    me, suffix = j.get("Self") or {}, str(j.get("MagicDNSSuffix") or "").lower()
    peers = [p for p in (j.get("Peer") or {}).values() if p.get("Online") and _dns(p) and str(p.get("OS")) not in ("iOS", "android", "tvOS")]
    with concurrent.futures.ThreadPoolExecutor(16) as ex:
        found = list(ex.map(_probe, peers))
    hosts = []
    for p, h in zip(peers, found):
        if h:
            own = p.get("UserID") == me.get("UserID") or bool(p.get("Tags"))
            hosts.append({**h, "mine": bool(own and suffix and h["dns"].endswith("." + suffix))})
    hosts.sort(key=lambda h: (not h["steam"], h["name"].lower()))
    return {"problem": "", "hosts": hosts}

def _use_host(h, auto):
    cfg = _host_cfg()
    direct = h.get("direct")
    name = h["name"].lower() if direct else h["dns"].split(".")[0]
    same = cfg["dns"] == h["dns"] or (not cfg["dns"] and cfg["name"] == name)
    _save_host_cfg(name=name, dns=h["dns"], label=h["name"], steam=h["steam"], auto=auto, mac=(cfg["mac"] if same else "") or h.get("mac") or "",
                   direct=direct)
    _write_direct()
    LOG.info("host: %s (%s, games: %s)%s", h["name"], h["platform"], h["steam"], ", found by itself" if auto else "")

def _choose_host(hosts):
    """Settle on a PC without asking, when there's only one it can be. True if it's settled."""
    cfg = _host_cfg()
    now = next((h for h in hosts if h["dns"] == cfg["dns"]), None) if cfg["dns"] else \
        next((h for h in hosts if cfg["name"] and h["dns"].split(".")[0] == cfg["name"]), None)
    if now and now.get("code"):
        now = None
    if now:
        if (cfg["dns"], cfg["steam"]) != (now["dns"], now["steam"]):
            _use_host(now, bool(cfg["auto"]))
        if now["steam"] or not cfg["auto"]:
            return True
    elif cfg["name"]:
        return True  # chosen before, and off or asleep now
    mine = [h for h in hosts if h["mine"]]
    games = [h for h in mine if h["steam"]]
    label = (_host_label or "").strip().lower()
    for some in ([h for h in games if h["name"].lower() == label], games, mine):
        if len(some) == 1:
            if not now or some[0]["dns"] != now["dns"]:
                _use_host(some[0], True)
            return True
        if some:
            return False  # several: the user picks one in the panel
    return False

def _host_dns():
    """The PC's address as the picker lists it, "" if it isn't known."""
    dns = _host_cfg()["dns"]
    if dns:
        return dns
    j, _ = _ts_status()
    peer = _peer(j)
    return _dns(peer) if peer else ""


# ---- set-up: the launcher, Google Chrome (it shows the stream) and, from the frontend, the library entry

CLIENT = os.path.join(decky.DECKY_PLUGIN_DIR, "client")
SHARE = os.path.join(decky.DECKY_USER_HOME, ".local/share/tailremote")
LAUNCHER = os.path.join(decky.DECKY_USER_HOME, ".local/bin/tailremote")
CHROME = "com.google.Chrome"
FLATHUB = "https://dl.flathub.org/repo/flathub.flatpakrepo"
_setup_step = ""  # what the set-up is doing now

def _copy_client():
    """The launcher's files, from the plugin's folder to the user's. Only what changed is written."""
    files = [("tailremote", LAUNCHER, 0o755)] + [(f, os.path.join(SHARE, f), 0o644) for f in ("picker.py", "picker.html", "backhook.py")]
    files += [("art/" + f, os.path.join(SHARE, "art", f), 0o644) for f in os.listdir(os.path.join(CLIENT, "art"))]
    n = 0
    for src, dst, mode in files:
        with open(os.path.join(CLIENT, src), "rb") as f:
            data = f.read()
        try:
            with open(dst, "rb") as f:
                if f.read() == data and os.stat(dst).st_mode & 0o777 == mode:
                    continue
        except OSError:
            pass
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst + ".new", "wb") as f:
            f.write(data)
        os.chmod(dst + ".new", mode)
        os.replace(dst + ".new", dst)
        n += 1
    return n

def _flatpak(*args, timeout=20):
    return subprocess.run(["flatpak", *args], capture_output=True, text=True, timeout=timeout, env=_run_env(), stdin=subprocess.DEVNULL)

def _has_chrome():
    try:
        return _flatpak("info", CHROME).returncode == 0
    except Exception as e:
        LOG.info("setup: flatpak %s", e)
        return False

def _setup():
    """Everything but the library entry. Safe to run again. Returns "" or what went wrong."""
    global _setup_step
    try:
        _setup_step = "Copying the launcher"
        _copy_client()
        if not _has_chrome():
            _setup_step = "Installing Google Chrome (a few minutes)"
            LOG.info("setup: installing %s", CHROME)
            _flatpak("remote-add", "--user", "--if-not-exists", "flathub", FLATHUB, timeout=60)
            r = _flatpak("install", "--user", "-y", "--noninteractive", "flathub", CHROME, timeout=1800)
            if not _has_chrome():
                LOG.info("setup: Chrome: %s", (r.stderr or r.stdout)[-600:])
                return "Google Chrome couldn't be installed. Check the Deck's internet connection and free space, then try again."
        # Chrome may see the Deck's controls (its sandbox hides them otherwise).
        _flatpak("override", "--user", "--device=all", "--filesystem=/run/udev:ro", CHROME)
        LOG.info("setup: done")
        return ""
    except Exception as e:
        LOG.info("setup: %s: %s", _setup_step, e)
        return f"Set-up stopped at: {_setup_step}. Details are in the plugin's log."
    finally:
        _setup_step = ""

def _host_online():
    """True/False from Tailscale's view of the PC, None when Tailscale can't say."""
    d = _host_cfg()["direct"]
    if d:
        return trhelper.direct_status(d["ip"], d["port"], d["code"], 2) is not None
    j, problem = _ts_status()
    if problem:
        return None
    peer = _peer(j)
    if not peer:
        return None
    if peer.get("Online"):
        _learn_mac(peer)
    return bool(peer.get("Online"))

def _dns(peer):
    return str(peer.get("DNSName") or "").rstrip(".").lower()

def _peer(status):
    dns = _host_cfg()["dns"]
    for peer in (status.get("Peer") or {}).values():
        if dns and _dns(peer) == dns:
            return peer
    want = _host_name()
    for peer in (status.get("Peer") or {}).values():
        if str(peer.get("HostName", "")).lower() == want or str(peer.get("DNSName", "")).lower().startswith(want + "."):
            return peer
    return None

def _learn_mac(peer):
    """Remember the host's MAC address for Wake-on-LAN: Tailscale's direct address for it is on
    this network, so the kernel's neighbour table has the MAC."""
    if _host_cfg()["mac"]:
        return
    ip = str(peer.get("CurAddr") or "").rsplit(":", 1)[0].strip("[]")
    if not ip or ip.startswith("100."):
        return
    try:
        out = subprocess.run(["ip", "neigh", "show", ip], capture_output=True, text=True, timeout=3).stdout
        parts = out.split()
        if "lladdr" in parts:
            mac = parts[parts.index("lladdr") + 1]
            _save_host_cfg(mac=mac)
            LOG.info("wake: learned @HOST's network address for Wake-on-LAN")
    except Exception as e:
        LOG.info("wake: learn address %s", e)

def _host_mac():
    mac = _host_cfg()["mac"]
    if not mac:
        raise ValueError("@HOST's network address isn't known yet: connect once while it's on")
    return mac

def _magic(mac):
    m = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    pkt = b"\xff" * 6 + m * 16
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for port in (9, 7):
            s.sendto(pkt, ("255.255.255.255", port))
    finally:
        s.close()

def _stream_volume(pct):
    """Set the level of the viewer's audio on this Deck (PipeWire)."""
    env = {k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH"}
    env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    try:
        out = subprocess.run(["pactl", "-f", "json", "list", "sink-inputs"], capture_output=True, env=env, timeout=5).stdout
        ids = [str(i["index"]) for i in json.loads(out or b"[]") if str(i.get("properties", {}).get("application.name", "")) == "Google Chrome"]
        for i in ids:
            subprocess.run(["pactl", "set-sink-input-volume", i, f"{int(pct)}%"], env=env, timeout=5)
        return len(ids)
    except Exception as e:
        LOG.info("volume: %s", e)
        return 0


def _apply_volume(ws, pct):
    """The stream's volume: up to 100% on this Deck; above it the PC sends it louder, through its
    limiter, because PipeWire above 100% cuts the peaks off (and 300% there is 27 times)."""
    try:
        _eval(ws, GAIN % max(1.0, pct / 100))
    except Exception as e:
        LOG.info("volume: %s", e)
    return _stream_volume(min(100, pct))


class _Host:
    """The PC of the stream that's running. TailRemote's page gets trhelper.SHIM, and games
    and controllers go through the helper."""
    def __init__(self):
        self.helper, self.link = None, None
        self.mic, self.fitted, self.ups = None, "", 0
        self.app, self.ran, self.big, self.leave, self.back = "", False, False, False, ""
        self.known = self.shared = 0.0
        self.busy = threading.RLock()  # several loops ask for the page and the helper at the same time

    def begin(self, picker=""):
        """A new stream is being opened."""
        self.close_link()
        self.app, self.ran, self.big, self.leave, self.known = "", False, False, False, 0.0
        self.back = picker.split("?")[0] if picker.startswith("http://127.0.0.1:") else self.back

    def settle(self):
        """What the PC runs now, asked once for each stream."""
        with self.busy:
            self._settle()

    def _settle(self):
        if self.known:
            return
        cfg = _host_cfg()
        try:
            h = _probe_direct(cfg["direct"], cfg["label"]) if cfg["direct"] else _probe({"DNSName": _host_dns()}) if _host_dns() else None
        except Exception as e:
            LOG.info("host: %s", e)
            h = None
        self.known = time.monotonic()
        if isinstance(h, dict):
            if h["steam"] != cfg["steam"] or not cfg["mac"] and h["mac"]:
                cfg = _save_host_cfg(steam=h["steam"], mac=cfg["mac"] or h["mac"])
                _write_direct()
        d = cfg["direct"]
        helper = trhelper.Helper(d["ip"], d["code"]) if d else trhelper.Helper(_host_dns())
        self.helper = helper if helper.status() else None
        LOG.info("host: @HOST has TailRemote%s", f" with the helper {self.helper.info.get('helper')} (controllers: {self.helper.info.get('controllers') or 'none'})"
                 if self.helper else ", without the helper")

    def page(self, ws):
        """TailRemote's page with what the plugin needs in it."""
        with self.busy:
            self._page(ws)

    def _page(self, ws):
        self.settle()
        lim = _limits()
        o = {"back": self.back or _picker_url(), "screen": _host_cfg().get("screen") or "same", "w": 1280, "h": 800, "limits": lim, "window": _host_cfg()["window"] is not False, "linux": bool(self.helper) and self.helper.info.get("platform") == "linux"}
        r = _eval(ws, trhelper.SHIM % json.dumps(o))
        if r == 2:
            LOG.info("page: TailRemote's viewer is ready for the plugin")
            if self.big:
                _eval(ws, "trPanel.big(true)")
            if DECKPAD.running() and self.helper and self.helper.info.get("controllers") == "deck":
                _eval(ws, DECKPAD_JS)

    def open_link(self):
        if not self.link or self.link.stop.is_set():
            self.link = trhelper.Link(self.helper, on_rumble=PADS.rumble)
        return self.link

    def close_link(self):
        self.release()
        if self.link:
            self.link.close()
            self.link = None

    def release(self):
        """The PC's own screen size and microphone again."""
        if self.mic:
            self.mic.close()
            self.mic = None
        if self.fitted and self.helper:
            threading.Thread(target=self.helper.screen, daemon=True).start()
        self.fitted = ""

    def extras(self, ws):
        """What the settings ask of the PC while its picture is here: the screen's size, and a microphone."""
        if not self.helper or not self.link or not self.link.up.is_set():
            return
        cfg, info = _host_cfg(), self.helper.info
        if cfg["mic"] is True and info.get("microphone"):
            if not self.mic:
                self.mic = trhelper.Mic(self.helper, ["parec", "--format=s16le", "--rate=48000", "--channels=1", "--latency-msec=20"], _run_env())
        elif self.mic:
            self.mic.close()
            self.mic = None
        name = self.streamed(ws) if cfg.get("screen") == "match" and info.get("screenSize") else ""
        # The PC puts its screens back when the Deck was away for longer, as after its sleep: ask again then.
        again, self.ups = bool(name) and self.ups != self.link.ups, self.link.ups
        if name != self.fitted or again:
            if name:
                size, why, same = self.helper.screen(name, 1280, 800)
                if same and name == self.fitted:
                    return
                LOG.info("screen: %s", size or why)
                _eval(ws, "trPanel.says(%s,%s)" % (json.dumps("matched" if size else why), "true" if size else "false"))
            else:
                self.helper.screen()
                _eval(ws, "trPanel.says('',true)")
            self.fitted = name

    def sharing(self):
        """Why the picture may not come: GNOME on the PC waits for its owner's answer. Asked while it's not there."""
        if not self.helper or time.monotonic() - self.shared < 3:
            return ""
        self.shared = time.monotonic()
        return SHARING.get((self.helper.status() or {}).get("screenShare"), "")

    def streamed(self, ws):
        """The name of the PC's screen in the picture."""
        try:
            return str(_eval(ws, "decodeURIComponent(location.pathname.split('/')[2]||'')") or "")[:200]
        except Exception:
            return ""

    def launch(self, ws, app, force):
        """(started, why not)"""
        code, j = self.helper.launch(app, force, _limits()["fps"], self.streamed(ws)) if self.helper else (409, {"error": NO_HELPER})
        if code == 200:
            self.app, self.ran = str(app), False
            _eval(ws, FRESH + ",trPanel.fresh(%s)" % json.dumps(self.app))
            return True, ""
        if code == 409 and j.get("error") == "busy":
            _eval(ws, FRESH + ",trPanel.fresh(%s),trPanel.game(%s,%s)" % (json.dumps(str(app)), json.dumps(str(app)), json.dumps({"state": "busy", "running": str((j.get("game") or {}).get("running") or "")})))
            return True, ""
        return False, str(j.get("error") or code) if code else ""

HOST = _Host()

# ---------- Moonlight instead of TailRemote's viewer (trmoon.py) ----------
MOON = trmoon.Runner(decky.DECKY_USER_HOME, f"/run/user/{os.getuid()}")

def _moon_on():
    return _host_cfg()["engine"] == "moonlight"

def _has_moonlight():
    try:
        return _flatpak("info", trmoon.APP).returncode == 0
    except Exception as e:
        LOG.info("moonlight: flatpak %s", e)
        return False

def _moon_name():
    """The address that always works: Tailscale's, or the home network's for a PC reached without it."""
    d = _host_cfg()["direct"]
    return d["ip"] if d else _host_dns()

def _moon_find():
    """Where Sunshine answers on the chosen PC now: (address, what it says, on this network), or None."""
    if _host_cfg()["direct"]:
        return trmoon.find(_moon_name(), lambda: "")
    return trmoon.find(_moon_name(), lambda: trmoon.lan_address(_peer(_ts_status()[0])))

def _moon_args(host, app, near):
    cfg = _host_cfg()
    return trmoon.stream_args(host, app, _limits(), near, trmoon.is_oled(), cfg["smooth"] is True, cfg.get("numbers") is True)

def _moon_idle():
    """What the library entry does when it's opened by itself: the PC's desktop, at the address that works everywhere."""
    name = _moon_name() if _moon_on() else ""
    MOON.write(_moon_args(name, trmoon.DESKTOP, trhelper.private_ip(name) and not name.startswith("100.")) if name else None)
NO_SUNSHINE = "Sunshine isn't answering on @HOST. Is it running there, and does the PC's firewall let it through?"
SHARING = {"off": "The screen @HOST shares is off. Switch it on, or choose another one in the question on @HOST.",
           "ask": "@HOST asks which screen to share. Choose one there, let it remember that, and press Share."}
NO_HELPER = "Starting games on @HOST needs the TailRemote Deck Helper there, a small program beside TailRemote. The plugin's page has the one-line install."

def _picker_url():
    """The picker's address, when the plugin was loaded again in the middle of a stream."""
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            a = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0")
        except OSError:
            continue
        for i, x in enumerate(a[:-1]):
            if x.endswith(b"/picker.py") and a[i + 1].isdigit():
                return f"http://127.0.0.1:{int(a[i + 1])}/"
    return ""


class Plugin:
    _volume, _pad_task = 150, None
    _prompt, _prompt_state, _prompt_at = None, None, 0.0
    _moon_live = False  # Moonlight shows the PC
    _moon_pairing = ""  # the PC that is being paired with
    _moon_pin = ""      # the PIN of a pairing under way
    async def status(self):
        pid, args = await asyncio.to_thread(MOON.running)
        if pid:
            on = self._moon_live and args[:1] == ["stream"]
            out = {"page": "viewer" if on else "picker", "connected": on, "steam": HOST.big, "engine": "moonlight"}
            if HOST.app:
                out.update(app=HOST.app, gameRunning=HOST.ran)
            return out
        pages = await asyncio.to_thread(_pages)
        v = _find(pages, True)
        if v:
            st = None
            try:
                await asyncio.to_thread(HOST.page, v["webSocketDebuggerUrl"])
                st = await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], "window.trPanel ? trPanel.status() : null")
            except Exception:
                pass
            st = st or {}
            out = {"page": "viewer", "connected": bool(st.get("connected")), "steam": bool(st.get("steam"))}
            if "gameRunning" in st:
                out["gameRunning"] = bool(st.get("gameRunning"))
            if st.get("app"):
                out["app"] = str(st["app"])
            return out
        return {"page": "picker" if _find(pages, False) else "none", "connected": False, "steam": False}

    async def host(self, label="", shortcut=0):
        """The host settings for the frontend. label: Steam's name for the host, when known;
        shortcut: the TailRemote shortcut's app id."""
        global _host_label, SHORTCUT
        if label:
            _host_label = str(label)[:40]
        if str(shortcut).isdigit() and int(shortcut):
            SHORTCUT = int(shortcut)
        cfg = _host_cfg()
        return {"name": _host_name(), "label": host_label(), "mac": cfg["mac"], "native": cfg.get("native") or {}, "dns": cfg["dns"], "chosen": bool(cfg["name"]), "steam": cfg["steam"],
                "direct": bool(cfg["direct"]), "screen": cfg.get("screen") or "same", "engine": "moonlight" if _moon_on() else "tailremote"}

    async def find_hosts(self):
        """Look for PCs with TailRemote now, and settle on one if there's only one it can be."""
        r = await asyncio.to_thread(_find_hosts)
        if not r["problem"]:
            _choose_host(r["hosts"])
        cfg = _host_cfg()
        return {**r, "dns": cfg["dns"], "name": cfg["name"], "label": host_label() if cfg["name"] else ""}

    async def use_host(self, dns):
        """The user picked this PC from the list."""
        h = next((h for h in (await asyncio.to_thread(_find_hosts))["hosts"] if h["dns"] == str(dns)), None)
        if not h:
            return {"ok": False, "why": "That PC isn't answering any more."}
        if h.get("code"):
            return {"ok": False, "code": True, "ip": h["ip"], "port": h["port"], "why": "That PC needs its code."}
        _use_host(h, False)
        await asyncio.to_thread(_moon_idle)
        return {"ok": True}

    async def use_direct(self, code, ip="", port=0):
        """A PC on the home network, with the code TailRemote shows on it (or the whole address)."""
        code, ip2, port2 = trhelper.clean_code(code)
        ip, port = ip2 or str(ip).strip(), int(port2 or port or trhelper.DIRECT_PORT)
        if not code:
            return {"ok": False, "why": "The code is the 6 letters and digits TailRemote shows on the PC, under Direct Network."}
        if not trhelper.private_ip(ip):
            return {"ok": False, "why": "The PC's address looks like 192.168.1.20."}
        h = await asyncio.to_thread(_probe_direct, {"ip": ip, "port": port, "code": code})
        if h == "code":
            return {"ok": False, "why": "The PC doesn't take that code."}
        if not h:
            return {"ok": False, "why": "No TailRemote is answering there. Is Direct Network on, on the PC?"}
        _use_host(h, False)
        await asyncio.to_thread(_moon_idle)
        return {"ok": True}

    async def screen_mode(self, value=None):
        """The PC's screen for a stream from TailRemote: same, match or virtual."""
        if value in ("same", "match", "virtual"):
            _save_host_cfg(screen=value)
            LOG.info("screen: %s", value)
        return _host_cfg().get("screen") or "same"

    async def screens(self, show=""):
        """The PC's screens, when TailRemote is streaming one of them; show: stream this one instead."""
        v = _find(await asyncio.to_thread(_pages), True)
        if not v:
            return []
        ws = v["webSocketDebuggerUrl"]
        try:
            if show:
                LOG.info("screen: another one chosen")
                await asyncio.to_thread(_eval, ws, "window.trPanel?.show ? trPanel.show(%s) : 0" % json.dumps(str(show)[:200]))
            r = await asyncio.to_thread(_eval, ws, "window.trPanel?.screens ? trPanel.screens() : []")
            return r if isinstance(r, list) else []
        except Exception as e:
            LOG.info("screens: %s", e)
            return []

    async def setup_state(self):
        """What the set-up still needs. running: the step it's at."""
        return {"launcher": os.access(LAUNCHER, os.X_OK) and os.path.exists(os.path.join(SHARE, "picker.py")),
                "chrome": await asyncio.to_thread(_has_chrome), "running": _setup_step, "exe": LAUNCHER, "icon": os.path.join(SHARE, "art/icon.png")}

    async def setup_run(self):
        if _setup_step:
            return "The set-up is already running."
        return await asyncio.to_thread(_setup)

    async def setup_art(self):
        """The library entry's own pictures."""
        out = {}
        for k in ("grid_p", "hero", "logo", "grid_wide"):
            with open(os.path.join(CLIENT, "art", k + ".png"), "rb") as f:
                out[k] = base64.b64encode(f.read()).decode()
        return out

    async def _find_loop(self):
        """Until a PC is settled on, keep looking for it; the launcher's files follow the plugin's."""
        try:
            if os.path.exists(LAUNCHER) and os.path.isdir(CLIENT):
                n = await asyncio.to_thread(_copy_client)
                if n:
                    LOG.info("setup: %s launcher files updated", n)
        except Exception as e:
            LOG.info("setup: update %s", e)
        while True:
            try:
                cfg = _host_cfg()
                if not cfg["name"] or not cfg["dns"] or (cfg["auto"] and not cfg["steam"]) \
                        or cfg["direct"] and not HOST.link and not await asyncio.to_thread(_host_online):
                    r = await asyncio.to_thread(_find_hosts)
                    if not r["problem"]:
                        _choose_host(r["hosts"])
            except Exception as e:
                LOG.info("host: search %s", e)
            await asyncio.sleep(60)

    async def set_host(self, name, mac):
        """Set the host's Tailscale name and Wake-on-LAN address ("" = learn it)."""
        name, mac = str(name).strip().lower(), str(mac).strip().lower().replace("-", ":")
        if name and not all(c.isalnum() or c in "-." for c in name):
            return {"ok": False, "why": "The name can have letters, digits, dots and dashes only."}
        if mac and (len(mac) != 17 or any(c not in "0123456789abcdef:" for c in mac)):
            return {"ok": False, "why": "The address looks like 01:23:45:67:89:ab."}
        old = _host_cfg()
        if name != old["name"]:
            _save_host_cfg(name=name, dns=name if name.count(".") > 1 else "", label="", steam=None, auto=False, direct=None)
            _write_direct()
        _save_host_cfg(mac=mac)
        await asyncio.to_thread(_moon_idle)
        LOG.info("host settings: name %s, wake address %s", name or "(from Steam)", "set" if mac else "learned")
        return {"ok": True}

    async def log(self, msg):
        LOG.info("ui: %s", str(msg)[:2000])

    async def pick(self, big_picture):
        self._stop_connecting()
        LOG.info("pick: %s", "big picture" if big_picture else "desktop")
        if _moon_on():
            return await self._moon_pick(bool(big_picture))
        for _ in range(50):
            p = _find(await asyncio.to_thread(_pages), False)
            if not p and _ == 49:
                LOG.info("pick: picker page never appeared")
            if p:
                try:
                    HOST.begin(p["url"])
                    await _send_limits(p["webSocketDebuggerUrl"])
                    if await asyncio.to_thread(_eval, p["webSocketDebuggerUrl"], PICK % (json.dumps(await asyncio.to_thread(_host_dns)), "true" if big_picture else "false")):
                        LOG.info("pick: clicked the picker entry")
                        arrival = _Arrival(await _picked_url(p["webSocketDebuggerUrl"]))
                        self._pad_task = asyncio.create_task(self._pad_when_connected(arrival, bool(big_picture)))
                        return True
                except Exception as e:
                    LOG.info(f"pick: {e}")
            await asyncio.sleep(0.5)
        return False

    async def _pad_when_connected(self, arrival, big=False):
        """Connect (no game): the controller goes to the PC as soon as the stream is up."""
        for _ in range(240):
            await asyncio.sleep(0.5)
            try:
                pages = await asyncio.to_thread(_pages)
                v, p = _find(pages, True), _find(pages, False)
                if v:
                    await asyncio.to_thread(HOST.page, v["webSocketDebuggerUrl"])
                st = (await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], "window.trPanel ? trPanel.status() : null") or {}) if v else {}
                await arrival.check(p, v, st)
                asks = await asyncio.to_thread(HOST.sharing) if v and not st.get("connected") else ""
                if asks:
                    await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], "(()=>{const s=document.getElementById('connectionSub');if(s){s.hidden=false;s.textContent=%s}})()" % json.dumps(asks))
                if v and st.get("connected"):
                    if big:
                        HOST.big = True  # already while it opens: leaving meanwhile closes it again
                        ok = bool(HOST.helper and await asyncio.to_thread(HOST.helper.bigpicture, True, await asyncio.to_thread(HOST.streamed, v["webSocketDebuggerUrl"])))
                        HOST.big = ok
                        LOG.info("pick: Big Picture through the helper: %s", ok)
                        await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], "trPanel.big(%s)" % ("true" if ok else "false"))
                    if _host_cfg().get("no_deckpad"):
                        return
                    ws = v["webSocketDebuggerUrl"]
                    await asyncio.to_thread(DECKPAD.start, ws)
                    PADS.start(ws)
                    for js in (TASKHOOK, RESKIN):
                        await asyncio.to_thread(_eval, ws, js)
                    await asyncio.to_thread(_apply_volume, ws, self._volume)
                    return
            except Exception as e:
                LOG.info("deckpad: %s", e)

    def _stop_connecting(self):
        """A Connect still on its way is over: it must not act on the stream after it."""
        if self._pad_task:
            self._pad_task.cancel()
            self._pad_task = None

    async def play(self, appid, art=None):
        """Start a Steam game on the PC through TailRemote, Remote Play style: a
        'Starting launch...' screen with the game's art covers the picker and the stream
        until the PC reports the game is running."""
        self._stop_connecting()
        appid = str(appid)
        art = art if isinstance(art, dict) else {}
        me = self._play_id = getattr(self, "_play_id", 0) + 1  # a newer launch, or leaving, ends this one
        global _host_label
        _host_label = str(art.get("host") or _host_label)[:40]
        LOG.info("play: app %s (%s)", appid, art.get("name", ""))
        if not appid.isdigit():
            return {"ok": False, "why": "bad app id"}
        if not _host_dns() and not _host_cfg()["name"]:
            hosts = (await asyncio.to_thread(_find_hosts))["hosts"]
            if not _choose_host(hosts):
                return {"ok": False, "why": "Choose your PC first: press ..., then TailRemote, Your PC." if hosts else
                        "No PC with TailRemote found. Press ..., then TailRemote: Your PC says what's missing."}
        if _moon_on():
            return await self._moon_play(appid, art, me)
        if _host_cfg()["steam"] is False:
            await asyncio.to_thread(self._look_again)
            if _host_cfg()["steam"] is False:
                return {"ok": False, "why": NO_HELPER}
        cover = json.dumps({k: art.get(k) or "" for k in ("hero", "logo", "name")})
        name = art.get("name") or "The game"
        t0 = time.monotonic()
        nonsteam = bool(art.get("shortcut") or art.get("target"))
        deadline = t0 + (300 if nonsteam else 180)
        picked = launched = False
        arrival = None
        looking_at, looking_shown = None, False  # the picker is up, without @HOST in it
        connected_at = None
        last_seen = time.monotonic()
        seen_any = False
        want_cover = True
        last_state = None
        state_at = 0.0
        why = "timed out"
        force = bool(art.get("force"))
        closed_other = asked = failed = False
        busy_tries, busy_app, retry_at, task_at, last_task = 0, "", 0.0, 0.0, None
        # What the launch screen says, checked against the PC's Steam (never assumed).
        launch_at, step_text, step_since, step_shown, stuck_shown, steam_txt, ws = None, None, 0.0, -1, False, None, None
        self._prompt, self._prompt_state, native_key = None, None, None
        woke = await self._wake_if_needed(name)
        if woke is False:
            return {"ok": False, "why": "@HOST is asleep or off, and didn't wake"}
        if woke:
            # The PC just booted: its login and Steam start take a while, so the launch clock starts now.
            t0 = time.monotonic()
            deadline = t0 + (300 if nonsteam else 240)
        while time.monotonic() < deadline:
            if me != self._play_id:
                LOG.info("play: launch of %s left", appid)
                return {"ok": False, "why": "left"}
            pages = await asyncio.to_thread(_pages)
            v, p = _find(pages, True), _find(pages, False)
            target = v or p
            if target:
                seen_any, last_seen = True, time.monotonic()
                try:
                    if want_cover:
                        await asyncio.to_thread(_eval, target["webSocketDebuggerUrl"],
                            f"(document.getElementById('tr-launch') ? 1 : ({COVER})({cover})) && {MUTE}")
                    if v:
                        for js in (STEAMUI, TASKHOOK, PROMPTHOOK, RESKIN):
                            await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], js)
                except Exception as e:
                    LOG.info("play: cover %s", e)
            elif seen_any and time.monotonic() - last_seen > 12:
                why = "TailRemote closed" + (" after the launch" if launched else "")
                break
            elif not seen_any and time.monotonic() - t0 > 40:
                why = "TailRemote's browser never showed up (debug port not found)"
                break
            if v:
                ws = v["webSocketDebuggerUrl"]
                try:
                    await asyncio.to_thread(HOST.page, ws)
                    st = await asyncio.to_thread(_eval, ws, STATUS) or {}
                except Exception as e:
                    st = {}
                    LOG.info("play: status %s", e)
                if arrival:
                    await arrival.check(p, v, st)
                if not st.get("connected") and not launched:
                    asks = await asyncio.to_thread(HOST.sharing)
                    if asks:
                        why = asks
                        await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps(asks), -1))
                if st.get("connected") and not launched and time.monotonic() >= retry_at:
                    connected_at = connected_at or time.monotonic()
                    if force and not closed_other:
                        closed_other = True
                        # The helper quits its game, waits for it and then starts ours, all from the forced launch below.
                        LOG.info("play: closing the game @HOST was running, for %s", appid)
                        await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps("Closing the other game..."), -1))
                        await asyncio.sleep(0.4)
                        continue
                    # The controller is on the PC before the game starts, as with Remote Play, so a
                    # game that looks for one at start-up finds it.
                    if not _host_cfg().get("no_deckpad"):
                        try:
                            await asyncio.to_thread(DECKPAD.start, ws)
                            PADS.start(ws)
                        except Exception as e:
                            LOG.info("deckpad: %s", e)
                    try:
                        launched, no = await asyncio.to_thread(HOST.launch, ws, _launch_id(appid, art), force)
                        if no:
                            LOG.info("play: the helper on @HOST says: %s", no)
                            why, failed = no, True
                            await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps(no), -1))
                            await asyncio.sleep(5)
                            break
                        if launched:
                            launch_at = time.monotonic()
                    except Exception as e:
                        LOG.info("play: launch %s", e)
                    LOG.info("play: connected; asked @HOST to start app %s: %s", appid, launched)
                    await asyncio.sleep(0.6)
                    continue
                busy_info = st.get("busy") if isinstance(st.get("busy"), dict) else None
                if launched and busy_info:
                    other = str(busy_info.get("running") or "")
                    if force and busy_tries < 12:
                        busy_tries += 1
                        launched = False
                        retry_at = time.monotonic() + 2
                        LOG.info("play: @HOST still running %s; trying again (%s)", other, busy_tries)
                        await asyncio.sleep(0.4)
                        continue
                    LOG.info("play: @HOST is busy with %s; asking on the Deck", other)
                    why, busy_app = "busy", other
                    break
                task = st.get("task") if isinstance(st.get("task"), dict) else None
                if launched and task:
                    tname, twait = str(task.get("task") or ""), bool(task.get("waiting"))
                    key = (tname, twait)
                    if key != last_task:
                        last_task = key
                        task_at = time.monotonic()
                        LOG.info("play: @HOST launch step %s%s%s", tname, " (waiting on you)" if twait else "",
                                 (": " + str(task.get("detail"))) if task.get("detail") else "")
                        try:
                            if tname == "Failed":
                                msg = "An error occurred while launching this game" + (f": {task.get('detail')}" if task.get("detail") else "")
                                await asyncio.to_thread(_eval, ws, ASKOFF)
                                await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps(msg), -1))
                                await asyncio.sleep(6)
                                why = "launch failed on @HOST" + (f" ({task.get('detail')})" if task.get("detail") else "")
                                failed = True
                                break
                            if tname == "Cancelled":
                                await asyncio.to_thread(_eval, ws, ASKOFF)
                                why = "cancelled"
                                failed = True
                                break
                            if twait:
                                step_text = None  # the wait is on you, not on the earlier step
                                # Asked below, once Steam has waited a moment (its own quick checks resolve at once)
                            else:
                                if asked:
                                    # The time spent on the question isn't the earlier step's.
                                    asked, step_text = False, None
                                    LOG.info("play: answered on @HOST, back to the launch screen")
                                    await asyncio.to_thread(_eval, ws, ASKOFF)
                                    want_cover = not st.get("gameRunning")
                                    deadline = max(deadline, time.monotonic() + 180)
                                    if want_cover:
                                        await asyncio.to_thread(_eval, ws, f"(document.getElementById('tr-launch') ? 1 : ({COVER})({cover})) && {MUTE}")
                                if tname in ("ProcessingShaderCache", "DownloadingDepots"):
                                    step_text = None  # these have their own progress text
                                elif tname in STEPS:
                                    step_text, step_since, step_shown, stuck_shown = STEPS[tname], time.monotonic(), -1, False
                                if tname in STEPS and tname not in ("ProcessingShaderCache", "DownloadingDepots") and want_cover:
                                    await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps(STEPS[tname]), -1))
                        except Exception as e:
                            LOG.info("play: launch step %s", e)
                    prompt = st.get("prompt") if isinstance(st.get("prompt"), dict) else None
                    if twait and prompt and prompt.get("request") == tname and tname in NATIVE and st.get("canAnswer") and not asked:
                        key = (str(prompt.get("actionId")), tname, round(task_at, 1))
                        if key != native_key:
                            native_key = key
                            self._prompt = dict(prompt, key="%s:%s:%s" % key, name=name)
                            self._prompt_state, self._prompt_at = "pending", time.monotonic()
                            deadline = max(deadline, time.monotonic() + 900)
                            LOG.info("play: Steam on @HOST asks %s (action %s); showing the Deck's own dialog", tname, prompt.get("actionId"))
                        if self._prompt_state == "pending" and time.monotonic() - self._prompt_at > 8:
                            LOG.info("play: the Deck's dialog didn't open; showing @HOST's screen instead")
                            self._prompt_state = "failed"
                    elif not twait and self._prompt:
                        LOG.info("play: Steam on @HOST moved on from %s (%s)", self._prompt.get("request"), self._prompt_state)
                        self._prompt, self._prompt_state = None, None
                    native = self._prompt is not None and self._prompt_state in ("pending", "shown", "answered")
                    wait_s = 4.0 if (tname in NATIVE and st.get("canAnswer")) else 1.5
                    if twait and not asked and not native and tname not in ("ProcessingShaderCache", "DownloadingDepots") and time.monotonic() - task_at > wait_s:
                        asked = True
                        want_cover = False
                        deadline = max(deadline, time.monotonic() + 900)
                        LOG.info("play: Steam on @HOST is waiting on the user (%s); showing @HOST's screen", tname)
                        try:
                            await asyncio.to_thread(_eval, ws, UNCOVER)
                            await asyncio.to_thread(_eval, ws, ASK % json.dumps(_ask_text(tname, name)))
                        except Exception as e:
                            LOG.info("play: ask %s", e)
                gs = st.get("gs2") if isinstance(st.get("gs2"), dict) else None
                if gs and gs.get("state") == "not-started" and launched and not st.get("gameRunning"):
                    LOG.info("play: @HOST's Steam finished, but %s never started", appid)
                    why, failed = f"{name} never started on @HOST", True
                    try:
                        await asyncio.to_thread(_eval, ws, ASKOFF)
                        await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps(f"{name} didn't start on @HOST."), -1))
                    except Exception:
                        pass
                    await asyncio.sleep(5)
                    break
                if launched and gs:
                    state = gs.get("state")
                    if nonsteam and state == "not-installed":
                        # Steam on the PC keeps no install record for a non-Steam game; its launcher decides.
                        if last_state != "nonsteam":
                            LOG.info("play: %s is a non-Steam game on @HOST; waiting for its launcher", appid)
                        state = "nonsteam"
                    try:
                        if state == "not-installed":
                            deadline = time.monotonic() + 600
                            if last_state != state:
                                LOG.info("play: %s is not installed on @HOST; showing @HOST's install screen", appid)
                                want_cover = False
                                await asyncio.to_thread(_eval, ws, UNCOVER)
                                await asyncio.to_thread(_eval, ws, BANNER % json.dumps(f"{name} isn't installed on @HOST. Confirm the install on screen, and it starts once it's downloaded."))
                        elif state == "downloading":
                            deadline = time.monotonic() + 3600
                            done, total = int(gs.get("done") or 0), int(gs.get("total") or 0)
                            pct = int(done * 100 / total) if total else 0
                            txt = f"Downloading on @HOST... {pct}%" + (f" ({done / 1e9:.1f} of {total / 1e9:.1f} GB)" if total else "")
                            if last_state != state:
                                LOG.info("play: %s downloading on @HOST", appid)
                                want_cover = True
                                await asyncio.to_thread(_eval, ws, "(()=>{const b=document.getElementById('tr-banner');if(b)b.remove();return 1})()")
                                await asyncio.to_thread(_eval, ws, f"(document.getElementById('tr-launch') ? 1 : ({COVER})({cover})) && {MUTE}")
                            await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps(txt), pct if total else -1))
                        elif state == "shaders":
                            deadline = time.monotonic() + 1800
                            if last_state != state:
                                LOG.info("play: @HOST is processing Vulkan shaders for %s", appid)
                                want_cover = True
                                await asyncio.to_thread(_eval, ws, f"(document.getElementById('tr-launch') ? 1 : ({COVER})({cover})) && {MUTE}")
                            pct = gs.get("pct")
                            await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps("Processing Vulkan shaders..." + (f" {int(pct)}%" if isinstance(pct, (int, float)) else "")), int(pct) if isinstance(pct, (int, float)) else -1))
                        elif state == "launching" and last_state != state:
                            LOG.info("play: %s@HOST is launching %s", "shaders done, " if last_state == "shaders" else "", appid)
                            deadline = time.monotonic() + 180
                            await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps("Starting launch..."), -1))
                        elif state == "installed" and last_state != state:
                            LOG.info("play: %s installed on @HOST, starting it", appid)
                            deadline = time.monotonic() + 180
                            want_cover = True
                            await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps("Starting launch..."), -1))
                        elif state == "nonsteam" and last_state != state:
                            await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps(f"Starting {name}..."), -1))
                    except Exception as e:
                        LOG.info("play: game state %s", e)
                    if last_state != state:
                        state_at = time.monotonic()
                    last_state = state
                # Steam's own view of the launch on the PC (trsteam.py status): updates, downloads,
                # verifying, cloud sync, and whether Steam is launching it at all.
                ss = st.get("steam") if isinstance(st.get("steam"), dict) else None
                now = time.monotonic()
                if launched and ss and not st.get("gameRunning") and not asked:
                    t2 = _steam_text(ss, name)
                    if t2 and t2[0] != steam_txt:
                        steam_txt = t2[0]
                        LOG.info("play: @HOST's Steam: %s", steam_txt)
                        deadline = max(deadline, now + 1800)
                        step_text, step_since, step_shown = None, now, -1
                        if want_cover:
                            try:
                                await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps(steam_txt), t2[1]))
                            except Exception:
                                pass
                    elif not t2 and steam_txt:
                        steam_txt = None
                    act = ss.get("action") if isinstance(ss.get("action"), dict) else None
                    if not nonsteam and not act and not ss.get("running") and ss.get("ds") == 11 and launch_at and now - max(launch_at, task_at) > 30 \
                            and last_state not in ("downloading", "shaders", "not-installed", "installed"):
                        done_launch = bool(last_task and last_task[0] == "Completed")
                        LOG.info("play: @HOST's Steam has no launch of %s in progress and it isn't running (last step %s)", appid, last_task)
                        msg = f"{name} closed on @HOST right after Steam started it." if done_launch else f"Steam on @HOST isn't starting {name}."
                        why, failed = msg, True
                        try:
                            await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps(msg), -1))
                        except Exception:
                            pass
                        await asyncio.sleep(5)
                        break
                # A step that runs long: say how long, from the step's own start.
                if launched and want_cover and step_text and not asked and not st.get("gameRunning"):
                    el = int(now - step_since)
                    if el >= 5 and el != step_shown:
                        step_shown = el
                        try:
                            await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps(f"{step_text} ({el} s)"), -1))
                        except Exception:
                            pass
                    # Stuck on one step: show the PC's screen with what Steam is doing, not a guess.
                    if el >= 90 and not stuck_shown and last_state not in ("downloading", "shaders") and not steam_txt:
                        stuck_shown = True
                        want_cover = False
                        deadline = max(deadline, now + 600)
                        LOG.info("play: @HOST's Steam has been on '%s' for %s s; showing @HOST's screen", step_text, el)
                        try:
                            await asyncio.to_thread(_eval, ws, UNCOVER)
                            await asyncio.to_thread(_eval, ws, BANNER % json.dumps(f"Steam on @HOST has been on \"{step_text}\" for {el} s. This is @HOST's screen."))
                        except Exception as e:
                            LOG.info("play: reveal %s", e)
                # No word from Steam at all (older the PC helper): show the PC's screen, and say only what's known.
                if launched and want_cover and not asked and not ss and not st.get("gameRunning") and last_state in (None, "installed", "launching", "nonsteam") \
                        and now - max(connected_at or 0, state_at, task_at) > 150:
                    LOG.info("play: %s not running after 45 s and no Steam status from @HOST; showing @HOST's screen", appid)
                    want_cover = False
                    deadline = max(deadline, now + 600)
                    try:
                        await asyncio.to_thread(_eval, ws, UNCOVER)
                        await asyncio.to_thread(_eval, ws, BANNER % json.dumps(f"{name} hasn't started after {150} s. This is @HOST's screen, so you can see why."))
                    except Exception as e:
                        LOG.info("play: reveal %s", e)
                if launched and st.get("gameRunning"):
                    if asked:
                        await asyncio.to_thread(_eval, ws, ASKOFF)
                    LOG.info("play: @HOST says the game is running")
                    await asyncio.sleep(2.5)
                    why = "game running"
                    break
                if launched and "gameRunning" not in st and time.monotonic() - connected_at > 15:
                    why = "started (this @HOST build doesn't report game start)"
                    break
            elif p and not picked:
                try:
                    # Like Remote Play: the game starts through the PC's plain Steam (no Big Picture),
                    # on a display made at the Deck's resolution and refresh rate.
                    HOST.begin(p["url"])
                    await _send_limits(p["webSocketDebuggerUrl"])
                    picked = bool(await asyncio.to_thread(_eval, p["webSocketDebuggerUrl"], PICK_GAME % json.dumps(await asyncio.to_thread(_host_dns))))
                    if picked:
                        arrival = _Arrival(await _picked_url(p["webSocketDebuggerUrl"]))
                        LOG.info("play: picked @HOST (game mode, no Big Picture)")
                    # Never Big Picture here: the picker may still be listing hosts; try again.
                    else:
                        now = time.monotonic()
                        looking_at = looking_at or now
                        if now - looking_at > 6 and not looking_shown:
                            looking_shown = True
                            await asyncio.to_thread(_eval, p["webSocketDebuggerUrl"], SETTEXT % (json.dumps("Looking for @HOST..."), -1))
                        # It scans every 6 s: three misses mean nobody answers (a PC that just booted gets longer).
                        if now - looking_at > (150 if woke else 24):
                            why = "@HOST is on, but TailRemote isn't answering there."
                            break
                except Exception as e:
                    LOG.info("play: pick %s", e)
            elif p and arrival:
                await arrival.check(p, None, {})
            await asyncio.sleep(0.4)
        if why == "busy":
            return {"ok": False, "why": "busy", "running": busy_app}
        if why == "timed out" and launched:
            # Ran out of time without the game: say so, don't hand over as if it started.
            LOG.info("play: %s didn't start in time", appid)
            why, failed = f"{name} didn't start on @HOST in time", True
            try:
                if ws:
                    await asyncio.to_thread(_eval, ws, ASKOFF)
                    await asyncio.to_thread(_eval, ws, SETTEXT % (json.dumps(f"{name} didn't start on @HOST."), -1))
                    await asyncio.sleep(5)
            except Exception:
                pass
        await self._uncover(quiet=True)
        if failed:
            await self.command("exit")
            return {"ok": False, "why": why}
        # Big Picture's start-up sound can land just as the game starts: stay quiet a moment longer.
        if why == "game running":
            await asyncio.sleep(5)
        try:
            gain = float(art.get("gain", 150))
        except Exception:
            gain = 150
        r = await self.set_gain(gain)
        if not str(r).startswith("volume "):
            await self._uncover()
        LOG.info("play: app %s done: %s", appid, why)
        if launched and not _host_cfg().get("no_deckpad"):
            v = _find(await asyncio.to_thread(_pages), True)
            if v:
                try:
                    await asyncio.to_thread(DECKPAD.start, v["webSocketDebuggerUrl"])
                    PADS.start(v["webSocketDebuggerUrl"])
                except Exception as e:
                    LOG.info("deckpad: %s", e)
        return {"ok": launched, "why": why}

    # ---- Moonlight
    async def engine(self, value=None):
        """Read (no value) or choose what streams: tailremote or moonlight. With what Moonlight still needs."""
        if value in ("tailremote", "moonlight"):
            _save_host_cfg(engine=value)
            LOG.info("engine: %s", value)
            await asyncio.to_thread(_moon_idle)
        on = _moon_on()
        out = {"engine": "moonlight" if on else "tailremote", "installed": True, "sunshine": None, "paired": None, "pin": self._moon_pin,
               "running": _setup_step, "smooth": _host_cfg()["smooth"] is True, "oled": trmoon.is_oled(), "page": ""}
        if on:
            out["installed"] = await asyncio.to_thread(_has_moonlight)
            r = await asyncio.to_thread(_moon_find)
            out["sunshine"] = bool(r)
            if r:
                out["paired"] = await asyncio.to_thread(trmoon.paired, decky.DECKY_USER_HOME, r[1]["id"])
                out["page"] = f"https://{r[0]}:{trmoon.WEB_PORT}/pin"
        return out

    async def moon_smooth(self, on):
        """Even pictures before the least delay, from the next stream on."""
        _save_host_cfg(smooth=bool(on))
        await asyncio.to_thread(_moon_idle)
        return True

    async def moon_install(self):
        """Moonlight from Flathub. "" or what went wrong."""
        global _setup_step
        if _setup_step:
            return "The set-up is already running."

        def run():
            _copy_client()
            _flatpak("remote-add", "--user", "--if-not-exists", "flathub", FLATHUB, timeout=60)
            return _flatpak("install", "--user", "-y", "--noninteractive", "flathub", trmoon.APP, timeout=1800)
        _setup_step = "Installing Moonlight"
        try:
            r = await asyncio.to_thread(run)
            if await asyncio.to_thread(_has_moonlight):
                LOG.info("moonlight: installed")
                return ""
            LOG.info("moonlight: %s", (r.stderr or r.stdout)[-600:])
        except Exception as e:
            LOG.info("moonlight: install %s", e)
        finally:
            _setup_step = ""
        return "Moonlight couldn't be installed. Check the Deck's internet connection and free space, then try again."

    async def moon_pair(self):
        """Gets Moonlight's own pairing ready, with a PIN: the library entry then shows it, and Sunshine's page takes it."""
        r = await asyncio.to_thread(_moon_find)
        if not r:
            return {"ok": False, "why": NO_SUNSHINE}
        self._moon_pin = "%04d" % secrets.randbelow(10000)
        self._moon_pairing = r[1]["id"]
        await asyncio.to_thread(MOON.write, ["pair", r[0], "--pin", self._moon_pin])
        LOG.info("moonlight: pairing with @HOST")
        return {"ok": True, "pin": self._moon_pin, "page": f"https://{r[0]}:{trmoon.WEB_PORT}/pin"}

    async def prepare(self, kind="game"):
        """Before the library entry is started. kind: game, desktop or big. With Moonlight: the PC is awake, Sunshine
        answers and knows this Deck, and the launcher has the address that's best right now."""
        if not _moon_on():
            await asyncio.to_thread(MOON.write, None)
            return {"ok": True, "why": ""}
        no = lambda why: {"ok": False, "why": why}
        if not await asyncio.to_thread(_has_moonlight):
            return no("Moonlight isn't installed yet: press ..., then TailRemote, Streaming with.")
        if not _host_dns() and not _host_cfg()["name"]:
            r = await asyncio.to_thread(_find_hosts)
            if not _choose_host(r["hosts"]):
                return no("Choose your PC first: press ..., then TailRemote, Your PC.")
        r = await asyncio.to_thread(_moon_find)
        if not r:
            woke = await self._wake_if_needed("")
            if woke is False:
                return no("@HOST is asleep or off, and didn't wake")
            end = time.monotonic() + (90 if woke else 5)  # after a start, Sunshine comes up with the desktop
            while not r and time.monotonic() < end:
                await asyncio.sleep(1)
                r = await asyncio.to_thread(_moon_find)
        if not r:
            return no(NO_SUNSHINE)
        host, says, near = r
        if await asyncio.to_thread(trmoon.paired, decky.DECKY_USER_HOME, says["id"]) is False:
            return no("Moonlight isn't paired with @HOST yet: press ..., then TailRemote, Streaming with.")
        helper = await asyncio.to_thread(self._helper_now)
        if kind == "game" and not helper:
            return no(NO_HELPER)
        HOST.begin()
        HOST.helper, self._moon_live = helper, False
        args = _moon_args(host, trmoon.BIG if kind == "big" and not helper else trmoon.DESKTOP, near)
        await asyncio.to_thread(MOON.write, args)
        LOG.info("moonlight: ready, %s: %s", "on the home network" if near else "over Tailscale or the internet", " ".join(args[3:]))
        return {"ok": True, "why": ""}

    async def _moon_connected(self, me, wait=60):
        """"" once Moonlight shows the PC, else why not."""
        t0, seen = time.monotonic(), False
        while time.monotonic() - t0 < wait:
            if me != self._play_id:
                return "left"
            pid, args = await asyncio.to_thread(MOON.running)
            if pid and args[:1] == ["stream"]:
                seen = True
                if await self._moon_up():
                    return ""
            elif seen:
                return "Moonlight closed before it was connected."
            elif time.monotonic() - t0 > 30:
                return "Moonlight never opened."
            await asyncio.sleep(0.3)
        return "Moonlight couldn't connect to Sunshine on @HOST."

    async def _moon_up(self):
        """Whether Moonlight shows the PC; the first time, what goes with a stream."""
        if self._moon_live:
            return True
        if not await asyncio.to_thread(MOON.streaming):
            return False
        if not self._moon_live:
            self._moon_live = True
            LOG.info("moonlight: connected")
            if not HOST.helper:  # the library entry was opened by itself, or the plugin was loaded again
                HOST.helper = await asyncio.to_thread(self._helper_now)
            if HOST.helper:
                # No controller goes over it: it tells the PC that the Deck is here (full speed, no screen lock).
                HOST.open_link()
            await asyncio.to_thread(self._moon_volume)
        return True

    def _moon_volume(self):
        try:
            return trmoon.volume(self._volume, _run_env())
        except Exception as e:
            LOG.info("volume: %s", e)
            return 0

    async def _moon_play(self, appid, art, me):
        """A game with Moonlight: Sunshine sends the PC's screen, and the helper starts the game there as soon as
        Sunshine's controller is connected."""
        name = art.get("name") or "The game"
        self._prompt = self._prompt_state = None

        async def fail(why):
            LOG.info("play: %s", why)
            if me == self._play_id:
                await self.command("exit")
            return {"ok": False, "why": why}
        why = await self._moon_connected(me)
        if why == "left":
            return {"ok": False, "why": "left"}
        if why:
            return await fail(why)
        h = HOST.helper
        if not h:
            return await fail(NO_HELPER)
        app = _launch_id(appid, art)
        fps = trmoon.settings(_limits(), True, trmoon.is_oled())[2]
        code, j = await asyncio.to_thread(h.launch, app, bool(art.get("force")), fps)
        if me != self._play_id:
            return {"ok": False, "why": "left"}
        if code == 409 and j.get("error") == "busy":
            return {"ok": False, "why": "busy", "running": str((j.get("game") or {}).get("running") or "")}
        if code != 200:
            return await fail(str(j.get("error") or f"{name} couldn't be started on @HOST."))
        HOST.app, HOST.ran = app, False
        LOG.info("play: asked @HOST to start app %s", app)
        asked, quiet, was, away = None, time.monotonic(), None, 0
        while True:
            await asyncio.sleep(0.7)
            if me != self._play_id:
                return {"ok": False, "why": "left"}
            # The PC's screen is in the picture, so what Steam does there is seen; only its end matters here.
            away = 0 if (await asyncio.to_thread(MOON.running))[0] else away + 1
            if away > 2:
                return await fail("Moonlight closed while the game was starting.")
            g = await asyncio.to_thread(h.game) or {}
            now = time.monotonic()
            if g.get("app") == app:
                step = g.get("step") if isinstance(g.get("step"), dict) else {}
                state = (g.get("state"), g.get("done"), step.get("task"), step.get("waiting"))
                if state != was:
                    was, quiet = state, now
                    LOG.info("play: @HOST: %s %s", g.get("state"), step.get("task") or "")
                if g.get("state") == "running":
                    HOST.ran = True
                    if g.get("onScreen") is not False:
                        self._prompt = None
                        LOG.info("play: @HOST says the game is running")
                        return {"ok": True, "why": "game running"}
                if step.get("task") == "Cancelled":
                    await self.command("exit")
                    return {"ok": False, "why": "cancelled"}
                if step.get("task") == "Failed":
                    return await fail("launch failed on @HOST")
                if g.get("state") in ("not-started", "ended"):
                    return await fail(f"{name} never started on @HOST")
                p = g.get("prompt") if isinstance(g.get("prompt"), dict) else None
                if p and step.get("waiting") and p.get("request") in NATIVE:
                    key = "%s:%s" % (p.get("actionId"), p["request"])
                    if key != asked:
                        asked = key
                        self._prompt, self._prompt_state = dict(p, key=key, name=name), "pending"
                        LOG.info("play: Steam on @HOST asks %s; showing the Deck's own dialog", p["request"])
                elif self._prompt and not step.get("waiting"):
                    self._prompt = self._prompt_state = None
                if step.get("waiting") or g.get("state") in ("shaders", "downloading", "not-installed", "closing-other"):
                    quiet = max(quiet, now - 60)  # these take as long as they take
            if now - quiet > 180:
                return await fail(f"{name} didn't start on @HOST in time")

    async def _moon_pick(self, big):
        """Connect: the PC's desktop, or Big Picture."""
        me = self._play_id = getattr(self, "_play_id", 0) + 1

        async def then():
            why = await self._moon_connected(me)
            if why:
                LOG.info("pick: %s", why)
            elif big:
                HOST.big = True
                if HOST.helper:
                    LOG.info("pick: Big Picture through the helper: %s", await asyncio.to_thread(HOST.helper.bigpicture, True))
        self._pad_task = asyncio.create_task(then())
        for _ in range(60):
            if (await asyncio.to_thread(MOON.running))[0]:
                return True
            await asyncio.sleep(0.5)
        return False

    async def _moon_command(self, cmd):
        """What the Deck's menus ask of a stream, with Moonlight."""
        if cmd == "guide":
            return False
        ok = True
        if cmd in ("closeGame", "closeHost") or cmd == "leave" and HOST.big:
            ok = bool(HOST.helper and (HOST.app or HOST.big) and await asyncio.to_thread(HOST.helper.close, cmd == "closeHost"))
            LOG.info("command %s: %s", cmd, ok)
        if cmd == "closeHost":
            HOST.app = ""
            return ok
        if cmd != "exit" and HOST.big and HOST.helper:
            await asyncio.to_thread(HOST.helper.bigpicture, False)
        HOST.app, HOST.big, self._moon_live = "", False, False
        HOST.close_link()
        await asyncio.to_thread(MOON.stop)
        await asyncio.to_thread(_moon_idle)
        return True

    async def _moon_loop(self):
        """While Moonlight runs: a game that ends on the PC ends the stream, and a finished pairing closes Moonlight."""
        was = False
        while True:
            await asyncio.sleep(1 if was else 3)
            try:
                pid, args = await asyncio.to_thread(MOON.running)
                if not pid:
                    if was:
                        was = False
                        LOG.info("moonlight: closed")
                        if HOST.big and HOST.helper:
                            await asyncio.to_thread(HOST.helper.bigpicture, False)
                        if self._moon_live:
                            HOST.app, HOST.big, self._moon_live = "", False, False
                            HOST.close_link()
                        if self._moon_pin:
                            self._moon_pin = ""
                            await asyncio.to_thread(_moon_idle)
                    continue
                was = True
                if args[:1] == ["pair"]:
                    if self._moon_pairing and await asyncio.to_thread(trmoon.paired, decky.DECKY_USER_HOME, self._moon_pairing):
                        LOG.info("moonlight: paired with @HOST")
                        await asyncio.sleep(1)  # it writes its settings
                        await asyncio.to_thread(MOON.stop)
                    continue
                if not await self._moon_up():
                    continue
                await asyncio.to_thread(HOST.extras, "")  # the Deck's microphone
                if HOST.app and HOST.helper:
                    g = await asyncio.to_thread(HOST.helper.game)
                    if HOST.app and g and g.get("app") == HOST.app:
                        if g.get("state") == "running":
                            HOST.ran = True
                        elif g.get("state") == "ended" and HOST.ran:
                            LOG.info("moonlight: the game ended on @HOST")
                            await self.command("exit")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOG.info("moonlight: %s", e)

    def _look_again(self):
        """The helper may have been installed since the last look."""
        HOST.known = 0.0
        HOST.settle()
        HOST.known = 0.0

    async def _helper_loop(self):
        """While a stream from TailRemote runs: its page stays ready, the game's state goes there
        from the helper, and leaving the game ends the stream."""
        away = 0
        while True:
            await asyncio.sleep(1 if away < 10 else 3)  # no stream for a while: less often
            try:
                if not HOST.known:
                    continue
                v = _find(await asyncio.to_thread(_pages), True)
                if not v:
                    away += 1
                    if away == 10 and HOST.link:
                        DECKPAD.end()
                        PADS.end()
                        HOST.close_link()
                        LOG.info("helper: the stream is over")
                        if HOST.big and HOST.helper:
                            await asyncio.to_thread(HOST.helper.bigpicture, False)
                            HOST.big = False
                    continue
                away, ws = 0, v["webSocketDebuggerUrl"]
                await asyncio.to_thread(HOST.page, ws)
                await asyncio.to_thread(HOST.extras, ws)
                if HOST.leave:
                    HOST.leave = False
                    LOG.info("helper: View + Menu held")
                    await self.command("closeGame" if HOST.app else "leave")
                    continue
                if HOST.app and HOST.helper:
                    g = await asyncio.to_thread(HOST.helper.game)
                    if g and g.get("app") == HOST.app:
                        if g.get("state") == "running":
                            HOST.ran = True
                        if await asyncio.to_thread(_eval, ws, "trPanel.game(%s,%s)" % (json.dumps(HOST.app), json.dumps(g))) == 2:
                            LOG.info("helper: skip the shaders: %s", await asyncio.to_thread(HOST.helper.skip_shaders))
                        if g.get("state") == "ended" and HOST.ran:
                            LOG.info("helper: the game ended on @HOST")
                            await self.command("exit")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOG.debug("helper: %s", e)

    async def prompt_get(self):
        """The Steam question waiting for the Deck's own dialog, once; None when there's none."""
        if self._prompt and self._prompt_state == "pending":
            return self._prompt
        return None

    async def prompt_state(self, key, state, info=""):
        """The frontend's dialog: shown / failed (then the PC's screen is shown instead)."""
        if self._prompt and self._prompt.get("key") == key and state in ("shown", "failed"):
            LOG.info("play: Deck dialog for %s %s %s", self._prompt.get("request"), state, info)
            self._prompt_state = state
            return True
        return False

    async def prompt_answer(self, key, kind, value=""):
        """The answer picked in the Deck's dialog, sent to the PC's Steam."""
        p = self._prompt
        if not p or p.get("key") != key or kind not in ("eula", "option", "cancel", "continue", "cloud") or (kind == "cloud" and value not in ("KeepLocal", "KeepRemote")):
            LOG.info("play: answer %s %s for a question no longer open", kind, value)
            return False
        ok = False
        try:
            ok = bool(HOST.helper) and await asyncio.to_thread(HOST.helper.answer, HOST.app, str(p.get("actionId") or ""), kind, value)
        except Exception as e:
            LOG.info("play: answer send %s", e)
        LOG.info("play: Deck answered %s: %s %s (sent %s)", p.get("request"), kind, value, ok)
        self._prompt_state = "answered" if ok else "failed"
        return ok

    async def _wake_if_needed(self, name):
        """Remote Play wakes a sleeping host: if Tailscale says the PC is offline, send Wake-on-LAN
        and wait for it. None = can't tell (carry on), True = woke, False = stayed off."""
        on = await asyncio.to_thread(_host_online)
        if on is not False:
            return None
        try:
            mac = _host_mac()
        except ValueError as e:
            LOG.info("wake: %s", e)
            return False
        LOG.info("wake: @HOST offline; sending Wake-on-LAN")
        t0 = time.monotonic()
        sent_at = None
        seen_at = None  # TailRemote's window: closing it (Exit on the Deck) stops the wait
        # One burst, then quiet while the PC boots: a packet during its start-up must not
        # interrupt it. Send again only if it still isn't up after 90 s.
        while time.monotonic() - t0 < 200:
            if sent_at is None or time.monotonic() - sent_at > 90:
                sent_at = time.monotonic()
                try:
                    await asyncio.to_thread(_magic, mac)
                    LOG.info("wake: packet sent at %.0f s", sent_at - t0)
                except Exception as e:
                    LOG.info("wake: send %s", e)
                p = _find(await asyncio.to_thread(_pages), False)
                if p:
                    try:
                        await asyncio.to_thread(_eval, p["webSocketDebuggerUrl"], SETTEXT % (json.dumps("Waking @HOST..."), -1))
                    except Exception:
                        pass
            await asyncio.sleep(2)
            pg = await asyncio.to_thread(_pages)
            if _find(pg, False) or _find(pg, True):
                seen_at = time.monotonic()
            elif seen_at and time.monotonic() - seen_at > 8:
                LOG.info("wake: TailRemote closed while waking @HOST; stopped waiting")
                return False
            if await asyncio.to_thread(_host_online):
                LOG.info("wake: @HOST is up after %.0f s", time.monotonic() - t0)
                await asyncio.sleep(3)
                return True
        LOG.info("wake: @HOST didn't come up in 200 s")
        return False

    async def wake(self):
        """Quick-menu Wake the PC: send Wake-on-LAN now; reports Tailscale's view."""
        on = await asyncio.to_thread(_host_online)
        try:
            await asyncio.to_thread(_magic, _host_mac())
            LOG.info("wake: sent on request (@HOST online: %s)", on)
            return {"sent": True, "online": on}
        except Exception as e:
            return {"sent": False, "online": on, "error": str(e)}

    async def stats(self):
        v = _find(await asyncio.to_thread(_pages), True)
        if not v:
            return None
        try:
            await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], TASKHOOK)
            return await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], STATS)
        except Exception as e:
            LOG.info("stats: %s", e)
            return None

    async def perf_overlay(self, on):
        if _moon_on():  # Moonlight's own numbers, from the next stream on
            _save_host_cfg(numbers=bool(on))
            await asyncio.to_thread(_moon_idle)
            return bool(on)
        v = _find(await asyncio.to_thread(_pages), True)
        if not v:
            return False
        try:
            await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], TASKHOOK)
            r = await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], OVERLAY % ("true" if on else "false"))
            LOG.info("stats: on-screen numbers %s", "on" if on else "off")
            return bool(r)
        except Exception as e:
            LOG.info("stats overlay: %s", e)
            return False

    async def keep_skin(self, overlay=False):
        """Called while a stream runs: Steam-styled reconnect screen and stats hooks stay in the page
        (a reload would drop them)."""
        v = _find(await asyncio.to_thread(_pages), True)
        if not v:
            return False
        try:
            ws = v["webSocketDebuggerUrl"]
            for js in (TASKHOOK, RESKIN):
                await asyncio.to_thread(_eval, ws, js)
            st = await asyncio.to_thread(_eval, ws, "window.trPanel ? trPanel.status() : null") or {}
            if st.get("steam"):
                await asyncio.to_thread(_eval, ws, STEAMUI)
            if overlay and not await asyncio.to_thread(_eval, ws, "!!document.getElementById('tr-perf')"):
                await asyncio.to_thread(_eval, ws, OVERLAY % "true")
            await asyncio.to_thread(_apply_volume, ws, self._volume)
            return True
        except Exception as e:
            LOG.info("skin: %s", e)
            return False

    async def peek(self):
        """Test hook: what the viewer shows now (connection card, Steam prompt, stats corner)."""
        v = _find(await asyncio.to_thread(_pages), True)
        if not v:
            return None
        try:
            return await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], PEEK)
        except Exception as e:
            return {"error": str(e)}

    async def set_gain(self, volume):
        """The stream's volume in percent of this Deck's normal level (the PC sends its own level)."""
        try:
            self._volume = max(0, min(300, int(float(volume))))
        except Exception:
            return "bad volume"
        if self._moon_live:
            return "volume %s%% on %s audio stream(s)" % (min(100, self._volume), await asyncio.to_thread(self._moon_volume))
        v = _find(await asyncio.to_thread(_pages), True)
        if not v:
            return "not streaming"
        n = await asyncio.to_thread(_apply_volume, v["webSocketDebuggerUrl"], self._volume)
        r = f"volume {self._volume}% on {n} audio stream(s)"
        LOG.info(r)
        return r

    async def stream_limits(self, value=None):
        """Read (no value) or change the stream limits: fps, mbps, height; 0 = Automatic.
        Bandwidth changes a running stream at once, the others count from the next one."""
        if isinstance(value, dict):
            _save_host_cfg(stream={**_limits(), **{k: value[k] for k in ("fps", "mbps", "height") if k in value}})
            if "fps" in value and HOST.app and HOST.helper and not self._moon_live:
                await asyncio.to_thread(HOST.helper.frames, _limits()["fps"])
            if _moon_on():
                await asyncio.to_thread(_moon_idle)
            v = _find(await asyncio.to_thread(_pages), True)
            if v:
                try:
                    await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], "window.trPanel?.setStreamSettings ? (trPanel.setStreamSettings(%s), true) : false" % json.dumps(_limits()))
                except Exception as e:
                    LOG.info("stream limits: %s", e)
            LOG.info("stream limits: %s", _limits())
        cfg = _host_cfg()
        return {**_limits(), "window": cfg["window"] is not False, "mic": cfg["mic"] is True}

    async def stream_switch(self, name, on):
        """window: only the game's window in the picture; mic: this Deck's microphone on the PC."""
        if name in ("window", "mic"):
            _save_host_cfg(**{name: bool(on)})
            LOG.info("%s: %s", name, "on" if on else "off")
            v = _find(await asyncio.to_thread(_pages), True)
            if v and name == "window":
                await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], "window.trPanel?.windowOnly ? trPanel.windowOnly(%s) : 0" % ("true" if on else "false"))
        return await self.stream_limits()

    async def pads(self, items):
        """The controllers this Deck's Steam has, other than its own; from the frontend, on every change."""
        want = []
        for x in (items if isinstance(items, list) else [])[:8]:
            try:
                want.append({"i": int(x["i"]), "n": int(x["n"]), "id": "%04x%04x" % (int(x["vid"]) & 0xFFFF, int(x["pid"]) & 0xFFFF), "name": str(x.get("name") or "controller")[:60]})
            except (KeyError, TypeError, ValueError):
                pass
        PADS.want = want
        return True

    async def pad_players(self, mode=None):
        """Read (no value) or choose how the Deck's own controls go with another controller."""
        global _pad_mode
        if mode in _PAD_MODES:
            _save_host_cfg(pad_players=mode)
            _pad_mode = mode
            LOG.info("pads: players %s", mode)
        return _pad_players()

    async def _uncover(self, quiet=False):
        for t in [_find(await asyncio.to_thread(_pages), True), _find(await asyncio.to_thread(_pages), False)]:
            if t:
                try:
                    await asyncio.to_thread(_eval, t["webSocketDebuggerUrl"], UNCOVER_QUIET if quiet else UNCOVER)
                except Exception:
                    pass

    async def fetch_b64(self, url):
        url = str(url)
        if not url.startswith(("https://cdn.cloudflare.steamstatic.com/", "https://shared.cloudflare.steamstatic.com/",
                               "https://shared.fastly.steamstatic.com/", "https://cdn.fastly.steamstatic.com/",
                               "https://cdn.akamai.steamstatic.com/", "https://shared.akamai.steamstatic.com/")):
            return ""
        def get():
            with urllib.request.urlopen(url, timeout=8, context=_ctx()) as r:
                ct = r.headers.get("Content-Type", "")
                data = r.read(8_000_000)
            if not ct.startswith("image/"):
                return ""
            return f"data:{ct.split(';')[0]};base64," + base64.b64encode(data).decode()
        try:
            return await asyncio.to_thread(get)
        except Exception as e:
            LOG.info("art: %s: %s", url, e)
            return ""

    # The TailRemote shortcut is dressed as the game while it streams; its own art is kept here.
    async def art_backup(self):
        if os.path.isdir(BACKUP) and os.path.exists(os.path.join(BACKUP, "done")):
            n = len(glob.glob(os.path.join(BACKUP, "*", "*")))
            LOG.info("art: backup already there (%s files)", n)
        else:
            shutil.rmtree(BACKUP, ignore_errors=True)
            n = 0
            for i, g in enumerate(_grid_dirs()):
                d = os.path.join(BACKUP, str(i))
                os.makedirs(d, exist_ok=True)
                open(os.path.join(d, ".path"), "w").write(g)
                for f in glob.glob(os.path.join(g, f"{SHORTCUT}*")):
                    shutil.copy2(f, d)
                    n += 1
            open(os.path.join(BACKUP, "icon"), "w").write(json.dumps(_shortcut_icon()))
            open(os.path.join(BACKUP, "done"), "w").write("1")
            LOG.info("art: backed up %s files of the shortcut's own art", n)
        try:
            icon = json.loads(open(os.path.join(BACKUP, "icon")).read())
        except Exception:
            icon = None
        return {"files": n, "icon": icon}

    async def art_original(self):
        out = {}
        for d in sorted(glob.glob(os.path.join(BACKUP, "*", ""))):
            for f in glob.glob(os.path.join(d, f"{SHORTCUT}*")):
                stem, ext = os.path.splitext(os.path.basename(f))
                t = {f"{SHORTCUT}p": "0", f"{SHORTCUT}_hero": "1", f"{SHORTCUT}_logo": "2", f"{SHORTCUT}": "3"}.get(stem)
                if t and t not in out and ext.lower() in (".png", ".jpg", ".jpeg"):
                    mime = "png" if ext.lower() == ".png" else "jpeg"
                    out[t] = f"data:image/{mime};base64," + base64.b64encode(open(f, "rb").read()).decode()
            if out:
                break
        LOG.info("art: original art types %s", sorted(out))
        return out

    async def art_done(self):
        # Put back files Steam doesn't take through its API (logo position), then drop the backup.
        for d in glob.glob(os.path.join(BACKUP, "*", "")):
            try:
                g = open(os.path.join(d, ".path")).read()
                for f in glob.glob(os.path.join(d, f"{SHORTCUT}*.json")):
                    shutil.copy2(f, g)
            except Exception:
                pass
        shutil.rmtree(BACKUP, ignore_errors=True)
        LOG.info("art: shortcut restored, backup removed")

    async def save_icon(self, appid, icon_hash):
        appid, icon_hash = str(appid), str(icon_hash)
        if not appid.isdigit() or not icon_hash.isalnum():
            return ""
        path = os.path.join(decky.DECKY_PLUGIN_RUNTIME_DIR, f"icon-{appid}.jpg")
        hosts = ["shared.fastly.steamstatic.com/community_assets/images", "shared.cloudflare.steamstatic.com/community_assets/images",
                 "cdn.cloudflare.steamstatic.com/steamcommunity/public/images"]
        def get():
            for h in hosts:
                url = f"https://{h}/apps/{appid}/{icon_hash}.jpg"
                try:
                    with urllib.request.urlopen(url, timeout=8, context=_ctx()) as r:
                        data = r.read(2_000_000)
                    open(path, "wb").write(data)
                    LOG.info("art: icon from %s", h.split("/")[0])
                    return path
                except Exception as e:
                    LOG.info("art: icon %s: %s", h.split("/")[0], e)
            return ""
        return await asyncio.to_thread(get)

    async def deck_menu(self, open):
        _DeckPad.deck_menu = bool(open)

    async def command(self, cmd):
        if cmd not in ("exit", "guide", "closeGame", "closeHost", "leave"):
            return False
        if cmd in ("exit", "closeGame", "leave"):
            self._play_id = getattr(self, "_play_id", 0) + 1  # a launch still waiting is over
            self._prompt = self._prompt_state = None
            self._stop_connecting()
        if (await asyncio.to_thread(MOON.running))[0]:
            return await self._moon_command(cmd)
        v = _find(await asyncio.to_thread(_pages), True)
        if not v:
            return False
        if HOST.app and HOST.helper and HOST.helper.info.get("recording") and cmd in ("exit", "closeGame", "leave"):
            g = await asyncio.to_thread(HOST.helper.game) or {}
            try:
                await self._rec_send(v["webSocketDebuggerUrl"], "disconnect" if cmd == "exit" and g.get("state") == "running" else "exit")
            except Exception as e:
                LOG.info("recording: %s", e)
        if cmd == "guide":
            _DeckPad.guide_until = time.monotonic() + 0.15
            return DECKPAD.running()
        if cmd in ("closeGame", "closeHost"):
            ok = bool(HOST.helper and HOST.app and await asyncio.to_thread(HOST.helper.close, cmd == "closeHost"))
            LOG.info("command %s: %s", cmd, ok)
            if cmd == "closeHost":
                HOST.app = ""
                return ok
            cmd = "leave"
        if cmd in ("exit", "closeGame", "leave"):  # closeHost: the stream goes on, with its controller
            PADS.end()
            await asyncio.to_thread(DECKPAD.end, v["webSocketDebuggerUrl"])
        if cmd == "exit":
            # Leave the PC's game running (reconnect), and give Chrome back its normal level:
            # PipeWire remembers it for the next time.
            await asyncio.to_thread(_stream_volume, 100)
            await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], "window.__trKeep=1")
        if cmd == "leave":
            # Exit game on a desktop or Big Picture stream: the viewer's own Exit, so the PC is told
            # (and closes Big Picture) instead of finding the viewer gone.
            await asyncio.to_thread(_stream_volume, 100)
            cmd = "exit"
            if HOST.big and HOST.helper:
                await asyncio.to_thread(HOST.helper.close)  # a game that the Deck started; others stay
                await asyncio.to_thread(HOST.helper.bigpicture, False)
                HOST.big = False
        if cmd == "exit":
            HOST.app = ""
            HOST.close_link()
        try:
            ok = bool(await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], "window.trPanel ? (trPanel.exit(), true) : false"))
            LOG.info("command %s: %s", cmd, ok)
            return ok
        except Exception as e:
            LOG.info(f"command {cmd}: {e}")
            return False

    async def recording(self, value=None):
        """Whether the PC records the streams (it keeps the switch; this Deck remembers what it last set)."""
        # The helper on the PC records what it can see; None when there's none, or the PC can't.
        h = HOST.helper or await asyncio.to_thread(self._helper_now)
        if not h:
            return None
        j = await asyncio.to_thread(h.recording, (), **({} if value is None else {"on": bool(value)}))
        if value is not None:
            LOG.info("recording streams: %s", "on" if value else "off")
        return j.get("recording")

    async def mark_problem(self, text=""):
        """The user saw something wrong just now: a mark in the recording."""
        ok = bool(await self._rec_eval("window.trRec ? trRec.mark(%s) : false" % json.dumps(str(text)[:200])))
        LOG.info("recording: problem marked by the user%s", "" if ok else " (no stream page)")
        return ok

    def _helper_now(self):
        """The chosen PC's helper, with no stream open."""
        cfg = _host_cfg()
        d = cfg["direct"]
        if not d and not _host_dns():
            return None
        h = trhelper.Helper(d["ip"], d["code"]) if d else trhelper.Helper(_host_dns())
        return h if h.status() else None

    async def _rec_send(self, ws, stop=""):
        """The page's lines, and this Deck's own, to the helper."""
        lines = await asyncio.to_thread(_eval, ws, "window.trRec&&trRec.take?trRec.take():[]")
        n = list(REC_LOG.lines)[:100]
        lines = (lines if isinstance(lines, list) else []) + [{"type": "rec", "t": int(time.time() * 1000), "k": "deck", "deck": await asyncio.to_thread(_sensors), "log": n}]
        j = await asyncio.to_thread(HOST.helper.recording, lines, **({"stop": stop} if stop else {}))
        if j.get("ok"):
            for _ in n:
                REC_LOG.lines.popleft()

    async def _rec_eval(self, js):
        v = _find(await asyncio.to_thread(_pages), True)
        if not v:
            return None
        try:
            return await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], js)
        except Exception:
            return None

    async def _rec_loop(self):
        """While a stream runs: this Deck's log lines and sensors go into the recording."""
        streaming = False
        while True:
            await asyncio.sleep(2)
            try:
                if not (DECKPAD.running() or PADS.running()):
                    if streaming:
                        await asyncio.to_thread(DECK_JOURNAL.stop)
                    streaming = False
                    continue
                if not streaming:
                    streaming = True
                    old = (time.time() - 180) * 1000  # the launch, not the session before
                    while REC_LOG.lines and REC_LOG.lines[0][0] < old:
                        REC_LOG.lines.popleft()
                    await asyncio.to_thread(DECK_JOURNAL.start)
                v = _find(await asyncio.to_thread(_pages), True) if HOST.helper and HOST.app and HOST.helper.info.get("recording") else None
                if v:
                    await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], TASKHOOK)
                    await asyncio.to_thread(_eval, v["webSocketDebuggerUrl"], trhelper.RECORDER)
                    await self._rec_send(v["webSocketDebuggerUrl"])
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOG.debug("recording: %s", e)

    async def _main(self):
        self._rec_task = asyncio.get_running_loop().create_task(self._rec_loop())
        self._find_task = asyncio.get_running_loop().create_task(self._find_loop())
        self._help_task = asyncio.get_running_loop().create_task(self._helper_loop())
        self._moon_task = asyncio.get_running_loop().create_task(self._moon_loop())
        LOG.info("backend %s loaded; TailRemote ports %s; tailscale %s, @HOST online %s", VERSION, list(_candidate_ports()), _tailscale(), _host_online())

    async def _unload(self):
        for t in (getattr(self, "_rec_task", None), getattr(self, "_find_task", None), getattr(self, "_help_task", None), getattr(self, "_moon_task", None)):
            if t:
                t.cancel()
        self._stop_connecting()
        DECK_JOURNAL.stop()
        HOST.close_link()

    async def clear_viewer(self):
        pat = '--user-data-dir=[^ ]*tailremote-profile'

        def run():
            n = len(subprocess.run(['pgrep', '-f', '--', pat], capture_output=True, text=True).stdout.split())
            if not n:
                return 0
            subprocess.run(['pkill', '-f', '--', pat])
            time.sleep(2)
            subprocess.run(['pkill', '-9', '-f', '--', pat])
            for _ in range(10):
                if subprocess.run(['pgrep', '-f', '--', pat], capture_output=True).returncode:
                    break
                time.sleep(0.3)
            prof = os.path.join(decky.DECKY_USER_HOME, '.var/app/com.google.Chrome/tailremote-profile')
            for f in ('SingletonLock', 'SingletonSocket', 'SingletonCookie'):
                try:
                    os.unlink(os.path.join(prof, f))
                except OSError:
                    pass
            return n
        n = await asyncio.to_thread(run)
        if n:
            LOG.info('viewer: ended a leftover viewer (%d processes)', n)
        return n
