package main

import "testing"

// Only on a PC with a desktop; the build machines have none.
func TestScreens(t *testing.T) {
	x, err := openX()
	if err != nil {
		t.Skip(err)
	}
	defer x.c.Close()
	for _, s := range x.screens() {
		t.Logf("%+v", s)
		if s.name == "" || s.w < 1 || s.h < 1 {
			t.Fatal("not a screen")
		}
	}
}
