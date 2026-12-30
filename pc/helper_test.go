package main

import (
	"bufio"
	"encoding/binary"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

type fakeSteam struct {
	plainOS
	dir    string
	mu     sync.Mutex
	now    string
	urls   []string
	closed int
}

func (f *fakeSteam) root() string { return f.dir }
func (f *fakeSteam) open(u string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.urls = append(f.urls, u)
	return nil
}
func (f *fakeSteam) running() bool { return true }
func (f *fakeSteam) game() string  { f.mu.Lock(); defer f.mu.Unlock(); return f.now }
func (f *fakeSteam) closeGames([]string, string) int {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.closed++
	f.now = ""
	return 1
}
func (f *fakeSteam) set(id string) { f.mu.Lock(); f.now = id; f.mu.Unlock() }
func (f *fakeSteam) opened() string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return strings.Join(f.urls, " ")
}

func manifestFile(t *testing.T, lib, id, flags string) {
	t.Helper()
	_ = os.MkdirAll(filepath.Join(lib, "steamapps"), 0o755)
	s := "\"AppState\"\n{\n\t\"appid\"\t\t\"" + id + "\"\n\t\"StateFlags\"\t\t\"" + flags + "\"\n\t\"installdir\"\t\t\"Some Game\"\n\t\"BytesToDownload\"\t\t\"200\"\n\t\"BytesDownloaded\"\t\t\"50\"\n}\n"
	if err := os.WriteFile(filepath.Join(lib, "steamapps", "appmanifest_"+id+".acf"), []byte(s), 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestGameStates(t *testing.T) {
	root, other := t.TempDir(), t.TempDir()
	manifestFile(t, root, "10", "4")
	manifestFile(t, other, "20", "1026")
	_ = os.WriteFile(filepath.Join(root, "steamapps", "libraryfolders.vdf"),
		[]byte("\"libraryfolders\"\n{\n\t\"1\"\n\t{\n\t\t\"path\"\t\t\""+strings.ReplaceAll(other, `\`, `\\`)+"\"\n\t}\n}\n"), 0o644)
	f := &fakeSteam{dir: root}
	s := &steam{os: f, poll: time.Hour}
	is := func(want string) map[string]any {
		t.Helper()
		st := s.state()
		if st["state"] != want {
			t.Fatalf("state %v, want %s", st, want)
		}
		return st
	}
	_ = s.launch("10", false)
	is("launching")
	f.set("10")
	is("running")
	if err := s.launch("20", false); !errors.As(err, &busyError{}) {
		t.Fatalf("busy expected, got %v", err)
	}
	f.set("")
	is("ended")
	_ = s.launch("20", false)
	if st := is("downloading"); st["done"] != uint64(50) || st["total"] != uint64(200) {
		t.Fatal(st)
	}
	_ = s.launch("30", false)
	is("not-installed")
	_ = s.launch("9000000000033554432", false)
	is("launching")
	f.set("10")
	if err := s.launch("20", true); err != nil {
		t.Fatal(err)
	}
	time.Sleep(700 * time.Millisecond)
	if f.closed != 1 || !strings.HasSuffix(f.opened(), "rungameid/20") {
		t.Fatal(f.closed, f.opened())
	}
}

func TestAppIDs(t *testing.T) {
	sc := uint64(3000000000)<<32 | 0x02000000
	if !sameApp("12884901888033554432", "12884901888033554432") || !sameApp("10", "10") || sameApp("10", "11") || sameApp("", "") {
		t.Fatal("same")
	}
	if !isShortcut(sc) || !sameApp("12884901888033554432", "3000000000") {
		t.Fatal("shortcut", sc)
	}
	for _, bad := range []string{"", "0", "-1", "1;ls", "123456789012345678901", "a"} {
		if validApp(bad) {
			t.Fatal(bad)
		}
	}
}

func get(a *auth, from, code string) int {
	r := httptest.NewRequest("GET", "/v1/status", nil)
	r.RemoteAddr = from
	if code != "" {
		r.Header.Set("Authorization", "TailRemote "+code)
	}
	c, _ := a.allow(r)
	return c
}

func TestWhoMayUseIt(t *testing.T) {
	a := newAuth(1)
	asked := 0
	a.self = func() (string, error) { return "1", nil }
	a.whois = func(addr string) (string, error) {
		if strings.HasPrefix(addr, "100.100.0.1:") || strings.HasPrefix(addr, "[fd7a:") {
			return "1", nil
		}
		return "2", nil
	}
	a.code = func(c string) bool { asked++; return c == "ABC123" }
	for _, x := range []struct {
		from, code string
		want       int
	}{{"100.100.0.1:5", "", 200}, {"[fd7a:115c:a1e0::5]:5", "", 200}, {"100.100.0.2:5", "", 403}, {"100.100.0.2:5", "ABC123", 403},
		{"8.8.8.8:5", "ABC123", 403}, {"192.168.1.5:5", "", 401}, {"192.168.1.5:5", "abc-12", 401}, {"192.168.1.5:5", "ABC123", 200},
		{"[::ffff:192.168.1.5]:5", "ABC123", 200}, {"127.0.0.1:5", "", 401}, {"nonsense", "", 403}} {
		if c := get(a, x.from, x.code); c != x.want {
			t.Errorf("%s %q: %d, want %d", x.from, x.code, c, x.want)
		}
	}
	asked = 0
	for i := 0; i < 10; i++ {
		get(a, "192.168.1.9:5", "WRONG"+string(rune('0'+i)))
	}
	if asked != 5 || get(a, "192.168.1.9:5", "ABC123") != 429 {
		t.Fatalf("guessing isn't stopped: %d", asked)
	}
	a.self = func() (string, error) { return "", errors.New("off") }
	if c := get(a, "100.100.0.3:5", ""); c != 503 {
		t.Fatal(c)
	}
}

func TestWhois(t *testing.T) {
	if u, err := whoisUser([]byte(`{"Node":{"ID":5},"UserProfile":{"ID":7204321907654321,"LoginName":"x"}}`)); err != nil || u != "7204321907654321" {
		t.Fatal(u, err)
	}
	for _, s := range []string{`{"Node":{"Tags":["tag:x"]},"UserProfile":{"ID":7}}`, `{}`, `x`} {
		if u, err := whoisUser([]byte(s)); err == nil {
			t.Fatal(s, u)
		}
	}
}

func TestAskTailRemote(t *testing.T) {
	cookie, body := "tr_auth", `{"code":"GOOD12","method":"code","token":"GOOD12"}`
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		if r.Method == "POST" && r.URL.Path == "/api/auth" && r.Header.Get("Origin") == "http://"+r.Host && string(b) == body {
			w.Header().Set("Set-Cookie", cookie+"=GOOD12; Path=/")
			return
		}
		w.WriteHeader(401)
	}))
	defer srv.Close()
	a := newAuth(srv.Listener.Addr().(*net.TCPAddr).Port)
	if !a.askTailRemote("GOOD12") || a.askTailRemote("BAD") || newAuth(1).askTailRemote("GOOD12") {
		t.Fatal("code check")
	}
	if cookie = "tr_direct"; !a.askTailRemote("GOOD12") {
		t.Fatal("as on Windows")
	}
	if cookie = "tr_sess"; !a.askTailRemote("GOOD12") {
		t.Fatal("as since 2.6.0")
	}
	if cookie = "other"; a.askTailRemote("GOOD12") {
		t.Fatal("not TailRemote")
	}
}

func TestNotForBrowsers(t *testing.T) {
	s := &server{auth: newAuth(1), steam: &steam{os: &fakeSteam{dir: "x"}}, input: newInputHub(nil, nil), mode: &screenMode{}, mic: &micHub{}}
	s.auth.self = func() (string, error) { return "1", nil }
	s.auth.whois = func(string) (string, error) { return "1", nil }
	for _, h := range []map[string]string{{}, {"X-TailRemote-Deck": "1", "Origin": "https://evil.example"}} {
		r := httptest.NewRequest("POST", "/v1/launch", strings.NewReader(`{"app":"10"}`))
		r.RemoteAddr = "100.100.0.1:5"
		for k, v := range h {
			r.Header.Set(k, v)
		}
		w := httptest.NewRecorder()
		s.handler().ServeHTTP(w, r)
		if w.Code != 403 {
			t.Fatal(h, w.Code)
		}
	}
	r := httptest.NewRequest("POST", "/v1/launch", strings.NewReader(`{"app":"10 -shutdown"}`))
	r.RemoteAddr = "100.100.0.1:5"
	r.Header.Set("X-TailRemote-Deck", "1")
	w := httptest.NewRecorder()
	if s.handler().ServeHTTP(w, r); w.Code != 400 {
		t.Fatal(w.Code)
	}
}

// ---- controllers ----
type fakePad struct {
	name string
	log  *[]string
	st   padState
	raws int
	gone bool
	r    rumbleFn
	h    func([]byte)
}

func (f *fakePad) set(st padState)     { f.st = st }
func (f *fakePad) pad(st padState)     { f.st = st }
func (f *fakePad) raw(r []byte)        { f.raws++; f.st = deckToPad(r) }
func (f *fakePad) ids(attrs, _ []byte) { *f.log = append(*f.log, f.name+" ids") }
func (f *fakePad) close()              { f.gone = true; *f.log = append(*f.log, f.name+" gone") }

type rig struct {
	*inputHub
	first *fakePad
	own   map[int]*fakePad
	log   []string
	t     int64
}

func newRig() *rig {
	r := &rig{own: map[int]*fakePad{}}
	r.inputHub = newInputHub(func(h func([]byte), f rumbleFn) (firstPad, error) {
		r.first = &fakePad{name: "first", log: &r.log, r: f, h: h}
		return r.first, nil
	}, func(n int, f rumbleFn) (xboxPad, error) {
		r.own[n-1] = &fakePad{name: "own", log: &r.log, r: f}
		return r.own[n-1], nil
	})
	r.t = 1000
	r.now = func() int64 { return r.t }
	return r
}

func deckWith(buttons uint32) []byte { x := padToDeck(padState{buttons: buttons}); return x[:] }
func padWith(i int, buttons uint32) []byte {
	b := make([]byte, 15)
	b[0] = byte(i)
	binary.LittleEndian.PutUint32(b[1:], buttons)
	return b
}

func TestOnePlayerSwitches(t *testing.T) {
	r := newRig()
	r.message('D', deckWith(1<<bA))
	if r.first.raws != 1 || r.first.st.buttons != 1<<bA {
		t.Fatal("deck isn't first")
	}
	r.message('D', deckWith(0))
	r.t += 1000
	r.message('D', deckWith(0))
	r.message('P', padWith(0, 1<<bB))
	if r.first.st.buttons != 1<<bB || len(r.own) != 0 {
		t.Fatalf("the pad in use doesn't drive the first one: %+v", r.first.st)
	}
	r.message('X', []byte{0})
	if r.first.st.buttons != 0 {
		t.Fatal("still held after the pad went")
	}
}

func TestTwoPlayers(t *testing.T) {
	r := newRig()
	r.message('D', deckWith(1<<bA))
	for i := 0; i < 20; i++ {
		r.t += 20
		r.message('P', padWith(0, 1<<bB))
		r.message('D', deckWith(1<<bA))
	}
	if r.own[0] == nil || r.own[0].st.buttons != 1<<bB || r.first.st.buttons != 1<<bA {
		t.Fatalf("no second player: %+v %+v", r.first, r.own)
	}
	r.message('P', padWith(3, 1<<bX))
	if r.own[3].st.buttons != 1<<bX {
		t.Fatal("third")
	}
	r.message('M', []byte{modeOne})
	r.message('P', padWith(0, 0))
	if !r.own[0].gone {
		t.Fatal("one player: the second controller stays")
	}
}

func TestBadMessages(t *testing.T) {
	r := newRig()
	for _, c := range "DPXMIOKz" {
		for _, n := range []int{0, 1, 2, 14, 15, 16, 63, 64, 65, 128, 255} {
			b := make([]byte, n)
			for i := range b {
				b[i] = 0xff
			}
			r.message(byte(c), b)
		}
	}
	if r.first != nil || len(r.own) != 0 {
		t.Fatal("made a controller out of nonsense")
	}
}

func TestDeckReports(t *testing.T) {
	st := padState{buttons: 1<<bA | 1<<bLS | 1<<bRS | 1<<bGuide | 1<<bLT | 1<<bRT, axes: [4]int16{100, -200, 32767, 32767}, lt: 255, rt: 128}
	x := padToDeck(st)
	got := deckToPad(x[:])
	if got.buttons != st.buttons || got.axes != st.axes || got.lt != 255 || got.rt < 126 || got.rt > 128 {
		t.Fatalf("%+v", got)
	}
	x = padToDeck(padState{axes: [4]int16{0, -32767, 0, 0}})
	if rd16(x[50:]) != 32767 {
		t.Fatal("up isn't up")
	}
	if !validDeck(x[:]) || validDeck(x[:63]) {
		t.Fatal("valid")
	}
}

func TestStream(t *testing.T) {
	r := newRig()
	r.now = newInputHub(nil, nil).now
	srv := httptest.NewServer(http.HandlerFunc(r.serve))
	defer srv.Close()
	dial := func() (net.Conn, *bufio.Reader) {
		c, err := net.Dial("tcp", srv.Listener.Addr().String())
		if err != nil {
			t.Fatal(err)
		}
		_, _ = io.WriteString(c, "GET /v1/input HTTP/1.1\r\nHost: x\r\nConnection: Upgrade\r\nUpgrade: tailremote-deck\r\n\r\n")
		b := bufio.NewReader(c)
		res, err := http.ReadResponse(b, nil)
		if err != nil || res.StatusCode != 101 {
			t.Fatal(res, err)
		}
		return c, b
	}
	say := func(c net.Conn, k byte, p []byte) { _, _ = c.Write(append([]byte{k, byte(len(p))}, p...)) }
	until := func(what string, f func() bool) {
		t.Helper()
		for i := 0; i < 200; i++ {
			r.mu.Lock()
			ok := f()
			r.mu.Unlock()
			if ok {
				return
			}
			time.Sleep(10 * time.Millisecond)
		}
		t.Fatal(what)
	}
	c, b := dial()
	say(c, 'I', make([]byte, 128))
	say(c, 'D', deckWith(1<<bA))
	until("pressed", func() bool { return r.first != nil && r.first.st.buttons == 1<<bA })
	r.first.r(1000, 2000, 50)
	m := make([]byte, 66)
	if _, err := io.ReadFull(b, m); err != nil || m[0] != 'H' || m[1] != 64 || m[2] != 0xEB || binary.LittleEndian.Uint16(m[7:]) != 1000 {
		t.Fatal(m, err)
	}
	c.Close()
	until("let go when the connection ends, but still there", func() bool { return r.conn == nil && r.first.st.buttons == 0 && !r.first.gone })
	c, b = dial()
	say(c, 'P', padWith(2, 1<<bY))
	until("pad", func() bool { return r.first.st.buttons == 1<<bY })
	r.first.r(3, 4, 50)
	m = m[:9]
	if _, err := io.ReadFull(b, m); err != nil || m[0] != 'R' || m[2] != 2 || m[3] != 3 || m[5] != 4 || m[7] != 50 {
		t.Fatal(m, err)
	}
	// A whole Deck's own motors, while the other controller drives it: to that one, repeated until the stop.
	eb := rumbleReport(500, 600)
	r.first.h(eb[:])
	for n := 0; n < 2; n++ {
		if _, err := io.ReadFull(b, m); err != nil || m[0] != 'R' || m[2] != 2 || binary.LittleEndian.Uint16(m[3:]) != 500 || binary.LittleEndian.Uint16(m[5:]) != 600 || binary.LittleEndian.Uint16(m[7:]) != 2000 {
			t.Fatal(n, m, err)
		}
	}
	eb = rumbleReport(0, 0)
	r.first.h(eb[:])
	if _, err := io.ReadFull(b, m); err != nil || m[0] != 'R' || m[3]|m[4]|m[5]|m[6]|m[7]|m[8] != 0 {
		t.Fatal(m, err)
	}
	time.Sleep(1200 * time.Millisecond) // nothing more: the next thing read is the end
	c2, _ := dial()
	if _, err := b.ReadByte(); err == nil {
		t.Fatal("two connections at once")
	}
	c2.Close()
	r.closeAll()
	if !r.first.gone && r.inputHub.first != nil {
		t.Fatal("left over")
	}
}

func TestRumbleEffects(t *testing.T) {
	r := rumble{gain: 0xffff}
	r.fx[1] = effect{strong: 1000, weak: 500, length: 100}
	r.play(1, 1, 10)
	if s, w, ms, ok := r.step(10); !ok || s != 1000 || w != 500 || ms != 100 {
		t.Fatal(s, w, ms, ok)
	}
	if _, _, _, ok := r.step(50); ok {
		t.Fatal("told twice")
	}
	if s, _, ms, ok := r.step(111); !ok || s != 0 || ms != 0 {
		t.Fatal("didn't end")
	}
	r.play(99, 1, 0)
}

func TestStartsAfterInstall(t *testing.T) {
	f := &fakeSteam{dir: t.TempDir()}
	s := &steam{os: f, poll: 10 * time.Millisecond}
	const one = "steam://rungameid/77"
	soon := func(want string) {
		t.Helper()
		for i := 0; i < 100 && f.opened() != want; i++ {
			time.Sleep(10 * time.Millisecond)
		}
		if f.opened() != want {
			t.Fatalf("%q, want %q", f.opened(), want)
		}
	}
	_ = s.launch("77", false)
	if st := s.state(); st["state"] != "not-installed" {
		t.Fatal(st)
	}
	manifestFile(t, f.dir, "77", "1026")
	time.Sleep(50 * time.Millisecond)
	soon(one)
	manifestFile(t, f.dir, "77", "4")
	soon(one + " " + one)
	time.Sleep(50 * time.Millisecond)
	soon(one + " " + one)

	// Another game was asked for meanwhile, or the Deck has gone: nothing starts.
	f.mu.Lock()
	f.urls = nil
	f.mu.Unlock()
	_ = s.launch("88", false)
	_ = s.launch("77", false)
	manifestFile(t, f.dir, "88", "4")
	_ = s.launch("99", false)
	s.mu.Lock()
	s.asked = s.asked.Add(-time.Minute)
	asked := s.asked
	s.looked = time.Now().Add(-time.Minute)
	s.mu.Unlock()
	s.afterInstall("99", asked) // gives up at once
	manifestFile(t, f.dir, "99", "4")
	time.Sleep(50 * time.Millisecond)
	soon("steam://rungameid/88 " + one + " steam://rungameid/99")
}
