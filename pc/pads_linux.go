package main

import (
	"encoding/binary"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

func canWrite(p string) bool { return syscall.Access(p, 2) == nil }

// "deck": the whole Steam Deck controller; "xbox": Xbox controllers; "": none, /dev/uinput isn't allowed.
func padSupport() string {
	switch {
	case canWrite(vhci+"attach") && canWrite(vhci+"detach"):
		return "deck"
	case canWrite("/dev/uinput"):
		return "xbox"
	}
	return ""
}

func openFirst(haptic func([]byte), r rumbleFn) (firstPad, error) {
	if padSupport() == "deck" {
		if d, err := newDeck(haptic); err == nil {
			return d, nil
		}
	}
	x, err := openPad(0, r)
	if err != nil {
		return nil, err
	}
	return xboxFirst{x}, nil
}

// ---- Xbox pads through uinput, looking the way Linux's own xpad driver shows them ----
const (
	evSyn, evKey, evAbs, evFF, evUinput = 0, 1, 3, 0x15, 0x0101
	ffRumble, ffGain                    = 0x50, 0x60

	uiDevCreate, uiDevDestroy            = 0x5501, 0x5502
	uiDevSetup, uiAbsSetup               = 0x405c5503, 0x401c5504
	uiSetEv, uiSetKey, uiSetAbs, uiSetFF = 0x40045564, 0x40045565, 0x40045567, 0x4004556b
	uiBeginUpload, uiEndUpload           = 0xc06855c8, 0x406855c9
	uiBeginErase, uiEndErase             = 0xc00c55ca, 0x400c55cb
)

var keys = [...]struct {
	bit  uint
	code uint16
}{{bA, 0x130}, {bB, 0x131}, {bX, 0x133}, {bY, 0x134}, {bLB, 0x136}, {bRB, 0x137}, {bBack, 0x13a}, {bStart, 0x13b}, {bGuide, 0x13c}, {bLS, 0x13d}, {bRS, 0x13e}}
var stickCodes = [4]uint16{0, 1, 3, 4}

func ioctl(fd int, req, arg uintptr) error {
	if _, _, e := syscall.Syscall(syscall.SYS_IOCTL, uintptr(fd), req, arg); e != 0 {
		return e
	}
	return nil
}

type uinputPad struct {
	mu     sync.Mutex
	fd     int
	f      *os.File
	last   padState
	fresh  time.Time // until then the game may not be looking yet
	held   padState
	closed bool
	rumble rumble
	stop   chan struct{}
}

func openPad(n int, tell rumbleFn) (xboxPad, error) {
	fd, err := syscall.Open("/dev/uinput", syscall.O_RDWR|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("/dev/uinput: %w", err)
	}
	do := func(req, arg uintptr) {
		if err == nil {
			err = ioctl(fd, req, arg)
		}
	}
	for _, e := range []uintptr{evKey, evAbs, evSyn, evFF} {
		do(uiSetEv, e)
	}
	do(uiSetFF, ffRumble)
	do(uiSetFF, ffGain)
	for _, k := range keys {
		do(uiSetKey, uintptr(k.code))
	}
	abs := func(code uint16, lo, hi, fuzz, flat int32) {
		var a [28]byte
		binary.NativeEndian.PutUint16(a[0:], code)
		for i, v := range []int32{0, lo, hi, fuzz, flat, 0} {
			binary.NativeEndian.PutUint32(a[4+4*i:], uint32(v))
		}
		do(uiSetAbs, uintptr(code))
		do(uiAbsSetup, uintptr(unsafe.Pointer(&a[0])))
	}
	for _, c := range stickCodes {
		abs(c, -32768, 32767, 16, 128)
	}
	abs(2, 0, 255, 0, 0)
	abs(5, 0, 255, 0, 0)
	abs(16, -1, 1, 0, 0)
	abs(17, -1, 1, 0, 0)
	var s [92]byte
	for i, v := range []uint16{3, 0x045e, 0x028e, 0x0114} { // USB, Microsoft, Xbox 360 Controller
		binary.NativeEndian.PutUint16(s[2*i:], v)
	}
	copy(s[8:87], fmt.Sprintf("TailRemote Gamepad %d (Xbox 360)", n+1))
	binary.NativeEndian.PutUint32(s[88:], 16)
	do(uiDevSetup, uintptr(unsafe.Pointer(&s[0])))
	do(uiDevCreate, 0)
	if err != nil {
		_ = syscall.Close(fd)
		return nil, fmt.Errorf("uinput: %w", err)
	}
	p := &uinputPad{fd: fd, f: os.NewFile(uintptr(fd), "uinput"), fresh: time.Now().Add(500 * time.Millisecond), stop: make(chan struct{})}
	p.rumble.gain = 0xffff
	go p.events()
	go p.tick(tell)
	return p, nil
}

func hat(b uint32, neg, pos uint) int32 { return int32(b>>pos&1) - int32(b>>neg&1) }

func (p *uinputPad) set(st padState) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.closed {
		return
	}
	if !p.fresh.IsZero() {
		// A new controller's first presses wait until games have found it.
		if st.buttons != 0 || p.held.buttons == 0 {
			p.held = st
		}
		return
	}
	p.write(st)
}

func (p *uinputPad) write(st padState) {
	var b []byte
	ev := func(typ, code uint16, v int32) {
		var e [24]byte
		binary.NativeEndian.PutUint16(e[16:], typ)
		binary.NativeEndian.PutUint16(e[18:], code)
		binary.NativeEndian.PutUint32(e[20:], uint32(v))
		b = append(b, e[:]...)
	}
	for _, k := range keys {
		if (st.buttons^p.last.buttons)>>k.bit&1 != 0 {
			ev(evKey, k.code, int32(st.buttons>>k.bit&1))
		}
	}
	for i, c := range stickCodes {
		if st.axes[i] != p.last.axes[i] {
			ev(evAbs, c, int32(st.axes[i]))
		}
	}
	if st.lt != p.last.lt {
		ev(evAbs, 2, int32(st.lt))
	}
	if st.rt != p.last.rt {
		ev(evAbs, 5, int32(st.rt))
	}
	if v := hat(st.buttons, bLeft, bRight); v != hat(p.last.buttons, bLeft, bRight) {
		ev(evAbs, 16, v)
	}
	if v := hat(st.buttons, bUp, bDown); v != hat(p.last.buttons, bUp, bDown) {
		ev(evAbs, 17, v)
	}
	p.last = st
	if b != nil {
		ev(evSyn, 0, 0)
		_, _ = p.f.Write(b)
	}
}

func (p *uinputPad) close() {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.closed {
		return
	}
	p.write(padState{})
	p.closed = true
	close(p.stop)
	_ = ioctl(p.fd, uiDevDestroy, 0)
	_ = p.f.Close()
}

var clock0 = time.Now()

func ms() int64 { return time.Since(clock0).Milliseconds() + 1 }

// A game's force feedback requests; the game waits in its call until the upload is answered.
func (p *uinputPad) events() {
	var e [24]byte
	for {
		if n, err := p.f.Read(e[:]); err != nil || n != len(e) {
			if errors.Is(err, syscall.EINTR) {
				continue
			}
			return
		}
		typ, code := binary.NativeEndian.Uint16(e[16:]), binary.NativeEndian.Uint16(e[18:])
		val := binary.NativeEndian.Uint32(e[20:])
		p.mu.Lock()
		if p.closed {
			p.mu.Unlock()
			return
		}
		switch {
		case typ == evUinput && code == 1:
			var up [104]byte
			binary.NativeEndian.PutUint32(up[0:], val)
			if ioctl(p.fd, uiBeginUpload, uintptr(unsafe.Pointer(&up[0]))) == nil {
				fx := up[8:56]
				id := int(int16(binary.NativeEndian.Uint16(fx[2:])))
				ret := -int32(syscall.EINVAL)
				if binary.NativeEndian.Uint16(fx) == ffRumble && id >= 0 && id < len(p.rumble.fx) {
					f := &p.rumble.fx[id]
					f.length, f.delay = int64(binary.NativeEndian.Uint16(fx[10:])), int64(binary.NativeEndian.Uint16(fx[12:]))
					f.strong, f.weak = binary.NativeEndian.Uint16(fx[16:]), binary.NativeEndian.Uint16(fx[18:])
					ret = 0
				}
				binary.NativeEndian.PutUint32(up[4:], uint32(ret))
				_ = ioctl(p.fd, uiEndUpload, uintptr(unsafe.Pointer(&up[0])))
			}
		case typ == evUinput && code == 2:
			var er [12]byte
			binary.NativeEndian.PutUint32(er[0:], val)
			if ioctl(p.fd, uiBeginErase, uintptr(unsafe.Pointer(&er[0]))) == nil {
				if id := binary.NativeEndian.Uint32(er[8:]); id < uint32(len(p.rumble.fx)) {
					p.rumble.fx[id] = effect{}
				}
				binary.NativeEndian.PutUint32(er[4:], 0)
				_ = ioctl(p.fd, uiEndErase, uintptr(unsafe.Pointer(&er[0])))
			}
		case typ == evFF && code == ffGain:
			p.rumble.gain = min(val, 0xffff)
		case typ == evFF:
			p.rumble.play(int(code), int(int32(val)), ms())
		}
		p.mu.Unlock()
	}
}

func (p *uinputPad) tick(tell rumbleFn) {
	t := time.NewTicker(10 * time.Millisecond)
	defer t.Stop()
	for {
		select {
		case <-p.stop:
			return
		case <-t.C:
		}
		p.mu.Lock()
		if !p.fresh.IsZero() && time.Now().After(p.fresh) && !p.closed {
			p.fresh = time.Time{}
			p.write(p.held)
		}
		s, w, d, ok := p.rumble.step(ms())
		p.mu.Unlock()
		if ok {
			tell(s, w, d)
		}
	}
}

// ---- the Steam Deck's controller, whole: a USB device made of software ----
// Attached to the kernel's virtual USB port (vhci_hcd) with the USB/IP protocol over a socket pair. Steam
// only takes a Deck that is a real USB device with its controller as interface 2.
const vhci = "/sys/devices/platform/vhci_hcd.0/"

var deckDesc = []byte{0x06, 0xFF, 0xFF, 0x09, 0x01, 0xA1, 0x01,
	0x09, 0x02, 0x15, 0x00, 0x26, 0xFF, 0x00, 0x75, 0x08, 0x95, 0x40, 0x81, 0x02,
	0x09, 0x03, 0x15, 0x00, 0x26, 0xFF, 0x00, 0x75, 0x08, 0x95, 0x40, 0x91, 0x02,
	0x09, 0x04, 0x15, 0x00, 0x26, 0xFF, 0x00, 0x75, 0x08, 0x95, 0x40, 0xB1, 0x02, 0xC0}
var mouseDesc = []byte{0x05, 0x01, 0x09, 0x02, 0xA1, 0x01, 0x09, 0x01, 0xA1, 0x00, 0x05, 0x09, 0x19, 0x01, 0x29, 0x03,
	0x15, 0x00, 0x25, 0x01, 0x95, 0x03, 0x75, 0x01, 0x81, 0x02, 0x95, 0x01, 0x75, 0x05, 0x81, 0x03, 0x05, 0x01, 0x09, 0x30, 0x09, 0x31,
	0x15, 0x81, 0x25, 0x7F, 0x75, 0x08, 0x95, 0x02, 0x81, 0x06, 0xC0, 0xC0}
var keyboardDesc = []byte{0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x05, 0x07, 0x19, 0xE0, 0x29, 0xE7, 0x15, 0x00, 0x25, 0x01,
	0x75, 0x01, 0x95, 0x08, 0x81, 0x02, 0x95, 0x01, 0x75, 0x08, 0x81, 0x03, 0x95, 0x06, 0x75, 0x08, 0x15, 0x00, 0x25, 0x65, 0x19, 0x00,
	0x29, 0x65, 0x81, 0x00, 0xC0}
var usbDescs = [3][]byte{mouseDesc, keyboardDesc, deckDesc}

func usbConfig() []byte {
	b := []byte{9, 2, 0, 0, 3, 1, 0, 0x80, 250}
	for i, d := range usbDescs {
		sub, proto := byte(1), byte(2-i)
		if i == 2 {
			sub, proto = 0, 0
		}
		b = append(b, 9, 4, byte(i), 0, 1, 3, sub, proto, 0,
			9, 0x21, 0x11, 0x01, 0, 1, 0x22, byte(len(d)), byte(len(d)>>8),
			7, 5, 0x81+byte(i), 3, 64, 0, 6)
	}
	binary.LittleEndian.PutUint16(b[2:], uint16(len(b)))
	return b
}

func usbString(s string) []byte {
	b := []byte{byte(2 + 2*len(s)), 3}
	for i := 0; i < len(s); i++ {
		b = append(b, s[i], 0)
	}
	return b
}

type deckUSB struct {
	mu            sync.Mutex
	f             *os.File
	port          int
	last          []byte // the last feature command
	attrs, serial []byte
	state         [report]byte
	counter       uint32
	rawAt         time.Time
	pending       []struct{ seq, ep uint32 }
	haptic        func([]byte)
	stop          chan struct{}
	closed        bool
}

func newDeck(haptic func([]byte)) (*deckUSB, error) {
	b, err := os.ReadFile(vhci + "status")
	if err != nil {
		return nil, err
	}
	port := -1
	for _, l := range strings.Split(string(b), "\n") {
		var hub string
		var n, sta int
		if k, _ := fmt.Sscanf(l, "%s %d %d", &hub, &n, &sta); k == 3 && hub == "hs" && sta == 4 {
			port = n
			break
		}
	}
	if port < 0 {
		return nil, errors.New("no free virtual USB port")
	}
	sv, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	defer syscall.Close(sv[1]) // the kernel has its own reference
	_ = syscall.SetNonblock(sv[0], true)
	d := serveDeck(os.NewFile(uintptr(sv[0]), "vhci"), haptic)
	d.port = port
	if err := os.WriteFile(vhci+"attach", []byte(fmt.Sprintf("%d %d %d 3", port, sv[1], 1<<16|2)), 0); err != nil {
		d.port = -1
		d.close()
		return nil, err
	}
	return d, nil
}

func serveDeck(f *os.File, haptic func([]byte)) *deckUSB {
	d := &deckUSB{f: f, port: -1, haptic: haptic, stop: make(chan struct{}), state: padToDeck(padState{})}
	if b, err := os.ReadFile(filepath.Join(configDir(), "deck-ids")); err == nil && len(b) == 2*report {
		d.attrs, d.serial = b[:report], b[report:]
	}
	go func() {
		for d.one() {
		}
	}()
	go d.tick()
	return d
}

func (d *deckUSB) answer(cmd, seq uint32, status int32, data []byte, actual int) {
	h := make([]byte, 48, 48+len(data))
	binary.BigEndian.PutUint32(h, cmd)
	binary.BigEndian.PutUint32(h[4:], seq)
	binary.BigEndian.PutUint32(h[20:], uint32(status))
	if cmd == 3 {
		binary.BigEndian.PutUint32(h[24:], uint32(actual))
	}
	_, _ = d.f.Write(append(h, data...))
}

func readFull(f *os.File, b []byte) bool {
	for n := 0; n < len(b); {
		k, err := f.Read(b[n:])
		if err != nil || k <= 0 {
			return false
		}
		n += k
	}
	return true
}

func (d *deckUSB) one() bool {
	h := make([]byte, 48)
	if !readFull(d.f, h) {
		return false
	}
	be := func(o int) uint32 { return binary.BigEndian.Uint32(h[o:]) }
	cmd, seq, in, ep := be(0), be(4), be(12) == 1, be(16)
	var out []byte
	if cmd == 1 && !in {
		if be(24) > 512 {
			return false
		}
		out = make([]byte, be(24))
		if !readFull(d.f, out) {
			return false
		}
	}
	var hap []byte
	d.mu.Lock()
	switch {
	case cmd == 2:
		var st int32
		for i, p := range d.pending {
			if p.seq == be(20) {
				d.pending = append(d.pending[:i], d.pending[i+1:]...)
				st = -int32(syscall.ECONNRESET)
				break
			}
		}
		d.answer(4, seq, st, nil, 0)
	case ep == 0:
		hap = d.control(seq, h[40:48], out)
	case in && len(d.pending) < 64:
		d.pending = append(d.pending, struct{ seq, ep uint32 }{seq, ep})
	default:
		d.answer(3, seq, 0, nil, len(out))
	}
	d.mu.Unlock()
	if hap != nil && d.haptic != nil {
		d.haptic(hap)
	}
	return true
}

func (d *deckUSB) control(seq uint32, s, out []byte) (hap []byte) {
	typ, req, iface, want := s[0], s[1], int(s[4]), int(binary.LittleEndian.Uint16(s[6:]))
	var b []byte
	bad := false
	switch {
	case typ == 0x80 && req == 6 && s[3] == 1:
		b = []byte{18, 1, 0x00, 0x02, 0, 0, 0, 64, 0xde, 0x28, 0x05, 0x12, 0x00, 0x02, 1, 2, 3, 1}
	case typ == 0x80 && req == 6 && s[3] == 2:
		b = usbConfig()
	case typ == 0x80 && req == 6 && s[3] == 3:
		switch s[2] {
		case 0:
			b = []byte{4, 3, 0x09, 0x04}
		case 1:
			b = usbString("Valve Software")
		case 2:
			b = usbString("Steam Deck Controller")
		default:
			sn := "TAILREMOTE"
			if len(d.serial) == report {
				if t, _, _ := strings.Cut(string(d.serial[3:23]), "\x00"); t != "" {
					sn = t
				}
			}
			b = usbString(sn)
		}
	case typ == 0x81 && req == 6 && s[3] == 0x22 && iface < 3:
		b = usbDescs[iface]
	case typ == 0x80 && req == 0:
		b = []byte{0, 0}
	case typ == 0x21 && req == 9:
		if iface == 2 && len(out) > 0 {
			d.last = append([]byte(nil), stripID(out)...)
			if len(d.last) >= 2 && (d.last[0] == 0x8F || d.last[0] == 0xEA || d.last[0] == 0xEB) {
				hap = make([]byte, report)
				copy(hap, d.last)
			}
		}
		d.answer(3, seq, 0, nil, len(out))
		return
	case typ == 0xA1 && req == 1 && iface == 2:
		r := featureReply(d.last, d.attrs, d.serial)
		b = r[:]
	case typ == 0 && req == 9, typ == 1 && req == 11, typ == 2 && req == 1, typ == 0x21 && (req == 10 || req == 11):
	default:
		bad = true
	}
	if bad {
		d.answer(3, seq, -int32(syscall.EPIPE), nil, 0)
		return
	}
	b = b[:min(len(b), want)]
	d.answer(3, seq, 0, b, len(b))
	return
}

func stripID(b []byte) []byte {
	if len(b) == report+1 && b[0] == 0 {
		return b[1:]
	}
	return b
}

func featureReply(last, attrs, serial []byte) (r [report]byte) {
	if len(last) == 0 {
		return
	}
	switch last[0] {
	case 0x83:
		if len(attrs) >= 2 && attrs[0] == 0x83 {
			copy(r[:], attrs)
		} else {
			copy(r[:], []byte{0x83, 10, 0, 1, 0, 0, 0, 1, 0x05, 0x12, 0, 0})
		}
	case 0xAE:
		if len(serial) >= 3 && serial[0] == 0xAE && (len(last) < 3 || serial[2] == last[2]) {
			copy(r[:], serial)
			return
		}
		sn := "TRDECK0001"
		r[0], r[1], r[2] = 0xAE, byte(len(sn)+1), 1
		if len(last) >= 3 {
			r[2] = last[2]
		}
		copy(r[3:], sn)
	default: // settings, haptics: the firmware repeats the command
		copy(r[:], last)
	}
	return
}

func (d *deckUSB) sendReport(r []byte) {
	for i, p := range d.pending {
		if p.ep == 3 {
			d.answer(3, p.seq, 0, r, report)
			d.pending = append(d.pending[:i], d.pending[i+1:]...)
			return
		}
	}
}

// 250 reports a second whenever the Deck's own don't arrive; that also lets go of what they held.
func (d *deckUSB) tick() {
	t := time.NewTicker(4 * time.Millisecond)
	defer t.Stop()
	for {
		select {
		case <-d.stop:
			return
		case <-t.C:
		}
		d.mu.Lock()
		if time.Since(d.rawAt) > 300*time.Millisecond {
			d.counter++
			binary.LittleEndian.PutUint32(d.state[4:], d.counter)
			d.sendReport(d.state[:])
		}
		d.mu.Unlock()
	}
}

func (d *deckUSB) raw(r []byte) {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.rawAt = time.Now()
	d.sendReport(r)
	d.state = padToDeck(padState{})
}

func (d *deckUSB) pad(st padState) {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.state = padToDeck(st)
	d.sendReport(d.state[:])
	d.rawAt = time.Time{}
}

func (d *deckUSB) ids(attrs, serial []byte) {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.attrs, d.serial = append([]byte(nil), attrs...), append([]byte(nil), serial...)
	if os.MkdirAll(configDir(), 0o700) == nil { // for the next time: Steam asks before the Deck has told
		_ = os.WriteFile(filepath.Join(configDir(), "deck-ids"), append(append([]byte(nil), attrs...), serial...), 0o600)
	}
}

func (d *deckUSB) close() {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.closed {
		return
	}
	d.closed = true
	close(d.stop)
	if d.port >= 0 {
		_ = os.WriteFile(vhci+"detach", []byte(fmt.Sprint(d.port)), 0)
	}
	_ = d.f.Close()
}
