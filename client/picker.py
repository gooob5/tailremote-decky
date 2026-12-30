#!/usr/bin/python3 -I
"""TailRemote picker: lists tailnet hosts answering on the viewer port, serves a
controller-friendly menu on 127.0.0.1, and exits when the launcher stops it."""
import json, os, shutil, ssl, subprocess, sys, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DIRECT = os.path.expanduser("~/.config/tailremote/direct.json")
CFG_PATH = os.path.expanduser("~/.config/tailremote/picker.json")
HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "picker.html")

def cfg():
    try: return json.load(open(CFG_PATH))
    except Exception: return {}

def tailscale():
    """Its command: Gaming Mode doesn't have every place it can be in PATH."""
    for t in (shutil.which("tailscale"), "/usr/bin/tailscale", "/opt/tailscale/tailscale", os.path.expanduser("~/.local/bin/tailscale"),
              "/var/lib/extensions/tailscale/usr/bin/tailscale"):
        if t and os.access(t, os.X_OK): return t
    return "tailscale"

def probe(dns, port):
    """TailRemote's own status if it answers there (with a valid certificate for `dns`), else None."""
    try:
        with urllib.request.urlopen(f"https://{dns}:{port}/api/status", timeout=3, context=ssl.create_default_context()) as r:
            st = json.loads(r.read(200000))
        return st if isinstance(st, dict) and st.get("platform") else None
    except Exception:
        return None

def helper(host, code=""):
    """The Deck helper beside the official TailRemote: can it start Steam games there?"""
    try:
        r = urllib.request.Request(f"http://{host}:7446/v1/status", headers={"X-TailRemote-Deck": "1", **({"Authorization": "TailRemote " + code} if code else {})})
        with urllib.request.urlopen(r, timeout=3) as a: return json.loads(a.read(100000)).get("steam") is True
    except Exception: return False

SESSIONS = {}
def status(base, code):
    """TailRemote's status with its code: signed in as its own page does (method, code: since 2.6.0; token: before)."""
    for _ in range(2):
        known = base in SESSIONS
        if not known:
            r = urllib.request.Request(base + "/api/auth", json.dumps({"method": "code", "code": code, "token": code}).encode(), {"Origin": base, "Content-Type": "application/json"})
            with urllib.request.urlopen(r, timeout=3) as a: SESSIONS[base] = (a.headers.get("Set-Cookie") or "").split(";")[0]
        try:
            with urllib.request.urlopen(urllib.request.Request(base + "/api/status", headers={"Cookie": SESSIONS[base]}), timeout=3) as a: return json.loads(a.read(200000))
        except urllib.error.HTTPError:
            SESSIONS.pop(base, None)
            if not known: raise

def direct():
    """The PC chosen in the plugin that's reached on the home network, without Tailscale."""
    try: known = json.load(open(DIRECT))
    except Exception: return []
    out = []
    for d in known if isinstance(known, list) else []:
        try:
            base = f"http://{d['ip']}:{int(d['port'])}"
            st = status(base, d["code"])
            out.append({"name": d["name"], "dns": d["key"], "desc": f"{d['ip']}, on this network", "os": st.get("platform", ""), "url": f"{base}/t/{d['code']}",
                        "bigpicture": helper(d["ip"], d["code"])})
        except Exception: pass
    return out

def scan():
    r = tailnet(); d = direct()
    if d: r = {**r, "hosts": d + r["hosts"]}; r.pop("error", None)
    r.setdefault("query", "mode=game&steam=1&res=deck"); r.setdefault("return_param", "return")
    return r

def tailnet():
    c = cfg(); port = int(c.get("port", 7443)); alias = c.get("aliases", {}); bp = set(c.get("bigpicture_hosts", []))
    try:
        st = json.loads(subprocess.run([tailscale(), "status", "--json"], capture_output=True, text=True, timeout=8).stdout)
    except Exception as e:
        return {"error": f"tailscale: {e}", "hosts": []}
    if st.get("BackendState") != "Running":
        return {"error": "Tailscale is not connected", "hosts": []}
    peers = [p for p in (st.get("Peer") or {}).values() if p.get("Online") and p.get("DNSName") and p.get("OS") not in ("iOS", "android", "tvOS")]
    def one(p):
        dns = p["DNSName"].rstrip(".")
        st = probe(dns, port)
        if not st: return None
        short = dns.split(".")[0]
        return {"name": alias.get(short, st.get("name") or p.get("HostName") or short), "dns": dns, "os": p.get("OS", ""),
                "url": f"https://{dns}:{port}", "bigpicture": short in bp or st.get("steam") is True or "steam" not in st and helper(dns)}
    with ThreadPoolExecutor(16) as ex:
        hosts = [h for h in ex.map(one, peers) if h]
    hosts.sort(key=lambda h: h["name"].lower())
    return {"hosts": hosts, "query": c.get("bigpicture_query", "mode=game&steam=1&res=deck"), "return_param": c.get("return_param", "return")}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body, ctype):
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        if self.path == "/api/hosts": self.send(200, json.dumps(scan()).encode(), "application/json")
        elif self.path == "/": self.send(200, open(HTML, "rb").read(), "text/html; charset=utf-8")
        else: self.send(404, b"", "text/plain")
    def do_POST(self):
        if self.path == "/api/quit":
            open(os.path.expanduser("~/.local/state/tailremote/launcher.log"),"a").write(__import__("time").strftime("%F %T")+" picker: quit POST received\n"); self.send(200, b"bye", "text/plain"); open(os.environ["TR_QUIT"], "w").close() if os.environ.get("TR_QUIT") else None
        else: self.send(404, b"", "text/plain")

if __name__ == "__main__":
    if "--scan" in sys.argv: print(json.dumps(scan(), indent=1)); sys.exit()
    srv = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H); srv.serve_forever()
