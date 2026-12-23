package main

import (
	"bytes"
	"encoding/binary"
	"errors"
	"io"
	"log"
	"net"
	"os"
	"strconv"
	"strings"
	"time"
)

// Just enough of X11 to find a game's window and ask it to close, so that the game can save first.
type x11 struct {
	c    net.Conn
	root uint32
	seq  uint16
}

var le = binary.LittleEndian

func pad4(b []byte) []byte { return append(b, make([]byte, -len(b)&3)...) }

func xCookie(display string) []byte {
	p := os.Getenv("XAUTHORITY")
	if p == "" {
		h, _ := os.UserHomeDir()
		p = h + "/.Xauthority"
	}
	b, _ := os.ReadFile(p)
	next := func() []byte {
		if len(b) < 2 {
			b = nil
			return nil
		}
		n := int(binary.BigEndian.Uint16(b))
		if b = b[2:]; len(b) < n {
			b = nil
			return nil
		}
		v := b[:n]
		b = b[n:]
		return v
	}
	for len(b) > 2 {
		b = b[2:] // family
		_, number, name, data := next(), next(), next(), next()
		if string(name) == "MIT-MAGIC-COOKIE-1" && (len(number) == 0 || string(number) == display) {
			return data
		}
	}
	return nil
}

func openX() (*x11, error) {
	d, _, _ := strings.Cut(strings.TrimPrefix(os.Getenv("DISPLAY"), ":"), ".")
	if _, err := strconv.Atoi(d); err != nil {
		return nil, errors.New("no X display")
	}
	c, err := net.DialTimeout("unix", "/tmp/.X11-unix/X"+d, time.Second)
	if err != nil {
		return nil, err
	}
	_ = c.SetDeadline(time.Now().Add(3 * time.Second))
	x := &x11{c: c}
	name, data := []byte("MIT-MAGIC-COOKIE-1"), xCookie(d)
	if data == nil {
		name = nil
	}
	b := []byte{'l', 0, 11, 0, 0, 0}
	b = le.AppendUint16(b, uint16(len(name)))
	b = le.AppendUint16(b, uint16(len(data)))
	b = append(b, 0, 0)
	b = append(append(b, pad4(bytes.Clone(name))...), pad4(bytes.Clone(data))...)
	_, err = c.Write(b)
	h := make([]byte, 8)
	if err == nil {
		_, err = io.ReadFull(c, h)
	}
	if err == nil {
		r := make([]byte, int(le.Uint16(h[6:]))*4)
		if _, err = io.ReadFull(c, r); err == nil {
			at := 0
			if len(r) > 32 {
				at = 32 + (int(le.Uint16(r[16:]))+3)&^3 + 8*int(r[21])
			}
			if h[0] != 1 || at == 0 || len(r) < at+4 {
				err = errors.New("X refused")
			} else {
				x.root = le.Uint32(r[at:])
			}
		}
	}
	if err != nil {
		c.Close()
		return nil, err
	}
	return x, nil
}

func (x *x11) send(op, arg byte, body []byte) error {
	b := le.AppendUint16([]byte{op, arg}, uint16(1+len(body)/4))
	x.seq++
	_, err := x.c.Write(append(b, body...))
	return err
}

// The answer to the request just sent: its 32 bytes, and what follows them.
func (x *x11) reply() (h, more []byte, err error) {
	for {
		h = make([]byte, 32)
		if _, err = io.ReadFull(x.c, h); err != nil {
			return
		}
		mine := le.Uint16(h[2:]) == x.seq
		if h[0] == 1 {
			n := le.Uint32(h[4:])
			if n > 1<<18 {
				return nil, nil, errors.New("too long")
			}
			more = make([]byte, n*4)
			if _, err = io.ReadFull(x.c, more); err != nil || mine {
				return
			}
		} else if h[0] == 0 && mine {
			return nil, nil, errors.New("X error " + strconv.Itoa(int(h[1])))
		}
	}
}

func (x *x11) atom(name string) uint32 {
	b := le.AppendUint16(nil, uint16(len(name)))
	if x.send(16, 0, append(append(b, 0, 0), pad4([]byte(name))...)) != nil {
		return 0
	}
	h, _, err := x.reply()
	if err != nil {
		return 0
	}
	return le.Uint32(h[8:])
}

func (x *x11) property(w, atom uint32) []byte {
	var b []byte
	for _, v := range []uint32{w, atom, 0, 0, 4096} {
		b = le.AppendUint32(b, v)
	}
	if x.send(20, 0, b) != nil {
		return nil
	}
	h, v, err := x.reply()
	if err != nil {
		return nil
	}
	n := int(le.Uint32(h[16:])) * int(h[1]) / 8
	return v[:min(n, len(v))]
}

// The windows of games, as the desktop lists them.
func (x *x11) games(gameOf func(int) string) (r []uint32) {
	list, pid, class := x.property(x.root, x.atom("_NET_CLIENT_LIST")), x.atom("_NET_WM_PID"), x.atom("WM_CLASS")
	for ; len(list) >= 4; list = list[4:] {
		w := le.Uint32(list)
		c := string(x.property(w, class))
		p := x.property(w, pid)
		if strings.HasPrefix(c, "steam\x00") || strings.HasPrefix(c, "steamwebhelper") {
			continue
		}
		if strings.HasPrefix(c, "steam_app_") || len(p) >= 4 && gameOf(int(le.Uint32(p))) != "" {
			r = append(r, w)
		}
	}
	return
}

func (x *x11) close(w uint32) {
	x.ask(w, "_NET_CLOSE_WINDOW", 0, 2)
}

func (l linuxSteam) window() bool {
	x, err := openX()
	if err != nil {
		return false
	}
	defer x.c.Close()
	return len(x.games(l.gameOf)) > 0
}

func (l linuxSteam) closeWindows() int {
	x, err := openX()
	if err != nil {
		return 0
	}
	defer x.c.Close()
	g := x.games(l.gameOf)
	for _, w := range g {
		x.close(w)
	}
	return len(g)
}

type screen struct {
	name       string
	x, y, w, h int
}

// The screens, in the order the window manager counts them.
func (x *x11) screens() (r []screen) {
	if x.send(98, 0, append(le.AppendUint16(nil, 5), append([]byte{0, 0}, pad4([]byte("RANDR"))...)...)) != nil {
		return
	}
	h, _, err := x.reply()
	if err != nil || h[8] == 0 {
		return
	}
	op := h[9]
	if x.send(op, 0, le.AppendUint32(le.AppendUint32(nil, 1), 5)) != nil { // its version first, or it hides what is newer
		return
	}
	if _, _, err = x.reply(); err != nil {
		return
	}
	if x.send(op, 42, le.AppendUint32(le.AppendUint32(nil, x.root), 1)) != nil {
		return
	}
	h, b, err := x.reply()
	if err != nil {
		return
	}
	var names []uint32
	for n := le.Uint32(h[12:]); n > 0 && len(b) >= 24; n-- {
		at := func(i int) int { return int(int16(le.Uint16(b[i:]))) }
		names = append(names, le.Uint32(b))
		r = append(r, screen{x: at(8), y: at(10), w: at(12), h: at(14)})
		b = b[min(len(b), 24+4*int(le.Uint16(b[6:]))):]
	}
	for i, a := range names {
		if x.send(17, 0, le.AppendUint32(nil, a)) != nil {
			return
		}
		if h, b, err := x.reply(); err == nil {
			r[i].name = string(b[:min(len(b), int(le.Uint16(h[8:])))])
		}
	}
	return
}

// The middle of a window.
func (x *x11) middle(w uint32) (mx, my int, ok bool) {
	if x.send(14, 0, le.AppendUint32(nil, w)) != nil {
		return
	}
	h, _, err := x.reply()
	if err != nil {
		return
	}
	half := func(i int) uint16 { return le.Uint16(h[i:]) / 2 }
	b := le.AppendUint32(le.AppendUint32(nil, w), x.root)
	if x.send(40, 0, le.AppendUint16(le.AppendUint16(b, half(16)), half(18))) != nil {
		return
	}
	if h, _, err = x.reply(); err != nil {
		return
	}
	return int(int16(le.Uint16(h[12:]))), int(int16(le.Uint16(h[14:]))), true
}

func (x *x11) full(w uint32) bool {
	f := x.atom("_NET_WM_STATE_FULLSCREEN")
	for s := x.property(w, x.atom("_NET_WM_STATE")); len(s) >= 4; s = s[4:] {
		if le.Uint32(s) == f {
			return true
		}
	}
	return false
}

func (x *x11) ask(w uint32, what string, v ...uint32) {
	msg := []byte{33, 32, 0, 0}
	for _, n := range append([]uint32{w, x.atom(what)}, append(v, make([]uint32, 5-len(v))...)...) {
		msg = le.AppendUint32(msg, n)
	}
	b := le.AppendUint32(le.AppendUint32(nil, x.root), 1<<19|1<<20) // to the window manager
	_ = x.send(25, 0, append(b, msg...))
	x.atom("WM_CLASS") // it has arrived when this is answered
}

// Steam's Big Picture: its window that fills a screen.
func (x *x11) big() (r []uint32) {
	class := x.atom("WM_CLASS")
	for list := x.property(x.root, x.atom("_NET_CLIENT_LIST")); len(list) >= 4; list = list[4:] {
		if w := le.Uint32(list); strings.HasPrefix(string(x.property(w, class)), "steamwebhelper") && x.full(w) {
			r = append(r, w)
		}
	}
	return
}

// The official TailRemote streams one screen, and Steam or a game may open on another: each window is brought
// over once, and stays where somebody puts it after that. True when there was a window.
func (l linuxSteam) place(name string, big bool, seen map[uint32]bool) bool {
	x, err := openX()
	if err != nil {
		return false
	}
	defer x.c.Close()
	all, to := x.screens(), -1
	for i, s := range all {
		if s.name == name {
			to = i
		}
	}
	if to < 0 || len(all) < 2 {
		return true
	}
	win := x.big
	if !big {
		win = func() []uint32 { return x.games(l.gameOf) }
	}
	found, s := false, all[to]
	for _, w := range win() {
		found = true
		mx, my, ok := x.middle(w)
		if seen[w] || !ok {
			continue
		}
		seen[w] = true
		if mx >= s.x && mx < s.x+s.w && my >= s.y && my < s.y+s.h {
			continue
		}
		if n := uint32(to); x.full(w) {
			x.ask(w, "_NET_WM_FULLSCREEN_MONITORS", n, n, n, n, 2)
		} else {
			x.ask(w, "_NET_MOVERESIZE_WINDOW", 1|1<<8|1<<9|2<<12, uint32(s.x), uint32(s.y))
		}
		log.Printf("moved a window to the streamed screen %s", name)
	}
	return found
}
