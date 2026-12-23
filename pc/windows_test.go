//go:build windows

package main

import (
	"os"
	"testing"
	"time"
)

func TestWindowsGameProcesses(t *testing.T) {
	ps := []process{{10, 1, "steam.exe"}, {11, 10, "steamwebhelper.exe"}, {12, 11, "steamwebhelper.exe"}, {20, 10, "game.exe"}, {21, 20, "child.exe"},
		{30, 1, "detached.exe"}, {40, 1, "other.exe"}, {13, 10, "gameoverlayui64.exe"}}
	img := map[uint32]string{30: `D:\Steam\steamapps\common\Some Game\bin\detached.exe`, 40: `C:\Windows\other.exe`, 10: `C:\Steam\steam.exe`}
	got := gamePids(ps, []string{`d:\steam\steamapps\common\Some Game`}, func(p uint32) string { return img[p] })
	if len(got) != 3 || got[20] == "" || got[21] == "" || got[30] == "" {
		t.Fatal(got)
	}
	if inside(`D:\Games2\x.exe`, []string{`D:\Games`}) {
		t.Fatal("a folder that only starts the same")
	}
}

func TestWindowsCalls(t *testing.T) {
	me := uint32(os.Getpid())
	if p := imagePath(me); p == "" {
		t.Fatal("own path")
	}
	found := false
	for _, p := range processes() {
		found = found || p.pid == me
	}
	if !found {
		t.Fatal("own process")
	}
	w := windowsSteam{}
	t.Log("steam:", w.root(), w.running(), w.game(), "tailscale:", tailscaleExes(), "controllers:", padSupport())
}

func TestRealPads(t *testing.T) {
	if os.Getenv("TR_REAL") == "" {
		t.Skip("TR_REAL isn't set")
	}
	rumbles := make(chan [2]uint16, 10)
	p, err := openPad(0, func(s, w uint16, ms int) { rumbles <- [2]uint16{s, w} })
	if err != nil {
		t.Fatal(err)
	}
	defer p.close()
	x := newXInput(t)
	p.set(padState{buttons: 1<<bA | 1<<bUp, lt: 200, axes: [4]int16{1000, -2000, 0, 0}})
	// The first controller of a PC: Windows sets up its driver.
	var st xstate
	slot, t0 := -1, time.Now()
	for time.Since(t0) < 40*time.Second && st.buttons != 0x1001 {
		time.Sleep(100 * time.Millisecond)
		st, slot = x.state()
	}
	v := p.(*vigemPad)
	v.mu.Lock()
	t.Log("serial", v.serial, "taken:", v.last == v.want, "after", time.Since(t0))
	v.mu.Unlock()
	if slot < 0 || st.buttons != 0x1001 || st.lt != 200 || st.lx != 1000 || st.ly != 2000 {
		t.Fatalf("%d %+v", slot, st)
	}
	x.rumble(slot, 0x4000, 0x8000)
	select {
	case r := <-rumbles:
		t.Log(r)
	case <-time.After(2 * time.Second):
		t.Fatal("no rumble")
	}
}
