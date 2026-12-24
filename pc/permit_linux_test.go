package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestScreenPermissionKept(t *testing.T) {
	c := t.TempDir()
	key := filepath.Join(c, "tailremote/portal_restore_token")
	_ = os.MkdirAll(filepath.Dir(key), 0o700)
	keepScreenPermission(c) // nothing was ever allowed: nothing is made up
	if _, err := os.Stat(key); err == nil {
		t.Fatal("a key appeared from nowhere")
	}
	want := "0123abcd-0000-4000-8000-0123456789ab"
	_ = os.WriteFile(key, []byte(want), 0o600)
	keepScreenPermission(c)
	_ = os.Remove(key)
	keepScreenPermission(c)
	if got, _ := os.ReadFile(key); string(got) != want {
		t.Fatalf("got %q", got)
	}
}
