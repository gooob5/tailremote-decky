package main

import "slices"

func (x *x11) hidden(w uint32) bool {
	f := x.atom("_NET_WM_STATE_HIDDEN")
	for s := x.property(w, x.atom("_NET_WM_STATE")); len(s) >= 4; s = s[4:] {
		if le.Uint32(s) == f {
			return true
		}
	}
	return false
}

// A window's place on the desktop.
func (x *x11) rect(w uint32) (r [4]int, ok bool) {
	if x.send(14, 0, le.AppendUint32(nil, w)) != nil {
		return
	}
	h, _, err := x.reply()
	if err != nil {
		return
	}
	r[2], r[3] = int(le.Uint16(h[16:])), int(le.Uint16(h[18:]))
	if x.send(40, 0, append(le.AppendUint32(le.AppendUint32(nil, w), x.root), 0, 0, 0, 0)) != nil {
		return
	}
	if h, _, err = x.reply(); err != nil {
		return
	}
	r[0], r[1] = int(int16(le.Uint16(h[12:]))), int(int16(le.Uint16(h[14:])))
	return r, true
}

// Proton draws a windowed game's title bar and frame inside the window: the picture is its large child.
func (x *x11) picture(w uint32) (r [4]int, ok bool) {
	if r, ok = x.rect(w); !ok || x.send(15, 0, le.AppendUint32(nil, w)) != nil {
		return
	}
	_, kids, err := x.reply()
	for ; err == nil && len(kids) >= 4; kids = kids[4:] {
		c, ok := x.rect(le.Uint32(kids))
		if whole, part := r[2]*r[3], c[2]*c[3]; ok && part < whole && part*10 >= whole*7 {
			return c, true
		}
	}
	return
}

// The part of a screen that the windows cover: x, y, width, height, and the screen's own size. Nothing
// when they aren't on it, or fill it anyway.
func cut(s screen, wins [][4]int) []int {
	x0, y0, x1, y1 := s.w, s.h, 0, 0
	for _, r := range wins {
		l, t := max(r[0]-s.x, 0), max(r[1]-s.y, 0)
		if e, b := min(r[0]-s.x+r[2], s.w), min(r[1]-s.y+r[3], s.h); e-l >= 64 && b-t >= 64 {
			x0, y0, x1, y1 = min(x0, l), min(y0, t), max(x1, e), max(y1, b)
		}
	}
	w, h := x1-x0, y1-y0
	if w < 64 || h < 64 || w*100 >= s.w*98 && h*100 >= s.h*98 {
		return nil
	}
	return []int{x0, y0, w, h, s.w, s.h}
}

// Where the game is on the streamed screen, so that the Deck can show that part alone.
func (l linuxSteam) where(name string) []int {
	x, err := openX()
	if err != nil {
		return nil
	}
	defer x.c.Close()
	all := x.screens()
	i := slices.IndexFunc(all, func(s screen) bool { return s.name == name })
	if i < 0 {
		return nil
	}
	var wins [][4]int
	for _, w := range x.games(l.gameOf) {
		if x.hidden(w) {
			continue
		}
		if r, ok := x.picture(w); ok {
			wins = append(wins, r)
		}
	}
	return cut(all[i], wins)
}
