package main

// TailRemote changes the screen's size itself on Windows. A microphone would need a driver of its own.
func newScreenMode() *screenMode { return &screenMode{} }
func newMicHub() *micHub         { return &micHub{} }
