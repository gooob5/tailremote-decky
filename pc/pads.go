package main

import (
	"bufio"
	"encoding/binary"
	"io"
	"log"
	"net"
	"net/http"
	"sync"
	"time"
)

// Controllers. The Deck sends what its controls and the controllers connected to it do; here they become
// controllers of this PC. One connection at a time; messages both ways are: type, length, payload.
//
//	from the Deck: D raw Steam Deck report (64)   I the Deck controller's own answers about itself (128)
//	               P pad: index, buttons u32, 4 x i16, lt, rt (15)   X pad gone: index
//	               M players: 0 automatic, 1 one, 2 two   O the Deck's own controls off   K still here
//	to the Deck:   H haptic report for the Deck (64)   R rumble: index, strong u16, weak u16, ms u16 (7)
const (
	bA = iota
	bB
	bX
	bY
	bLB
	bRB
	bLT
	bRT
	bBack
	bStart
	bLS
	bRS
	bUp
	bDown
	bLeft
	bRight
	bGuide
	bCount
)

const report = 64

type padState struct {
	buttons uint32
	axes    [4]int16 // left x y, right x y; down is positive, as in a browser
	lt, rt  uint8
}

type rumbleFn func(strong, weak uint16, ms int)

// An Xbox controller of this PC.
type xboxPad interface {
	set(padState)
	close()
}

// The first controller: the Deck's whole controller where this PC can have one, else an Xbox pad.
type firstPad interface {
	raw(r []byte)
	pad(st padState)
	ids(attrs, serial []byte)
	close()
}

func rd16(p []byte) int16 { return int16(binary.LittleEndian.Uint16(p)) }

func parsePad(p []byte) (int, padState, bool) {
	if len(p) != 15 || p[0] >= maxPads {
		return 0, padState{}, false
	}
	st := padState{buttons: binary.LittleEndian.Uint32(p[1:]) & (1<<bCount - 1), lt: p[13], rt: p[14]}
	for i := range st.axes {
		st.axes[i] = max(rd16(p[5+2*i:]), -32767)
	}
	return int(p[0]), st, true
}

func validDeck(r []byte) bool { return len(r) == report && r[0] == 1 && r[1] == 0 && r[2] == 9 }

// Bit positions in a Deck report, as Linux's hid-steam reads them.
var deckBits = [...]struct{ b, at, bit uint8 }{{bRB, 8, 2}, {bLB, 8, 3}, {bY, 8, 4}, {bB, 8, 5}, {bX, 8, 6}, {bA, 8, 7},
	{bUp, 9, 0}, {bRight, 9, 1}, {bLeft, 9, 2}, {bDown, 9, 3}, {bBack, 9, 4}, {bGuide, 9, 5}, {bStart, 9, 6}, {bLS, 10, 6}, {bRS, 11, 2}}

func flip(v int16) int16 {
	if v == -32768 {
		return 32767
	}
	return -v
}

func deckToPad(r []byte) (st padState) {
	for _, m := range deckBits {
		if r[m.at]&(1<<m.bit) != 0 {
			st.buttons |= 1 << m.b
		}
	}
	st.lt = uint8(int(max(rd16(r[44:]), 0)) * 255 / 32767)
	st.rt = uint8(int(max(rd16(r[46:]), 0)) * 255 / 32767)
	if st.lt > 30 {
		st.buttons |= 1 << bLT
	}
	if st.rt > 30 {
		st.buttons |= 1 << bRT
	}
	for i := range st.axes {
		v := rd16(r[48+2*i:])
		if i&1 == 1 { // the Deck has up positive
			v = flip(v)
		}
		st.axes[i] = v
	}
	return
}

func padToDeck(st padState) (r [report]byte) {
	r[0], r[2], r[3] = 1, 9, 0x40
	for _, m := range deckBits {
		if st.buttons&(1<<m.b) != 0 {
			r[m.at] |= 1 << m.bit
		}
	}
	if st.rt > 250 {
		r[8] |= 1
	}
	if st.lt > 250 {
		r[8] |= 2
	}
	put := func(at int, v int16) { binary.LittleEndian.PutUint16(r[at:], uint16(v)) }
	put(44, int16(int(st.lt)*32767/255))
	put(46, int16(int(st.rt)*32767/255))
	put(48, st.axes[0])
	put(50, flip(st.axes[1]))
	put(52, st.axes[2])
	put(54, flip(st.axes[3]))
	return
}

func rumbleReport(strong, weak uint16) (r [report]byte) {
	r[0], r[1], r[9] = 0xEB, 9, 2
	binary.LittleEndian.PutUint16(r[5:], strong)
	binary.LittleEndian.PutUint16(r[7:], weak)
	return
}

func over(v int16, n int) bool { return int(v) > n || int(v) < -n }

func padActive(st padState) bool {
	if st.buttons != 0 || st.lt > 60 || st.rt > 60 {
		return true
	}
	for _, a := range st.axes {
		if over(a, 16000) {
			return true
		}
	}
	return false
}

// Not the sticks' touch sensors: a thumb resting there isn't playing.
func deckActive(r []byte) bool {
	if r[8]|r[9]|r[10]|r[11]|(r[13]&0x3f)|r[14] != 0 {
		return true
	}
	for o := 44; o < 56; o += 2 {
		if over(rd16(r[o:]), 16000) {
			return true
		}
	}
	return false
}

// ---- one player or two ----
// Games often read only the first controller, so whichever of the Deck's own controls and another
// controller is in use drives that one. Both in use at the same moment means two people: from then on
// the one who joined has a controller of their own.
const (
	whoDeck = iota
	whoPad
)
const (
	routeDrop = iota
	routeFirst
	routeOwn
)
const (
	modeAuto = iota
	modeOne
	modeTwo
)

type mix struct {
	mode, holder int
	two          bool
	here, active [2]bool
	seen, used   [2]int64
	taken, both  int64
}

func (m *mix) input(who int, active bool, now int64) (route int, changed bool) {
	other, holder0, two0 := 1-who, m.holder, m.two
	if !m.here[who] {
		m.here[who] = true
		if !m.here[other] {
			m.holder = who
		}
	}
	m.active[who], m.seen[who] = active, now
	if active {
		m.used[who] = now
	}
	otherOn := m.here[other] && m.active[other] && now-m.seen[other] < 200
	switch {
	case m.mode == modeOne:
		m.two = false
	case m.mode == modeTwo:
		m.two = m.here[0] && m.here[1]
	case !m.two:
		if !active || !otherOn {
			m.both = 0
		} else if m.both == 0 {
			m.both = max(now, 1)
		} else if now-m.both >= 250 {
			m.two = true
			if m.taken != 0 && now-m.taken < 10000 { // whoever was playing already stays the first player
				m.holder = 1 - m.holder
			}
		}
	}
	if !m.two && m.holder != who && active && !otherOn && (m.used[other] == 0 || now-m.used[other] >= 250) {
		m.holder = who
		m.taken = 0
		if m.used[other] != 0 {
			m.taken = now
		}
	}
	changed = m.holder != holder0 || m.two != two0
	switch {
	case m.holder == who:
		route = routeFirst
	case m.two:
		route = routeOwn
	}
	return
}

func (m *mix) setMode(mode int) {
	if m.mode != mode {
		*m = mix{mode: mode, holder: m.holder, here: m.here, used: m.used}
	}
}

func (m *mix) gone(who int) {
	if !m.here[who] {
		return
	}
	m.here[who], m.active[who], m.two = false, false, false
	m.used[who], m.seen[who], m.both, m.taken = 0, 0, 0, 0
	m.holder = 1 - who
}

// ---- the connection's controllers ----
const (
	maxPads  = 8
	keepPads = 30 * time.Second // after the connection ended: it may come back, and the game keeps its controller
)

type inputHub struct {
	tap       func([]byte) // sees the Deck's reports
	here      func(bool)   // the Deck came, or has been gone for a while
	openFirst func(haptic func([]byte), rumble rumbleFn) (firstPad, error)
	openPad   func(n int, rumble rumbleFn) (xboxPad, error)

	mu    sync.Mutex
	conn  net.Conn
	gen   int
	first firstPad
	deck  bool // the Deck's own controls are on
	pads  map[int]padState
	own   map[int]xboxPad
	bad   map[int]bool // couldn't be made: said once
	mix   mix
	late  *time.Timer
	attrs []byte
	now   func() int64
	// A rumble of the whole Deck's motors that plays on another controller: which one, and a count of changes.
	motorOn, motorGen int

	out sync.Mutex
}

func newInputHub(first func(func([]byte), rumbleFn) (firstPad, error), pad func(int, rumbleFn) (xboxPad, error)) *inputHub {
	t0 := time.Now()
	return &inputHub{openFirst: first, openPad: pad, pads: map[int]padState{}, own: map[int]xboxPad{}, bad: map[int]bool{}, motorOn: -1,
		now: func() int64 { return time.Since(t0).Milliseconds() + 1 }}
}

// The connection itself, for something that isn't a question and its answer; nil when it was refused.
func upgrade(w http.ResponseWriter, r *http.Request) (net.Conn, *bufio.Reader) {
	if r.Header.Get("Upgrade") != "tailremote-deck" {
		reply(w, 426, map[string]any{"error": "upgrade needed"})
		return nil, nil
	}
	hj, ok := w.(http.Hijacker)
	if !ok {
		reply(w, 500, map[string]any{"error": "no stream"})
		return nil, nil
	}
	c, rw, err := hj.Hijack()
	if err != nil {
		return nil, nil
	}
	_ = c.SetDeadline(time.Time{})
	if t, ok := c.(*net.TCPConn); ok {
		_ = t.SetNoDelay(true)
	}
	if _, err := io.WriteString(c, "HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: tailremote-deck\r\n\r\n"); err != nil {
		c.Close()
		return nil, nil
	}
	return c, rw.Reader
}

func (h *inputHub) serve(w http.ResponseWriter, r *http.Request) {
	if c, rd := upgrade(w, r); c != nil {
		defer c.Close()
		h.run(c, rd)
	}
}

func (h *inputHub) connected() bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.conn != nil
}

func (h *inputHub) run(c net.Conn, r *bufio.Reader) {
	h.mu.Lock()
	if h.conn != nil {
		_ = h.conn.Close() // the newest one counts
	}
	h.conn = c
	h.gen++
	gen := h.gen
	if h.late != nil {
		h.late.Stop()
	}
	h.mu.Unlock()
	log.Printf("controllers: connected")
	if h.here != nil {
		h.here(true)
	}
	var head [2]byte
	var buf [255]byte
	for {
		_ = c.SetReadDeadline(time.Now().Add(6 * time.Second))
		if _, err := io.ReadFull(r, head[:]); err != nil {
			break
		}
		p := buf[:head[1]]
		if _, err := io.ReadFull(r, p); err != nil {
			break
		}
		h.mu.Lock()
		if h.gen != gen {
			h.mu.Unlock()
			return
		}
		h.message(head[0], p)
		h.mu.Unlock()
	}
	_ = c.Close()
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.gen != gen {
		return
	}
	h.conn = nil
	h.release()
	h.mix.active, h.mix.used, h.mix.seen, h.mix.both, h.mix.taken = [2]bool{}, [2]int64{}, [2]int64{}, 0, 0
	h.late = time.AfterFunc(keepPads, func() {
		h.mu.Lock()
		defer h.mu.Unlock()
		if h.gen == gen && h.conn == nil {
			h.drop()
			if h.here != nil {
				h.here(false)
			}
		}
	})
	log.Printf("controllers: disconnected")
}

func (h *inputHub) message(t byte, p []byte) {
	switch t {
	case 'D':
		if validDeck(p) {
			if h.tap != nil {
				h.tap(p)
			}
			h.fromDeck(p)
		}
	case 'P':
		if i, st, ok := parsePad(p); ok {
			h.fromPad(i, st)
		}
	case 'X':
		if len(p) == 1 {
			h.padGone(int(p[0]))
		}
	case 'M':
		if len(p) == 1 && p[0] <= modeTwo {
			h.mix.setMode(int(p[0]))
			h.settle()
		}
	case 'I':
		if len(p) == 2*report {
			h.attrs = append([]byte(nil), p...)
			if h.first != nil {
				h.first.ids(h.attrs[:report], h.attrs[report:])
			}
		}
	case 'O':
		h.deck = false
		h.mix.gone(whoDeck)
		h.settle()
		if len(h.pads) == 0 {
			h.drop()
		}
	}
}

func (h *inputHub) needFirst() firstPad {
	if h.first == nil && !h.bad[-1] {
		// Rumble goes to whoever holds the first controller. Never called with h.mu held.
		rumble := func(s, w uint16, ms int) {
			h.mu.Lock()
			pad := h.mix.holder == whoPad
			i := h.lead()
			h.mu.Unlock()
			if pad && i >= 0 {
				h.sendRumble(i, s, w, ms)
			} else {
				r := rumbleReport(s, w)
				h.send('H', r[:])
			}
		}
		f, err := h.openFirst(func(r []byte) {
			if len(r) >= 11 && r[0] == 0xEB { // a whole Deck's motors; Steam sends start and stop once each
				if h.deckMotors(binary.LittleEndian.Uint16(r[5:]), binary.LittleEndian.Uint16(r[7:])) {
					return
				}
			}
			h.send('H', r)
		}, rumble)
		if err != nil {
			h.bad[-1] = true
			log.Printf("controllers: can't make one: %v", err)
			return nil
		}
		h.first = f
		if h.attrs != nil {
			f.ids(h.attrs[:report], h.attrs[report:])
		}
	}
	return h.first
}

func (h *inputHub) needPad(i int) xboxPad {
	if h.own[i] == nil && !h.bad[i] {
		p, err := h.openPad(i+1, func(s, w uint16, ms int) { h.sendRumble(i, s, w, ms) })
		if err != nil {
			h.bad[i] = true
			log.Printf("controllers: can't make one more: %v", err)
			return nil
		}
		h.own[i] = p
	}
	return h.own[i]
}

// The controller that shares the first place with the Deck's own controls.
func (h *inputHub) lead() int {
	best := -1
	for i := range h.pads {
		if best < 0 || i < best {
			best = i
		}
	}
	return best
}

func (h *inputHub) fromDeck(r []byte) {
	h.deck = true
	route, changed := h.mix.input(whoDeck, deckActive(r), h.now())
	if changed {
		h.settle()
	}
	switch route {
	case routeFirst:
		if f := h.needFirst(); f != nil {
			f.raw(r)
		}
	case routeOwn: // the other one is the first player
		if p := h.needPad(maxPads); p != nil {
			p.set(deckToPad(r))
		}
	}
}

func (h *inputHub) fromPad(i int, st padState) {
	_, had := h.pads[i]
	h.pads[i] = st
	if !had {
		h.settle()
	}
	if i != h.lead() {
		if p := h.needPad(i); p != nil {
			p.set(st)
		}
		return
	}
	route, changed := h.mix.input(whoPad, padActive(st), h.now())
	if changed {
		h.settle()
	}
	switch route {
	case routeFirst:
		if f := h.needFirst(); f != nil {
			f.pad(st)
		}
	case routeOwn:
		if p := h.needPad(i); p != nil {
			p.set(st)
		}
	}
}

func (h *inputHub) padGone(i int) {
	if _, ok := h.pads[i]; !ok {
		return
	}
	lead := h.lead() == i
	delete(h.pads, i)
	if p := h.own[i]; p != nil {
		p.close()
		delete(h.own, i)
	}
	if lead {
		h.mix.gone(whoPad)
		if len(h.pads) > 0 {
			h.mix.here[whoPad] = true
		}
		h.settle()
	}
}

// Who drives what has changed: nothing stays held, and a controller nobody drives goes away.
func (h *inputHub) settle() {
	h.motorsOff()
	if h.first != nil {
		h.first.pad(padState{})
	}
	lead := h.lead()
	for i, p := range h.own {
		if i == maxPads && !(h.mix.two && h.mix.holder == whoPad) || i == lead && !(h.mix.two && h.mix.holder == whoDeck) {
			p.close()
			delete(h.own, i)
		}
	}
}

func (h *inputHub) release() {
	h.motorsOff()
	if h.first != nil {
		h.first.pad(padState{})
	}
	for _, p := range h.own {
		p.set(padState{})
	}
}

func (h *inputHub) drop() {
	if h.first != nil {
		h.first.close()
		h.first = nil
	}
	for i, p := range h.own {
		p.close()
		delete(h.own, i)
	}
	h.pads, h.bad, h.mix, h.deck = map[int]padState{}, map[int]bool{}, mix{mode: h.mix.mode}, false
}

func (h *inputHub) closeAll() {
	h.mu.Lock()
	defer h.mu.Unlock()
	h.gen++
	if h.conn != nil {
		_ = h.conn.Close()
	}
	h.drop()
}

// The whole Deck's motors, played by the controller that drives it. False: it's the Deck itself.
// A start is repeated until its stop, so that a lost connection can't leave a controller rumbling.
func (h *inputHub) deckMotors(s, w uint16) bool {
	h.mu.Lock()
	i := h.lead()
	if h.mix.holder != whoPad || i < 0 {
		h.mu.Unlock()
		return false
	}
	h.motorGen++
	gen := h.motorGen
	h.motorOn = -1
	if s|w != 0 {
		h.motorOn = i
	}
	h.mu.Unlock()
	h.motor(gen, i, s, w)
	return true
}

func (h *inputHub) motor(gen, i int, s, w uint16) {
	h.mu.Lock()
	ok := gen == h.motorGen
	h.mu.Unlock()
	if !ok {
		return
	}
	if s|w == 0 {
		h.sendRumble(i, 0, 0, 0)
		return
	}
	h.sendRumble(i, s, w, 2000)
	time.AfterFunc(time.Second, func() { h.motor(gen, i, s, w) })
}

// With h.mu held: who drives what has changed.
func (h *inputHub) motorsOff() {
	h.motorGen++
	if i := h.motorOn; i >= 0 {
		h.motorOn = -1
		go h.sendRumble(i, 0, 0, 0)
	}
}

func (h *inputHub) sendRumble(i int, s, w uint16, ms int) {
	if i == maxPads { // the Deck, as the second player
		r := rumbleReport(s, w)
		h.send('H', r[:])
		return
	}
	var b [7]byte
	b[0] = byte(i)
	binary.LittleEndian.PutUint16(b[1:], s)
	binary.LittleEndian.PutUint16(b[3:], w)
	binary.LittleEndian.PutUint16(b[5:], uint16(min(max(ms, 0), 65535)))
	h.send('R', b[:])
}

func (h *inputHub) send(t byte, p []byte) {
	h.out.Lock()
	defer h.out.Unlock()
	h.connMu(func(c net.Conn) {
		_ = c.SetWriteDeadline(time.Now().Add(500 * time.Millisecond))
		_, _ = c.Write(append([]byte{t, byte(len(p))}, p...))
	})
}

func (h *inputHub) connMu(f func(net.Conn)) {
	h.mu.Lock()
	c := h.conn
	h.mu.Unlock()
	if c != nil {
		f(c)
	}
}

// A first pad that is an Xbox pad.
type xboxFirst struct{ x xboxPad }

func (f xboxFirst) raw(r []byte)    { f.x.set(deckToPad(r)) }
func (f xboxFirst) pad(st padState) { f.x.set(st) }
func (f xboxFirst) ids(_, _ []byte) {}
func (f xboxFirst) close()          { f.x.close() }

// ---- a game's rumble effects ----
type effect struct {
	strong, weak  uint16
	length, delay int64
	playing       bool
	start, end    int64
}

type rumble struct {
	fx           [16]effect
	gain         uint32
	strong, weak uint16
	sent         int64
}

func (r *rumble) play(id, times int, now int64) {
	if id < 0 || id >= len(r.fx) {
		return
	}
	f := &r.fx[id]
	f.playing, f.start = times > 0, now+f.delay
	f.end = 1 << 62 // length 0: until it's stopped
	if f.length > 0 {
		f.end = now + (f.delay+f.length)*int64(max(times, 0))
	}
}

func (r *rumble) step(now int64) (strong, weak uint16, ms int, tell bool) {
	var s, w uint32
	var end int64
	for i := range r.fx {
		f := &r.fx[i]
		if f.playing && now >= f.end {
			f.playing = false
		}
		if !f.playing || now < f.start {
			continue
		}
		s, w, end = max(s, uint32(f.strong)), max(w, uint32(f.weak)), max(end, f.end)
	}
	s, w = s*r.gain/0xffff, w*r.gain/0xffff
	if uint16(s) == r.strong && uint16(w) == r.weak && (s|w == 0 || now-r.sent < 1000) {
		return
	}
	r.strong, r.weak, r.sent = uint16(s), uint16(w), now
	if s|w != 0 {
		ms = int(min(end-now, 2000))
	}
	return r.strong, r.weak, ms, true
}
