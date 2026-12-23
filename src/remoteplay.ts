// TailRemote behind Steam's own Remote Play UI.
// Steam already draws everything Remote Play needs: the "Play from" arrow, its "Stream from: <PC>"
// row and the green "Stream / from <PC>" button. TailRemote draws none of its own. It only:
// - catches Steam's stream call (SteamClient.Apps.StreamGame) to the PC and runs TailRemote instead;
// - puts the PC into Steam's list for games Steam can't see on the PC right now (the PC asleep or off,
//   or the Deck's own non-Steam entry of a game the PC also has), so Steam draws its own row for them;
// - picks the PC for games only the PC has, as Remote Play does; games on this Deck keep Play.
// Steam's code changes between updates, so nothing here relies on minified names, and every step
// is guarded: a failure only logs and leaves Steam's own buttons working.
import { findSP } from "@decky/ui";

type Log = (msg: string) => void;
const SHORTCUT_TYPE = 1073741824;
const LIB = "tailremote.hostLib"; // the PC's library, remembered while the PC is on

type Lib = { at?: number; client?: string; name?: string; ids?: Record<string, 1>; sc?: Record<string, string> };
export const readLib = (): Lib => {
  try {
    return JSON.parse(localStorage.getItem(LIB) || "{}") || {};
  } catch {
    return {};
  }
};
// A pick lasts until that stream ends: Play or Install on this Deck is always the default again.
const chosen: Record<string, string> = {};
const picks = (): Record<string, string> => chosen;
const savePick = (appid: string, client: string) => {
  chosen[appid] = client;
};
let setting = false; // our own SetStreamingClientForApp calls
// Choices made by automated tests: memory only, never saved.
export const testPicks: Record<string, string> = {};

const ov = (appid: string | number): any => (window as any).appStore?.GetAppOverviewByAppID?.(Number(appid));
const normName = (s: any) => String(s || "").toLowerCase().replace(/[^a-z0-9]/g, "");
// Steam's real entries for other PCs (ours are marked __tr and left out).
const remote = (o: any): any[] => (o?.per_client_data || []).filter((c: any) => String(c.clientid) !== "0" && !c.__tr);
const isShortcut = (o: any) => o?.app_type === SHORTCUT_TYPE;
const hostId = () => readLib().client || "";

// The plugin's host settings (main.py): Steam's name for the PC, and games the PC starts itself,
// outside Steam, by name -> the id its ~/.config/tailremote/native-apps gives them.
let settings: { label: string; name: string; native: Record<string, string> } = { label: "", name: "", native: {} };
export const setHostSettings = (h: any) => {
  const native: Record<string, string> = {};
  for (const [k, v] of Object.entries(h?.native || {})) if (/^\d{1,20}$/.test(String(v))) native[normName(k)] = "n" + v;
  settings = { label: String(h?.label || ""), name: String(h?.name || ""), native };
};
// The PC's name, as Steam shows it.
export const host = () => readLib().name || settings.label || "your PC";
// Texts from the backend name the PC by a token.
export const fill = (s: any) => String(s ?? "").replace(/@HOST/g, host());

// The Deck's own non-Steam entry for a game (one from another store) -> the PC's non-Steam game of
// the same name.
export const hostTarget = (appid: string): string => {
  try {
    const o = ov(appid);
    if (!isShortcut(o) || remote(o).length) return "";
    const n = normName(o.display_name);
    return readLib().sc?.[n] || settings.native[n] || "";
  } catch {
    return "";
  }
};
export const installedHere = (o: any): boolean => {
  const mine = (o?.per_client_data || []).find((c: any) => String(c.clientid) === "0");
  const r0 = remote(o).some((c: any) => c.installed);
  // undefined = unknown: then the local record, then ov.installed only when no other PC has it
  return !!(mine?.installed ?? o?.local_per_client_data?.installed ?? (r0 ? false : o?.installed));
};
// the PC has the game (Steam says so now, or the PC's last known library does).
export const onHost = (appid: string): boolean => {
  const o = ov(appid);
  const r = remote(o);
  if (r.length) return r.some((c: any) => c.installed);
  return !!readLib().ids?.[String(appid)] || !!hostTarget(appid);
};
export const onlyOnHost = (appid: string): boolean => {
  try {
    return !installedHere(ov(appid)) && onHost(appid);
  } catch {
    return false;
  }
};
// Where Play goes: the PC's client id or "0" (this Deck). A pick in Steam's menu wins; otherwise
// the PC for games only the PC has (Remote Play's default), this Deck for everything else.
// The PC can be picked before it has the game, when Steam lists it: the button is then Steam's own
// Install, and Steam installs on the PC and shows the progress.
export const target = (appid: string): string => {
  const id = String(appid);
  const p = testPicks[id] ?? picks()[id];
  if (p !== undefined) return p === "0" || !(onHost(id) || remote(ov(id)).length) ? "0" : hostId() || p;
  return "0"; // a PC-only game gets Steam's own Install; streaming is the second choice
};
export const streamsFromHost = (appid: string) => target(appid) !== "0";
export const isHost = (client: any) => !!client && String(client) !== "0" && (String(client) === hostId() || !hostId());

let libAt = 0;
export const refreshHostLib = () => {
  if (Date.now() - libAt < 30000) return;
  libAt = Date.now();
  try {
    const apps: any[] = (window as any).appStore?.allApps || [];
    // Steam may list several PCs: the one TailRemote is on, by name, else the first.
    const pcs = new Map<string, string>();
    for (const a of apps) for (const c of remote(a)) if (c.installed) pcs.set(String(c.clientid), String(c.client_name || ""));
    const ours = [settings.label, settings.name].map(normName).filter(Boolean);
    const [client, name] = [...pcs].find(([, n]) => ours.includes(normName(n))) || [...pcs][0] || ["", ""];
    const ids: Record<string, 1> = {};
    const sc: Record<string, string> = {};
    for (const a of apps) {
      if (!remote(a).some((c: any) => c.installed && String(c.clientid) === client)) continue;
      ids[String(a.appid)] = 1;
      // the PC's non-Steam games, by name, so the Deck's own entries of the same name can use them.
      if (isShortcut(a) && !(a.per_client_data || []).some((c: any) => String(c.clientid) === "0")) sc[normName(a.display_name)] = String(a.appid);
    }
    if (!client) return; // the PC not listed now: keep the last list
    const old = readLib();
    // the PC's Steam can list its Steam games a moment before its non-Steam ones: keep the last
    // non-Steam list until a new one shows up.
    localStorage.setItem(LIB, JSON.stringify({ at: Date.now(), client, name, ids, sc: Object.keys(sc).length ? sc : old.sc || {} }));
  } catch {}
};

const fiberOf = (el: any) => {
  const k = Object.keys(el).find((x) => x.startsWith("__reactFiber"));
  return k ? el[k] : null;
};
// The Play button component on screen, with its game.
function playComponents(): { inst: any; appid: string }[] {
  const out: { inst: any; appid: string }[] = [];
  const doc = findSP()?.document;
  // Big Picture keeps earlier pages in the document: visible buttons only.
  for (const el of Array.from(doc?.querySelectorAll("[role=button]") || []) as any[]) {
    if (!el.getClientRects().length) continue;
    let f = fiberOf(el);
    for (let i = 0; f && i < 25; i++, f = f.return) {
      const p = f.memoizedProps;
      if (p && "bShowStreamingSelector" in p && p.overview && f.stateNode?.forceUpdate) {
        if (!out.some((x) => x.inst === f.stateNode)) out.push({ inst: f.stateNode, appid: String(p.overview.appid) });
        break;
      }
    }
  }
  return out;
}

// Put the PC into Steam's list for this game when Steam can't see it there, and show the target
// that Play goes to. Returns true when the overview changed.
// Steam's own record of the PC's copy can be left in a launch step (launching, cloud sync,
// closing) after a stream: the PC's Steam sends no last update to this Deck when TailRemote, not
// Steam, streamed. Once no stream runs, show the PC's copy as ready again, as Remote Play does.
const PASSING = [1, 8, 36]; // Launching, Synchronizing, Terminating
let streaming = false;
let streamEndedAt = 0;
export const setStreaming = (on: boolean) => {
  streaming = on;
  if (!on) {
    streamEndedAt = Date.now();
    for (const id of Object.keys(chosen)) delete chosen[id];
  }
};
function settle(o: any): boolean {
  if (streaming || Date.now() - streamEndedAt < 20000) return false;
  let changed = false;
  for (const c of remote(o)) {
    if (c.installed && PASSING.includes(Number(c.display_status))) {
      c.display_status = 11; // ReadyToLaunch
      changed = true;
    }
  }
  return changed;
}

function dress(appid: string): boolean {
  const o = ov(appid);
  if (!o || !Array.isArray(o.per_client_data)) return false;
  let changed = settle(o);
  const client = hostId();
  const want = client && !remote(o).length && onHost(appid);
  const fake = o.per_client_data.find((c: any) => c.__tr);
  if (want && !fake) {
    o.per_client_data.push({
      __tr: true,
      clientid: client,
      client_name: host(),
      display_status: 11,
      status_percentage: 100,
      installed: true,
      is_available_on_current_platform: true,
    });
    changed = true;
  } else if (!want && fake) {
    o.per_client_data.splice(o.per_client_data.indexOf(fake), 1);
    changed = true;
  }
  // Which target Steam shows: ours for the PC entries we added; for Steam's own the PC entry, only a
  // pick made in the menu, or the PC for a game only the PC has (Steam's own choice is kept otherwise).
  const rc = remote(o)[0]?.clientid;
  let sel = String(o.selected_clientid ?? "0");
  if (want) sel = target(appid) !== "0" ? client : "0";
  else if (rc !== undefined) sel = target(appid) !== "0" ? String(rc) : "0";
  if (String(o.selected_clientid ?? "0") !== sel) {
    // Steam keeps its own copy of the choice, and Play would still stream: set that back too.
    if (sel === "0") {
      try {
        setting = true;
        (window as any).SteamClient?.Apps?.SetStreamingClientForApp?.(Number(appid), "0");
      } catch {
      } finally {
        setting = false;
      }
    }
    o.selected_clientid = sel;
    changed = true;
  }
  return changed;
}

export type RemotePlay = { refresh: () => void; dispose: () => void; diag: () => any };
export function installRemotePlay(play: (appid: string) => void, log: Log): RemotePlay {
  const A = (window as any).SteamClient?.Apps;
  const undo: (() => void)[] = [];

  // Steam's own stream call: to the PC, TailRemote streams instead.
  if (typeof A?.StreamGame === "function") {
    const orig = A.StreamGame;
    A.StreamGame = function (appid: any, client: any, ...rest: any[]) {
      try {
        if (isHost(client)) {
          const id = String(norm(appid));
          log(`stream: Steam's Stream pressed for ${id}, TailRemote streams it`);
          play(id);
          return;
        }
      } catch (e) {
        log(`stream: hook error ${e}`);
      }
      return orig.call(this, appid, client, ...rest);
    };
    undo.push(() => (A.StreamGame = orig));
  } else log("stream: Steam's stream call not found");

  // A pick in Steam's own "Play from" menu: remember it (Steam can't keep it for the PC entries it
  // doesn't know about), and show it at once.
  if (typeof A?.SetStreamingClientForApp === "function") {
    const orig = A.SetStreamingClientForApp;
    A.SetStreamingClientForApp = function (appid: any, client: any, ...rest: any[]) {
      try {
        if (!setting) {
          const id = String(norm(appid));
          savePick(id, String(client ?? "0"));
          log(`menu: ${id} set to ${isHost(client) ? "Stream from @HOST" : "this Deck"}`);
          setTimeout(tick, 50);
        }
      } catch {}
      try {
        return orig.call(this, appid, client, ...rest);
      } catch (e) {
        log(`menu: Steam refused the target (${e}); kept for TailRemote`);
      }
    };
    undo.push(() => (A.SetStreamingClientForApp = orig));
  }

  // Safety net: if Steam still calls Play or Install for a game set to stream, stream it.
  const guardCall = (obj: any, name: string, idOf: (a: any[]) => string) => {
    const orig = obj?.[name];
    if (typeof orig !== "function") return log(`hooks: ${name} not found`);
    obj[name] = function (...a: any[]) {
      try {
        const id = idOf(a);
        if (id && streamsFromHost(id)) {
          log(`hooks: ${name} for ${id}, streaming from @HOST instead`);
          play(id);
          return;
        }
      } catch (e) {
        log(`hooks: ${name} error ${e}`);
      }
      return orig.apply(this, a);
    };
    undo.push(() => (obj[name] = orig));
  };
  guardCall(A, "RunGame", (a) => String(norm(a[0])));
  const ins = (window as any).SteamClient?.Installs;
  guardCall(ins, "OpenInstallWizard", (a) => {
    // Install on another PC (Steam names it in the second argument): Steam's own job.
    if (String(a[1] ?? "0") !== "0") return "";
    const l = Array.isArray(a[0]) ? a[0] : [a[0]];
    return l.length === 1 ? String(norm(l[0])) : "";
  });

  let last = 0;
  function tick() {
    refreshHostLib();
    for (const { inst, appid } of playComponents()) {
      try {
        if (dress(appid)) inst.forceUpdate();
      } catch (e) {
        if (Date.now() - last > 60000) {
          last = Date.now();
          log(`button: ${appid} ${e}`);
        }
      }
    }
  }
  const obs = watch(tick, log);
  const timer = setInterval(() => {
    try {
      const p = (window as any).SteamUIStore?.WindowStore?.GamepadUIMainWindowInstance?.m_history?.location?.pathname || "";
      if (/\/library\/app\//.test(p)) tick();
    } catch {}
  }, 1000);
  log("remote play: Steam's own Stream from @HOST now runs TailRemote");
  return {
    refresh: () => setTimeout(tick, 0) as any,
    diag: () => ({ client: hostId(), picks: picks(), test: { ...testPicks } }),
    dispose: () => {
      obs?.disconnect();
      clearInterval(timer);
      undo.forEach((u) => u());
    },
  };
}

// Steam passes a non-Steam game as its 64-bit game id; TailRemote keys games by the 32-bit app id.
export const norm = (id: any): string => {
  try {
    const b = BigInt(String(id));
    return b > 0xffffffffn ? String(b >> 32n) : String(b);
  } catch {
    return String(id);
  }
};

// Watch Steam's UI for changes, retrying until Big Picture's window exists.
function watch(fn: () => void, log: Log): MutationObserver | null {
  let obs: MutationObserver | null = null;
  let timer = 0;
  let tries = 0;
  let pending = 0;
  const start = () => {
    try {
      const sp: any = findSP();
      if (!sp?.document?.body || !sp.MutationObserver) throw new Error("Steam UI not ready");
      obs = new sp.MutationObserver(() => {
        if (pending) return;
        pending = setTimeout(() => {
          pending = 0;
          fn();
        }, 250) as unknown as number;
      });
      obs!.observe(sp.document.body, { childList: true, subtree: true });
      log(`remote play: watching Steam's UI${tries ? ` (after ${tries} retries)` : ""}`);
      fn();
    } catch (e) {
      if (++tries <= 120) timer = setTimeout(start, 1000) as unknown as number;
      else log(`remote play: gave up watching Steam's UI: ${e}`);
    }
  };
  start();
  return {
    disconnect: () => {
      clearTimeout(timer);
      clearTimeout(pending);
      obs?.disconnect();
    },
  } as any;
}
