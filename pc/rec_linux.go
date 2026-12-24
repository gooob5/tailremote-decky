package main

import (
	"bytes"
	_ "embed"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"time"
)

// Recordings of game streams, to find out afterwards what went wrong in one: the Deck's numbers and log lines,
// its controls, Steam's steps, and this PC's load, logs and the game's own logs. The official TailRemote gives its
// picture to nobody, so games/trscreen.py takes the screen and sound again on this PC. games/trrec.py collects this PC's side and writes the report.
var (
	//go:embed games/trrec.py
	recTool []byte
	//go:embed games/trgamelogs.py
	recLogs []byte
	//go:embed games/trscreen.py
	screenTool []byte
)

func (l linuxSteam) tools() (dir string) {
	dir = l.home + "/.local/share/tailremote-deck-helper"
	for n, b := range map[string][]byte{"trprofile.py": profileTool, "profiles.json": profileGames, "trrec.py": recTool, "trgamelogs.py": recLogs, "trscreen.py": screenTool} {
		p := filepath.Join(dir, n)
		if have, _ := os.ReadFile(p); bytes.Equal(have, b) {
			continue
		}
		_ = os.MkdirAll(dir, 0o755)
		if err := os.WriteFile(p+".new", b, 0o755); err != nil || os.Rename(p+".new", p) != nil {
			log.Printf("can't write %s", p)
			return ""
		}
	}
	return
}

type recorder struct {
	home string
	can  func() bool

	mu     sync.Mutex
	dir    string
	files  map[string]*os.File
	last   time.Time
	size   int64
	stream string // of the last "stream-size"
	screen string // the one that is streamed, "" for the main one
}

func (r *recorder) show(screen string) {
	r.mu.Lock()
	r.screen = screen
	r.mu.Unlock()
}

func newRecorder() *recorder {
	h, _ := os.UserHomeDir()
	return &recorder{home: h, can: sync.OnceValue(func() bool {
		// The report needs both; without them there's no use in recording.
		return exec.Command("python3", "-c", "import numpy, PIL").Run() == nil
	})}
}

func (r *recorder) flag() string { return r.home + "/.config/tailremote/rec-on" }

// Whether streams are recorded; nil when this PC can't.
func (r *recorder) state() any {
	if !r.can() {
		return nil
	}
	_, err := os.Stat(r.flag())
	return err == nil
}

func (r *recorder) set(on bool) {
	if !on {
		_ = os.Remove(r.flag())
		r.stop("switched off")
		return
	}
	_ = os.MkdirAll(filepath.Dir(r.flag()), 0o700)
	_ = os.WriteFile(r.flag(), nil, 0o600)
}

func (r *recorder) write(name string, b []byte) {
	if f := r.files[name]; f != nil && r.size < 2<<30 {
		n, _ := f.Write(b)
		r.size += int64(n)
	}
}

func (r *recorder) event(src string, v map[string]any) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.eventLocked(src, v)
}

func (r *recorder) eventLocked(src string, v map[string]any) {
	if r.dir == "" {
		return
	}
	v["t"], v["src"] = time.Now().UnixMicro(), src
	b, _ := json.Marshal(v)
	r.write("events.jsonl", append(b, '\n'))
}

// The folder of the recording that runs, "" when none does.
func (r *recorder) folder() string {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.dir
}

func (r *recorder) start(app string, joined bool) {
	if r.state() != true {
		return
	}
	r.stop("viewer lost")
	tools := linuxSteam{home: r.home}.tools()
	if tools == "" {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	dir := filepath.Join(r.home, ".local/share/tailremote/rec", time.Now().Format("20060102-150405"))
	if err := os.MkdirAll(dir, 0o700); err != nil {
		log.Printf("recording: %v", err)
		return
	}
	r.dir, r.files, r.size, r.stream, r.last = dir, map[string]*os.File{}, 0, "", time.Now()
	for _, n := range []string{"events.jsonl", "viewer.jsonl", "input.bin"} {
		f, err := os.OpenFile(filepath.Join(dir, n), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
		if err != nil {
			log.Printf("recording: %v", err)
			continue
		}
		r.files[n] = f
	}
	r.eventLocked("host", map[string]any{"type": "start", "kind": "game"})
	r.eventLocked("host", map[string]any{"type": "connected"})
	r.eventLocked("host", map[string]any{"type": "launch", "appid": app, "joined": map[bool]int{true: 1}[joined], "ok": 1, "screen": r.screen})
	if err := detach([]string{"python3", tools + "/trrec.py", "live", dir}, nil); err != nil {
		log.Printf("recording: %v", err)
	}
	log.Printf("recording this stream to %s", dir)
	go r.guard(dir)
}

// A recording that a crash left open: its tool would wait for the end forever.
func (r *recorder) leftover() {
	dirs, _ := filepath.Glob(filepath.Join(r.home, ".local/share/tailremote/rec/2*"))
	for _, d := range dirs {
		st, err := os.Stat(filepath.Join(d, "events.jsonl"))
		if err != nil || time.Since(st.ModTime()) > 24*time.Hour {
			continue
		}
		if _, err := os.Stat(filepath.Join(d, "closed")); err != nil {
			_ = os.WriteFile(filepath.Join(d, "closed"), nil, 0o600)
		}
	}
}

// Ends a recording whose Deck has gone.
func (r *recorder) guard(dir string) {
	for {
		time.Sleep(5 * time.Second)
		r.mu.Lock()
		here, late := r.dir == dir, time.Since(r.last) > 60*time.Second
		r.mu.Unlock()
		if !here {
			return
		}
		if late {
			r.stop("viewer lost")
			return
		}
	}
}

func (r *recorder) stop(why string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.dir == "" {
		return
	}
	r.eventLocked("host", map[string]any{"type": "stop", "why": why})
	for _, f := range r.files {
		_ = f.Close()
	}
	_ = os.WriteFile(filepath.Join(r.dir, "closed"), nil, 0o600)
	log.Printf("recording ended: %s", why)
	r.dir, r.files = "", nil
}

// Lines from the Deck, each a JSON object.
func (r *recorder) lines(ls []json.RawMessage) bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.dir == "" {
		return false
	}
	r.last = time.Now()
	for _, l := range ls {
		var b bytes.Buffer
		if len(l) > 60000 || json.Compact(&b, l) != nil {
			continue
		}
		r.write("viewer.jsonl", fmt.Appendf(nil, "%d %s\n", time.Now().UnixMicro(), b.Bytes()))
		var x struct {
			V struct{ W, H int }
		}
		if json.Unmarshal(l, &x) == nil && x.V.W > 0 {
			if s := fmt.Sprintf("%dx%d", x.V.W, x.V.H); s != r.stream {
				r.stream = s
				r.eventLocked("host", map[string]any{"type": "stream-size", "w": x.V.W, "h": x.V.H})
			}
		}
	}
	return true
}

// The Deck's own controller, as it came in.
func (r *recorder) pad(report []byte) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.dir != "" {
		r.write("input.bin", append(binary.LittleEndian.AppendUint64(nil, uint64(time.Now().UnixMicro())), report...))
	}
}
