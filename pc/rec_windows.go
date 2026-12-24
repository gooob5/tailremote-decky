package main

import "encoding/json"

// Recordings need Linux (rec_linux.go).
type recorder struct{}

func newRecorder() *recorder                   { return &recorder{} }
func (*recorder) state() any                   { return nil }
func (*recorder) set(bool)                     {}
func (*recorder) start(string, bool)           {}
func (*recorder) show(string)                  {}
func (*recorder) stop(string)                  {}
func (*recorder) leftover()                    {}
func (*recorder) folder() string               { return "" }
func (*recorder) event(string, map[string]any) {}
func (*recorder) lines([]json.RawMessage) bool { return false }
func (*recorder) pad([]byte)                   {}
