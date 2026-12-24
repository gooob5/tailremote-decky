package main

import (
	"bufio"
	"errors"
	"io"
	"os/exec"
	"strings"
	"sync"
	"time"
)

// Another size for the PC's screen while the Deck streams. TailRemote does this itself on Windows and macOS;
// on Linux it only resizes the screens it made.
type screenMode struct {
	mu   sync.Mutex
	args func(name, w, h string) []string // nil: this PC can't
	key  string
	size string
	in   io.Closer
	done chan struct{}
}

func (m *screenMode) can() bool { return m.args != nil }

// Whether the screen has that size from us already.
func (m *screenMode) has(name, w, h string) bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.in != nil && m.key == name+" "+w+"x"+h
}

func (m *screenMode) set(name, w, h string) (string, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.args == nil {
		return "", errors.New("this PC can't change its screen size")
	}
	key := name + " " + w + "x" + h
	if m.in != nil && m.key == key {
		return m.size, nil
	}
	m.back()
	a := m.args(name, w, h)
	c := exec.Command(a[0], a[1:]...)
	in, err := c.StdinPipe()
	if err != nil {
		return "", err
	}
	out, err := c.StdoutPipe()
	if err != nil {
		return "", err
	}
	if err := c.Start(); err != nil {
		return "", err
	}
	said, done := make(chan string, 1), make(chan struct{})
	go func() {
		l, _ := bufio.NewReader(out).ReadString('\n')
		said <- strings.TrimSpace(l)
		_ = c.Wait()
		close(done)
	}()
	var l string
	select {
	case l = <-said:
	case <-time.After(12 * time.Second):
	}
	size, ok := strings.CutPrefix(l, "ok ")
	if !ok {
		_ = in.Close()
		if l == "" {
			l = "no answer from the desktop"
		}
		return "", errors.New(l)
	}
	m.key, m.size, m.in, m.done = key, size, in, done
	return size, nil
}

// m.mu is held. Waits, so that the next change starts from the owner's own screens.
func (m *screenMode) back() {
	if m.in == nil {
		return
	}
	_ = m.in.Close()
	select {
	case <-m.done:
	case <-time.After(12 * time.Second):
	}
	m.in, m.key = nil, ""
}

func (m *screenMode) restore() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.back()
}
