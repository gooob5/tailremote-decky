// TailRemote Deck Helper: runs on the PC beside the official TailRemote and adds what the Steam Deck
// plugin needs and TailRemote itself doesn't have: starting and closing Steam games, and controllers.
// The picture, sound, mouse and keyboard stay TailRemote's.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"runtime"
	"strconv"
	"syscall"
	"time"
)

var Version = "dev"

const DefaultPort = 7446

type server struct {
	auth  *auth
	steam *steam
	input *inputHub
	name  string
	mode  *screenMode
	mic   *micHub
}

func configDir() string {
	d, err := os.UserConfigDir()
	if err != nil {
		d = "."
	}
	return filepath.Join(d, "tailremote-deck-helper")
}

func main() {
	port := flag.Int("port", DefaultPort, "port to listen on")
	direct := flag.Int("direct-port", 7444, "TailRemote's Direct Network port on this PC")
	version := flag.Bool("version", false, "print the version")
	check := flag.Bool("check", false, "say what works on this PC, and exit")
	logFile := flag.String("log", "", "write the log to this file")
	flag.Parse()
	if *version {
		fmt.Println(Version)
		return
	}
	if *logFile != "" {
		if st, err := os.Stat(*logFile); err == nil && st.Size() > 1<<20 {
			_ = os.Rename(*logFile, *logFile+".old")
		}
		_ = os.MkdirAll(filepath.Dir(*logFile), 0o700)
		if f, err := os.OpenFile(*logFile, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600); err == nil {
			log.SetOutput(f)
		}
	}
	name, _ := os.Hostname()
	s := &server{auth: newAuth(*direct), steam: newSteam(), input: newInputHub(openFirst, openPad), name: name, mode: newScreenMode(), mic: newMicHub()}
	if *check {
		b, _ := json.MarshalIndent(s.status(), "", " ")
		fmt.Println(string(b))
		return
	}
	ln, err := net.Listen("tcp", ":"+strconv.Itoa(*port))
	if err != nil {
		log.Fatalf("listen: %v", err)
	}
	log.Printf("TailRemote Deck Helper %s on port %d (steam %v, controllers %q)", Version, *port, s.steam.found(), padSupport())
	s.steam.rec.leftover()
	go watchScreenPermission()
	s.steam.os.frames(0, "")
	s.steam.recall()
	s.input.tap = s.steam.rec.pad
	desk := newDesk()
	s.input.here = func(on bool) {
		if desk != nil {
			desk(on)
		}
		if !on {
			go s.mode.restore()
		}
	}
	go s.steam.rec.state()                // looks once whether this PC can
	go s.steam.os.settings("restore", "") // left over when this PC went off during a game
	srv := &http.Server{Handler: s.handler(), ReadHeaderTimeout: 5 * time.Second, IdleTimeout: 60 * time.Second, MaxHeaderBytes: 16 << 10}
	stop := make(chan os.Signal, 1)
	signal.Notify(stop, os.Interrupt, syscall.SIGTERM)
	go func() { <-stop; _ = srv.Close() }()
	if err := srv.Serve(ln); err != http.ErrServerClosed {
		log.Printf("serve: %v", err)
	}
	s.input.closeAll()
	s.mic.close()
	s.mode.restore()
	s.steam.rec.stop("disconnect")
}

func (s *server) status() map[string]any {
	return map[string]any{"helper": Version, "name": s.name, "platform": runtime.GOOS, "steam": s.steam.found(),
		"controllers": padSupport(), "game": s.steam.state(), "recording": s.steam.rec.state(),
		"microphone": s.mic.can(), "screenSize": s.mode.can(), "screenShare": shareState()}
}

func reply(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}

func (s *server) handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /v1/status", func(w http.ResponseWriter, r *http.Request) { reply(w, 200, s.status()) })
	mux.HandleFunc("POST /v1/launch", func(w http.ResponseWriter, r *http.Request) {
		var q struct {
			App    string `json:"app"`
			Force  bool   `json:"force"`
			FPS    int    `json:"fps"`
			Screen string `json:"screen"`
		}
		if json.NewDecoder(io.LimitReader(r.Body, 4096)).Decode(&q) != nil || !validApp(q.App) {
			reply(w, 400, map[string]any{"error": "bad app id"})
			return
		}
		s.steam.setFrames(q.FPS)
		s.steam.setScreen(q.Screen)
		if err := s.steam.launch(q.App, q.Force); err != nil {
			log.Printf("launch %s: %v", q.App, err)
			reply(w, 409, map[string]any{"error": err.Error(), "game": s.steam.state()})
			return
		}
		reply(w, 200, map[string]any{"ok": true, "game": s.steam.state()})
	})
	mux.HandleFunc("POST /v1/frames", func(w http.ResponseWriter, r *http.Request) {
		var q struct {
			FPS int `json:"fps"`
		}
		if json.NewDecoder(io.LimitReader(r.Body, 4096)).Decode(&q) != nil {
			reply(w, 400, map[string]any{"error": "bad request"})
			return
		}
		s.steam.setFrames(q.FPS)
		reply(w, 200, map[string]any{"ok": true})
	})
	mux.HandleFunc("POST /v1/close", func(w http.ResponseWriter, r *http.Request) {
		var q struct {
			Force bool `json:"force"`
		}
		_ = json.NewDecoder(io.LimitReader(r.Body, 4096)).Decode(&q)
		n, kept := s.steam.close(q.Force)
		reply(w, 200, map[string]any{"ok": true, "closing": n, "kept": kept})
	})
	mux.HandleFunc("POST /v1/answer", func(w http.ResponseWriter, r *http.Request) {
		var q answer
		if json.NewDecoder(io.LimitReader(r.Body, 4096)).Decode(&q) != nil || !q.valid() {
			reply(w, 400, map[string]any{"error": "bad answer"})
			return
		}
		if err := s.steam.answer(q); err != nil {
			reply(w, 409, map[string]any{"error": err.Error()})
			return
		}
		reply(w, 200, map[string]any{"ok": true})
	})
	mux.HandleFunc("POST /v1/recording", func(w http.ResponseWriter, r *http.Request) {
		var q struct {
			On    *bool             `json:"on"`
			Lines []json.RawMessage `json:"lines"`
			Stop  string            `json:"stop"`
		}
		if json.NewDecoder(io.LimitReader(r.Body, 4<<20)).Decode(&q) != nil {
			reply(w, 400, map[string]any{"error": "bad request"})
			return
		}
		if q.On != nil {
			s.steam.rec.set(*q.On)
		}
		if len(q.Lines) > 0 && q.Stop == "" {
			s.steam.recordOn()
		}
		ok := s.steam.rec.lines(q.Lines)
		if q.Stop != "" {
			s.steam.rec.stop(map[bool]string{true: "exit", false: "disconnect"}[q.Stop == "exit"])
		}
		reply(w, 200, map[string]any{"ok": ok, "recording": s.steam.rec.state()})
	})
	mux.HandleFunc("POST /v1/skip-shaders", func(w http.ResponseWriter, r *http.Request) {
		reply(w, 200, map[string]any{"ok": s.steam.skipShaders()})
	})
	mux.HandleFunc("POST /v1/bigpicture", func(w http.ResponseWriter, r *http.Request) {
		var q struct {
			Open   bool   `json:"open"`
			Screen string `json:"screen"`
		}
		_ = json.NewDecoder(io.LimitReader(r.Body, 4096)).Decode(&q)
		url := "steam://close/bigpicture"
		if q.Open {
			url = "steam://open/bigpicture"
		} else if !s.steam.running() {
			reply(w, 200, map[string]any{"ok": true}) // nothing to close, and Steam isn't started for it
			return
		}
		if err := s.steam.open(url); err != nil {
			reply(w, 409, map[string]any{"error": err.Error()})
			return
		}
		if q.Open {
			go s.steam.placeBig(q.Screen)
		}
		reply(w, 200, map[string]any{"ok": true})
	})
	// The streamed screen in another size, until the stream ends; without a screen: its own size again.
	mux.HandleFunc("POST /v1/screen", func(w http.ResponseWriter, r *http.Request) {
		var q struct {
			Screen string `json:"screen"`
			W      int    `json:"w"`
			H      int    `json:"h"`
		}
		if json.NewDecoder(io.LimitReader(r.Body, 4096)).Decode(&q) != nil || q.Screen != "" && (q.W < 640 || q.H < 360 || q.W > 8192 || q.H > 8192) {
			reply(w, 400, map[string]any{"error": "bad size"})
			return
		}
		if q.Screen == "" {
			s.mode.restore()
			reply(w, 200, map[string]any{"ok": true})
			return
		}
		if !s.input.connected() { // its end is what gives the screen its size back
			reply(w, 409, map[string]any{"error": "the Deck's controls aren't connected"})
			return
		}
		width, height := strconv.Itoa(q.W), strconv.Itoa(q.H)
		same := s.mode.has(q.Screen, width, height) // the Deck asks again after each break in its connection
		size, err := s.mode.set(q.Screen, width, height)
		if err != nil {
			log.Printf("screen size: %v", err)
			reply(w, 409, map[string]any{"error": err.Error()})
			return
		}
		if !same {
			log.Printf("screen size: %s", size)
		}
		reply(w, 200, map[string]any{"ok": true, "size": size, "same": same})
	})
	mux.HandleFunc("GET /v1/mic", s.mic.serve)
	mux.HandleFunc("GET /v1/input", s.input.serve)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// Never for web pages: a browser can't send this header to another site without asking first,
		// and it's never told yes.
		if r.Header.Get("X-TailRemote-Deck") != "1" || r.Header.Get("Origin") != "" {
			reply(w, 403, map[string]any{"error": "not for browsers"})
			return
		}
		if code, why := s.auth.allow(r); code != 200 {
			reply(w, code, map[string]any{"error": why})
			return
		}
		mux.ServeHTTP(w, r)
	})
}
