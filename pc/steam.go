package main

import (
	"errors"
	"log"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Starting, watching and closing Steam games. What differs between Linux and Windows is behind steamOS.
type steamOS interface {
	root() string                            // Steam's folder, "" when there is none
	open(url string) error                   // hand a steam:// address to Steam
	running() bool                           // Steam itself
	game() string                            // the running game's id, "" when none
	closeGames(dirs []string, id string) int // ask the running game to end, force it later
}

type steam struct {
	os steamOS

	mu      sync.Mutex
	app     string // last one asked for
	asked   time.Time
	started bool
	pending bool      // waiting for another game to close
	looked  time.Time // when the Deck last asked how the game is doing
	poll    time.Duration
}

func newSteam() *steam { return &steam{os: osSteam(), poll: 2 * time.Second} }

func (s *steam) found() bool           { return s.os.root() != "" }
func (s *steam) running() bool         { return s.os.running() }
func (s *steam) open(url string) error { return s.os.open(url) }

func validApp(a string) bool {
	if len(a) == 0 || len(a) > 20 {
		return false
	}
	_, err := strconv.ParseUint(a, 10, 64)
	return err == nil && a != "0"
}

// A non-Steam game has two ids: the 64-bit one it's started with, and its upper half.
func sameApp(a, b string) bool {
	if a == b {
		return a != ""
	}
	x, e1 := strconv.ParseUint(a, 10, 64)
	y, e2 := strconv.ParseUint(b, 10, 64)
	if e1 != nil || e2 != nil {
		return false
	}
	return isShortcut(x) && x>>32 == y || isShortcut(y) && y>>32 == x
}

func isShortcut(id uint64) bool { return id>>32 != 0 && id&0xffffffff == 0x02000000 }

type busyError struct{ id string }

func (e busyError) Error() string { return "busy" }

func (s *steam) launch(app string, force bool) error {
	if !s.found() {
		return errors.New("Steam isn't installed on the PC")
	}
	now := s.os.game()
	if now != "" && !sameApp(now, app) && !force {
		return busyError{now}
	}
	s.mu.Lock()
	if s.app == app && s.pending {
		s.mu.Unlock()
		return nil
	}
	s.app, s.asked, s.started, s.pending = app, time.Now(), false, now != "" && !sameApp(now, app)
	wait := s.pending
	s.mu.Unlock()
	if sameApp(now, app) {
		return nil // it's running already: carry on with it
	}
	if !wait {
		return s.start(app)
	}
	s.closeGames()
	go func() {
		for end := time.Now().Add(40 * time.Second); time.Now().Before(end) && s.os.game() != ""; {
			time.Sleep(300 * time.Millisecond)
		}
		s.mu.Lock()
		still := s.app == app && s.pending
		s.pending, s.asked = false, time.Now()
		s.mu.Unlock()
		if still {
			if err := s.start(app); err != nil {
				log.Printf("launch %s: %v", app, err)
			}
		}
	}()
	return nil
}

func (s *steam) start(app string) error {
	log.Printf("starting %s", app)
	if id, _ := strconv.ParseUint(app, 10, 64); id>>32 == 0 && s.manifest(app) == nil {
		s.mu.Lock()
		asked := s.asked
		s.mu.Unlock()
		go s.afterInstall(app, asked)
	}
	return s.os.open("steam://rungameid/" + app)
}

// Steam asks to install a game that isn't there, and leaves it at that. It's started once it's
// installed, if the Deck is still waiting for it then.
func (s *steam) afterInstall(app string, asked time.Time) {
	for end := time.Now().Add(6 * time.Hour); time.Now().Before(end); {
		time.Sleep(s.poll)
		s.mu.Lock()
		ours, waiting := s.app == app && s.asked.Equal(asked), time.Since(s.looked) < 15*time.Second
		s.mu.Unlock()
		if !ours || !waiting && time.Since(asked) > 30*time.Second {
			return
		}
		if m := s.manifest(app); m == nil || !m.ready() {
			continue
		}
		if s.os.game() == "" {
			log.Printf("%s is installed; starting it", app)
			if err := s.os.open("steam://rungameid/" + app); err != nil {
				log.Printf("launch %s: %v", app, err)
			}
		}
		return
	}
}

func (s *steam) closeGames() int {
	id := s.os.game()
	if id == "" {
		return 0
	}
	var dirs []string
	if m := s.manifest(id); m != nil && m.dir != "" {
		dirs = append(dirs, m.dir)
	}
	n := s.os.closeGames(dirs, id)
	log.Printf("closing %s: %d process(es)", id, n)
	return n
}

// What the Deck shows: {running, app, state, done, total}. state: of the game last asked for.
func (s *steam) state() map[string]any {
	now := s.os.game()
	s.mu.Lock()
	s.looked = time.Now()
	app, asked, pending := s.app, s.asked, s.pending
	if app != "" && sameApp(now, app) {
		s.started = true
	}
	started := s.started
	s.mu.Unlock()
	r := map[string]any{"running": now, "app": app, "steamRunning": s.os.running()}
	if app == "" {
		return r
	}
	id, _ := strconv.ParseUint(app, 10, 64)
	switch {
	case sameApp(now, app):
		r["state"] = "running"
	case started:
		r["state"] = "ended"
	case pending:
		r["state"] = "closing-other"
	case id>>32 != 0:
		r["state"] = "launching"
	default:
		m := s.manifest(app)
		switch {
		case m == nil:
			r["state"] = "not-installed"
		case !m.ready():
			r["state"], r["done"], r["total"] = "downloading", m.done, m.total
		default:
			r["state"] = "launching"
		}
	}
	r["seconds"] = int(time.Since(asked).Seconds())
	return r
}

type manifest struct {
	flags, done, total uint64
	dir                string
}

// Fully installed, and nothing to fetch first.
func (m *manifest) ready() bool { return m.flags&4 != 0 && m.flags&(2|256|512|1024) == 0 }

var vdfPair = regexp.MustCompile(`(?m)^\s*"([^"\n]+)"\s+"((?:[^"\\\n]|\\.)*)"`)

func vdfValues(text string) map[string][]string {
	r := map[string][]string{}
	for _, m := range vdfPair.FindAllStringSubmatch(text, -1) {
		k := strings.ToLower(m[1])
		r[k] = append(r[k], strings.ReplaceAll(m[2], `\\`, `\`))
	}
	return r
}

func (s *steam) libraries() []string {
	root := s.os.root()
	if root == "" {
		return nil
	}
	libs := []string{root}
	b, _ := os.ReadFile(filepath.Join(root, "steamapps", "libraryfolders.vdf"))
	return append(libs, vdfValues(string(b))["path"]...)
}

func (s *steam) manifest(app string) *manifest {
	for _, lib := range s.libraries() {
		b, err := os.ReadFile(filepath.Join(lib, "steamapps", "appmanifest_"+app+".acf"))
		if err != nil {
			continue
		}
		v := vdfValues(string(b))
		num := func(k string) uint64 {
			if len(v[k]) == 0 {
				return 0
			}
			n, _ := strconv.ParseUint(v[k][0], 10, 64)
			return n
		}
		m := &manifest{flags: num("stateflags"), done: num("bytesdownloaded"), total: num("bytestodownload")}
		if d := v["installdir"]; len(d) > 0 && d[0] != "" && filepath.IsLocal(d[0]) && filepath.Clean(d[0]) != "." {
			m.dir = filepath.Join(lib, "steamapps", "common", d[0])
		}
		return m
	}
	return nil
}
