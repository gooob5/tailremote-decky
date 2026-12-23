package main

import (
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

var (
	kernel32 = syscall.NewLazyDLL("kernel32.dll")
	user32   = syscall.NewLazyDLL("user32.dll")
	advapi32 = syscall.NewLazyDLL("advapi32.dll")

	pQueryImage    = kernel32.NewProc("QueryFullProcessImageNameW")
	pEnumWindows   = user32.NewProc("EnumWindows")
	pWindowProcess = user32.NewProc("GetWindowThreadProcessId")
	pPostMessage   = user32.NewProc("PostMessageW")
	pIsVisible     = user32.NewProc("IsWindowVisible")
)

type windowsSteam struct{ plainOS }

func osSteam() steamOS { return windowsSteam{} }

func hideWindow(c *exec.Cmd) {
	c.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
}

func tailscaleExes() []string {
	for _, d := range []string{os.Getenv("ProgramFiles"), os.Getenv("ProgramW6432"), os.Getenv("ProgramFiles(x86)")} {
		if d == "" {
			continue
		}
		p := filepath.Join(d, "Tailscale", "tailscale.exe")
		if _, err := os.Stat(p); err == nil {
			return []string{p}
		}
	}
	return nil
}

const steamKey = `Software\Valve\Steam`

func regValue(hive syscall.Handle, key, name string) ([]byte, uint32) {
	k, _ := syscall.UTF16PtrFromString(key)
	n, _ := syscall.UTF16PtrFromString(name)
	var h syscall.Handle
	if syscall.RegOpenKeyEx(hive, k, 0, syscall.KEY_READ, &h) != nil {
		return nil, 0
	}
	defer syscall.RegCloseKey(h)
	var typ uint32
	buf := make([]byte, 2048)
	size := uint32(len(buf))
	if syscall.RegQueryValueEx(h, n, nil, &typ, &buf[0], &size) != nil {
		return nil, 0
	}
	return buf[:size], typ
}

func regString(hive syscall.Handle, key, name string) string {
	b, typ := regValue(hive, key, name)
	if typ != syscall.REG_SZ || len(b) < 2 {
		return ""
	}
	return syscall.UTF16ToString(unsafe.Slice((*uint16)(unsafe.Pointer(&b[0])), len(b)/2))
}

func regDword(key, name string) uint32 {
	b, typ := regValue(syscall.HKEY_CURRENT_USER, key, name)
	if typ != syscall.REG_DWORD || len(b) != 4 {
		return 0
	}
	return *(*uint32)(unsafe.Pointer(&b[0]))
}

func (windowsSteam) root() string {
	for _, p := range []string{
		regString(syscall.HKEY_CURRENT_USER, steamKey, "SteamPath"),                              // written by Steam itself, late at its first start
		regString(syscall.HKEY_LOCAL_MACHINE, `SOFTWARE\WOW6432Node\Valve\Steam`, "InstallPath"), // by its installer
		regString(syscall.HKEY_LOCAL_MACHINE, `SOFTWARE\Valve\Steam`, "InstallPath"),
	} {
		p = filepath.FromSlash(p)
		if !filepath.IsAbs(p) {
			continue
		}
		if _, err := os.Stat(filepath.Join(p, "steam.exe")); err == nil {
			return p
		}
	}
	return ""
}

func (w windowsSteam) open(url string) error {
	r := w.root()
	if r == "" {
		return os.ErrNotExist
	}
	c := exec.Command(filepath.Join(r, "steam.exe"), url)
	if err := c.Start(); err != nil {
		return err
	}
	go func() { _ = c.Wait() }()
	return nil
}

type process struct {
	pid, parent uint32
	name        string
}

func processes() []process {
	h, err := syscall.CreateToolhelp32Snapshot(syscall.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return nil
	}
	defer syscall.CloseHandle(h)
	var e syscall.ProcessEntry32
	e.Size = uint32(unsafe.Sizeof(e))
	var r []process
	for err = syscall.Process32First(h, &e); err == nil; err = syscall.Process32Next(h, &e) {
		r = append(r, process{e.ProcessID, e.ParentProcessID, strings.ToLower(syscall.UTF16ToString(e.ExeFile[:]))})
	}
	return r
}

func (windowsSteam) running() bool {
	for _, p := range processes() {
		if p.name == "steam.exe" {
			return true
		}
	}
	return false
}

func (w windowsSteam) game() string {
	id := regDword(steamKey, "RunningAppID")
	if id == 0 || !w.running() { // left over when Steam itself crashed
		return ""
	}
	return strconv.FormatUint(uint64(id), 10)
}

const processQuery, processTerminate = 0x1000, 0x0001

func imagePath(pid uint32) string {
	h, err := syscall.OpenProcess(processQuery, false, pid)
	if err != nil {
		return ""
	}
	defer syscall.CloseHandle(h)
	buf := make([]uint16, 1024)
	n := uint32(len(buf))
	if r, _, _ := pQueryImage.Call(uintptr(h), 0, uintptr(unsafe.Pointer(&buf[0])), uintptr(unsafe.Pointer(&n))); r == 0 {
		return ""
	}
	return syscall.UTF16ToString(buf[:n])
}

// Steam's own programs, which run below steam.exe like the games do.
var steamOwn = map[string]bool{"steamwebhelper.exe": true, "gameoverlayui.exe": true, "gameoverlayui64.exe": true, "steamservice.exe": true,
	"steamerrorreporter.exe": true, "steamerrorreporter64.exe": true, "streaming_client.exe": true, "steam.exe": true, "conhost.exe": true,
	"steamsysinfo.exe": true, "vulkandriverquery.exe": true, "vulkandriverquery64.exe": true, "gldriverquery.exe": true, "gldriverquery64.exe": true,
	"fossilize-replay.exe": true, "fossilize-replay64.exe": true, "x64launcher.exe": true, "x86launcher.exe": true}

func inside(path string, dirs []string) bool {
	for _, d := range dirs {
		if len(path) > len(d)+1 && strings.EqualFold(path[:len(d)], d) && path[len(d)] == '\\' {
			return true
		}
	}
	return false
}

// The game's processes: what runs from its folder, and what Steam started, with everything below.
func gamePids(ps []process, dirs []string, image func(uint32) string) map[uint32]string {
	r := map[uint32]string{}
	steams := map[uint32]bool{}
	for _, p := range ps {
		if p.name == "steam.exe" {
			steams[p.pid] = true
		}
	}
	for _, p := range ps {
		if p.pid > 4 && (steams[p.parent] && !steamOwn[p.name] || !steamOwn[p.name] && inside(image(p.pid), dirs)) {
			r[p.pid] = p.name
		}
	}
	for more := true; more; {
		more = false
		for _, p := range ps {
			if _, up := r[p.parent]; up && r[p.pid] == "" && !steamOwn[p.name] && p.pid > 4 {
				r[p.pid], more = p.name, true
			}
		}
	}
	return r
}

var closeSet map[uint32]string
var closeCallback = syscall.NewCallback(func(hwnd, _ uintptr) uintptr {
	var pid uint32
	pWindowProcess.Call(hwnd, uintptr(unsafe.Pointer(&pid)))
	if _, ok := closeSet[pid]; ok {
		if v, _, _ := pIsVisible.Call(hwnd); v != 0 {
			pPostMessage.Call(hwnd, 0x0010 /* WM_CLOSE */, 0, 0)
		}
	}
	return 1
})
var closeLock = make(chan struct{}, 1)

func (w windowsSteam) closeGames(dirs []string, id string) int {
	set := gamePids(processes(), dirs, imagePath)
	if len(set) == 0 {
		return 0
	}
	closeLock <- struct{}{}
	closeSet = set
	pEnumWindows.Call(closeCallback, 0)
	<-closeLock
	go func() {
		for i := 0; i < 32; i++ {
			time.Sleep(250 * time.Millisecond)
			if w.game() != id {
				return
			}
		}
		n := 0
		for pid, name := range gamePids(processes(), dirs, imagePath) {
			if set[pid] != name { // only what was asked to close
				continue
			}
			if h, err := syscall.OpenProcess(processTerminate, false, pid); err == nil {
				if syscall.TerminateProcess(h, 1) == nil {
					n++
				}
				syscall.CloseHandle(h)
			}
		}
		log.Printf("forced %d game process(es) that didn't close", n)
	}()
	return len(set)
}
