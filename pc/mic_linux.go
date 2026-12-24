package main

import (
	"bufio"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

// A shell makes the microphone and puts everything back when its input ends, so also when the helper
// crashes. The file has the owner's own default microphone, for the case where the whole PC went off.
// The microphone is a PipeWire process of its own. As a module of the PC's sound server (pactl load-module
// module-pipe-source) it took that down now and then when it was removed, and all sound with it.
const micScript = `f="$1"; p="$2"; c="$2.conf"; n=tailremote_deck_mic; k=default.configured.audio.source
set_() { [ -n "$1" ] && pw-metadata 0 $k "$1" Spa:String:JSON >/dev/null || pw-metadata -d 0 $k >/dev/null; }
get_() { pw-metadata 0 $k 2>/dev/null | sed -n "s/.*key:'$k' value:'\(.*\)' type:.*/\1/p" | tail -n 1; }
mixed() { pw-link -o -l 2>/dev/null | grep -A 1 "^$n:" | grep -q -- '|->'; }
back() {
  if [ -e "$f" ]; then case "$(get_)" in *$n*) set_ "$(cat "$f")";; esac; rm -f "$f"; fi
  pkill -f "^pipewire -c $c\$" 2>/dev/null
  pactl list short modules 2>/dev/null | awk -v n="source_name=$n" 'index($0, n) {print $1}' | xargs -r -n1 pactl unload-module >/dev/null 2>&1 # of a helper before 1.23.1
  rm -f "$p" "$c"
}
back
[ -z "$3" ] || exit 0
trap : TERM INT HUP
cat > "$c" <<END
context.properties = { log.level = 0 }
context.spa-libs = { audio.convert.* = audioconvert/libspa-audioconvert support.* = support/libspa-support }
context.modules = [
  { name = libpipewire-module-protocol-native }
  { name = libpipewire-module-client-node }
  { name = libpipewire-module-adapter }
  { name = libpipewire-module-pipe-tunnel args = {
    tunnel.mode = source pipe.filename = "$p"
    audio.format = S16LE audio.rate = 48000 audio.channels = 1 audio.position = [ MONO ]
    stream.props = { node.name = $n node.description = "Steam Deck Microphone" device.description = "Steam Deck Microphone"
      media.class = Audio/Source device.icon-name = audio-input-microphone
      node.driver = true priority.driver = 50000 priority.session = 2000 } } }
]
END
pipewire -c "$c" </dev/null >/dev/null 2>&1 &
i=0; until pactl list short sources 2>/dev/null | grep -q "[[:space:]]$n[[:space:]]"; do
  i=$((i+1)); [ $i -lt 40 ] && kill -0 $! 2>/dev/null || { back; echo "couldn't add a microphone"; exit 1; }
  sleep .1
done
# A sound mixer such as OpenXLR can have this microphone among its own. When the default is a mixer's (no real
# device), it stays: what records from it gets the Deck's voice from there.
i=0; while [ $i -lt 10 ] && ! mixed; do sleep .1; i=$((i+1)); done
case "$(get_)" in ''|*alsa_input*|*bluez*) own=;; *) own=1;; esac
[ -n "$own" ] && mixed || { mkdir -p "${f%/*}" && get_ > "$f" && pactl set-default-source $n; }
echo ok
read -r _
back`

type pipeMic struct {
	fd   int
	in   io.Closer
	done chan struct{}
}

// Late sound is left out, not queued: the pipe is short and never waited for.
func (m *pipeMic) Write(b []byte) (int, error) {
	if _, err := syscall.Write(m.fd, b); err != nil && err != syscall.EAGAIN && err != syscall.EINTR {
		return 0, err
	}
	return len(b), nil
}

func (m *pipeMic) Close() error {
	_ = syscall.Close(m.fd)
	return m.end()
}

func (m *pipeMic) end() error {
	_ = m.in.Close()
	select {
	case <-m.done:
	case <-time.After(5 * time.Second):
	}
	return nil
}

func micArgs(more ...string) []string {
	home, _ := os.UserHomeDir()
	return append([]string{"-c", micScript, "sh", filepath.Join(home, ".config/tailremote-deck-helper/microphone-before"),
		filepath.Join(os.Getenv("XDG_RUNTIME_DIR"), "tailremote-deck-mic")}, more...)
}

func newMicHub() *micHub {
	for _, p := range []string{"pactl", "pw-metadata", "pipewire", "pkill"} {
		if _, err := exec.LookPath(p); err != nil {
			return &micHub{}
		}
	}
	if os.Getenv("XDG_RUNTIME_DIR") == "" {
		return &micHub{}
	}
	if _, err := os.Stat(micArgs()[3]); err == nil {
		_ = exec.Command("sh", micArgs("back")...).Run()
	}
	return &micHub{open: openMic}
}

func openMic() (io.WriteCloser, error) {
	a := micArgs()
	c := exec.Command("sh", a...)
	in, err := c.StdinPipe()
	if err != nil {
		return nil, err
	}
	out, err := c.StdoutPipe()
	if err != nil {
		return nil, err
	}
	if err := c.Start(); err != nil {
		return nil, err
	}
	m := &pipeMic{fd: -1, in: in, done: make(chan struct{})}
	said := make(chan string, 1)
	go func() {
		l, _ := bufio.NewReader(out).ReadString('\n')
		said <- strings.TrimSpace(l)
		_ = c.Wait()
		close(m.done)
	}()
	select {
	case l := <-said:
		if l != "ok" {
			err = errors.New(l)
		}
	case <-time.After(8 * time.Second):
		err = errors.New("the sound system doesn't answer")
	}
	for end := time.Now().Add(2 * time.Second); err == nil && m.fd < 0; time.Sleep(20 * time.Millisecond) {
		fd, e := syscall.Open(a[4], syscall.O_WRONLY|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
		if e == nil {
			m.fd = fd
			_, _, _ = syscall.Syscall(syscall.SYS_FCNTL, uintptr(fd), 1031 /* F_SETPIPE_SZ */, 4096)
		} else if time.Now().After(end) {
			err = e
		}
	}
	if err != nil {
		_ = m.end()
		return nil, err
	}
	return m, nil
}
