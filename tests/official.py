"""The plugin's own code against a running official TailRemote with Direct Network, without a Deck:

    python3 tests/official.py http://192.168.1.20:7444/t/ABC123 linux /path/to/chrome

The second word is the system it must say it is. Without a browser, only what needs none. The build runs this
on Linux (official-linux.sh), Windows and macOS (.github/workflows/official.yml); "helper" as a fourth word: the
helper must be there too. It connects for real: it ends another stream."""
import json, os, subprocess, sys, tempfile, time, types, urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
TMP = tempfile.mkdtemp(prefix="tr-official-")
decky = types.ModuleType("decky")
decky.DECKY_PLUGIN_SETTINGS_DIR = decky.DECKY_PLUGIN_LOG_DIR = decky.DECKY_PLUGIN_RUNTIME_DIR = decky.DECKY_USER_HOME = TMP
decky.DECKY_PLUGIN_DIR = ROOT
sys.modules["decky"] = decky
if os.name == "nt":
    sys.modules["fcntl"] = types.ModuleType("fcntl")
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True
import main as M
import trhelper as T

url, platform = sys.argv[1], sys.argv[2]
chrome = sys.argv[3] if len(sys.argv) > 3 else ""
bad = []


def check(name, ok, says=""):
    print(("ok    " if ok else "WRONG ") + name + (f": {says}" if says != "" else ""), flush=True)
    if not ok:
        bad.append(name)


def until(f, seconds=30):
    end = time.monotonic() + seconds
    while True:
        try:
            r = f()
        except Exception as e:
            r, err = None, e
        else:
            err = None
        if r or time.monotonic() > end:
            return r if r or not err else print("     ", err)
        time.sleep(0.5)


code, ip, port = T.clean_code(url)
check("the address with its code is understood", bool(code and ip and port), (len(code), port))
check("a wrong code is refused", M._probe_direct({"ip": ip, "port": port, "code": "WRONG2"}) == "code")
def raw(timeout=20):
    t = time.monotonic()
    q = urllib.request.Request(f"http://{ip}:{port}/api/status", headers={"Cookie": T._session(ip, port, code, timeout)[1]})
    try:
        with urllib.request.urlopen(q, timeout=timeout) as a:
            says = f"{a.status}, {len(a.read())} bytes"
    except Exception as e:
        says = f"{e}"
    return f"{says} after {time.monotonic() - t:.1f} s"


print("      its status:", raw(), "; again:", raw())
h = until(lambda: M._probe_direct({"ip": ip, "port": port, "code": code}))
h = h if isinstance(h, dict) else {}
check("it answers", h.get("platform") == platform, {k: h.get(k) for k in ("platform", "helper", "steam", "controller")})
near = until(lambda: [x for x in T.discover(2) if x["port"] == port], 8) or []
print("      found on the network by itself:", [(x["os"], x["port"]) for x in near])

if "helper" in sys.argv[4:]:
    check("the helper takes TailRemote's code", h.get("helper") is True)
sys.path.insert(0, os.path.join(ROOT, "client"))
import picker
try:
    says = picker.status(f"http://{ip}:{port}", code)
except Exception as e:
    says = {"error": str(e)}
check("the picker's list can ask it too", says.get("platform") == platform, says.get("error", ""))

if h.get("helper"):
    link = T.Link(T.Helper(ip, code))
    check("controllers can connect to the helper", link.up.wait(8))
    link.close()

if chrome:
    log = open(os.path.join(TMP, "chrome.log"), "w")
    b = subprocess.Popen([chrome, "--headless=new", "--remote-debugging-port=9333", "--user-data-dir=" + os.path.join(TMP, "c"), "--no-first-run",
                          "--no-default-browser-check", "--no-sandbox", "--password-store=basic", "--autoplay-policy=no-user-gesture-required", "--window-size=1280,800", url], stdout=log, stderr=log)
    try:
        def page():
            with urllib.request.urlopen("http://127.0.0.1:9333/json", timeout=3) as r:
                return next(p["webSocketDebuggerUrl"] for p in json.load(r) if p["type"] == "page" and p["url"].startswith("http://" + ip))
        ws = until(page)
        check("the viewer opens with the code", bool(ws))
        o = {"back": "about:blank", "screen": "same", "w": 1280, "h": 800, "limits": {"fps": 60, "mbps": 5}}
        ready = until(lambda: M._eval(ws, T.SHIM % json.dumps(o))) if ws else 0
        check("the viewer page is as the plugin expects it", ready in (1, 2), ready)
        st = until(lambda: (lambda s: s if s and s.get("connected") else None)(M._eval(ws, "trPanel.status()"))) if ready else None
        check("the picture arrives", bool(st), st or (ws and M._eval(ws, "document.body.innerText.slice(0,300)")))
        if st:
            n = "(document.getElementById('screen').getVideoPlaybackQuality().totalVideoFrames)"
            a = M._eval(ws, n)
            check("and moves on", bool(until(lambda: M._eval(ws, n) > a, 15)), f"{a}, then {M._eval(ws, n)} frames")
            M._eval(ws, "trPanel.game('10',{state:'downloading',done:1,total:2}),1")
            check("a game's state reaches the page", (M._eval(ws, "trPanel.status()") or {}).get("gameState", {}).get("state") == "downloading")
            M._eval(ws, M.TASKHOOK)
            M._eval(ws, M.PROMPTHOOK)
            g = {"state": "shaders", "step": {"task": "ShowEula", "waiting": True, "detail": ""}, "prompt": {"request": "ShowEula", "actionId": "3"}, "steam": {"ds": 1}}
            M._eval(ws, f"trPanel.game('10',{json.dumps(g)}),1")
            x = M._eval(ws, M.STATUS) or {}
            check("Steam's steps and questions reach it", (x["task"] or {}).get("task") == "ShowEula" and (x["prompt"] or {}).get("actionId") == "3" and (x["steam"] or {}).get("ds") == 1 and (x["gs2"] or {}).get("state") == "shaders", x)
            M._eval(ws, "trPanel.game('10',{state:'shaders',pct:7}),trPanel.game('10',{state:'shaders',pct:42}),1")
            check("and how far the shaders are", ((M._eval(ws, M.STATUS) or {}).get("gs2") or {}).get("pct") == 42)
            M._eval(ws, "document.getElementById('tr-skip').click(),1")
            check("shaders can be skipped", M._eval(ws, "trPanel.game('10',{state:'launching'})") == 2 and not M._eval(ws, "!!document.getElementById('tr-skip')"))
            M._eval(ws, "trPanel.game('10',{state:'running',onScreen:false}),1")
            early = M._eval(ws, "trPanel.status().gameRunning")
            M._eval(ws, "trPanel.game('10',{state:'running',onScreen:true}),1")
            check("a game counts once it has a window", early is False and M._eval(ws, "trPanel.status().gameRunning") is True)
            loud = until(lambda: M._eval(ws, "trPanel.setGain(2),(window.__trb||{c:{}}).c.state==='running'&&document.getElementById('screen').volume===0"), 8)
            check("the sound can be made louder", bool(loud), M._eval(ws, "[document.getElementById('screen').srcObject.getAudioTracks().length,window.__trb?__trb.c.state:'none']"))
            M._eval(ws, "trPanel.setGain(1),1")
            check("and normal again", M._eval(ws, "!window.__trb&&document.getElementById('screen').volume===1"))
            M._eval(ws, T.RECORDER)
            time.sleep(4)
            took = [l for l in M._eval(ws, "trRec.take()") if l.get("v")]
            check("its numbers can be recorded", bool(took) and took[-1]["v"]["w"] > 0, took[-1:])
            screens = M._eval(ws, "trPanel.screens()") or []
            check("its screens are listed", sum(x["on"] for x in screens) == 1, [(x["w"], x["h"], x["on"]) for x in screens])
            other = next((x for x in screens if not x["on"]), None)
            if other:
                M._eval(ws, f"trPanel.show({json.dumps(other['id'])})")
                until(lambda: M._eval(ws, T.SHIM % json.dumps(o)) == 2)
                check("another one can be shown", bool(until(lambda: M._eval(ws, "trPanel.status().connected && trPanel.screens()"))) and
                      next(x["on"] for x in M._eval(ws, "trPanel.screens()") if x["id"] == other["id"]))
            M._eval(ws, "trPanel.exit(),1")
            check("leaving goes back", bool(until(lambda: not any(p["url"].startswith("http://" + ip) for p in json.load(urllib.request.urlopen("http://127.0.0.1:9333/json", timeout=3))), 10)))
    finally:
        b.terminate()
print("WRONG:", bad if bad else "nothing")
sys.exit(bool(bad))
