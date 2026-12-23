package main

import (
	"bytes"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
)

func TestScreenMode(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("no sh")
	}
	f := filepath.Join(t.TempDir(), "log")
	m := &screenMode{args: func(name, w, h string) []string {
		return []string{"sh", "-c", `[ "$1" != none ] || { echo "no such screen"; exit; }; echo "on $1" >> "$0"; echo "ok $2x$3"; read -r _; echo "off $1" >> "$0"`, f, name, w, h}
	}}
	for _, n := range []string{"A", "A", "B"} { // the same one again changes nothing
		if s, err := m.set(n, "1280", "800"); err != nil || s != "1280x800" {
			t.Fatal(s, err)
		}
	}
	if _, err := m.set("none", "1280", "800"); err == nil || err.Error() != "no such screen" {
		t.Fatal(err)
	}
	m.restore()
	b, _ := os.ReadFile(f)
	if string(b) != "on A\noff A\non B\noff B\n" {
		t.Fatalf("%q", b)
	}
	if _, err := (&screenMode{}).set("A", "1", "1"); err == nil {
		t.Fatal("a PC that can't")
	}
}

type fakeMic struct {
	mu   sync.Mutex
	b    bytes.Buffer
	gone bool
}

func (f *fakeMic) Write(b []byte) (int, error) { f.mu.Lock(); defer f.mu.Unlock(); return f.b.Write(b) }
func (f *fakeMic) Close() error                { f.mu.Lock(); defer f.mu.Unlock(); f.gone = true; return nil }

func TestMicrophone(t *testing.T) {
	var mics []*fakeMic
	var mu sync.Mutex
	h := &micHub{open: func() (io.WriteCloser, error) {
		mu.Lock()
		defer mu.Unlock()
		if len(mics) > 0 && !mics[len(mics)-1].gone {
			return nil, errors.New("two at once")
		}
		mics = append(mics, &fakeMic{})
		return mics[len(mics)-1], nil
	}}
	srv := httptest.NewServer(http.HandlerFunc(h.serve))
	defer srv.Close()
	dial := func() net.Conn {
		c, err := net.Dial("tcp", strings.TrimPrefix(srv.URL, "http://"))
		if err != nil {
			t.Fatal(err)
		}
		_, _ = io.WriteString(c, "GET /v1/mic HTTP/1.1\r\nHost: x\r\nConnection: Upgrade\r\nUpgrade: tailremote-deck\r\n\r\n"+strings.Repeat("ab", 960))
		return c
	}
	heard := func(i int) func() bool {
		return func() bool {
			mu.Lock()
			defer mu.Unlock()
			if len(mics) <= i {
				return false
			}
			mics[i].mu.Lock()
			defer mics[i].mu.Unlock()
			return mics[i].b.String() == strings.Repeat("ab", 960)
		}
	}
	a := dial()
	defer a.Close()
	soon(t, "the first one", heard(0))
	b := dial()
	soon(t, "the newer one", heard(1))
	b.Close()
	h.close()
	soon(t, "it to go", func() bool { mics[1].mu.Lock(); defer mics[1].mu.Unlock(); return mics[1].gone })
}
