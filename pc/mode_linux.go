package main

import (
	_ "embed"
	"os"
	"os/exec"
	"strings"
)

//go:embed mode_linux.py
var modeScript string

func newScreenMode() *screenMode {
	m := &screenMode{}
	if strings.Contains(os.Getenv("XDG_CURRENT_DESKTOP"), "GNOME") && exec.Command("python3", "-c", "from gi.repository import Gio").Run() == nil {
		m.args = func(name, w, h string) []string { return []string{"python3", "-c", modeScript, name, w, h} }
	}
	return m
}
