#!/usr/bin/python3
"""The streamed screen and this PC's sound, into DIR/screen.mkv, until ended. trscreen.py DIR [SCREEN]

The official TailRemote gives its picture to nobody else, so it is taken again here, from GNOME itself
(org.gnome.Mutter.ScreenCast), and encoded on the graphics card where that works. SCREEN is a connector such
as DP-1; without one, the main screen. DIR/screen.start gets the time of the first second."""
import os, signal, subprocess, sys, time

from gi.repository import Gio, GLib

W, H, FPS = 1280, 800, 30  # the Deck's screen
CAST = "org.gnome.Mutter.ScreenCast"


def main_screen(bus):
    s = bus.call_sync("org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig", "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None, None, 0, 5000, None).unpack()
    return next(ms[0][0] for *_, first, ms, _ in s[2] if first)


def node(bus, screen):
    """The PipeWire node of a capture of that screen. It lasts as long as this program."""
    def call(path, face, method, args=None):
        return bus.call_sync(CAST, path, face, method, args, None, 0, 5000, None)
    session = call("/org/gnome/Mutter/ScreenCast", CAST, "CreateSession", GLib.Variant("(a{sv})", ({},))).unpack()[0]
    stream = call(session, CAST + ".Session", "RecordMonitor", GLib.Variant("(sa{sv})", (screen, {"cursor-mode": GLib.Variant("u", 1)}))).unpack()[0]
    got, loop = [], GLib.MainLoop()
    bus.signal_subscribe(CAST, CAST + ".Stream", "PipeWireStreamAdded", stream, None, 0, lambda *a: (got.append(a[5].unpack()[0]), loop.quit()))
    call(session, CAST + ".Session", "Start")
    GLib.timeout_add_seconds(8, loop.quit)
    loop.run()
    return got[0]


def encoder():
    test = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=256x256:d=0.1", "-c:v", "h264_nvenc", "-f", "null", "-"]
    if subprocess.run(test, capture_output=True).returncode == 0:
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "28", "-b:v", "0"]
    return ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", "-threads", "2"]


def main(d, screen=""):
    end = GLib.MainLoop()
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, lambda *_: GLib.idle_add(end.quit))
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    n = node(bus, screen or main_screen(bus))
    enc = encoder()
    take = subprocess.Popen(["gst-launch-1.0", "-q", "pipewiresrc", "path=%d" % n, "do-timestamp=true", "keepalive-time=500", "!",
                             # Unlimited, GNOME draws every screen frame twice over and the stream gets 10 pictures a second.
                             "video/x-raw,max-framerate=%d/1" % FPS, "!",
                             "videorate", "!", "video/x-raw,framerate=%d/1" % FPS, "!", "videoscale", "add-borders=true", "!", "videoconvert", "!",
                             "video/x-raw,format=NV12,width=%d,height=%d,pixel-aspect-ratio=1/1" % (W, H), "!", "fdsink", "fd=1"], stdout=subprocess.PIPE)
    first = take.stdout.read1(65536)
    open(d + "/screen.start", "w").write("%.3f" % time.time())
    make = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "nv12", "-s", "%dx%d" % (W, H), "-r", str(FPS), "-thread_queue_size", "64", "-i", "-",
                             "-f", "pulse", "-thread_queue_size", "512", "-i", "@DEFAULT_MONITOR@", *enc, "-g", str(FPS * 2), "-bf", "0", "-c:a", "libopus", "-b:a", "96k", "-shortest", d + "/screen.mkv"], stdin=subprocess.PIPE)

    def pump():
        try:
            block = first
            while block:
                make.stdin.write(block)
                block = take.stdout.read1(1 << 20)
        except (OSError, ValueError):
            pass
        finally:
            try:
                make.stdin.close()
            except OSError:
                pass
            GLib.idle_add(end.quit)

    import threading
    t = threading.Thread(target=pump, daemon=True)
    t.start()
    end.run()
    take.terminate()  # its output ends, then the encoder's input, and the file is finished
    t.join(5)
    try:
        make.wait(6)
    except subprocess.TimeoutExpired:
        make.terminate()


if __name__ == "__main__":
    main(*sys.argv[1:3])
