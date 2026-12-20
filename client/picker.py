#!/usr/bin/python3 -I
"""TailRemote picker: lists tailnet hosts answering on the viewer port, serves a
controller-friendly menu on 127.0.0.1, and exits when the launcher stops it."""
import json, os, socket, ssl, subprocess, sys, threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CFG_PATH = os.path.expanduser("~/.config/tailremote/picker.json")
HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "picker.html")

def cfg():
    try: return json.load(open(CFG_PATH))
    except Exception: return {}

def probe(dns, port):
    """True if a TLS handshake with a valid cert for `dns` works on port."""
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((dns, port), timeout=2.5) as s:
            with ctx.wrap_socket(s, server_hostname=dns):
                return True
    except Exception:
        return False

def scan():
    c = cfg(); port = int(c.get("port", 7443)); alias = c.get("aliases", {}); bp = set(c.get("bigpicture_hosts", []))
    try:
        st = json.loads(subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=8).stdout)
    except Exception as e:
        return {"error": f"tailscale: {e}", "hosts": []}
    if st.get("BackendState") != "Running":
        return {"error": "Tailscale is not connected", "hosts": []}
    peers = [p for p in st.get("Peer", {}).values() if p.get("Online") and p.get("DNSName")]
    def one(p):
        dns = p["DNSName"].rstrip(".")
        if not probe(dns, port): return None
        short = dns.split(".")[0]
        return {"name": alias.get(short, p.get("HostName") or short), "dns": dns, "os": p.get("OS", ""),
                "url": f"https://{dns}:{port}", "bigpicture": short in bp}
    with ThreadPoolExecutor(16) as ex:
        hosts = [h for h in ex.map(one, peers) if h]
    hosts.sort(key=lambda h: h["name"].lower())
    return {"hosts": hosts, "query": c.get("bigpicture_query", ""), "return_param": c.get("return_param", "")}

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
