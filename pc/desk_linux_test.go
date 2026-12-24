package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestDesk(t *testing.T) {
	dir := t.TempDir()
	state := filepath.Join(dir, "banners")
	_ = os.WriteFile(state, []byte("true\n"), 0o600)
	put := func(name, body string) { _ = os.WriteFile(filepath.Join(dir, name), []byte("#!/bin/sh\n"+body), 0o755) }
	put("gsettings", `[ "$1" = get ] && cat "`+state+`" || echo "$4" > "`+state+`"`)
	put("gdbus", "exit 1")
	put("powerprofilesctl", "exit 1")
	put("gnome-session-inhibit", `while [ "$1" != sh ]; do shift; done; exec "$@"`)
	t.Setenv("PATH", dir+":"+os.Getenv("PATH"))
	t.Setenv("HOME", dir)
	t.Setenv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME")
	is := func(want string) func() bool {
		return func() bool { b, _ := os.ReadFile(state); return strings.TrimSpace(string(b)) == want }
	}
	marker := filepath.Join(dir, ".config/tailremote-deck-helper/banners-off")
	gone := func() bool { _, err := os.Stat(marker); return err != nil }

	here := newDesk()
	here(true)
	here(true)
	soon(t, "banners off", is("false"))
	here(false)
	soon(t, "banners back", is("true"))
	soon(t, "the marker to go", gone)

	// This PC went off during a stream: the next start puts it right.
	_ = os.WriteFile(state, []byte("false\n"), 0o600)
	_ = os.WriteFile(marker, nil, 0o600)
	here = newDesk()
	if !is("true")() || !gone() {
		t.Fatal("not put back at the start")
	}

	// Off by the owner's own choice: it stays off.
	_ = os.WriteFile(state, []byte("false\n"), 0o600)
	here(true)
	here(false)
	soon(t, "the marker to go", gone)
	if !is("false")() {
		t.Fatal("the owner's choice was changed")
	}

	t.Setenv("XDG_CURRENT_DESKTOP", "KDE")
	if newDesk() != nil {
		t.Fatal("only for GNOME")
	}

	// The power mode, on any desktop.
	mode := filepath.Join(dir, "mode")
	put("powerprofilesctl", `[ "$1" = launch ] || { echo "  performance:"; exit; }
while [ "$1" != sh ]; do shift; done; echo performance > "`+mode+`"; "$@"; echo own > "`+mode+`"`)
	in := func(want string) func() bool {
		return func() bool { b, _ := os.ReadFile(mode); return strings.TrimSpace(string(b)) == want }
	}
	here = newDesk()
	here(true)
	soon(t, "performance", in("performance"))
	here(false)
	soon(t, "the owner's mode", in("own"))
	bat := filepath.Join(dir, "supply", "BAT0")
	_ = os.MkdirAll(bat, 0o755)
	_ = os.WriteFile(filepath.Join(bat, "status"), []byte("Discharging\n"), 0o600)
	if fast(filepath.Dir(bat)) != nil {
		t.Fatal("a laptop on its battery keeps its mode")
	}
	_ = os.WriteFile(filepath.Join(bat, "scope"), []byte("Device\n"), 0o600)
	if fast(filepath.Dir(bat)) == nil {
		t.Fatal("a mouse's battery doesn't count")
	}
}
