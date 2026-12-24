package main

import (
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

//go:embed permit_linux.py
var permitScript string

// What GNOME will do when TailRemote asks for the screen: "ready" (it has the owner's answer), "off" (the
// screen they chose is off), "ask", or "" when that can't be known.
var screenShare atomic.Value

func shareState() string { s, _ := screenShare.Load().(string); return s }

// What can change the answer: TailRemote's key, GNOME's records, the screens. Looking costs next to nothing.
func shareMarks(config, data string) string {
	var b strings.Builder
	for _, f := range []string{filepath.Join(config, "tailremote/portal_restore_token"), filepath.Join(data, "flatpak/db/remote-desktop")} {
		if st, err := os.Stat(f); err == nil {
			fmt.Fprint(&b, st.ModTime().UnixNano(), " ")
		} else {
			b.WriteString("- ")
		}
	}
	drm, _ := filepath.Glob("/sys/class/drm/card*-*/")
	for _, d := range drm {
		for _, f := range []string{"status", "enabled"} {
			s, _ := os.ReadFile(filepath.Join(d, f))
			b.Write(s)
		}
	}
	return b.String()
}

func watchScreenPermission() {
	config, err := os.UserConfigDir()
	if err != nil || !strings.Contains(os.Getenv("XDG_CURRENT_DESKTOP"), "GNOME") {
		return
	}
	data := os.Getenv("XDG_DATA_HOME")
	if data == "" {
		home, _ := os.UserHomeDir()
		data = filepath.Join(home, ".local/share")
	}
	last, again, said := "", time.Time{}, ""
	for ; ; time.Sleep(2 * time.Second) {
		marks := shareMarks(config, data)
		if marks == last && time.Now().Before(again) {
			continue
		}
		// Once more a little later: GNOME may still be busy with the change that was seen.
		if marks != last {
			again = time.Now().Add(4 * time.Second)
		} else {
			again = time.Now().Add(2 * time.Minute)
		}
		last = marks
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		out, err := exec.CommandContext(ctx, "python3", "-c", permitScript, config).CombinedOutput()
		cancel()
		state := ""
		lines := strings.Split(strings.TrimSpace(string(out)), "\n")
		for _, l := range lines {
			if s, ok := strings.CutPrefix(l, "state "); ok {
				state = s
			} else if err == nil && l != "" {
				log.Printf("%s", l)
			}
		}
		if err != nil && lines[len(lines)-1] != said {
			said = lines[len(lines)-1]
			log.Printf("the screen sharing answer can't be looked after: %.200s", said)
		}
		screenShare.Store(state)
	}
}
