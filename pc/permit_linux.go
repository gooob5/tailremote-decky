package main

import (
	"log"
	"os"
	"path/filepath"
	"regexp"
	"time"
)

// TailRemote on GNOME keeps the key to the owner's "Remember This Selection" in one file, and deletes it when
// a request to share the screen times out (a sleeping desktop, a crashed portal): from then on GNOME asks
// every time. This keeps a copy and puts it back. It grants nothing: GNOME still holds what the owner allowed,
// and asks again if that was taken away.

var portalKey = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\s*$`)

func keepScreenPermission(config string) {
	key, copy := filepath.Join(config, "tailremote/portal_restore_token"), filepath.Join(config, "tailremote-deck-helper/screen-permission")
	now, err := os.ReadFile(key)
	old, _ := os.ReadFile(copy)
	switch {
	case err == nil && portalKey.Match(now) && string(now) != string(old):
		_ = os.MkdirAll(filepath.Dir(copy), 0o700)
		_ = os.WriteFile(copy, now, 0o600)
	case os.IsNotExist(err) && portalKey.Match(old):
		if os.WriteFile(key, old, 0o600) == nil {
			log.Printf("TailRemote's screen sharing key was gone; put back")
		}
	}
}

func watchScreenPermission() {
	config, err := os.UserConfigDir()
	for ; err == nil; time.Sleep(3 * time.Second) {
		keepScreenPermission(config)
	}
}
