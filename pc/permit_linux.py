# GNOME: keeps the owner's answers to "share this screen" usable for TailRemote. One pass; prints what it did.
#
# TailRemote holds a key, and GNOME a record under that key which names the screen. When that screen is switched
# off, GNOME can't find it, starts without a picture and overwrites the record with "no screen"; TailRemote then
# throws its key away and GNOME asks, usually with nobody there. From then on every stream fails, also with the
# screen back on. So this keeps each record as the owner's answer made it, puts that same record back, and hands
# TailRemote the key to a screen that's on. It never makes a record for a screen the owner didn't choose, and
# drops one that was taken away.
import json
import os
import sys
import time

GONE = 90  # seconds without a record, while TailRemote has the key: taken away, not a request under way


def plan(saved, key, records, on, now):
    """What to do. saved: [{key, screen, perms, data, gone}], the first is the owner's usual screen.
    key: TailRemote's, or "". records: key -> (screen or "", perms, data), or None when GNOME has none.
    on: the screens in use. Returns saved, the records to write back and the key TailRemote should have."""
    saved = [dict(s) for s in saved]
    rec = records.get(key) if key else None
    known = next((s for s in saved if s["key"] == key), None)
    if rec and rec[0]:
        new = {"key": key, "screen": rec[0], "perms": rec[1], "data": rec[2], "gone": 0}
        if known and known["screen"] == rec[0]:
            known.update(new)
        else:
            # A new answer. Given while the usual screen was on, it's the new usual one; else it's for such times.
            first = not saved or saved[0]["screen"] in on or saved[0]["screen"] == rec[0]
            saved = [s for s in saved if s["key"] != key and s["screen"] != rec[0]]
            saved.insert(0 if first else len(saved), new)
    back, keep = [], []
    for s in saved:
        r = records.get(s["key"])
        if r is None and key == s["key"]:
            s["gone"] = s["gone"] or now
            if now - s["gone"] >= GONE:
                continue
        else:
            s["gone"] = 0
            if r is None or not r[0]:
                back.append(s)
        keep.append(s)
    use = next((s["key"] for s in keep if s["screen"] in on), None)
    if not use:  # none of them is on: TailRemote's own key, or the usual one if it threw that away
        use = key or (keep[0]["key"] if keep else "")
    return keep, back, use


def split(text):
    """TailRemote's file: its key, and since 2.6.0 lines after it (clipboard=1: GNOME was asked for that too).
    Without them TailRemote doesn't use the key, and GNOME asks again."""
    key, _, more = text.partition("\n")
    return key.strip(), more.strip()


def join(key, more):
    return key + ("\n" + more + "\n" if more else "")


def write(path, text):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = "%s.%d" % (path, os.getpid())
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)
    os.replace(tmp, path)


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def main(config):
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    keyfile, mine = os.path.join(config, "tailremote/portal_restore_token"), os.path.join(config, "tailremote-deck-helper/screen-permission.json")

    def store(method, args):
        d = "org.freedesktop.impl.portal.PermissionStore"
        return bus.call_sync(d, "/org/freedesktop/impl/portal/PermissionStore", d, method, args, None, 0, 5000, None)

    def record(key):
        try:
            r = store("Lookup", GLib.Variant("(ss)", ("remote-desktop", key)))
        except GLib.Error as e:
            if "NotFound" in str(e):
                return None
            raise
        data = r.get_child_value(1).get_variant()
        try:
            who, version, inner = data.unpack()
            # version 1: made, last used, devices, clipboard, [(id, kind, screen)]; kind 1 is a monitor
            screens = [s[2] for s in inner[4] if s[1] == 1] if who == "GNOME" and version == 1 else None
        except (TypeError, ValueError, IndexError):
            screens = None
        if screens is None:
            raise ValueError("GNOME's record has a shape this doesn't know")
        return (screens[0] if len(screens) == 1 else "", r.get_child_value(0).print_(True), data.print_(True))

    d = "org.gnome.Mutter.DisplayConfig"
    _, _, logical, _ = bus.call_sync(d, "/org/gnome/Mutter/DisplayConfig", d, "GetCurrentState", None, None, 0, 5000, None).unpack()
    on = {":".join(m[1:4]) for scr in logical for m in scr[5]}

    try:
        saved = json.loads(read(mine) or "[]")
    except ValueError:
        saved = []
    text = read(keyfile)
    key, more = split(text)
    records = {k: record(k) for k in {key, *(s["key"] for s in saved)} if k}
    keep, back, use = plan(saved, key, records, on, int(time.time()))
    for s in keep:
        if s["key"] == key and s.get("more", "") != more:
            s["more"] = more
    if keep != saved:
        write(mine, json.dumps(keep))
    for s in back:
        store("Set", GLib.Variant.new_tuple(
            GLib.Variant("s", "remote-desktop"), GLib.Variant("b", True), GLib.Variant("s", s["key"]),
            GLib.Variant.parse(GLib.VariantType("a{sas}"), s["perms"], None, None),
            GLib.Variant.new_variant(GLib.Variant.parse(None, s["data"], None, None))))
        print("GNOME had lost the screen you share (%s); put back" % s["screen"].split(":")[1])
    if use and use != key and read(keyfile) == text:
        write(keyfile, join(use, next((s.get("more", "") for s in keep if s["key"] == use), "")))
        print("TailRemote's key to the shared screen: put back" if not key else "TailRemote's key: the one for the screen that's on")
    print("state", "ready" if any(s["key"] == use and s["screen"] in on for s in keep) else "off" if keep else "ask")


if __name__ == "__main__":
    main(sys.argv[1])
