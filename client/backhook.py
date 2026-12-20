#!/usr/bin/python3 -I
"""Injects a 'back to picker' hook into every page Chrome loads (via DevTools protocol).
Hold View+Menu (gamepad buttons 8+9) for ~2.5s (fallback; the viewer's own 1.2s chord comes first), or press Ctrl+Alt+Home, to return to the picker.
Usage: backhook.py <devtools-port> <picker-url>"""
import base64, hashlib, json, os, socket, struct, sys, time, urllib.request
WEBHID_WORKAROUNDS = False  # False: no WebHID auto-grant, no steamdeck-hello workaround (reverted 2120)

PORT, PICKER = int(sys.argv[1]), sys.argv[2]
ORIGIN = PICKER.rstrip("/")
JS = r"""(()=>{ if(window.top!==window||location.origin===%(o)s||window.__trBack)return; window.__trBack=1;
const D=window.__trd={sent:[],pcs:[],t0:Date.now()};
const hx=u=>[...u].map(x=>x.toString(16).padStart(2,'0')).join('');
const wrap=(P,k)=>{if(!P)return;const o=P.send;P.send=function(d){try{const r={t:Date.now()-D.t0,k};
 if(d instanceof ArrayBuffer||ArrayBuffer.isView(d)){const u=new Uint8Array(d.buffer||d,d.byteOffset||0,d.byteLength);r.n=u.length;r.h=hx(u.subarray(0,80))}else{r.s=String(d).slice(0,240);r.n=r.s.length}
 if((r.h||'').startsWith('43')||(r.h||'').startsWith('42')){const k=r.h.slice(0,2);D['n'+k]=(D['n'+k]||0)+1;D['last'+k]=r;(D['ring'+k]=D['ring'+k]||[]).push(r);if(D['ring'+k].length>400)D['ring'+k].shift()}else{if(typeof d==='string')D.jch=this;D.sent.push(r);if(D.sent.length>3000)D.sent.shift()}}catch(e){}return o.apply(this,arguments)}};
wrap(window.WebSocket&&WebSocket.prototype,'ws');wrap(window.RTCDataChannel&&RTCDataChannel.prototype,'dc');
 D.hello=async()=>{const ch=D.jch;if(!ch||ch.readyState!=='open')return 'wait: no open channel';const g=await navigator.hid.getDevices();const dev=g.find(d=>d.opened&&d.vendorId===0x28de&&d.productId===0x1205);if(!dev)return 'wait: no opened device';  const q=async(cmd)=>{const out=new Uint8Array(64);out.set(cmd);for(let i=0;i<3;i++){await dev.sendFeatureReport(0,out);const v=await dev.receiveFeatureReport(0);let b=new Uint8Array(v.buffer,v.byteOffset,v.byteLength);if(b.length===65&&b[0]===0)b=b.subarray(1);b=b.subarray(0,64);if(b[0]===cmd[0])return b}return new Uint8Array(0)};  let attrs=new Uint8Array(0),serial=attrs;try{attrs=await q([0x83]);serial=await q([0xae,0x15,0x01])}catch(e){}  ch.send(JSON.stringify({type:'steamdeck-hello',attrs:hx(attrs),serial:hx(serial)}));D.hd=1;return 'sent'}; const O=window.RTCPeerConnection;if(O&&!O.__w){const W=function(...a){const p=new O(...a);D.pcs.push(p);return p};W.prototype=O.prototype;W.__w=1;window.RTCPeerConnection=W}

const go=()=>{location.href=%(p)s};
addEventListener('keydown',e=>{if(e.ctrlKey&&e.altKey&&e.key==='Home')go()},true);
let since=0;setInterval(()=>{for(const g of navigator.getGamepads()){if(!g)continue;
 if(g.buttons[8]?.pressed&&g.buttons[9]?.pressed){since=since||Date.now();if(Date.now()-since>2500)go()}else since=0}},100);
})();""" % {"o": json.dumps(ORIGIN), "p": json.dumps(PICKER)}

class WS:
    def __init__(self, url):
        host, rest = url[5:].split("/", 1); h, p = host.split(":")
        self.s = socket.create_connection((h, int(p)), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /{rest} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf: buf += self.s.recv(4096)
        assert b" 101 " in buf.split(b"\r\n")[0]; self.n = 0
    def call(self, method, params=None, wait=True):
        self.n += 1; data = json.dumps({"id": self.n, "method": method, "params": params or {}}).encode()
        mask = os.urandom(4); l = len(data)
        hdr = b"\x81" + (bytes([0x80 | l]) if l < 126 else b"\xfe" + struct.pack(">H", l) if l < 65536 else b"\xff" + struct.pack(">Q", l))
        self.s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
        if not wait: return None
        while True:  # read frames until our reply id
            b1, b2 = self._n(2); ln = b2 & 0x7F
            if ln == 126: ln = struct.unpack(">H", self._n(2))[0]
            elif ln == 127: ln = struct.unpack(">Q", self._n(8))[0]
            payload = self._n(ln)
            try:
                m = json.loads(payload)
                if m.get("id") == self.n: return m
            except Exception: pass
    def _n(self, n):
        d = b""
        while len(d) < n:
            c = self.s.recv(n - len(d))
            if not c: raise EOFError
            d += c
        return d

def pages():
    try: return [t for t in json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=3)) if t.get("type") == "page"]
    except Exception: return []


import subprocess, threading
HERE = os.path.dirname(os.path.abspath(__file__))
def evaluate(ws, expr, gesture=False, await_=True):
    m = ws.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": await_, "userGesture": gesture})
    return (m.get("result", {}).get("result", {}) or {}).get("value")

def ensure_hid_grant(t):
    """Chrome keeps WebHID grants for serial-less devices for the browser session only, and a kiosk has no
    visible chooser. So: ask for the Deck controller on the viewer origin and answer the chooser with a
    virtual keyboard (Tab, Down, Enter) -- only when the chooser is really open -- then reload so the viewer
    attaches it on its own."""
    try:
        time.sleep(7)
        ws = WS(t["webSocketDebuggerUrl"])
        if evaluate(ws, "!!document.getElementById('deckButton')&&!!navigator.hid") is not True: return
        if evaluate(ws, "navigator.hid.getDevices().then(d=>d.length)") not in (0, None): return
        evaluate(ws, "window.__trGrant='pending';navigator.hid.requestDevice({filters:[{vendorId:0x28de,productId:0x1205,usagePage:0xffff}]}).then(d=>window.__trGrant='ok '+d.length,e=>window.__trGrant='ERR '+e.name);1", gesture=True, await_=False)
        time.sleep(2.5)
        if evaluate(ws, "String(window.__trGrant)") == "pending":  # chooser is open
            subprocess.run([sys.executable, "-I", os.path.join(HERE, "dev", "vkbd.py"), "TAB", "DOWN", "ENTER"], capture_output=True, timeout=20)
            time.sleep(1.5)
        got = evaluate(ws, "navigator.hid.getDevices().then(d=>d.length)")
        print("hid grant:", evaluate(ws, "String(window.__trGrant)"), "devices", got, file=sys.stderr)
        if got:
            ws.call("Runtime.evaluate", {"expression": "location.reload()"}, wait=False)  # viewer attaches granted devices on load
        ws.s.close()
    except Exception as e:
        print("grant failed:", e, file=sys.stderr)

tried = {}; running = set()

def poke_hello(t):
    try:
        ws = WS(t["webSocketDebuggerUrl"])
        r = evaluate(ws, "window.__trd&&!window.__trd.hd&&!window.__trd.sent.some(r=>/steamdeck-hello/.test(r.s||""))&&window.__trd.hello?window.__trd.hello():null")
        if r == "sent": print("hello sent to host", file=sys.stderr)
        ws.s.close()
    except Exception as e:
        print("hello failed:", e, file=sys.stderr)
last_poke = {}
sessions = {}  # target id -> open WS. The script lives only while the socket stays open.
while True:  # keeps running until the launcher kills it
    live = {t["id"]: t for t in pages()}
    for tid in [k for k in sessions if k not in live]:
        try: sessions.pop(tid).s.close()
        except Exception: pass
    for tid, t in live.items():
        if WEBHID_WORKAROUNDS and ':7443' in t.get('url','') and time.time() - last_poke.get(tid, 0) > 2:
            last_poke[tid] = time.time(); threading.Thread(target=poke_hello, args=(t,), daemon=True).start()
        key = (tid, t.get('url','').split('/')[2] if ':7443' in t.get('url','') else None)
        if WEBHID_WORKAROUNDS and key[1] and tried.get(key, 0) < 2 and key not in running:
            tried[key] = tried.get(key, 0) + 1; running.add(key)
            threading.Thread(target=lambda t=t, key=key: (ensure_hid_grant(t), running.discard(key)), daemon=True).start()
        if tid in sessions: continue
        try:
            ws = WS(t["webSocketDebuggerUrl"])
            ws.call("Page.enable")  # required, or the script is not applied to new documents
            ws.call("Page.addScriptToEvaluateOnNewDocument", {"source": JS})
            ws.call("Runtime.evaluate", {"expression": JS}); sessions[tid] = ws
        except Exception as e:
            print("hook failed:", e, file=sys.stderr)
    for tid in list(sessions):  # drain the event stream so Chrome never blocks on us
        try:
            sessions[tid].s.setblocking(False)
            while True:
                d = sessions[tid].s.recv(65536)
                if not d: raise EOFError
        except BlockingIOError: pass
        except Exception: sessions.pop(tid, None)
        finally:
            try: sessions[tid].s.setblocking(True); sessions[tid].s.settimeout(10)
            except Exception: pass
    time.sleep(1)
