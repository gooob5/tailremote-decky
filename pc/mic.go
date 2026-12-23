package main

import (
	"io"
	"log"
	"net/http"
	"sync"
	"time"
)

// The Deck's microphone on the PC: a microphone that is there, and the default one, while the Deck sends.
// The sound is 48000 Hz, one channel, signed 16-bit little endian.
type micHub struct {
	mu   sync.Mutex
	open func() (io.WriteCloser, error) // nil: this PC can't
	conn io.Closer
	busy sync.Mutex
}

func (h *micHub) can() bool { return h.open != nil }

func (h *micHub) serve(w http.ResponseWriter, r *http.Request) {
	if h.open == nil {
		reply(w, 409, map[string]any{"error": "this PC can't take a microphone"})
		return
	}
	c, rd := upgrade(w, r)
	if c == nil {
		return
	}
	defer c.Close()
	h.mu.Lock()
	if h.conn != nil {
		_ = h.conn.Close() // the newest one counts
	}
	h.conn = c
	h.mu.Unlock()
	h.busy.Lock() // the one before has taken its microphone away
	defer h.busy.Unlock()
	mic, err := h.open()
	if err != nil {
		log.Printf("microphone: %v", err)
		return
	}
	log.Print("microphone: on")
	b := make([]byte, 1920) // 20 ms
	for err == nil {
		_ = c.SetReadDeadline(time.Now().Add(6 * time.Second))
		if _, err = io.ReadFull(rd, b); err == nil {
			_, err = mic.Write(b)
		}
	}
	_ = mic.Close()
	log.Print("microphone: off")
}

func (h *micHub) close() {
	h.mu.Lock()
	if h.conn != nil {
		_ = h.conn.Close()
	}
	h.mu.Unlock()
	h.busy.Lock() // it's put back
	h.busy.Unlock()
}
