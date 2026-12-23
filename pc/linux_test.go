//go:build linux

package main

import (
	"encoding/binary"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"syscall"
	"testing"
	"time"
)

func TestGameProcesses(t *testing.T) {
	c := exec.Command("sleep", "30")
	c.Env = []string{"SteamGameId=4242424"}
	if c.Start() != nil {
		t.Skip("no sleep")
	}
	l := linuxSteam{t.TempDir(), "/proc"}
	time.Sleep(100 * time.Millisecond)
	if l.gameOf(c.Process.Pid) != "4242424" {
		t.Fatal("not seen")
	}
	// Only this one: the test must not close a real game.
	proc := t.TempDir()
	_ = os.Symlink("/proc/"+strconv.Itoa(c.Process.Pid), filepath.Join(proc, strconv.Itoa(c.Process.Pid)))
	l.proc = proc
	if l.game() != "4242424" || l.closeGames(nil, "") != 1 {
		t.Fatal("close")
	}
	_ = c.Wait()
	if l.game() != "" {
		t.Fatal("still there")
	}
}

func TestDeckOverUSB(t *testing.T) {
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
	sv, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM, 0)
	if err != nil {
		t.Fatal(err)
	}
	_ = syscall.SetNonblock(sv[0], true)
	haps := make(chan []byte, 8)
	d := serveDeck(os.NewFile(uintptr(sv[0]), "dev"), func(b []byte) { haps <- b })
	defer d.close()
	k := os.NewFile(uintptr(sv[1]), "kernel")
	defer k.Close()
	seq := uint32(0)
	ask := func(in bool, ep uint32, setup [8]byte, n int, out []byte) (int32, []byte) {
		t.Helper()
		seq++
		h := make([]byte, 48)
		be := binary.BigEndian
		be.PutUint32(h, 1)
		be.PutUint32(h[4:], seq)
		if in {
			be.PutUint32(h[12:], 1)
		}
		be.PutUint32(h[16:], ep)
		be.PutUint32(h[24:], uint32(n))
		copy(h[40:], setup[:])
		_, _ = k.Write(append(h, out...))
		r := make([]byte, 48)
		if !readFull(k, r) || be.Uint32(r[4:]) != seq {
			t.Fatal("no answer")
		}
		var b []byte
		if in {
			b = make([]byte, be.Uint32(r[24:]))
			readFull(k, b)
		}
		return int32(be.Uint32(r[20:])), b
	}
	if _, b := ask(true, 0, [8]byte{0x80, 6, 0, 1, 0, 0, 18, 0}, 18, nil); len(b) != 18 || b[8] != 0xde || b[10] != 0x05 {
		t.Fatal("device", b)
	}
	if _, b := ask(true, 0, [8]byte{0x80, 6, 0, 2, 0, 0, 255, 0}, 255, nil); len(b) != 9+3*25 || int(b[2]) != len(b) {
		t.Fatal("config", b)
	}
	if _, b := ask(true, 0, [8]byte{0x81, 6, 0, 0x22, 2, 0, 255, 0}, 255, nil); len(b) != len(deckDesc) {
		t.Fatal("report descriptor", b)
	}
	if st, _ := ask(true, 0, [8]byte{0x80, 6, 0, 9, 0, 0, 1, 0}, 1, nil); st == 0 {
		t.Fatal("unknown request accepted")
	}
	attrs, serial := make([]byte, report), make([]byte, report)
	copy(attrs, []byte{0x83, 5, 1, 2, 3})
	copy(serial, []byte{0xAE, 5, 1, 'F', 'A', 'K', 'E'})
	d.ids(attrs, serial)
	cmd := make([]byte, 64)
	cmd[0] = 0x83
	ask(false, 0, [8]byte{0x21, 9, 0, 3, 2, 0, 64, 0}, 64, cmd)
	if _, b := ask(true, 0, [8]byte{0xA1, 1, 0, 3, 2, 0, 64, 0}, 64, nil); len(b) != 64 || b[0] != 0x83 || b[4] != 3 {
		t.Fatal("attributes", b)
	}
	cmd[0], cmd[1] = 0xEB, 9
	ask(false, 0, [8]byte{0x21, 9, 0, 3, 2, 0, 64, 0}, 64, cmd)
	select {
	case hap := <-haps:
		if len(hap) != 64 || hap[0] != 0xEB {
			t.Fatal("rumble", hap)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("rumble isn't passed on")
	}
	d.pad(padState{buttons: 1 << bA})
	if _, b := ask(true, 3, [8]byte{}, 64, nil); len(b) != 64 || b[8] != 0x80 {
		t.Fatal("report", b)
	}
}

// Real devices of this PC, only when asked for: TR_REAL=1
func TestRealPads(t *testing.T) {
	if os.Getenv("TR_REAL") == "" {
		t.Skip("TR_REAL isn't set")
	}
	t.Setenv("XDG_CONFIG_HOME", t.TempDir())
	rumbles := make(chan [2]uint16, 10)
	p, err := openPad(6, func(s, w uint16, ms int) { rumbles <- [2]uint16{s, w} })
	if err != nil {
		t.Fatal(err)
	}
	defer p.close()
	t.Log("pad support:", padSupport())
	time.Sleep(700 * time.Millisecond)
	out, err := exec.Command("python3", "-I", "-c", `
import fcntl,glob,os,struct,sys,time
for d in glob.glob('/sys/class/input/event*/device/name'):
    if 'TailRemote Gamepad 7' in open(d).read(): dev='/dev/input/'+d.split('/')[4]
fd=os.open(dev,os.O_RDWR)
e=bytearray(struct.pack('=HhHHHHH2xHH',0x50,-1,0,0,0,300,0,5000,6000).ljust(48,b'\0'))
fcntl.ioctl(fd,0x40304580,e)
i=struct.unpack_from('h',e,2)[0]
os.write(fd,struct.pack('=qqHHi',0,0,0x15,i,1)); time.sleep(.6)
print('ok',i)`).CombinedOutput()
	t.Logf("%s %v", out, err)
	select {
	case r := <-rumbles:
		if r != [2]uint16{5000, 6000} {
			t.Fatal(r)
		}
	case <-time.After(time.Second):
		t.Fatal("no rumble")
	}
	select {
	case r := <-rumbles:
		if r != [2]uint16{} {
			t.Fatal(r)
		}
	case <-time.After(time.Second):
		t.Fatal("rumble goes on")
	}
	if padSupport() == "deck" {
		d, err := newDeck(nil)
		if err != nil {
			t.Fatal(err)
		}
		time.Sleep(2500 * time.Millisecond)
		m, _ := filepath.Glob("/sys/bus/hid/devices/*28DE:1205*")
		t.Log(m)
		d.close()
		if len(m) < 3 {
			t.Fatal("the kernel doesn't take the Deck")
		}
	}
}
