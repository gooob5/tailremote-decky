package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestSettingsOffAndOn(t *testing.T) {
	l := linuxSteam{t.TempDir(), "/proc"}
	tool := l.home + "/.local/share/tailremote-deck-helper/trprofile.py"
	l.settings("apply", "10")
	if _, err := os.Stat(tool); err == nil {
		t.Fatal("used while it's off")
	}
	_ = os.MkdirAll(l.home+"/.config/tailremote", 0o755)
	_ = os.WriteFile(l.home+"/.config/tailremote/profiles-on", nil, 0o600)
	l.settings("apply", "10")
	if b, _ := os.ReadFile(tool); string(b) != string(profileTool) {
		t.Fatal("not written")
	}
}

func TestOwnApps(t *testing.T) {
	l := linuxSteam{t.TempDir(), "/proc"}
	if err := l.startOwn("5"); err != errNotOwn {
		t.Fatal(err)
	}
	out := filepath.Join(l.home, "out")
	sh := filepath.Join(l.home, "app")
	_ = os.WriteFile(sh, []byte("#!/bin/sh\necho \"$SteamGameId $1\" > "+out+"\n"), 0o755)
	_ = os.MkdirAll(l.home+"/.config/tailremote", 0o755)
	_ = os.WriteFile(l.home+"/.config/tailremote/native-apps", []byte("# apps\n6 relative\n5 "+sh+" one\n"), 0o600)
	t.Setenv("INVOCATION_ID", "")
	if err := l.startOwn("6"); err != errNotOwn {
		t.Fatal(err)
	}
	if err := l.startOwn("5"); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 200; i++ {
		if b, _ := os.ReadFile(out); strings.TrimSpace(string(b)) == "5 one" {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("didn't run")
}
