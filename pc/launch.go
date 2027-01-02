package main

import (
	"encoding/json"
	"errors"
	"io"
	"log"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// What Steam does between "start this game" and the game: its steps, its questions, and the end of a launch
// that leads nowhere. Steam writes each step to logs/console_log.txt:
//
//	[2026-12-18 22:14:38] GameAction [AppID 10, ActionID 34] : LaunchApp changed task to ShowEula with ""
//	[...] GameAction [AppID 10, ActionID 34] : LaunchApp waiting for user response to ShowEula ""
//	[...] GameAction [AppID 10, ActionID 34] : LaunchApp continues with user response "ShowEula"
type step struct {
	Name    string `json:"task"`
	Waiting bool   `json:"waiting"`
	Detail  string `json:"detail"`
	action  string
}

const shaderStep = "ProcessingShaderCache"

var (
	actionLine  = regexp.MustCompile(`GameAction \[AppID (\d+), ActionID (\d+)\] : LaunchApp (.*)`)
	changedLine = regexp.MustCompile(`^changed task to (\w+)(?:[^"]*"([^"]*))?`)
	waitingLine = regexp.MustCompile(`^waiting for user response(?: to (\w+))?`)
)

// Takes one line of the log in; false when it changes nothing for this game.
func (t *step) line(app, l string) bool {
	m := actionLine.FindStringSubmatch(l)
	if m == nil || m[1] != app {
		return false
	}
	if c := changedLine.FindStringSubmatch(m[3]); c != nil {
		*t = step{Name: c[1], Detail: c[2], action: m[2]}
		return true
	}
	if w := waitingLine.FindStringSubmatch(m[3]); w != nil {
		if w[1] != "" {
			t.Name = w[1]
		}
		t.action, t.Waiting = m[2], t.Name != shaderStep // that one is progress, not a question
		return true
	}
	if strings.HasPrefix(m[3], "continues with user response") {
		was := t.Waiting
		t.Waiting = false
		return was
	}
	return false
}

func (t *step) over() bool { return t.Name == "Failed" || t.Name == "Cancelled" }

// The end of a log file, as it grows.
type tail struct {
	path string
	at   int64
	part string
}

func newTail(path string) *tail {
	t := &tail{path: path}
	if st, err := os.Stat(path); err == nil {
		t.at = st.Size()
	}
	return t
}

func (t *tail) lines() []string {
	st, err := os.Stat(t.path)
	if err != nil || st.Size() == t.at {
		return nil
	}
	if st.Size() < t.at { // Steam began a new one
		t.at, t.part = 0, ""
	}
	f, err := os.Open(t.path)
	if err != nil {
		return nil
	}
	defer f.Close()
	b, _ := io.ReadAll(io.NewSectionReader(f, t.at, 1<<20))
	t.at += int64(len(b))
	l := strings.Split(t.part+string(b), "\n")
	t.part = l[len(l)-1]
	return l[:len(l)-1]
}

// How far Steam is with a game's shaders. Its interface counts them as they go; logs/shader_log.txt also says it
// about every ten seconds, for a Steam without its debugging port:
//
//	[2026-12-18 22:14:48] Still replaying 10 (73%, 26975/36488).
var shaderLine = regexp.MustCompile(`Still replaying (\d+) \((\d+)%`)

func shaderLog(app, l string) (int, bool) {
	m := shaderLine.FindStringSubmatch(l)
	if m == nil || m[1] != app {
		return 0, false
	}
	n, err := strconv.Atoi(m[2])
	return n, err == nil && n <= 100
}

func shaderCount(app string) (int, bool) {
	r, err := steamCall(jsShaders, clientID(app))
	var n *float64
	if err != nil || json.Unmarshal(r, &n) != nil || n == nil || *n < 0 || *n > 100 {
		return 0, false
	}
	return int(*n), true
}

// Steam finds more shaders while it works, so its own number drops by a little now and then: that isn't shown.
// A big drop is another round.
func (s *steam) setShaders(gen, pct int) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.gen == gen && (pct > s.shaders || pct < s.shaders-15) {
		s.shaders = pct
	}
}

func (s *steam) logTail() *tail {
	return newTail(filepath.Join(s.os.root(), "logs", "console_log.txt"))
}

// Hands a game to Steam, with the Deck's settings for it in place where there are any.
func (s *steam) run(app string) error {
	s.os.settings("apply", app)
	err := s.os.startOwn(app)
	if errors.Is(err, errNotOwn) {
		err = s.os.open("steam://rungameid/" + app)
	}
	if err != nil {
		s.os.settings("restore", app)
		return err
	}
	s.os.settings("watch", app)
	return nil
}

func (s *steam) current(gen int) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.gen == gen
}

// Follows one launch until the game is on screen, or it's clear that it won't be.
func (s *steam) follow(app string, gen int, log1 *tail) {
	var t step
	client := strconv.FormatUint(clientID(app), 10)
	n, _ := strconv.ParseUint(app, 10, 64)
	quiet, waiting, looked := time.Now(), time.Time{}, time.Time{}
	var up time.Time
	described, locked, overlay := false, false, false
	log2, counted := newTail(filepath.Join(s.os.root(), "logs", "shader_log.txt")), false
	giveUp := func(why string, state bool) {
		log.Printf("launch of %s: %s", app, why)
		if !t.over() {
			steamAction(app, false) // or Steam ignores every later start of this game
		}
		s.os.settings("restore", app)
		s.mu.Lock()
		if s.gen == gen && state {
			s.failed = true
		}
		s.mu.Unlock()
	}
	for ; ; time.Sleep(s.poll / 8) {
		if !s.current(gen) {
			return
		}
		changed := false
		for _, l := range log1.lines() {
			overlay = overlay || strings.Contains(l, "GameOverlay: started")
			before := t
			if t.line(client, l) && t != before {
				changed = true
				s.tell("steam", map[string]any{"type": "game", "msg": map[string]any{"type": "game-state", "state": "task", "task": t.Name, "waiting": t.Waiting, "detail": t.Detail}})
				log.Printf("launch step %s%s %s", t.Name, map[bool]string{true: " (waiting for an answer)"}[t.Waiting], t.Detail)
			}
		}
		if changed {
			quiet, described, counted = time.Now(), false, false
			if waiting = (time.Time{}); t.Waiting {
				waiting = time.Now()
			}
			s.mu.Lock()
			if s.gen == gen {
				c := t
				s.step, s.prompt, s.shaders = &c, nil, -1
			}
			s.mu.Unlock()
			if t.over() {
				giveUp(strings.ToLower(t.Name), false)
				return
			}
		}
		for _, l := range log2.lines() {
			if n, ok := shaderLog(client, l); ok && t.Name == shaderStep && !counted {
				s.setShaders(gen, n)
			}
		}
		// Steam settles its own quick checks at once; a question still open after a second is the user's.
		if t.Waiting && !described && time.Since(waiting) > time.Second {
			described = true
			act, _ := strconv.Atoi(t.action)
			if p, err := steamCall(jsDescribe, clientID(app), act, t.Name); err == nil && len(p) > 1 && p[0] == '{' {
				s.mu.Lock()
				if s.gen == gen {
					s.prompt = p
				}
				s.mu.Unlock()
			} else {
				log.Printf("no details for Steam's question %s (%v); the Deck shows this PC's screen", t.Name, err)
			}
		}
		if time.Since(looked) < s.poll {
			continue
		}
		looked = time.Now()
		if sameApp(s.os.game(), app) {
			if up.IsZero() {
				up = time.Now()
				s.keep(app)
			}
			// Until it has a window, the stream would only show the desktop.
			if overlay || s.os.window() || time.Since(up) > 7*s.poll {
				s.mu.Lock()
				if s.gen == gen {
					s.onScreen = true
				}
				s.mu.Unlock()
				s.tell("steam", map[string]any{"type": "game", "msg": map[string]any{"type": "game-started"}})
				log.Printf("%s is on screen", app)
				return
			}
			continue
		}
		if !up.IsZero() {
			return // it has ended already
		}
		var view json.RawMessage
		if t.Name != shaderStep {
			view, _ = steamCall(jsStatus, clientID(app))
		} else if n, ok := shaderCount(app); ok {
			counted = true
			s.setShaders(gen, n)
		}
		if lk := s.os.locked(); lk != locked {
			locked = lk
			log.Printf("this PC's screen is locked: %v", lk)
		}
		m := s.manifest(app)
		s.mu.Lock()
		if s.gen == gen {
			s.view, s.locked = view, locked
		}
		gone := time.Since(s.looked) > 8*s.poll
		s.mu.Unlock()
		if t.Waiting || locked {
			if gone && t.Waiting {
				giveUp("nobody is left to answer", false)
				return
			}
			quiet = time.Now()
		}
		if t.Name == shaderStep || n>>32 == 0 && (m == nil || !m.ready()) {
			quiet = time.Now()
		}
		if time.Since(quiet) > 90*s.poll {
			giveUp("it never started", true)
			return
		}
	}
}

// Leaves the launch that's under way: Steam is told, and a game that comes up all the same is closed.
func (s *steam) cancel(app string, gen int) {
	log.Printf("launch of %s cancelled (Steam told: %v)", app, steamAction(app, false))
	s.os.settings("restore", app)
	for end := time.Now().Add(30 * s.poll); time.Now().Before(end) && s.current(gen); time.Sleep(s.poll / 2) {
		if sameApp(s.os.game(), app) {
			s.closeGames()
			return
		}
	}
}

// Ends the stream's game. One that was already running when the Deck joined stays, unless that's what is
// asked for (force). kept: it was left running.
func (s *steam) close(force bool) (n int, kept bool) {
	now := s.os.game()
	s.mu.Lock()
	app, ours, launching := s.app, now != "" && sameApp(now, s.ours), s.app != "" && !s.started && !s.failed
	if now == "" || ours || force {
		s.gen++
		s.app, s.pending, s.step, s.prompt, s.view = "", false, nil, nil, nil
	}
	gen := s.gen
	s.mu.Unlock()
	switch {
	case now == "" && launching:
		go s.cancel(app, gen)
	case now == "":
	case ours || force:
		s.keep("")
		log.Printf("the Deck asked to close the game")
		s.tell("steam", map[string]any{"type": "game", "msg": map[string]any{"type": "game-ended"}})
		n = s.closeGames()
	default:
		log.Printf("%s was running before the Deck came; it stays", now)
		kept = true
	}
	return
}

// The Deck slept, or this helper was restarted, and the stream of the same game goes on: so does its recording.
func (s *steam) recordOn() {
	if s.rec == nil || s.rec.folder() != "" {
		return
	}
	s.mu.Lock()
	app := s.ours
	s.mu.Unlock()
	if app != "" && sameApp(s.os.game(), app) {
		s.rec.start(app, true)
		s.tell("steam", map[string]any{"type": "game", "msg": map[string]any{"type": "game-started"}})
	}
}

// Which game the Deck started, also after a restart of the helper.
func (s *steam) keep(app string) {
	s.mu.Lock()
	s.ours = app
	s.mu.Unlock()
	if s.note == "" {
		return
	}
	if app == "" {
		_ = os.Remove(s.note)
		return
	}
	_ = os.MkdirAll(filepath.Dir(s.note), 0o700)
	_ = os.WriteFile(s.note, []byte(app), 0o600)
}

func (s *steam) recall() {
	b, _ := os.ReadFile(s.note)
	if app := strings.TrimSpace(string(b)); validApp(app) && sameApp(s.os.game(), app) {
		s.ours = app
		s.setFrames(0)
		go s.limit(app, s.gen)
	} else {
		_ = os.Remove(s.note)
	}
}

// While the Deck looks at a game, the game needn't draw more frames than are sent.
func (s *steam) limit(app string, gen int) {
	s.mu.Lock()
	s.limiter++
	mine := s.limiter
	s.mu.Unlock()
	defer func() { // a newer launch keeps the limit it has just set
		s.mu.Lock()
		last := s.limiter == mine
		s.mu.Unlock()
		if last {
			s.os.frames(0, "")
		}
	}()
	seen, placed := false, map[uint32]bool{}
	for ; s.current(gen); time.Sleep(s.poll) {
		if sameApp(s.os.game(), app) {
			seen = true
		} else if seen {
			s.mu.Lock()
			ours := sameApp(s.ours, app)
			s.mu.Unlock()
			if ours {
				s.keep("")
			}
			s.tell("steam", map[string]any{"type": "game", "msg": map[string]any{"type": "game-ended"}})
			return
		}
		s.mu.Lock()
		fps, here, screen := s.fps, time.Since(s.looked) < 8*s.poll, s.screen
		s.mu.Unlock()
		if !here {
			fps = 0
		} else if seen && screen != "" {
			s.os.place(screen, false, placed)
		}
		dir := ""
		if s.rec != nil {
			dir = s.rec.folder()
		}
		s.os.frames(fps, dir)
	}
}

// Steam's question, answered on the Deck.
func (s *steam) answer(a answer) error {
	act, _ := strconv.Atoi(a.Action)
	_, err := steamCall(jsAnswer, clientID(a.App), act, a.Kind, a.Value)
	log.Printf("the Deck answered %s: %s %s (%v)", a.App, a.Kind, a.Value, err)
	return err
}

var errNotOwn = errors.New("Steam's")

// What only some systems have.
type plainOS struct{}

func (plainOS) locked() bool                             { return false }
func (plainOS) window() bool                             { return false }
func (plainOS) frames(int, string)                       {}
func (plainOS) settings(_, _ string)                     {}
func (plainOS) place(string, bool, map[uint32]bool) bool { return true }
func (plainOS) where(string) []int                       { return nil }
func (plainOS) startOwn(_ string) error                  { return errNotOwn }

func (s *steam) setFrames(fps int) {
	if fps < 30 { // no limit asked for: TailRemote's own
		fps = 60
	}
	s.mu.Lock()
	s.fps = min(fps, 240)
	s.mu.Unlock()
}

func (s *steam) setScreen(name string) {
	s.mu.Lock()
	s.screen = name
	s.mu.Unlock()
	if s.rec != nil {
		s.rec.show(name)
	}
}

// Big Picture takes a few seconds to open.
func (s *steam) placeBig(name string) {
	seen := map[uint32]bool{}
	for end := time.Now().Add(20 * time.Second); name != "" && time.Now().Before(end) && !s.os.place(name, true, seen); {
		time.Sleep(300 * time.Millisecond)
	}
}

func (s *steam) skipShaders() bool {
	s.mu.Lock()
	app := s.app
	on := s.step != nil && s.step.Name == shaderStep
	s.mu.Unlock()
	return on && steamAction(app, true)
}
