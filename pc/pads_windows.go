package main

import (
	"errors"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

// Xbox 360 controllers through ViGEmBus, the driver most Windows streaming programs use for this.
// Messages as in ViGEmClient's BusShared.h (MIT licence, Nefarius Software Solutions).
var (
	setupapi    = syscall.NewLazyDLL("setupapi.dll")
	pClassDevs  = setupapi.NewProc("SetupDiGetClassDevsW")
	pEnumIface  = setupapi.NewProc("SetupDiEnumDeviceInterfaces")
	pIfaceInfo  = setupapi.NewProc("SetupDiGetDeviceInterfaceDetailW")
	pFreeList   = setupapi.NewProc("SetupDiDestroyDeviceInfoList")
	pEvent      = kernel32.NewProc("CreateEventW")
	pOverlapped = kernel32.NewProc("GetOverlappedResult")
)

const (
	vigemPlugin  = 0x2AA004
	vigemUnplug  = 0x2AA008
	vigemVersion = 0x2AA00C
	vigemReady   = 0x2AA010
	xusbNotify   = 0x2AE804
	xusbReport   = 0x2AA808
)

type guid struct {
	a    uint32
	b, c uint16
	d    [8]byte
}

var vigemGUID = guid{0x96E42B22, 0xF5E9, 0x42F8, [8]byte{0xB0, 0x43, 0xED, 0x0F, 0x93, 0x2F, 0x01, 0x4F}}

type ifaceData struct {
	size     uint32
	class    guid
	flags    uint32
	reserved uintptr
}

func vigemPath() string {
	set, _, _ := pClassDevs.Call(uintptr(unsafe.Pointer(&vigemGUID)), 0, 0, 0x2|0x10)
	if set == ^uintptr(0) {
		return ""
	}
	defer pFreeList.Call(set)
	d := ifaceData{}
	d.size = uint32(unsafe.Sizeof(d))
	if r, _, _ := pEnumIface.Call(set, 0, uintptr(unsafe.Pointer(&vigemGUID)), 0, uintptr(unsafe.Pointer(&d))); r == 0 {
		return ""
	}
	var buf [1024]uint16
	*(*uint32)(unsafe.Pointer(&buf[0])) = 8 // the structure's own size on 64-bit Windows
	if r, _, _ := pIfaceInfo.Call(set, uintptr(unsafe.Pointer(&d)), uintptr(unsafe.Pointer(&buf[0])), unsafe.Sizeof(buf), 0, 0); r == 0 {
		return ""
	}
	return syscall.UTF16ToString(buf[2:])
}

func padSupport() string {
	if vigemPath() != "" {
		return "xbox"
	}
	return ""
}

type bus struct{ h syscall.Handle }

func openBus() (*bus, error) {
	path := vigemPath()
	if path == "" {
		return nil, errors.New("the controller driver (ViGEmBus) isn't installed")
	}
	p, _ := syscall.UTF16PtrFromString(path)
	h, err := syscall.CreateFile(p, syscall.GENERIC_READ|syscall.GENERIC_WRITE, syscall.FILE_SHARE_READ|syscall.FILE_SHARE_WRITE, nil,
		syscall.OPEN_EXISTING, syscall.FILE_ATTRIBUTE_NORMAL|syscall.FILE_FLAG_OVERLAPPED|0x20000000|0x80000000, 0)
	if err != nil {
		return nil, err
	}
	b := &bus{h}
	if err := b.do(vigemVersion, unsafe.Pointer(&[2]uint32{8, 1}), 8, false); err != nil {
		_ = syscall.CloseHandle(h)
		return nil, err
	}
	return b, nil
}

func (b *bus) do(code uint32, p unsafe.Pointer, n uint32, out bool) error {
	ev, _, err := pEvent.Call(0, 1, 0, 0)
	if ev == 0 {
		return err
	}
	defer syscall.CloseHandle(syscall.Handle(ev))
	ov := &syscall.Overlapped{HEvent: syscall.Handle(ev)}
	var got uint32
	var o *byte
	var on uint32
	if out {
		o, on = (*byte)(p), n
	}
	e := syscall.DeviceIoControl(b.h, code, (*byte)(p), n, o, on, &got, ov)
	if e != nil && e != syscall.ERROR_IO_PENDING {
		return e
	}
	if r, _, err := pOverlapped.Call(uintptr(b.h), uintptr(unsafe.Pointer(ov)), uintptr(unsafe.Pointer(&got)), 1); r == 0 {
		return err
	}
	return nil
}

type pluginMsg struct {
	size, serial uint32
	kind         int32
	vid, pid     uint16
}
type reportMsg struct {
	size, serial   uint32
	buttons        uint16
	lt, rt         uint8
	lx, ly, rx, ry int16
}
type notifyMsg struct {
	size, serial      uint32
	large, small, led uint8
	_                 uint8
}

type vigemPad struct {
	mu     sync.Mutex
	b      *bus
	serial uint32
	last   padState // what the driver has
	want   padState
	again  bool // a try to send it is due
	closed bool
}

func openPad(_ int, tell rumbleFn) (xboxPad, error) {
	b, err := openBus()
	if err != nil {
		return nil, err
	}
	p := &vigemPad{b: b}
	for s := uint32(1); s <= 0xFFFF; s++ {
		m := pluginMsg{16, s, 0, 0x045E, 0x028E}
		if err = b.do(vigemPlugin, unsafe.Pointer(&m), 16, false); err == nil {
			p.serial = s
			break
		}
		if s > 64 {
			break
		}
	}
	if p.serial == 0 {
		_ = syscall.CloseHandle(b.h)
		return nil, err
	}
	_ = b.do(vigemReady, unsafe.Pointer(&[2]uint32{8, p.serial}), 8, false) // older drivers don't have it
	// The driver only tells about changes; the Deck is told again while it goes on, so it can stop by
	// itself when the connection is lost.
	news := make(chan [2]uint16)
	go func() {
		defer close(news)
		for {
			m := notifyMsg{size: 12, serial: p.serial}
			if b.do(xusbNotify, unsafe.Pointer(&m), 12, true) != nil {
				return // unplugged
			}
			news <- [2]uint16{uint16(m.large) * 257, uint16(m.small) * 257}
		}
	}()
	go func() {
		var now [2]uint16
		t := time.NewTicker(time.Second)
		defer t.Stop()
		for {
			select {
			case v, ok := <-news:
				if !ok {
					return
				}
				if v == now {
					continue
				}
				now = v
			case <-t.C:
				if now == [2]uint16{} {
					continue
				}
			}
			d := 0
			if now != [2]uint16{} {
				d = 2000
			}
			tell(now[0], now[1], d)
		}
	}()
	return p, nil
}

var xusb = [bCount]uint16{bA: 0x1000, bB: 0x2000, bX: 0x4000, bY: 0x8000, bLB: 0x100, bRB: 0x200, bBack: 0x20, bStart: 0x10,
	bLS: 0x40, bRS: 0x80, bUp: 1, bDown: 2, bLeft: 4, bRight: 8, bGuide: 0x400}

func (p *vigemPad) send(st padState) error {
	m := reportMsg{size: 20, serial: p.serial, lt: st.lt, rt: st.rt, lx: st.axes[0], ly: flip(st.axes[1]), rx: st.axes[2], ry: flip(st.axes[3])}
	for i, x := range xusb {
		if st.buttons>>i&1 != 0 {
			m.buttons |= x
		}
	}
	return p.b.do(xusbReport, unsafe.Pointer(&m), 20, false)
}

func (p *vigemPad) set(st padState) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.want = st
	if !p.again {
		p.push()
	}
}

// A controller that was just plugged in takes nothing for a moment, the first time on a PC for some seconds.
func (p *vigemPad) push() {
	if p.closed || p.want == p.last {
		return
	}
	if p.send(p.want) == nil {
		p.last = p.want
		return
	}
	p.again = true
	time.AfterFunc(50*time.Millisecond, func() {
		p.mu.Lock()
		defer p.mu.Unlock()
		p.again = false
		p.push()
	})
}

func (p *vigemPad) close() {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.closed {
		return
	}
	p.closed = true
	_ = p.send(padState{})
	_ = p.b.do(vigemUnplug, unsafe.Pointer(&[2]uint32{8, p.serial}), 8, false)
	_ = syscall.CloseHandle(p.b.h)
}

func openFirst(_ func([]byte), r rumbleFn) (firstPad, error) {
	x, err := openPad(0, r)
	if err != nil {
		return nil, err
	}
	return xboxFirst{x}, nil
}
