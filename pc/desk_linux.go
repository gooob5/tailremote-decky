package main

import (
	"io"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
)

// GNOME while the Deck streams: its screen stays on (a controller isn't activity to GNOME, so it would go
// dark and lock in the middle of a game), and its notification banners stay off the picture; they're still
// in the list. A shell holds both and gives them back when its input ends, so also when the helper crashes.
// The marker file is for the case where the whole PC went off.
const deskScript = `f="$1"; s="org.gnome.desktop.notifications show-banners"
back() { [ ! -e "$f" ] || { gsettings set $s true && rm -f "$f"; }; }
[ -z "$2" ] || { back; exit; }
trap : TERM INT HUP
gdbus call --session --dest org.gnome.Mutter.DisplayConfig --object-path /org/gnome/Mutter/DisplayConfig --method org.freedesktop.DBus.Properties.Set org.gnome.Mutter.DisplayConfig PowerSaveMode '<int32 0>' >/dev/null 2>&1
[ "$(gsettings get $s)" != true ] || { mkdir -p "${f%/*}" && : > "$f" && gsettings set $s false; }
read -r _
back`

type desk struct {
	mu     sync.Mutex
	marker string
	in     io.Closer
	run    func(args ...string) (io.Closer, error)
}

func newDesk() func(bool) {
	home, _ := os.UserHomeDir()
	d := &desk{marker: filepath.Join(home, ".config/tailremote-deck-helper/banners-off"), run: held}
	if !strings.Contains(os.Getenv("XDG_CURRENT_DESKTOP"), "GNOME") {
		if fast("/sys/class/power_supply") == nil {
			return nil
		}
		d.marker = "" // only the power mode
		return d.here
	}
	if _, err := os.Stat(d.marker); err == nil {
		_ = exec.Command("sh", "-c", deskScript, "sh", d.marker, "back").Run()
	}
	return d.here
}

// The PC's performance power mode for as long as the command after it runs: the desktop puts the owner's own mode
// back by itself, also after a crash, and leaves a mode alone that the owner picks meanwhile. Not on a laptop that
// runs on its battery.
func fast(supplies string) []string {
	if _, err := exec.LookPath("powerprofilesctl"); err != nil {
		return nil
	}
	states, _ := filepath.Glob(filepath.Join(supplies, "*", "status"))
	for _, f := range states {
		scope, _ := os.ReadFile(filepath.Join(filepath.Dir(f), "scope")) // "Device": a mouse or a headset
		if b, _ := os.ReadFile(f); strings.TrimSpace(string(b)) == "Discharging" && strings.TrimSpace(string(scope)) != "Device" {
			return nil
		}
	}
	if out, err := exec.Command("powerprofilesctl", "list").Output(); err != nil || !strings.Contains(string(out), "performance:") {
		return nil
	}
	return []string{"powerprofilesctl", "launch", "--profile", "performance", "--reason", "Streaming to the Steam Deck", "--appid", "tailremote-deck-helper"}
}

// Runs until the returned pipe is closed, or this process ends.
func held(args ...string) (io.Closer, error) {
	c := exec.Command(args[0], args[1:]...)
	in, err := c.StdinPipe()
	if err != nil {
		return nil, err
	}
	if err := c.Start(); err != nil {
		return nil, err
	}
	go func() { _ = c.Wait() }()
	return in, nil
}

func (d *desk) here(on bool) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if !on {
		if d.in != nil {
			_ = d.in.Close()
			d.in = nil
		}
		return
	}
	if d.in != nil {
		return
	}
	args := []string{"sh", "-c", deskScript, "sh", d.marker}
	if d.marker == "" {
		args = []string{"sh", "-c", "trap : TERM INT HUP; read -r _"}
	} else if _, err := exec.LookPath("gnome-session-inhibit"); err == nil {
		args = append([]string{"gnome-session-inhibit", "--app-id", "tailremote-deck-helper", "--reason", "Streaming to the Steam Deck", "--inhibit", "idle", "--inhibit", "suspend"}, args...)
	}
	in, err := d.run(append(fast("/sys/class/power_supply"), args...)...)
	if err != nil {
		log.Printf("screen: can't keep it on: %v", err)
		return
	}
	d.in = in
}
