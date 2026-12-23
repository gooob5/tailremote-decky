package main

import (
	"bytes"
	"context"
	_ "embed"
	"fmt"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync/atomic"
	"time"
)

// Games' own settings for the Deck (off until switched on with "trprofile.py on"): put in before the game
// starts, and this PC's own put back when it has ended, whether the helper still runs then or not.
var (
	//go:embed games/trprofile.py
	profileTool []byte
	//go:embed games/profiles.json
	profileGames []byte
)

func (l linuxSteam) settings(verb, app string) {
	conf, state := l.home+"/.config/tailremote/", l.home+"/.local/state/tailremote/profiles"
	if _, err := os.Stat(conf + "profiles-on"); err != nil {
		if used, _ := filepath.Glob(state + "/*.json"); len(used) == 0 {
			return // never switched on, and nothing left to put back
		}
	}
	py, err := exec.LookPath("python3")
	if err != nil {
		return
	}
	dir := l.tools()
	if dir == "" {
		return
	}
	args := []string{py, dir + "/trprofile.py", verb}
	if app != "" {
		args = append(args, app)
	}
	if verb == "apply" {
		args = append(args, "screen") // the official host streams the whole screen, never one window
	}
	if verb == "watch" {
		if err := detach(args, nil); err != nil {
			log.Printf("game settings: %v", err)
		}
		return
	}
	ctx, stop := context.WithTimeout(context.Background(), 12*time.Second)
	defer stop()
	out, err := exec.CommandContext(ctx, args[0], args[1:]...).CombinedOutput()
	if t := strings.TrimSpace(string(out)); t != "" || err != nil {
		if err != nil {
			t = strings.TrimSpace(t + " (" + err.Error() + ")")
		}
		log.Printf("game settings: %s", t)
	}
}

// Apps the helper starts itself, without Steam: ~/.config/tailremote/native-apps has a line
// "<numeric id> <absolute path> [arguments]" for each.
func (l linuxSteam) startOwn(app string) error {
	b, _ := os.ReadFile(l.home + "/.config/tailremote/native-apps")
	for _, line := range strings.Split(string(b), "\n") {
		f := strings.Fields(line)
		if len(f) < 2 || f[0] != app || !filepath.IsAbs(f[1]) {
			continue
		}
		return detach(f[1:], []string{"SteamGameId=" + app})
	}
	return errNotOwn
}

// The screen lock, as GNOME and KDE tell it.
func (l linuxSteam) locked() bool {
	for _, n := range [][2]string{{"org.gnome.ScreenSaver", "/org/gnome/ScreenSaver"}, {"org.freedesktop.ScreenSaver", "/ScreenSaver"}} {
		ctx, stop := context.WithTimeout(context.Background(), 2*time.Second)
		out, err := exec.CommandContext(ctx, "gdbus", "call", "--session", "--dest", n[0], "--object-path", n[1], "--method", n[0]+".GetActive").Output()
		stop()
		if err == nil {
			return bytes.Contains(out, []byte("true"))
		}
	}
	return false
}

var lastFrames atomic.Value

// MangoHud's frame limit, where games on this PC are set up to read this file. A running game follows it.
// rec: the folder of a recording, which gets every frame's time.
func (l linuxSteam) frames(fps int, rec string) {
	p := l.home + "/.config/tailremote/mangohud.conf"
	conf := fmt.Sprintf("no_display\nfps_limit=%d\n", fps)
	if rec != "" && fps > 0 { // with no_display the log never starts, so: an empty, clear display
		conf = fmt.Sprintf("legacy_layout=0\nalpha=0\nbackground_alpha=0\noutput_folder=%s\nautostart_log=1\nlog_interval=0\nfps_limit=%d\n", rec, fps)
	}
	if lastFrames.Swap(conf) == conf {
		return
	}
	if _, err := os.Stat(p); err != nil {
		return
	}
	if err := os.WriteFile(p, []byte(conf), 0o644); err == nil {
		log.Printf("game frame limit %d", fps)
	}
}
