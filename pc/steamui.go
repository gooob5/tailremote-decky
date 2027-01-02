package main

import (
	"bufio"
	"crypto/rand"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
)

// Steam's own interface on this PC, through its debugging port (127.0.0.1:8080). The port is only there when
// Steam was told to open it (a file named .cef-enable-remote-debugging in its folder; Decky Loader uses it
// too). Without it the Deck shows the PC's screen when Steam asks something.
var steamDebug = "http://127.0.0.1:8080"

// Not through the system's proxy.
var noProxy = &http.Client{Timeout: 3 * time.Second, Transport: &http.Transport{DisableKeepAlives: true}}

// Runs a function in Steam's interface: js is the function, args go in as JSON.
func steamCall(js string, args ...any) (json.RawMessage, error) {
	r, err := noProxy.Get(steamDebug + "/json")
	if err != nil {
		return nil, err
	}
	var pages []struct{ Title, WebSocketDebuggerUrl string }
	err = json.NewDecoder(io.LimitReader(r.Body, 4<<20)).Decode(&pages)
	_ = r.Body.Close()
	if err != nil {
		return nil, err
	}
	at := ""
	for _, p := range pages {
		if p.Title == "SharedJSContext" {
			at = p.WebSocketDebuggerUrl
		}
	}
	u, err := url.Parse(at)
	if err != nil || u.Path == "" {
		return nil, errors.New("Steam's interface isn't there")
	}
	base, _ := url.Parse(steamDebug)
	c, err := net.DialTimeout("tcp", base.Host, 3*time.Second)
	if err != nil {
		return nil, err
	}
	defer c.Close()
	_ = c.SetDeadline(time.Now().Add(10 * time.Second))
	key := make([]byte, 16)
	_, _ = rand.Read(key)
	fmt.Fprintf(c, "GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n",
		u.Path, base.Host, base64.StdEncoding.EncodeToString(key))
	b := bufio.NewReader(c)
	h, err := http.ReadResponse(b, nil)
	if err != nil {
		return nil, err
	}
	if h.StatusCode != 101 {
		return nil, errors.New("Steam's interface: " + h.Status)
	}
	a := make([]string, len(args))
	for i, x := range args {
		j, _ := json.Marshal(x)
		a[i] = string(j)
	}
	q, _ := json.Marshal(map[string]any{"id": 1, "method": "Runtime.evaluate", "params": map[string]any{
		"expression": "(" + js + ")(" + strings.Join(a, ",") + ")", "returnByValue": true, "awaitPromise": true}})
	if _, err = c.Write(wsFrame(q)); err != nil {
		return nil, err
	}
	for {
		m, err := wsRead(b)
		if err != nil {
			return nil, err
		}
		var v struct {
			ID     int
			Result struct {
				Result           struct{ Value json.RawMessage }
				ExceptionDetails *struct {
					Exception struct{ Description string }
				}
			}
		}
		if json.Unmarshal(m, &v) != nil || v.ID != 1 {
			continue
		}
		if e := v.Result.ExceptionDetails; e != nil {
			return nil, errors.New("Steam: " + e.Exception.Description)
		}
		return v.Result.Result.Value, nil
	}
}

func wsFrame(p []byte) []byte {
	f := []byte{0x81}
	switch n := len(p); {
	case n < 126:
		f = append(f, 0x80|byte(n))
	case n < 1<<16:
		f = binary.BigEndian.AppendUint16(append(f, 0x80|126), uint16(n))
	default:
		f = binary.BigEndian.AppendUint64(append(f, 0x80|127), uint64(n))
	}
	var k [4]byte
	_, _ = rand.Read(k[:])
	f = append(f, k[:]...)
	for i, x := range p {
		f = append(f, x^k[i&3])
	}
	return f
}

func wsRead(b *bufio.Reader) ([]byte, error) {
	var all []byte
	for {
		var h [2]byte
		if _, err := io.ReadFull(b, h[:]); err != nil {
			return nil, err
		}
		n := uint64(h[1] & 127)
		if n > 125 {
			x := make([]byte, map[uint64]int{126: 2, 127: 8}[n])
			if _, err := io.ReadFull(b, x); err != nil {
				return nil, err
			}
			n = 0
			for _, v := range x {
				n = n<<8 | uint64(v)
			}
		}
		if n > 8<<20 || uint64(len(all))+n > 8<<20 {
			return nil, errors.New("too long")
		}
		p := make([]byte, n)
		if _, err := io.ReadFull(b, p); err != nil {
			return nil, err
		}
		if h[0]&8 != 0 { // ping, close
			if h[0]&15 == 8 {
				return nil, io.EOF
			}
			continue
		}
		if all = append(all, p...); h[0]&0x80 != 0 {
			return all, nil
		}
	}
}

// A question Steam has for this launch, with what the Deck's own dialog needs.
const jsDescribe = `async(a,id,task)=>{const A=SteamClient.Apps,o={request:task,appid:String(a),actionId:String(id)};
if(task==='ShowEula'){try{o.eulas=((await A.LoadEula(a))||[]).map(e=>({id:String(e.id),version:Number(e.version)||0,url:String(e.url||'')}))}catch(e){o.err=String(e)}}
if(task==='ShowLaunchOption'){try{const r=(await A.GetLaunchOptionsForApp(a))||[];o.options=r.map(x=>{const y={};for(const k in x){const v=x[k];if(['string','number','boolean'].includes(typeof v))y[k]=typeof v==='string'?v.slice(0,160):v}return y}).slice(0,12)}catch(e){o.err=String(e)}}
return o}`

const jsAnswer = `async(a,id,k,v)=>{const A=SteamClient.Apps;
if(k==='eula'){for(const x of (await A.LoadEula(a))||[])await A.MarkEulaAccepted(a,x.id,x.version);await A.ContinueGameAction(id,'ShowEula')}
else if(k==='cancel')await A.CancelGameAction(id);
else await A.ContinueGameAction(id,String(v));return true}`

// Steam's view of a launch. ds, its display status: 1 launching, 4 running, 11 ready to play.
const jsStatus = `async a=>{const A=SteamClient.Apps,o={appid:String(a)},has=v=>Object.values(v||{}).some(x=>String(x)===String(a));
const ov=appStore.GetAppOverviewByAppID(a);
if(ov){const L=ov.per_client_data||[],pc=L.find(c=>c.client_name==='This machine'||String(c.clientid)==='0')||null;
o.installed=!!(pc?pc.installed:ov.installed);o.ds=pc?pc.display_status:ov.display_status;o.pct=pc?pc.status_percentage:null}else o.unknown=true;
try{const x=((await A.GetActiveGameActions())||[]).find(has);if(x){const id=Object.keys(x).find(k=>/action/i.test(k)&&typeof x[k]==='number');
o.action={id:id?String(x[id]):'',task:String(x.strTaskName||''),ui:!!x.bWaitingForUI}}}catch(e){}
try{o.running=(SteamUIStore.RunningApps||[]).some(r=>String(r.appid)===String(a))}catch(e){}
try{const m=downloadsStore.m_DownloadOverview,v=m&&(m.get?m.get('0'):m['0']);if(v&&String(v.update_appid)===String(a)){o.dl={};for(const k in v)if(/^update_/.test(k)&&['string','number','boolean'].includes(typeof v[k]))o.dl[k.slice(7)]=v[k]}}catch(e){}
return o}`

// How much of the shader step is done, in percent; null when Steam doesn't say.
const jsShaders = `async a=>{const x=((await SteamClient.Apps.GetActiveGameActions())||[]).find(v=>Object.values(v||{}).some(y=>String(y)===String(a)));
if(!x||x.strTaskName!=='ProcessingShaderCache')return null;const d=parseFloat(x.strNumDone),t=parseFloat(x.strNumTotal);
if(t>0&&d>=0)return Math.min(100,Math.floor(d*100/t));const m=/(\d+)(?:\.\d+)?\s*%/.exec(x.strTaskDetails||'');return m?Math.min(100,+m[1]):null}`

// The launch of that game Steam is busy with: cancel it, or go on without the shaders.
const jsAction = `async(a,skip)=>{const A=SteamClient.Apps,x=((await A.GetActiveGameActions())||[]).find(v=>Object.values(v||{}).some(y=>String(y)===String(a)));
const id=x&&Object.keys(x).find(k=>/action/i.test(k)&&typeof x[k]==='number');if(!id)return false;
if(skip)await A.ContinueGameAction(x[id],'SkipShaders');else await A.CancelGameAction(x[id]);return true}`

// The id Steam's own interface and log use: the upper half for a game that isn't from Steam.
func clientID(app string) uint64 {
	n, _ := strconv.ParseUint(app, 10, 64)
	if isShortcut(n) {
		return n >> 32
	}
	return n
}

func steamAction(app string, skip bool) bool {
	r, err := steamCall(jsAction, clientID(app), skip)
	return err == nil && string(r) == "true"
}

type answer struct {
	App    string `json:"app"`
	Action string `json:"action"`
	Kind   string `json:"kind"`
	Value  string `json:"value"`
}

func plain(s string, letters bool) bool {
	for _, c := range s {
		if (c < '0' || c > '9') && !(letters && (c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z')) {
			return false
		}
	}
	return len(s) < 40
}

func (a answer) valid() bool {
	switch a.Kind {
	case "eula", "cancel", "option", "continue":
	case "cloud":
		if a.Value != "KeepLocal" && a.Value != "KeepRemote" {
			return false
		}
	default:
		return false
	}
	return validApp(a.App) && a.Action != "" && len(a.Action) < 16 && plain(a.Action, false) && plain(a.Value, true)
}
