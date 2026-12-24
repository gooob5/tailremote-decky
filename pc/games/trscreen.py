#!/usr/bin/python3
"""The streamed screen and this PC's sound, into DIR/screen.mkv, until ended. trscreen.py DIR [SCREEN]

The official TailRemote gives its picture to nobody else, so it is taken again here, from GNOME itself
(org.gnome.Mutter.ScreenCast), and encoded on the graphics card where that works. SCREEN is a connector such
as DP-1; without one, the main screen. DIR/screen.start gets the time of the first second."""
import os, signal, subprocess, sys, threading, time

from gi.repository import Gio, GLib

W, H, FPS = 1280, 800, 30  # the Deck's screen
FRAME = W * H * 3 // 2  # one NV12 picture
CAST = "org.gnome.Mutter.ScreenCast"


def main_screen(bus):
    s = bus.call_sync("org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig", "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None, None, 0, 5000, None).unpack()
    return next(ms[0][0] for *_, first, ms, _ in s[2] if first)


def node(bus, screen, closed):
    """The PipeWire node of a capture of that screen. It lasts until GNOME ends it (closed is called): when the
    screen changes its size, for one."""
    def call(path, face, method, args=None):
        return bus.call_sync(CAST, path, face, method, args, None, 0, 5000, None)
    session = call("/org/gnome/Mutter/ScreenCast", CAST, "CreateSession", GLib.Variant("(a{sv})", ({},))).unpack()[0]
    stream = call(session, CAST + ".Session", "RecordMonitor", GLib.Variant("(sa{sv})", (screen, {"cursor-mode": GLib.Variant("u", 1)}))).unpack()[0]
    got, loop = [], GLib.MainLoop()
    bus.signal_subscribe(CAST, CAST + ".Session", "Closed", session, None, 0, lambda *a: closed())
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
    now = {"take": None, "over": False, "make": None, "starts": 0}

    def closed():
        if now["take"]:
            now["take"].terminate()

    def capture():
        """One capture of the screen into the encoder; another follows when it ends."""
        if now["over"]:
            return False
        now["starts"] += 1
        try:
            n = node(bus, screen or main_screen(bus), closed)
            now["take"] = take = subprocess.Popen(["gst-launch-1.0", "-q", "pipewiresrc", "path=%d" % n, "do-timestamp=true", "keepalive-time=500", "!",
                                                   # Never ask GNOME for fewer pictures than the game draws: for each one that comes too
                                                   # early it draws the screen once more, and the stream gets 35 repeats a second at uneven
                                                   # times. So all are taken, and most dropped here before any work is done on them.
                                                   "videorate", "drop-only=true", "max-rate=%d" % FPS, "!", "queue", "max-size-buffers=2", "leaky=downstream", "!",
                                                   "videorate", "!", "video/x-raw,framerate=%d/1" % FPS, "!", "videoscale", "add-borders=true", "!", "videoconvert", "!",
                                                   "video/x-raw,format=NV12,width=%d,height=%d,pixel-aspect-ratio=1/1" % (W, H), "!", "fdsink", "fd=1"], stdout=subprocess.PIPE)
        except Exception as e:  # the screen is between two sizes
            print("capture: %s" % e, file=sys.stderr, flush=True)
            again()
            return False
        threading.Thread(target=pump, args=(take,), daemon=True).start()
        return False

    def again():
        if now["starts"] < 20:
            GLib.timeout_add(1500, capture)
        else:
            end.quit()

    def pump(take):
        try:
            block = take.stdout.read1(65536)
            if block and not now["make"]:
                open(d + "/screen.start", "w").write("%.3f" % time.time())
                # The pictures keep the time they came at, so a new capture leaves a gap and the sound stays in step.
                now["make"] = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-use_wallclock_as_timestamps", "1", "-f", "rawvideo", "-pix_fmt", "nv12", "-s", "%dx%d" % (W, H), "-r", str(FPS),
                                                "-thread_queue_size", "64", "-i", "-", "-f", "pulse", "-thread_queue_size", "512", "-i", "@DEFAULT_MONITOR@", *enc,
                                                "-fps_mode", "passthrough", "-g", str(FPS * 2), "-bf", "0", "-c:a", "libopus", "-b:a", "96k", "-shortest", d + "/screen.mkv"], stdin=subprocess.PIPE)
            left = b""
            while block:
                block = left + block  # whole pictures only: a capture that ends mid-picture would shift all that follow
                whole = len(block) - len(block) % FRAME
                for at in range(0, whole, FRAME):
                    now["make"].stdin.write(block[at:at + FRAME])
                left, block = block[whole:], take.stdout.read1(1 << 20)
        except (OSError, ValueError):
            pass
        take.terminate()
        if not now["over"]:
            GLib.idle_add(lambda: again() or False)

    enc = encoder()
    GLib.idle_add(capture)
    end.run()
    now["over"] = True
    closed()  # the capture's output ends, then the encoder's input, and the file is finished
    time.sleep(1)
    if now["make"]:
        try:
            now["make"].stdin.close()
            now["make"].wait(6)
        except (OSError, subprocess.TimeoutExpired):
            now["make"].terminate()


if __name__ == "__main__":
    main(*sys.argv[1:3])
