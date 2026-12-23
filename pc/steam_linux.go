package main

import (
	"bytes"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const flatpakSteam = "com.valvesoftware.Steam"

type linuxSteam struct {
	home, proc string
}

func osSteam() steamOS {
	h, _ := os.UserHomeDir()
	return linuxSteam{h, "/proc"}
}

func hideWindow(*exec.Cmd) {}

func tailscaleExes() (r []string) {
	for _, p := range []string{"/usr/bin/tailscale", "/usr/local/bin/tailscale", "/snap/bin/tailscale", "/opt/tailscale/tailscale"} {
		if st, err := os.Stat(p); err == nil && !st.IsDir() {
			r = append(r, p)
		}
	}
	if p, err := exec.LookPath("tailscale"); err == nil && !slices.Contains(r, p) {
		r = append(r, p)
	}
	return
}

func (l linuxSteam) roots() []string {
	return []string{l.home + "/.steam/root", l.home + "/.local/share/Steam", l.home + "/.steam/debian-installation",
		l.home + "/.var/app/" + flatpakSteam + "/.local/share/Steam", l.home + "/snap/steam/common/.local/share/Steam"}
}

func (l linuxSteam) command() []string {
	for _, d := range append(filepath.SplitList(os.Getenv("PATH")), "/usr/bin", "/usr/games", "/snap/bin") {
		p := filepath.Join(d, "steam")
		if st, err := os.Stat(p); err == nil && !st.IsDir() && st.Mode()&0o111 != 0 && filepath.IsAbs(p) {
			return []string{p}
		}
	}
	for _, d := range []string{l.home + "/.local/share/flatpak/app/", "/var/lib/flatpak/app/"} {
		if _, err := os.Stat(d + flatpakSteam); err == nil {
			if p, err := exec.LookPath("flatpak"); err == nil {
				return []string{p, "run", flatpakSteam}
			}
		}
	}
	return nil
}

func (l linuxSteam) root() string {
	if l.command() == nil {
		return ""
	}
	for _, r := range l.roots() {
		if _, err := os.Stat(r + "/steamapps"); err == nil {
			return r
		}
	}
	return ""
}

func (l linuxSteam) open(url string) error {
	argv := append(l.command(), url)
	if len(argv) < 2 {
		return os.ErrNotExist
	}
	return detach(argv, nil)
}

// Starts a program that doesn't end with this service.
func detach(argv, env []string) error {
	if os.Getenv("INVOCATION_ID") != "" {
		if p, err := exec.LookPath("systemd-run"); err == nil {
			run := []string{p, "--user", "--collect", "--quiet"}
			for _, e := range env {
				run = append(run, "--setenv="+e)
			}
			argv = append(append(run, "--"), argv...)
		}
	}
	c := exec.Command(argv[0], argv[1:]...)
	c.Env = append(os.Environ(), env...)
	c.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	if err := c.Start(); err != nil {
		return err
	}
	go func() { _ = c.Wait() }()
	return nil
}

func (l linuxSteam) pids() []int {
	d, _ := os.ReadDir(l.proc)
	var r []int
	for _, e := range d {
		if n, err := strconv.Atoi(e.Name()); err == nil && n > 1 && n != os.Getpid() {
			r = append(r, n)
		}
	}
	return r
}

func (l linuxSteam) running() bool {
	for _, p := range l.pids() {
		b, _ := os.ReadFile(l.proc + "/" + strconv.Itoa(p) + "/comm")
		if string(bytes.TrimSpace(b)) == "steam" {
			return true
		}
	}
	return false
}

// The game a process belongs to: Steam puts its id into every game's environment. Only this user's
// processes can be read.
func (l linuxSteam) gameOf(pid int) string {
	b, err := os.ReadFile(l.proc + "/" + strconv.Itoa(pid) + "/environ")
	if err != nil {
		return ""
	}
	for _, v := range strings.Split(string(b), "\x00") {
		if id, ok := strings.CutPrefix(v, "SteamGameId="); ok && validApp(id) {
			return id
		}
	}
	return ""
}

func (l linuxSteam) games() map[int]string {
	r := map[int]string{}
	for _, p := range l.pids() {
		if id := l.gameOf(p); id != "" {
			r[p] = id
		}
	}
	return r
}

func (l linuxSteam) game() string {
	best, id := 0, ""
	for p, g := range l.games() {
		if best == 0 || p < best {
			best, id = p, g
		}
	}
	return id
}

func (l linuxSteam) closeGames(_ []string, _ string) int {
	g := l.games()
	each := func(sig syscall.Signal) (n int) {
		for p, id := range g {
			if l.gameOf(p) == id && syscall.Kill(p, sig) == nil { // still the same process
				n++
			}
		}
		return
	}
	if len(g) == 0 {
		return 0
	}
	// Its window first, so that the game can save and end by itself.
	asked := l.closeWindows() > 0
	if !asked {
		each(syscall.SIGTERM)
	}
	go func() {
		if asked {
			for i := 0; i < 24 && each(0) > 0; i++ {
				time.Sleep(250 * time.Millisecond)
			}
			if k := each(syscall.SIGTERM); k > 0 {
				log.Printf("asked %d game process(es) still there to end", k)
			} else {
				log.Print("the game closed by itself")
				return
			}
		}
		time.Sleep(20 * time.Second)
		if k := each(syscall.SIGKILL); k > 0 {
			log.Printf("forced %d game process(es) that didn't close", k)
		}
	}()
	return len(g)
}
