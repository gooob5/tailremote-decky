"""The plugin's background service from the picker to a stream and back, against a running official TailRemote with
Direct Network, without a Deck: python3 tests/service.py http://192.168.1.20:7444/t/ABC123 /path/to/chrome"""
import asyncio, os, socket, subprocess, sys, tempfile, time, types

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
TMP = tempfile.mkdtemp(prefix="tr-service-")
decky = types.ModuleType("decky")
for k in ("SETTINGS", "LOG", "RUNTIME"):
    setattr(decky, f"DECKY_PLUGIN_{k}_DIR", TMP)
decky.DECKY_USER_HOME, decky.DECKY_PLUGIN_DIR = TMP, ROOT
sys.modules["decky"] = decky
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True
import main as M

url, chrome = sys.argv[1:3]
bad, scans, evals = [], [], []


def counted(f, l):
    def g(*a):
        l.append(1)
        return f(*a)
    return g


M._find_ports, M._eval = counted(M._find_ports, scans), counted(M._eval, evals)


def check(name, ok, says=""):
    print(("ok    " if ok else "WRONG ") + name + (f": {says}" if says != "" else ""), flush=True)
    if not ok:
        bad.append(name)


async def until(f, seconds=40):
    end = time.monotonic() + seconds
    while True:
        r = await f()
        if r or time.monotonic() > end:
            return r
        await asyncio.sleep(0.5)


def free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def run():
    p = M.Plugin()

    async def page(want, connected=False):
        s = await p.status()
        return s["page"] == want and s["connected"] == connected and s
    r = await p.use_direct(url)
    check("the PC is taken with its link", r["ok"], r.get("why", ""))
    port, env = free(), {**os.environ, "HOME": TMP}
    with open(os.path.join(TMP, "out.log"), "w") as out:
        ps = [subprocess.Popen([sys.executable, "-I", os.path.join(ROOT, "client", "picker.py"), str(port)], env=env, stdout=out, stderr=out)]
        await asyncio.sleep(1)
        ps.append(subprocess.Popen([chrome, "--headless=new", f"--remote-debugging-port={free()}", f"--user-data-dir={TMP}/tailremote-profile",
                                    "--no-first-run", "--no-default-browser-check", "--no-sandbox", "--password-store=basic",
                                    "--autoplay-policy=no-user-gesture-required", "--window-size=1280,800", f"http://127.0.0.1:{port}/"], env=env, stdout=out, stderr=out))
        try:
            await p._main()
            check("the picker is found", bool(await until(lambda: page("picker"))))
            for n in ("a stream", "another one after it"):
                check(f"{n}: picked", await p.pick(False))
                check(f"{n}: connected", bool(await until(lambda: page("viewer", True))))
                check(f"{n}: the helper is known", bool(M.HOST.helper))
                scans.clear(), evals.clear()
                await asyncio.sleep(12)
                check(f"{n}: it stays up without looking through the processes", bool(await page("viewer", True)) and not scans, f"{len(scans)} looks, {len(evals)} calls to the page in 12 s")
                check(f"{n}: left", await p.command("leave"))
                check(f"{n}: back at the picker", bool(await until(lambda: page("picker"))))
        finally:
            await p._unload()
            for x in ps[::-1]:
                x.terminate()
                x.wait(10)


asyncio.run(run())
print("WRONG: " + (", ".join(bad) or "nothing"))
if bad:
    with open(os.path.join(TMP, "tailremote-panel.log")) as f:
        print(f.read()[-6000:])
    with open(os.path.join(TMP, "out.log")) as f:
        print(f.read()[-2000:])
sys.exit(1 if bad else 0)
