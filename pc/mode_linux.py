# GNOME: gives one screen another size for as long as this runs, and then its own back.
# screen, width, height. Says one line: "ok 1280x720", or what is wrong. Ends when its input does.
# The change is a temporary one to GNOME: it's never saved, so a new login has the owner's own screens.
import sys


def pick(modes, w, h):
    """The mode for a picture of w x h: that size, else the next larger one. At 60 Hz GNOME's capture drops
    frames (about 38 of 60 reach the Deck), so a screen that can go faster never goes down to 60: the smallest
    size with 100 Hz or more, at its fastest. Only a screen with no such mode gets one near 60."""
    ok = [m for m in modes if m["w"] >= w and m["h"] >= min(h, w * 9 // 16) and m["hz"] > 49]
    fast = [m for m in ok if m["hz"] > 99]
    if fast:
        return min(fast, key=lambda m: (m["w"] * m["h"], -m["hz"]))
    return min(ok, key=lambda m: (m["w"] * m["h"], abs(m["hz"] - 60)), default=None)


def arrange(screens, name, size):
    """The screens after one of them changed to size: those right of it and below it close up."""
    t = next(s for s in screens if name in s["names"])
    dx, dy = t["w"] - size[0], t["h"] - size[1]
    out = []
    for s in screens:
        s = dict(s)
        if s["names"] == t["names"]:
            s.update(w=size[0], h=size[1])
        else:
            if s["x"] >= t["x"] + t["w"]:
                s["x"] -= dx
            elif s["y"] >= t["y"] + t["h"]:
                s["y"] -= dy
        out.append(s)
    return out


def main(name, w, h):
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)

    def call(method, args=None):
        d = "org.gnome.Mutter.DisplayConfig"
        return bus.call_sync(d, "/org/gnome/Mutter/DisplayConfig", d, method, args, None, 0, 5000, None)

    def state():
        serial, monitors, logical, props = call("GetCurrentState").unpack()
        mons = {}
        for (con, *_), modes, p in monitors:
            ms = [{"id": m[0], "w": m[1], "h": m[2], "hz": m[3], "scales": m[5], "now": bool(m[6].get("is-current"))} for m in modes]
            mons[con] = {"modes": ms, "now": next((m for m in ms if m["now"]), None), "props": {k: p[k] for k in ("color-mode", "rgb-range") if k in p}}
        scr = []
        for x, y, scale, turn, first, ms, _ in logical:
            m = mons[ms[0][0]]["now"]
            a, b = (m["h"], m["w"]) if turn % 2 else (m["w"], m["h"])
            by = scale if props.get("layout-mode", 1) == 1 else 1
            scr.append({"x": x, "y": y, "w": round(a / by), "h": round(b / by), "scale": scale, "turn": turn, "first": first, "names": [i[0] for i in ms]})
        return serial, mons, scr, props

    def apply(scr, mode, mons, serial, props):
        extra = {"layout-mode": GLib.Variant("u", props["layout-mode"])} if props.get("supports-changing-layout-mode") and "layout-mode" in props else {}
        for keep in (True, False):  # older GNOMEs don't know the colour settings
            ls = [(s["x"], s["y"], s["scale"], s["turn"], s["first"],
                   [(n, mode[n], {k: GLib.Variant("u", v) for k, v in mons[n]["props"].items()} if keep else {}) for n in s["names"]]) for s in scr]
            try:
                call("ApplyMonitorsConfig", GLib.Variant("(uua(iiduba(ssa{sv}))a{sv})", (serial, 1, ls, extra)))
                return
            except GLib.Error:
                if not keep:
                    raise

    serial, mons, before, props = state()
    t = next((s for s in before if name in s["names"]), None)
    if not t:
        return "GNOME has no such screen"
    if t["turn"] % 2 or len(t["names"]) > 1:
        return "a turned or mirrored screen stays as it is"
    was = {n: mons[n]["now"]["id"] for s in before for n in s["names"]}
    m = pick(mons[name]["modes"], w, h)
    if not m:
        return "the screen has no smaller size"
    now = mons[name]["now"]
    changed = m["w"] * m["h"] < now["w"] * now["h"]
    if changed:
        after = arrange(before, name, (m["w"], m["h"]))
        for s in after:
            if name in s["names"]:
                s["scale"] = 1.0
        apply(after, {**was, name: m["id"]}, mons, serial, props)
        now = m
    print("ok %dx%d" % (now["w"], now["h"]), flush=True)
    sys.stdin.read()
    if changed:
        serial, mons, scr, props = state()
        # Somebody who changed the screens in between wants them that way.
        if name in mons and mons[name]["now"] and mons[name]["now"]["id"] == m["id"] and {n for s in scr for n in s["names"]} == set(was):
            apply(before, was, mons, serial, props)


if __name__ == "__main__":
    import signal
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, signal.SIG_IGN)  # its input ends too, and then the screen gets its size back
    try:
        why = main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
    except Exception as e:
        why = "GNOME refused: %s" % str(e)[:150]
    if why:
        print(why, flush=True)
