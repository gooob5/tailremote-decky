package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

const logHead = "[2026-12-18 22:14:38] GameAction [AppID 10, ActionID 34] : LaunchApp "

func TestLaunchSteps(t *testing.T) {
	var s step
	is := func(l string, want bool, name string, waiting bool) {
		t.Helper()
		if s.line("10", l) != want || s.Name != name || s.Waiting != waiting {
			t.Fatalf("%s: %+v", l, s)
		}
	}
	is(logHead+`changed task to SynchronizingCloud with ""`, true, "SynchronizingCloud", false)
	is(strings.Replace(logHead, "10", "11", 2)+`changed task to ShowEula with ""`, false, "SynchronizingCloud", false)
	is(logHead+`waiting for user response to ShowEula ""`, true, "ShowEula", true)
	is(logHead+`continues with user response "ShowEula"`, true, "ShowEula", false)
	is(logHead+`continues with user response "ShowEula"`, false, "ShowEula", false)
	is(logHead+`changed task to ProcessingShaderCache with ""`, true, shaderStep, false)
	is(logHead+`waiting for user response to ProcessingShaderCache ""`, true, shaderStep, false)
	is(logHead+`changed task to Failed with "no licence"`+"\r", true, "Failed", false)
	if s.Detail != "no licence" || !s.over() || s.action != "34" {
		t.Fatalf("%+v", s)
	}
	is("GameAction nonsense", false, "Failed", false)
}

func TestTail(t *testing.T) {
	p := filepath.Join(t.TempDir(), "log")
	_ = os.WriteFile(p, []byte("old\n"), 0o600)
	l := newTail(p)
	add := func(s string) {
		f, _ := os.OpenFile(p, os.O_APPEND|os.O_WRONLY, 0)
		_, _ = f.WriteString(s)
		f.Close()
	}
	add("a\nb")
	if x := l.lines(); len(x) != 1 || x[0] != "a" {
		t.Fatal(x)
	}
	add("c\n")
	if x := l.lines(); len(x) != 1 || x[0] != "bc" {
		t.Fatal(x)
	}
	_ = os.WriteFile(p, []byte("n\n"), 0o600)
	if x := l.lines(); len(x) != 1 || x[0] != "n" {
		t.Fatal(x)
	}
}

// Steam's debugging port, as far as the helper uses it: says what it was asked, answers with reply.
type fakeUI struct {
	mu    sync.Mutex
	asked []string
	reply string
}

func (f *fakeUI) has(part string) bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	return strings.Contains(strings.Join(f.asked, "\n"), part)
}

var ui = startUI() // one for all tests: launches of earlier ones may still be asking

func (f *fakeUI) says(v string) *fakeUI {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.asked, f.reply = nil, v
	return f
}

func startUI() *fakeUI {
	f := &fakeUI{}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/json" {
			fmt.Fprintf(w, `[{"title":"Steam","webSocketDebuggerUrl":"ws://x/1"},{"title":"SharedJSContext","webSocketDebuggerUrl":"ws://x/2"}]`)
			return
		}
		c, b, _ := http.NewResponseController(w).Hijack()
		defer c.Close()
		_, _ = io.WriteString(c, "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
		q := clientFrame(b.Reader)
		var m struct{ Params struct{ Expression string } }
		_ = json.Unmarshal(q, &m)
		f.mu.Lock()
		f.asked = append(f.asked, m.Params.Expression)
		v := f.reply
		f.mu.Unlock()
		if strings.Contains(m.Params.Expression, "SkipShaders") {
			v = "true"
		}
		out := `{"id":1,"result":{"result":{"value":` + v + `}}}`
		half := len(out) / 2 // in two parts, with a ping in between and another message before
		note := `{"method":"x"}`
		_, _ = c.Write(append([]byte{0x81, byte(len(note))}, note...))
		_, _ = c.Write(append([]byte{1, byte(half)}, out[:half]...))
		_, _ = c.Write([]byte{0x89, 0})
		_, _ = c.Write(append([]byte{0x80, byte(len(out) - half)}, out[half:]...))
	}))
	steamDebug = srv.URL
	return f
}

func clientFrame(b *bufio.Reader) []byte {
	h := make([]byte, 2)
	_, _ = io.ReadFull(b, h)
	n := int(h[1] & 127)
	if n == 126 {
		x := make([]byte, 2)
		_, _ = io.ReadFull(b, x)
		n = int(x[0])<<8 | int(x[1])
	}
	k := make([]byte, 4)
	_, _ = io.ReadFull(b, k)
	p := make([]byte, n)
	_, _ = io.ReadFull(b, p)
	for i := range p {
		p[i] ^= k[i&3]
	}
	return p
}

type deckSteam struct {
	fakeSteam
	calls []string
	limit int
}

func (d *deckSteam) settings(verb, app string) {
	d.mu.Lock()
	d.calls = append(d.calls, verb+" "+app)
	d.mu.Unlock()
}
func (d *deckSteam) frames(n int, _ string) { d.mu.Lock(); d.limit = n; d.mu.Unlock() }
func (d *deckSteam) forget()                { d.mu.Lock(); d.calls = nil; d.mu.Unlock() }
func (d *deckSteam) did() string {
	d.mu.Lock()
	defer d.mu.Unlock()
	return strings.Join(d.calls, ",")
}

func soon(t *testing.T, what string, f func() bool) {
	t.Helper()
	for i := 0; i < 400; i++ {
		if f() {
			return
		}
		time.Sleep(5 * time.Millisecond)
	}
	t.Fatal("waited in vain: ", what)
}

func launching(t *testing.T) (*deckSteam, *steam, func(string)) {
	d := &deckSteam{fakeSteam: fakeSteam{dir: t.TempDir()}}
	manifestFile(t, d.dir, "10", "4")
	_ = os.MkdirAll(filepath.Join(d.dir, "logs"), 0o755)
	p := filepath.Join(d.dir, "logs", "console_log.txt")
	_ = os.WriteFile(p, []byte(logHead+"changed task to Failed with \"earlier\"\n"), 0o600)
	s := &steam{os: d, poll: 40 * time.Millisecond, note: filepath.Join(d.dir, "note")}
	return d, s, func(l string) {
		f, _ := os.OpenFile(p, os.O_APPEND|os.O_WRONLY, 0)
		_, _ = f.WriteString(logHead + l + "\n")
		f.Close()
	}
}

func TestLaunchQuestion(t *testing.T) {
	ui.says(`{"request":"ShowEula","actionId":"34"}`)
	d, s, says := launching(t)
	s.setFrames(30)
	if err := s.launch("10", false); err != nil {
		t.Fatal(err)
	}
	if d.did() != "apply 10,watch 10" {
		t.Fatal(d.did())
	}
	says(`changed task to ShowEula with ""`)
	says(`waiting for user response to ShowEula ""`)
	soon(t, "the question", func() bool { return s.state()["prompt"] != nil })
	if st := s.state()["step"].(step); st.Name != "ShowEula" || !st.Waiting {
		t.Fatal(st)
	}
	if !ui.has(`(10,34,"ShowEula")`) {
		t.Fatal(ui.asked)
	}
	if err := s.answer(answer{"10", "34", "eula", ""}); err != nil || !ui.has(`(10,34,"eula","")`) {
		t.Fatal(err, ui.asked)
	}
	says(`continues with user response "ShowEula"`)
	soon(t, "the question to go", func() bool { return s.state()["prompt"] == nil })
	says(`changed task to ProcessingShaderCache with ""`)
	soon(t, "shaders", func() bool { return s.state()["state"] == "shaders" })
	if !s.skipShaders() || !ui.has("(10,true)") {
		t.Fatal(ui.asked)
	}
	says(`changed task to Completed with ""`)
	soon(t, "launching", func() bool { return s.state()["state"] == "launching" })
	d.set("10")
	if s.state()["onScreen"] != false {
		t.Fatal("on screen too early")
	}
	soon(t, "on screen", func() bool { return s.state()["onScreen"] == true })
	soon(t, "the frame limit", func() bool { d.mu.Lock(); defer d.mu.Unlock(); return d.limit == 30 })
	if b, _ := os.ReadFile(s.note); string(b) != "10" {
		t.Fatal(string(b))
	}
	// A helper started again knows it's the Deck's game.
	n := &steam{os: d, poll: s.poll, note: s.note}
	n.recall()
	if n.ours != "10" {
		t.Fatal(n.ours)
	}
	if k, kept := n.close(false); k != 1 || kept {
		t.Fatal(k, kept)
	}
	soon(t, "no frame limit", func() bool { s.state(); d.mu.Lock(); defer d.mu.Unlock(); return d.limit == 0 })
}

func TestJoinedGameStays(t *testing.T) {
	d, s, _ := launching(t)
	d.set("10")
	_ = s.launch("10", false)
	if s.state()["onScreen"] != true || d.did() != "" {
		t.Fatal(s.state(), d.did())
	}
	time.Sleep(3 * s.poll)
	if n, kept := s.close(false); n != 0 || !kept || d.game() != "10" {
		t.Fatal(n, kept)
	}
	if n, _ := s.close(true); n != 1 || d.game() != "" {
		t.Fatal(n)
	}
}

func TestLaunchEnds(t *testing.T) {
	ui.says("true")
	d, s, says := launching(t)
	_ = s.launch("10", false)
	says(`changed task to Cancelled with ""`)
	soon(t, "settings back", func() bool { return d.did() == "apply 10,watch 10,restore 10" })

	// Exit during the launch: Steam is told, and the game that comes up all the same is closed.
	d.forget()
	_ = s.launch("10", false)
	if n, kept := s.close(false); n != 0 || kept {
		t.Fatal(n, kept)
	}
	soon(t, "the cancel", func() bool { return ui.has("(10,false)") && strings.HasSuffix(d.did(), "restore 10") })
	d.set("10")
	soon(t, "closed", func() bool { return d.game() == "" })

	// It never starts.
	_, s, _ = launching(t)
	s.poll = 2 * time.Millisecond
	_ = s.launch("10", false)
	soon(t, "not started", func() bool { return s.state()["state"] == "not-started" })

	// Nobody is left to answer.
	d, s, says = launching(t)
	_ = s.launch("10", false)
	says(`waiting for user response to ShowEula ""`)
	soon(t, "given up", func() bool { return strings.HasSuffix(d.did(), "restore 10") })
}

func TestAnswers(t *testing.T) {
	for _, a := range []answer{{"10", "34", "eula", ""}, {"10", "34", "option", "2"}, {"10", "34", "cloud", "KeepLocal"}, {"10", "34", "cancel", ""}} {
		if !a.valid() {
			t.Fatal(a)
		}
	}
	for _, a := range []answer{{"", "34", "eula", ""}, {"10", "x", "eula", ""}, {"10", "", "eula", ""}, {"10", "34", "run", ""}, {"10", "34", "cloud", "Other"}, {"10", "34", "option", "a b"}, {"10", "34", "option", "');"}} {
		if a.valid() {
			t.Fatal(a)
		}
	}
}

func TestLimitOfTheNextGame(t *testing.T) {
	d, s, _ := launching(t)
	s.fps, s.looked, s.gen = 60, time.Now().Add(time.Hour), 1
	limit := func() int { d.mu.Lock(); defer d.mu.Unlock(); return d.limit }
	old, next := make(chan bool), make(chan bool)
	d.set("10")
	go func() { s.limit("10", 1); close(old) }()
	soon(t, "the first limit", func() bool { return limit() == 60 })
	s.mu.Lock()
	s.gen = 2
	s.limiter++ // the next game's limiter is there before the old one notices
	s.mu.Unlock()
	<-old
	if limit() != 60 {
		t.Fatal("the old game took the next one's limit away")
	}
	go func() { s.limit("10", 2); close(next) }()
	time.Sleep(20 * time.Millisecond)
	s.mu.Lock()
	s.gen = 3
	s.mu.Unlock()
	<-next
	if limit() != 0 {
		t.Fatal("the limit stayed after the last game")
	}
}

func TestShaderProgress(t *testing.T) {
	if n, ok := shaderLog("10", "[2026-12-18 22:14:48] Still replaying 10 (73%, 26975/36488)."); !ok || n != 73 {
		t.Fatal(n, ok)
	}
	for _, l := range []string{"Still replaying 11 (73%, 1/2).", "Still replaying 10 (999%, 1/2).", "Still replaying 10"} {
		if _, ok := shaderLog("10", l); ok {
			t.Fatal(l)
		}
	}
	ui.says("null") // Steam's interface has no number: its log does
	d, s, says := launching(t)
	p := filepath.Join(d.dir, "logs", "shader_log.txt")
	_ = os.WriteFile(p, []byte("Still replaying 10 (99%, 99/100).\n"), 0o600)
	replay := func(l string) {
		f, _ := os.OpenFile(p, os.O_APPEND|os.O_WRONLY, 0)
		_, _ = f.WriteString(l + "\n")
		f.Close()
	}
	if err := s.launch("10", false); err != nil {
		t.Fatal(err)
	}
	pct := func(want any) func() bool { return func() bool { return s.state()["pct"] == want } }
	says(`changed task to ProcessingShaderCache with ""`)
	soon(t, "shaders", func() bool { return s.state()["state"] == "shaders" })
	if s.state()["pct"] != nil {
		t.Fatal("an earlier run's number: ", s.state())
	}
	replay("Still replaying 10 (20%, 20/100).")
	soon(t, "the log's number", pct(20))
	ui.says("41")
	soon(t, "the interface's number", pct(41))
	ui.says("38")
	replay("Still replaying 10 (60%, 60/100).") // the interface goes first once it counts
	soon(t, "another look", func() bool { return ui.has("ProcessingShaderCache") })
	time.Sleep(2 * s.poll)
	if !pct(41)() {
		t.Fatal(s.state())
	}
	ui.says("2")
	soon(t, "another round", pct(2))
	says(`changed task to Completed with ""`)
	soon(t, "launching", func() bool { st := s.state(); return st["state"] == "launching" && st["pct"] == nil })
	s.close(true)
}
