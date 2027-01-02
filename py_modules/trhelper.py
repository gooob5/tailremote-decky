"""The official TailRemote and this plugin: finding PCs on the home network, the helper program that runs
beside TailRemote on the PC (Steam games, controllers), and what the official viewer page lacks."""
import http.client, json, logging, os, re, socket, struct, subprocess, threading, time

LOG = logging.getLogger("tailremote-panel")
HELPER_PORT = 7446
DIRECT_PORT = 7444


# ---------- PCs on the home network (TailRemote's Direct Network), over mDNS ----------
SERVICE = "_tailremote._tcp.local"

def _name(labels):
    return b"".join(bytes([len(x)]) + x for x in (l.encode() for l in labels.split("."))) + b"\0"

def mdns_query():
    """A question for PTR records, answered to this address alone (the QU bit)."""
    return struct.pack(">6H", 0, 0, 1, 0, 0, 0) + _name(SERVICE) + struct.pack(">HH", 12, 0x8001)

def _read_name(b, i, depth=0):
    out = []
    while True:
        n = b[i]
        if n & 0xC0 == 0xC0:
            if depth > 10:
                raise ValueError("name")
            out += _read_name(b, (n & 0x3F) << 8 | b[i + 1], depth + 1)[0]
            return out, i + 2
        i += 1
        if not n:
            return out, i
        if len(out) > 40:
            raise ValueError("name")
        out.append(b[i:i + n].decode("utf-8", "replace"))
        i += n

def mdns_parse(b):
    """The TXT entries of TailRemote's records in an answer: [{name, os, host, port, scheme, url}]."""
    found = []
    try:
        q, *counts = struct.unpack(">4H", b[4:12])
        i = 12
        for _ in range(q):
            i = _read_name(b, i)[1] + 4
        for _ in range(min(sum(counts), 60)):
            name, i = _read_name(b, i)
            typ, _, _, ln = struct.unpack(">HHIH", b[i:i + 10])
            i += 10
            if typ == 16 and ".".join(name).lower().endswith(SERVICE):
                d, j = {}, i
                while j < i + ln:
                    s = b[j + 1:j + 1 + b[j]].decode("utf-8", "replace")
                    j += 1 + b[j]
                    k, eq, v = s.partition("=")
                    if eq:
                        d[k.lower()] = v[:200]
                found.append(d)
            i += ln
    except (IndexError, struct.error, ValueError):
        pass
    return found

def private_ip(s):
    """An address on a home network, or a Tailscale one: the code never goes out over the open internet."""
    m = re.fullmatch(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})", str(s))
    if not m or any(int(x) > 255 for x in m.groups()):
        return False
    a, b = int(m[1]), int(m[2])
    return a == 10 or a == 192 and b == 168 or a == 172 and 16 <= b < 32 or a == 169 and b == 254 or a == 100 and 64 <= b < 128

def discover(wait=1.5):
    """PCs that offer Direct Network here: [{name, os, ip, port}]."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    hosts = {}
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        s.settimeout(0.2)
        end, again = time.monotonic() + wait, 0.0
        while time.monotonic() < end:
            if time.monotonic() >= again:
                again = time.monotonic() + 0.6
                s.sendto(mdns_query(), ("224.0.0.251", 5353))
            try:
                b, (ip, _) = s.recvfrom(9000)
            except socket.timeout:
                continue
            for d in mdns_parse(b):
                h = found_host(d, ip)
                if h:
                    hosts[(h["name"], h["ip"])] = h
    except OSError as e:
        LOG.info("home network: %s", e)
    finally:
        s.close()
    return sorted(hosts.values(), key=lambda h: h["name"].lower())

def found_host(d, sender):
    """A PC from its own announcement; only at the address it was sent from."""
    if d.get("scheme") != "http" or not private_ip(sender) or not str(d.get("port", "")).isdigit():
        return None  # with a url it's one that's reached over Tailscale
    port = int(d["port"])
    return {"name": (d.get("name") or sender)[:40], "os": d.get("os", "")[:20], "ip": sender, "port": port} if 0 < port < 65536 else None

def clean_code(code):
    """A Direct Network code, or the whole address with one, as people type or paste it: (code, ip, port)."""
    s = str(code).strip()
    m = re.fullmatch(r"(?:http://)?([\d.]+)(?::(\d+))?/(?:t/|\?token=)([^/?&\s]+)/?", s, re.I)
    ip, port = "", 0
    if m:
        ip, port, s = m[1], int(m[2] or 80), m[3]
    s = re.sub(r"\s", "", s)
    if len(s.replace("-", "")) == 6:
        s = s.replace("-", "").upper().replace("O", "0").replace("I", "1").replace("L", "1")
    return (s if re.fullmatch(r"[A-Za-z0-9_.~-]{4,64}", s) else ""), ip, port

_sessions = {}  # (ip, port, code) -> the cookie TailRemote gave for it

def _session(ip, port, code, timeout):
    """Sign in with the code, as TailRemote's own page does. (HTTP status, "name=value" of its cookie)"""
    c = http.client.HTTPConnection(ip, port, timeout=timeout)
    try:
        # method and code: since 2.6.0, which answers with a cookie of its own; token: before, when it was the code itself.
        c.request("POST", "/api/auth", json.dumps({"method": "code", "code": code, "token": code}),
                  {"Origin": f"http://{ip}" + (f":{port}" if port != 80 else ""), "Content-Type": "application/json"})
        r = c.getresponse()
        r.read(10_000)
        cookie = (r.getheader("Set-Cookie") or "").split(";")[0].strip()
        return r.status, cookie if cookie.startswith(("tr_sess=", "tr_auth=", "tr_direct=")) else ""
    finally:
        c.close()

def direct_status(ip, port, code, timeout=3):
    """TailRemote's status with that code. None: not there; "code": it doesn't take the code."""
    who = (ip, port, code)
    try:
        for _ in range(2):  # once more when the session it gave before has ended
            known = who in _sessions
            if not known:
                status, cookie = _session(ip, port, code, timeout)
                if status in (401, 403, 429):
                    return "code"
                if status != 200 or not cookie:
                    return None
                _sessions[who] = cookie
            c = http.client.HTTPConnection(ip, port, timeout=timeout)
            try:
                c.request("GET", "/api/status", headers={"Cookie": _sessions.get(who, "")})
                r = c.getresponse()
                b = r.read(200_000)
            finally:
                c.close()
            if r.status not in (401, 403, 429):
                j = json.loads(b)
                return j if isinstance(j, dict) and j.get("platform") else None
            _sessions.pop(who, None)
            if not known:
                break
        return "code"
    except (OSError, ValueError, http.client.HTTPException):
        return None


# ---------- the helper on the PC ----------
class Helper:
    def __init__(self, host, code="", port=HELPER_PORT):
        self.host, self.code, self.port = host, code, port
        self.info = {}

    def headers(self):
        h = {"X-TailRemote-Deck": "1"}
        if self.code:
            h["Authorization"] = "TailRemote " + self.code
        return h

    def call(self, method, path, body=None, timeout=4):
        """(HTTP status, answer); status 0 when it isn't there."""
        try:
            c = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
            c.request(method, path, None if body is None else json.dumps(body), {**self.headers(), "Content-Type": "application/json"})
            r = c.getresponse()
            j = json.loads(r.read(100_000) or b"{}")
            c.close()
            return r.status, j if isinstance(j, dict) else {}
        except (OSError, ValueError, http.client.HTTPException) as e:
            return 0, {"error": str(e)}

    def status(self, timeout=3):
        code, j = self.call("GET", "/v1/status", timeout=timeout)
        if code == 200 and j.get("helper"):
            self.info = j
            return j
        return None

    def game(self):
        j = self.status()
        return j.get("game") if j else None

    def launch(self, app, force, fps=0, screen=""):
        # Longer than the other calls: the PC may put the Deck's settings for the game in place first.
        return self.call("POST", "/v1/launch", {"app": str(app), "force": bool(force), "fps": int(fps), "screen": screen}, 20)

    def close(self, force=False):
        """End the stream's game, or its launch. force: also one that was running before the Deck came."""
        return self.call("POST", "/v1/close", {"force": bool(force)}, 8)[0] == 200

    def answer(self, app, action, kind, value):
        """Steam's question on the PC, answered here."""
        return self.call("POST", "/v1/answer", {"app": str(app), "action": str(action), "kind": kind, "value": str(value)}, 15)[0] == 200

    def recording(self, lines=(), **more):
        """Lines for the PC's recording of the stream; on: its switch; stop: why the stream ends."""
        code, j = self.call("POST", "/v1/recording", {"lines": list(lines), **more}, 6)
        return j if code == 200 else {}

    def skip_shaders(self):
        code, j = self.call("POST", "/v1/skip-shaders", {}, 12)
        return code == 200 and j.get("ok") is True

    def bigpicture(self, on, screen=""):
        return self.call("POST", "/v1/bigpicture", {"open": bool(on), "screen": screen}, 8)[0] == 200

    def frames(self, fps):
        """The most frames a second the game should draw; 0: no wish."""
        return self.call("POST", "/v1/frames", {"fps": int(fps)})[0] == 200

    def screen(self, name="", w=0, h=0):
        """That screen of the PC in another size while the Deck streams, no name: its own again.
        (size, why not, whether it was in that size already)"""
        code, j = self.call("POST", "/v1/screen", {"screen": name, "w": int(w), "h": int(h)}, 30)
        return (str(j.get("size") or ""), "", j.get("same") is True) if code == 200 else ("", str(j.get("error") or code), False)

    def connect(self, path="/v1/input"):
        s = socket.create_connection((self.host, self.port), timeout=5)
        try:
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            req = f"GET {path} HTTP/1.1\r\nHost: deck\r\nConnection: Upgrade\r\nUpgrade: tailremote-deck\r\n"
            s.sendall((req + "".join(f"{k}: {v}\r\n" for k, v in self.headers().items()) + "\r\n").encode())
            head = b""
            while b"\r\n\r\n" not in head:
                d = s.recv(1)  # not into the messages that follow
                if not d or len(head) > 8000:
                    raise OSError("closed")
                head += d
            if b" 101 " not in head.split(b"\r\n")[0]:
                raise OSError(head.split(b"\r\n")[0].decode("latin1")[:80])
            s.settimeout(3)
            return s
        except BaseException:
            s.close()
            raise


class Mic:
    """This Deck's microphone, sent to the PC for as long as this lives."""
    def __init__(self, helper, argv, env=None):
        self.helper, self.argv, self.env = helper, argv, env
        self.stop, self.sent = threading.Event(), 0
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        said = False
        while not self.stop.is_set():
            s = p = None
            try:
                s = self.helper.connect("/v1/mic")
                p = subprocess.Popen(self.argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.env)
                LOG.info("microphone: on")
                said = False
                while not self.stop.is_set():
                    b = p.stdout.read(1920)  # 20 ms
                    if len(b) < 1920:
                        raise OSError("this Deck's microphone ended")
                    s.sendall(b)
                    self.sent += 1
            except OSError as e:
                if not said and not self.stop.is_set():
                    LOG.info("microphone: %s; trying again", e)
                said = True
            finally:
                if p:
                    p.kill()
                    p.wait()
                    p.stdout.close()
                if s:
                    s.close()
            self.stop.wait(2)
        LOG.info("microphone: off")

    def close(self):
        self.stop.set()


class Link:
    """The controllers' connection to the helper: stays up, says what it was told again after a break."""
    def __init__(self, helper, on_haptic=None, on_rumble=None):
        self.helper, self.on_haptic, self.on_rumble = helper, on_haptic, on_rumble
        self.stop, self.sock, self.lock = threading.Event(), None, threading.Lock()
        self.ids = self.mode = None
        self.up, self.ups = threading.Event(), 0  # connected now, and how many times
        threading.Thread(target=self._run, daemon=True).start()

    def send(self, kind, data=b""):
        with self.lock:
            if kind == b"I":
                self.ids = data
            elif kind == b"M":
                self.mode = data
            return self._put(kind, data)

    def _put(self, kind, data):
        if not self.sock:
            return False
        try:
            self.sock.sendall(kind + bytes([len(data)]) + data)
            return True
        except OSError:
            self._cut()
            return False

    def _cut(self):
        s, self.sock = self.sock, None
        self.up.clear()
        if s:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _run(self):
        said = False
        while not self.stop.is_set():
            try:
                s = self.helper.connect()
            except OSError as e:
                if not said:
                    LOG.info("helper: controllers can't connect: %s", e)
                said = True
                self.stop.wait(1)
                continue
            said = False
            with self.lock:
                self.sock = s
                for kind, data in ((b"M", self.mode), (b"I", self.ids)):
                    if data is not None:
                        self._put(kind, data)
                self.ups += 1
                self.up.set()
            LOG.info("helper: controllers connected")
            threading.Thread(target=self._alive, args=(s,), daemon=True).start()
            try:
                self._read(s)
            except OSError as e:
                if not self.stop.is_set():
                    LOG.info("helper: controllers: %s; connecting again", e)
            with self.lock:
                if self.sock is s:
                    self._cut()
            s.close()
            self.stop.wait(0.3)

    def _alive(self, s):
        while not self.stop.wait(2):
            with self.lock:
                if self.sock is not s:
                    return
                self._put(b"K", b"")

    def _read(self, s):
        b = b""
        while not self.stop.is_set():
            try:
                d = s.recv(4096)
            except socket.timeout:
                continue
            if not d:
                raise OSError("closed by the PC")
            b += d
            while len(b) >= 2 and len(b) >= 2 + b[1]:
                kind, data, b = b[:1], b[2:2 + b[1]], b[2 + b[1]:]
                try:
                    if kind == b"H" and len(data) == 64 and self.on_haptic:
                        self.on_haptic(data)
                    elif kind == b"R" and len(data) == 7 and self.on_rumble:
                        self.on_rumble(*struct.unpack("<BHHH", data))
                except OSError as e:
                    LOG.info("helper: rumble refused: %s", e)

    def close(self):
        with self.lock:
            if self.sock:
                self._put(b"O", b"")
            self.stop.set()
            self._cut()


def pad_message(i, st):
    """A controller's state (buttons, x, y, rx, ry, lt, rt) as the helper takes it."""
    b, *axes, lt, rt = st
    c = lambda v: max(-32768, min(32767, int(v)))
    return struct.pack("<BI4hBB", i, b & 0x1FFFF, *map(c, axes), max(0, min(255, int(lt))), max(0, min(255, int(rt))))


# ---------- the official viewer page ----------
# It has no interface for launchers, so this adds the one the plugin talks to (window.trPanel), with what the
# page can do itself; games and controllers go through the helper. %s: {back: where Exit goes, screen: ...}.
SHIM = r"""(o=>{const $=i=>document.getElementById(i),v=$('screen');
if(!v||!$('stage')||!$('connection'))return 0;if(window.trPanel)return window.trPanel.official?1:3;
const S={app:'',running:false,game:null,steam:false};
const sid=()=>performance.getEntriesByType('resource').map(r=>(r.name.match(/\/api\/sessions\/([^\/?]+)/)||[])[1]).filter(Boolean).pop()||'';
const api=(p,m,b)=>fetch(p,{method:m||'GET',headers:b?{'Content-Type':'application/json'}:{},body:b?JSON.stringify(b):undefined}).then(async r=>{if(!r.ok)throw new Error(r.status+' '+(await r.text()).slice(0,120));return r.json().catch(()=>({}))});
const up=()=>!!(v.srcObject&&v.videoWidth>0&&$('connection').hidden);
performance.setResourceTimingBufferSize(2000);
const post=()=>{performance.getEntriesByType('resource').length>1500&&performance.clearResourceTimings()};setInterval(post,60000);
const limits={fps:0,mbps:0,height:0,...o.limits};let shown='';
// On Linux TailRemote sends each of a game's 30 pictures twice; told 30, it would make each twice as large.
const push=()=>{const s=sid();if(!s||!up())return;shown=s;const b={};if(limits.fps)b.fps=[30,60,90].find(f=>f>=limits.fps&&(f>30||!o.linux))||120;if(limits.mbps){b.maxBitrateMbps=limits.mbps;b.updateBitrate=true;if(!b.fps)b.fps=60}
 if(Object.keys(b).length)api('/api/sessions/'+encodeURIComponent(s)+'/stream','POST',b).catch(()=>{shown=''})};
setInterval(()=>{if(up()&&sid()!==shown)push()},1000);
// Sent once, the bandwidth limit didn't always hold (80 Mb/s under a limit of 50): say it again.
setInterval(()=>{if(limits.mbps)push()},15000);
// How many lines of the PC's screen are sent. The viewer asks for as many as this Deck shows; a limit asks for
// fewer, and when only a window of the screen is shown, the whole screen needs more for the window to be sharp.
// The PC takes this only in the request for a stream, so a change makes a new one.
const st=$('stage');let win=null,winOn=o.window!==false,exact=false,sent=0,need=0,steady=0,cutKey='';
const lines=()=>Math.round(innerHeight*(devicePixelRatio||1)),only=()=>winOn&&S.running&&!S.steam?win:null;
const want=()=>{const c=only(),h=limits.height;if(!c)return h||lines();
 return Math.min(c[5],Math.round(h?h*c[5]/c[3]:c[5]*Math.min(innerWidth/c[2],innerHeight/c[3])*(devicePixelRatio||1)))};
const ask=window.fetch;window.fetch=function(u,i){try{if(i&&i.body&&String(u&&u.url||u).split('?')[0].endsWith('/api/offer')){const b=JSON.parse(i.body),n=want();sent=n;exact=limits.height>0;
 if(n!==lines()){b.maxHeight=Math.max(320,n);b.maxWidth=Math.max(b.maxWidth||0,b.maxHeight*4)}
 if(limits.mbps)b.maxBitrateMbps=limits.mbps;
 i={...i,body:JSON.stringify(b)}}}catch(e){}return ask.call(window,u,i)};
// Fewer lines are asked for again too, a little later: a game that was in a window only while it started would
// otherwise stay at the window's size, far more than this Deck shows.
setInterval(()=>{if(!up())return;const n=want(),s=sent||lines(),off=limits.height||exact?Math.abs(n/s-1)>.05:n>s*1.15||n<s/1.15;
 steady=off&&Math.abs(n-need)<8?steady+1:0;need=n;if(steady>=(n<s?8:2)){steady=0;sent=n;$('reconnect').click()}},700);
// Only the game's window: the viewer's stage becomes so large that the window fills this Deck, and the rest is
// cut away. The pointer still meets what it's over, as the viewer measures its stage itself.
const cut=()=>{const c=only(),k=c?[...c,innerWidth,innerHeight].join():'';if(k===cutKey)return;cutKey=k;const z=st.style;
 if(!c){for(const p of ['left','top','right','bottom','width','height','clipPath'])z[p]='';return}
 const [x,y,w,h,W,H]=c,s=Math.min(innerWidth/w,innerHeight/h),px=n=>n+'px';z.right=z.bottom='auto';z.width=px(W*s);z.height=px(H*s);
 z.left=px((innerWidth-w*s)/2-x*s);z.top=px((innerHeight-h*s)/2-y*s);z.clipPath='inset('+[y,W-x-w,H-y-h,x].map(n=>px(n*s)).join(' ')+')'};
addEventListener('resize',cut);
// The PC's screen for this stream: as it is, matched to this Deck, or an extra one of the Deck's size.
let made='',asked=false,screenSays='';
const cur=()=>decodeURIComponent(location.pathname.split('/')[2]||'');
const fit=async()=>{if(asked||!o.screen||o.screen==='same'||!up()||sessionStorage.getItem('tr.picked'))return;asked=true;
 try{const h=await api('/api/status'),mac=h.platform==='macos',w=o.w||1280,t=o.h||800,size=mac?{width:w,height:t,hiDPI:false}:{width:w,height:t};
  if(o.screen==='virtual'){if(!h.virtualDisplays){screenSays='no virtual displays on this PC';return}
   if((h.displays||[]).some(d=>d.isVirtual&&d.id===cur())){return}
   const old=(h.displays||[]).find(d=>d.isVirtual),d=old||await api('/api/displays','POST',size);if(!old)sessionStorage.setItem('tr.made',d.id);
   window.__trKeep=1;location.assign('/display/'+encodeURIComponent(d.id));return}
  if(!h.displayModes){screenSays='this PC can\'t change its screen size';return}
  const d=(h.displays||[]).find(d=>d.id===cur());
  if(h.platform==='linux'&&d&&!d.isVirtual)return; // the helper does
  await api('/api/displays/'+encodeURIComponent(cur())+'/mode','POST',{...size,sessionID:sid()});made='match';screenSays='matched'}
 catch(e){const m=String(e.message||e);screenSays=/^4(04|22)/.test(m)?'this PC can\'t change its screen size':m}};
setInterval(fit,700);
const undo=async()=>{const id=sessionStorage.getItem('tr.made');sessionStorage.removeItem('tr.made');sessionStorage.removeItem('tr.picked');
 const opt=(m,b)=>({method:m,keepalive:true,headers:{'Content-Type':'application/json'},body:b});
 if(id)await fetch('/api/displays/'+encodeURIComponent(id),opt('DELETE')).catch(()=>{});
 else if(made==='match')await fetch('/api/displays/'+encodeURIComponent(cur())+'/mode',opt('POST',JSON.stringify({restore:true,sessionID:sid()}))).catch(()=>{})};
// Louder than the PC sends it: through a limiter, so that peaks aren't cut off. Only when more is asked for, as it
// takes the sound out of the player and adds a few milliseconds.
const boost=g=>{const b=window.__trb,ms=v.srcObject,a=ms&&ms.getAudioTracks()[0];
 if(b&&(g<=1||!a||b.a!==a)){try{b.c.close()}catch(e){}window.__trb=null}
 if(g>1&&a&&!window.__trb)try{const c=new AudioContext({latencyHint:'interactive'}),n=c.createGain(),l=c.createDynamicsCompressor();
  l.threshold.value=-3;l.knee.value=0;l.ratio.value=20;l.attack.value=.002;l.release.value=.1;
  c.createMediaStreamSource(new MediaStream([a])).connect(n).connect(l).connect(c.destination);window.__trb={c,n,a};
  c.onstatechange=()=>{if(window.__trb&&window.__trb.c===c)v.volume=c.state==='running'?0:1};c.resume().catch(()=>{})}catch(e){window.__trb=null}
 if(window.__trb)window.__trb.n.gain.value=Math.min(4,g)/1.2175; // the limiter itself makes everything 1.2175 times louder
 v.volume=window.__trb&&window.__trb.c.state==='running'?0:1;return 1};
// Steam's shaders can take minutes; the game also runs without them.
const skip=on=>{let b=$('tr-skip');if(!on){b&&b.remove();return}if(b){document.body.appendChild(b);return}
 b=document.createElement('button');b.id='tr-skip';b.textContent='Skip';b.style.cssText='position:fixed;left:50%%;bottom:7vh;transform:translateX(-50%%);z-index:2147483647;background:rgba(255,255,255,.16);color:#fff;border:0;border-radius:3px;font:500 20px Motiva Sans,Arial,sans-serif;padding:12px 44px';
 b.onclick=()=>{S.skip=true;b.textContent='Skipping...';b.disabled=true};document.body.appendChild(b)};
const tell=(k,d)=>{const j=d?JSON.stringify(d):'';if(j===(S[k]||''))return;S[k]=j;if(d)say({...d,state:k})};
const say=d=>window.dispatchEvent(new CustomEvent('tailremote-game-state',{detail:d}));
window.trPanel={official:true,send:()=>false,exit:async()=>{await Promise.race([undo(),new Promise(r=>setTimeout(r,1500))]);if(o.back)location.assign(o.back);else window.close()},
 guide:()=>false,closeGame:()=>false,launchApp:(app,force)=>false,fresh:app=>{Object.assign(S,{app,last:'',running:false,game:null,skip:false,task:'',prompt:'',steamSays:''});skip(false);return 1},
 // The PC's screens, and another one in this stream. The page is loaded again for it, as the viewer's own links do.
 screens:async()=>((await api('/api/status')).displays||[]).map(d=>({id:String(d.id),name:String(d.name||d.id),w:d.width,h:d.height,extra:!!d.isVirtual,main:!!d.primary,on:String(d.id)===cur()})),
 show:async id=>{if(id===cur())return 1;if(made==='match')await undo();sessionStorage.setItem('tr.picked','1');window.__trKeep=1;location.assign('/display/'+encodeURIComponent(id));return 1},
 // TailRemote's picture stands still when its screen changes size: a new stream has it again.
 says:(t,again)=>{screenSays=t;if(again)setTimeout(()=>$('reconnect').click(),500);return 1},windowOnly:on=>{winOn=!!on;cut();return 1},shown:()=>({window:only(),lines:sent}),
 streamSettings:()=>limits,setStreamSettings:x=>{Object.assign(limits,x);push();return limits},
 status:()=>({connected:up(),steam:S.steam,path:location.pathname,app:S.app,gameRunning:S.running,gameState:S.game,screen:screenSays}),
 // From the plugin: what the helper on the PC says about the game.
 game:(app,g)=>{S.app=app||'';if(!g)return 1;const st=g.state;S.running=st==='running'&&g.onScreen!==false;win=g.window||null;cut();if(S.running)S.game=null;
  tell('task',g.step);tell('prompt',g.prompt);const v2=g.steam?JSON.stringify(g.steam):'';if(v2&&v2!==S.steamSays){S.steamSays=v2;say({...g.steam,state:'steam'})}skip(st==='shaders');const d=JSON.stringify([st,g.done,g.total,g.pct]);
  if(d!==S.last){S.last=d;if(['downloading','not-installed','launching','busy','shaders','not-started'].includes(st)){S.game={state:st,done:g.done,total:g.total,pct:g.pct,running:g.running};say(S.game)}}if(S.skip){S.skip=false;return 2}return 1},setGain:boost,
 big:on=>{S.steam=!!on;cut();return 1}};
return 2})(%s)"""


# For the PC's recording of a stream: once a second what this Deck received, decoded and really showed. The
# plugin fetches the lines (take) and sends them to the helper. Needs window.__trStats (main.TASKHOOK).
RECORDER = r"""(()=>{if(window.trRec)return 1;const v=document.getElementById('screen');if(!v)return 0;
const Q=[],push=l=>{Q.push({type:'rec',t:Date.now(),...l});if(Q.length>900)Q.shift();return true};
let sh={n:0,max:0,slow:[],at:0,p:0,missed:0},last={};
const frame=(now,m)=>{if(sh.at){const g=now-sh.at;if(g>sh.max)sh.max=g;if(g>34&&sh.slow.length<40)sh.slow.push([Date.now(),Math.round(g)]);const j=m.presentedFrames-sh.p-1;if(j>0)sh.missed+=j}
 sh.n++;sh.at=now;sh.p=m.presentedFrames;v.requestVideoFrameCallback(frame)};v.requestVideoFrameCallback&&v.requestVideoFrameCallback(frame);
setInterval(()=>{const c=!!(window.trPanel&&trPanel.status().connected),s=window.__trStats||{},l={k:'s',conn:c?'connected':'disconnected',vis:document.visibilityState==='visible'?1:0,show:{n:sh.n,max:Math.round(sh.max),slow:sh.slow,missed:sh.missed}};
 sh={...sh,n:0,max:0,slow:[],missed:0};
 if(s.t&&s.t!==last.t){const d=(k,f)=>((s[k]||{})[f]||0)-((last[k]||{})[f]||0),f=d('v','framesDecoded'),b=d('v','jitterBufferEmittedCount');
  if(s.v&&last.v&&s.v.id===last.v.id&&f>=0)l.v={recv:d('v','framesReceived'),dec:f,drop:d('v','framesDropped'),freeze:d('v','freezeCount'),freezeMs:Math.round(d('v','totalFreezesDuration')*1000),lost:d('v','packetsLost'),nack:d('v','nackCount'),pli:d('v','pliCount'),
   kbps:Math.round(d('v','bytesReceived')*8/Math.max(1,d('v','timestamp'))),decMs:f>0?+(d('v','totalDecodeTime')*1000/f).toFixed(2):null,bufMs:b>0?+(d('v','jitterBufferDelay')*1000/b).toFixed(1):null,w:s.v.frameWidth||0,h:s.v.frameHeight||0};
  if(s.a&&last.a)l.a={lost:d('a','packetsLost'),concealed:d('a','concealedSamples')-d('a','silentConcealedSamples'),samples:d('a','totalSamplesReceived')};
  if(s.p)l.rtt=Math.round((s.p.currentRoundTripTime||0)*1000);last=s}
 push(l)},1000);
document.addEventListener('visibilitychange',()=>push({k:'page',what:document.visibilityState}));
window.addEventListener('error',e=>push({k:'page',what:'error',text:String(e.message).slice(0,300)}));
window.addEventListener('unhandledrejection',e=>push({k:'page',what:'rejection',text:String(e.reason).slice(0,300)}));
window.trRec={push,mark:t=>push({k:'mark',text:String(t||'').slice(0,200)}),enable:()=>false,take:()=>Q.splice(0,200)};return 2})()"""
