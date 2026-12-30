package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/netip"
	"os/exec"
	"strings"
	"sync"
	"time"
)

// Who may use the helper: over Tailscale, this PC owner's own devices, as Tailscale itself says. Without
// Tailscale, whoever has TailRemote's own Direct Network code, which TailRemote on this PC is asked to check.
type auth struct {
	directPort int
	whois      func(addr string) (user string, err error)
	self       func() (user string, err error)
	code       func(code string) bool

	mu     sync.Mutex
	known  map[string]time.Time // addresses found to be the owner's (or with a good code), until when
	misses map[netip.Addr][]time.Time
}

var tailnet4 = netip.MustParsePrefix("100.64.0.0/10")
var tailnet6 = netip.MustParsePrefix("fd7a:115c:a1e0::/48")

func newAuth(directPort int) *auth {
	a := &auth{directPort: directPort, known: map[string]time.Time{}, misses: map[netip.Addr][]time.Time{}}
	a.whois, a.self, a.code = tailscaleWhois, tailscaleSelf, a.askTailRemote
	return a
}

func (a *auth) allow(r *http.Request) (int, string) {
	ap, err := netip.ParseAddrPort(r.RemoteAddr)
	if err != nil {
		return 403, "unknown address"
	}
	ip := ap.Addr().Unmap().WithZone("")
	if tailnet4.Contains(ip) || tailnet6.Contains(ip) {
		if a.recent("ts " + ip.String()) {
			return 200, ""
		}
		me, err := a.self()
		if err != nil {
			return 503, "Tailscale on the PC isn't answering"
		}
		who, err := a.whois(netip.AddrPortFrom(ip, ap.Port()).String())
		if err != nil || who == "" || who != me {
			return 403, "only for the PC owner's own devices"
		}
		a.remember("ts "+ip.String(), time.Minute)
		return 200, ""
	}
	if !ip.IsPrivate() && !ip.IsLoopback() && !ip.IsLinkLocalUnicast() {
		return 403, "not from the internet"
	}
	code := normalCode(strings.TrimPrefix(r.Header.Get("Authorization"), "TailRemote "))
	if code == "" {
		return 401, "code needed"
	}
	if a.recent("code " + ip.String() + " " + code) {
		return 200, ""
	}
	if !a.mayTry(ip) {
		return 429, "too many wrong codes; wait a minute"
	}
	if !a.code(code) {
		a.mu.Lock()
		a.misses[ip] = append(a.misses[ip], time.Now())
		a.mu.Unlock()
		return 401, "wrong code"
	}
	a.remember("code "+ip.String()+" "+code, time.Minute)
	return 200, ""
}

// At most 5 wrong codes a minute from one address, and 20 from all of them.
func (a *auth) mayTry(ip netip.Addr) bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	all, old := 0, time.Now().Add(-time.Minute)
	for k, v := range a.misses {
		for len(v) > 0 && v[0].Before(old) {
			v = v[1:]
		}
		if len(v) == 0 {
			delete(a.misses, k)
			continue
		}
		a.misses[k] = v
		all += len(v)
	}
	return len(a.misses[ip]) < 5 && all < 20
}

func (a *auth) recent(k string) bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	return time.Now().Before(a.known[k])
}

func (a *auth) remember(k string, d time.Duration) {
	a.mu.Lock()
	defer a.mu.Unlock()
	for x, t := range a.known {
		if time.Now().After(t) {
			delete(a.known, x)
		}
	}
	a.known[k] = time.Now().Add(d)
}

// The code, if it can be one. TailRemote itself knows which spellings of a short code are the same.
func normalCode(s string) string {
	s = strings.TrimSpace(s)
	if len(s) > 64 {
		return ""
	}
	for _, c := range s {
		if c <= ' ' || c > '~' || c == '"' || c == '\\' {
			return ""
		}
	}
	return s
}

func (a *auth) askTailRemote(code string) bool {
	base := fmt.Sprintf("http://127.0.0.1:%d", a.directPort)
	body, _ := json.Marshal(map[string]string{"method": "code", "code": code, "token": code}) // token: before 2.6.0
	r, err := http.NewRequest("POST", base+"/api/auth", bytes.NewReader(body))
	if err != nil {
		return false
	}
	r.Header.Set("Origin", base)
	r.Header.Set("Content-Type", "application/json")
	c := http.Client{Timeout: 4 * time.Second, Transport: &http.Transport{Proxy: nil, DisableKeepAlives: true,
		DialContext: (&net.Dialer{Timeout: 2 * time.Second}).DialContext},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	res, err := c.Do(r)
	if err != nil {
		return false
	}
	defer res.Body.Close()
	c0 := res.Header.Get("Set-Cookie") // tr_sess since 2.6.0; before, tr_auth on Linux and tr_direct on Windows
	return res.StatusCode == 200 && (strings.HasPrefix(c0, "tr_sess=") || strings.HasPrefix(c0, "tr_auth=") || strings.HasPrefix(c0, "tr_direct="))
}

// Asks Tailscale's program. A PC can have more than one, and not every one works.
func tailscale(args ...string) (out []byte, err error) {
	err = errors.New("no tailscale")
	for _, exe := range tailscaleExes() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		c := exec.CommandContext(ctx, exe, args...)
		hideWindow(c)
		out, err = c.Output()
		cancel()
		if err == nil && json.Valid(out) {
			return out, nil
		}
		if err == nil {
			err = errors.New(exe + " doesn't answer")
		}
	}
	return nil, err
}

func tailscaleSelf() (string, error) {
	b, err := tailscale("status", "--json", "--peers=false")
	if err != nil {
		return "", err
	}
	var st struct {
		BackendState string
		Self         struct {
			UserID json.Number
			Tags   []string
		}
	}
	if err := json.Unmarshal(b, &st); err != nil {
		return "", err
	}
	if st.BackendState != "Running" || len(st.Self.Tags) > 0 || st.Self.UserID == "" || st.Self.UserID == "0" {
		return "", fmt.Errorf("this PC has no Tailscale owner")
	}
	return st.Self.UserID.String(), nil
}

func tailscaleWhois(addr string) (string, error) {
	b, err := tailscale("whois", "--json", addr)
	if err != nil {
		return "", err
	}
	return whoisUser(b)
}

func whoisUser(b []byte) (string, error) {
	var w struct {
		Node struct {
			Tags []string
		}
		UserProfile struct {
			ID json.Number
		}
	}
	if err := json.Unmarshal(b, &w); err != nil {
		return "", err
	}
	if len(w.Node.Tags) > 0 || w.UserProfile.ID == "" || w.UserProfile.ID == "0" {
		return "", fmt.Errorf("a device without an owner")
	}
	return w.UserProfile.ID.String(), nil
}
