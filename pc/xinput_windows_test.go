package main

import (
	"syscall"
	"testing"
	"unsafe"
)

type xinput struct{ get, set *syscall.LazyProc }
type xstate struct {
	packet         uint32
	buttons        uint16
	lt, rt         uint8
	lx, ly, rx, ry int16
}

func newXInput(t *testing.T) xinput {
	d := syscall.NewLazyDLL("xinput1_4.dll")
	if d.Load() != nil {
		t.Skip("no XInput here")
	}
	return xinput{d.NewProc("XInputGetState"), d.NewProc("XInputSetState")}
}

func (x xinput) state() (st xstate, slot int) {
	for i := 0; i < 4; i++ {
		if r, _, _ := x.get.Call(uintptr(i), uintptr(unsafe.Pointer(&st))); r == 0 {
			return st, i
		}
	}
	return st, -1
}

func (x xinput) rumble(slot int, l, r uint16) {
	v := [2]uint16{l, r}
	x.set.Call(uintptr(slot), uintptr(unsafe.Pointer(&v)))
}
