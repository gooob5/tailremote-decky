package main

import (
	"slices"
	"testing"
)

func TestCut(t *testing.T) {
	s := screen{"DP-1", 1000, 0, 2560, 1440}
	for _, c := range []struct {
		wins [][4]int
		want []int
	}{
		{nil, nil},
		{[][4]int{{1000, 0, 2560, 1440}}, nil}, // fills it
		{[][4]int{{0, 0, 900, 900}}, nil},      // on another screen
		{[][4]int{{1100, 50, 1280, 720}}, []int{100, 50, 1280, 720, 2560, 1440}},                       // a window
		{[][4]int{{900, -20, 1280, 720}}, []int{0, 0, 1180, 700, 2560, 1440}},                          // partly off it
		{[][4]int{{1100, 50, 800, 600}, {1700, 500, 400, 300}}, []int{100, 50, 1000, 750, 2560, 1440}}, // with its dialog
		{[][4]int{{1100, 50, 800, 600}, {1000, 0, 1, 1}}, []int{100, 50, 800, 600, 2560, 1440}},
	} {
		if g := cut(s, c.wins); !slices.Equal(g, c.want) {
			t.Errorf("%v: %v, not %v", c.wins, g, c.want)
		}
	}
}
