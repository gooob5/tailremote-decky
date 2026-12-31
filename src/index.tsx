import { ButtonItem, ConfirmModal, DialogBody, DialogButton, DialogHeader, DropdownItem, Focusable, ModalRoot, Field, Navigation, PanelSection, PanelSectionRow, SliderField, TextField, ToggleField, findSP, showModal, staticClasses } from "@decky/ui";
import { callable, definePlugin, toaster } from "@decky/api";
import { fill, host, hostTarget, installRemotePlay, onlyOnHost, readLib, setHostSettings, setStreaming, streamsFromHost, target, testPicks } from "./remoteplay";
import { useEffect, useState } from "react";

declare const SteamClient: any;
// The TailRemote shortcut in the Steam library (a non-Steam game named "TailRemote"). Its app id
// differs on every Deck, so it's found by name once and remembered: the plugin renames it to the
// game being streamed, as Remote Play shows the game.
const SHORTCUT_KEY = "tailremote.shortcut";
let SHORTCUT = Number(localStorage.getItem(SHORTCUT_KEY)) || 0;
const findShortcut = (): number => {
  try {
    const a = ((window as any).appStore?.allApps || []).find((x: any) => x.app_type === 1073741824 && /^tailremote$/i.test(String(x.display_name || "").trim()));
    if (a && a.appid !== SHORTCUT) {
      SHORTCUT = a.appid;
      localStorage.setItem(SHORTCUT_KEY, String(a.appid));
    }
  } catch {}
  return SHORTCUT;
};
// Its game id, as Steam's running-app calls take it.
const gameId = () => String((BigInt(SHORTCUT) << 32n) | 0x02000000n);
const DRESS = "tailremote.dressed";

type Status = { page: "none" | "picker" | "viewer"; connected: boolean; steam: boolean; gameRunning?: boolean; app?: string };
type Art = { hero: string; logo: string; capsule: string; header: string; name: string; gain?: number; force?: boolean; shortcut?: boolean; target?: string; host?: string };
type Stats = { res?: string; fps?: number; mbps?: number; loss?: number; rtt?: number; decode?: number; buffer?: number; codec?: string; dropped?: number } | null;
const getStatus = callable<[], Status>("status");
const pick = callable<[boolean], boolean>("pick");
const deckMenu = callable<[boolean], void>("deck_menu");
const command = callable<[string], boolean>("command");
const playApp = callable<[string, Art], { ok: boolean; why: string; running?: string }>("play");
const getStats = callable<[], Stats>("stats");
const perfOverlay = callable<[boolean], boolean>("perf_overlay");
const keepSkin = callable<[boolean], boolean>("keep_skin");
const wakeHost = callable<[], { sent: boolean; online: boolean | null; error?: string }>("wake");
const hostSettings = callable<[string, number], { name: string; label: string; mac: string; native: Record<string, string>; dns: string; chosen: boolean; steam: boolean | null; engine?: Engine }>("host");
const setHost = callable<[string, string], { ok: boolean; why?: string }>("set_host");
const peekViewer = callable<[], any>("peek");
const PERF = "tailremote.perf";
const perfOn = () => localStorage.getItem(PERF) === "1";
const fetchB64 = callable<[string], string>("fetch_b64");
const artBackup = callable<[], { files: number; icon: string | null }>("art_backup");
const artOriginal = callable<[], Record<string, string>>("art_original");
const artDone = callable<[], void>("art_done");
const saveIcon = callable<[string, string], string>("save_icon");
const logRemote = callable<[string], void>("log");
const setGain = callable<[number], string>("set_gain");
type Limits = { fps: number; mbps: number; height: number; window?: boolean; mic?: boolean };
const streamLimits = callable<[Partial<Limits> | null], Limits>("stream_limits");
const streamSwitch = callable<["window" | "mic", boolean], Limits>("stream_switch");
const recording = callable<[boolean | null], boolean | null>("recording");
const markProblem = callable<[string], boolean>("mark_problem");
const promptGet = callable<[], any>("prompt_get");
const promptState = callable<[string, string, string], boolean>("prompt_state");
const promptAnswer = callable<[string, string, string], boolean>("prompt_answer");
const sendPads = callable<[Pad[]], boolean>("pads");
const padPlayers = callable<[string | null], string>("pad_players");
// What streams: TailRemote's viewer, or Moonlight with Sunshine on the PC.
type Engine = "tailremote" | "moonlight";
type EngineState = { engine: Engine; installed: boolean; sunshine: boolean | null; paired: boolean | null; pin: string; running: string; smooth: boolean; oled: boolean; page: string };
const engineState = callable<[Engine | null], EngineState>("engine");
const prepareStream = callable<["game" | "desktop" | "big"], { ok: boolean; why: string }>("prepare");
const moonInstall = callable<[], string>("moon_install");
const moonPair = callable<[], { ok: boolean; why?: string; pin?: string; page?: string }>("moon_pair");
const moonSmooth = callable<[boolean], boolean>("moon_smooth");
let engine: Engine = "tailremote";
// Before the library entry starts. With Moonlight that can take a while: a sleeping PC is woken first.
async function prepare(kind: "game" | "desktop" | "big"): Promise<boolean> {
  const slow = setTimeout(() => say(`Reaching ${host()}...`), 4000);
  const r = await prepareStream(kind).catch((e) => ({ ok: false, why: `Couldn't get the stream ready: ${e}` })).finally(() => clearTimeout(slow));
  if (!r.ok) {
    log(`prepare: ${r.why}`);
    say(fill(r.why).replace(/[.]$/, ""));
  }
  return r.ok;
}
const clearViewer = callable<[], boolean>("clear_viewer");
const VOL = "tailremote.volume";
const gain = () => Number(localStorage.getItem(VOL) ?? 150);
const log = (m: string) => {
  console.log("[TailRemote]", m);
  logRemote(m).catch(() => {});
};
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const say = (body: string) => toaster.toast({ title: "TailRemote", body });

// Steam's own functions, kept before we wrap them.
const apps = (window as any).SteamClient?.Apps || {};
const origRun = apps.RunGame?.bind(apps);
const origTerminate = apps.TerminateApp?.bind(apps);
const runShortcut = () => origRun?.(gameId(), "", -1, 100);
const quitShortcut = () => origTerminate?.(gameId(), false);
// Back to the running TailRemote window, as Steam's own Resume button does (RunGame on a running
// app only shows "Game already running").
const resumeShortcut = () => {
  try {
    const S = (window as any).SteamUIStore;
    const a = S?.RunningApps?.find?.((x: any) => String(x.appid) === String(SHORTCUT));
    if (!a) return log("resume: TailRemote isn't running");
    S.WindowStore?.GamepadUIMainWindowInstance?.NavigateToRunningApp?.();
    S.SetRunningApp?.(a.appid);
    (window as any).SteamClient?.Apps?.RaiseWindowForGame?.(String(a.gameid || gameId()));
  } catch (e) {
    log(`resume: ${e}`);
  }
};

// An open stream makes way for another one: disconnected (its game stays), then TailRemote quits
// and is started afresh. Its own watcher goes first, or it would quit the new stream too.
async function endStream() {
  clearInterval(watching);
  await command("exit");
  await sleep(500);
  quitShortcut();
  for (let i = 0; i < 40 && (shortcutRunning() === true || (await getStatus().catch(() => null))?.page !== "none"); i++) await sleep(300);
  await sleep(1500); // the art goes back to TailRemote's own before the next game's
}

async function connect(bigPicture: boolean) {
  const st = await getStatus();
  if (st.page === "viewer") {
    await endStream();
    st.page = "none";
  }
  if (st.page === "none" && (await clearViewer().catch(() => false))) await sleep(3500);
  if (st.page === "none") {
    if (!(await prepare(bigPicture ? "big" : "desktop"))) return;
    clearTimeout(tidying);
    for (let i = 0; undressing && i < 50; i++) await sleep(100);
    await undress("no game this time");
    runShortcut();
  } else if (shortcutRunning() === true) resumeShortcut(); // already open, maybe behind Steam's own pages
  if (!(await pick(bigPicture))) say(`TailRemote isn't answering on ${host()}`);
}

// ---------- game art, so Steam's launch screen and menu show the game ----------
async function dataUrl(url: string): Promise<string> {
  try {
    const ac = new AbortController();
    const t = setTimeout(() => ac.abort(), 5000);
    const r = await fetch(url, { signal: ac.signal }).finally(() => clearTimeout(t));
    if (!r.ok) throw new Error(String(r.status));
    const b = await r.blob();
    if (!b.size || !b.type.startsWith("image")) throw new Error("not an image");
    return await new Promise((res) => {
      const fr = new FileReader();
      fr.onload = () => res(String(fr.result));
      fr.onerror = () => res("");
      fr.readAsDataURL(b);
    });
  } catch {
    if (/^https:\/\/[a-z.]*steamstatic\.com\//.test(url)) return (await fetchB64(url).catch(() => "")) || "";
    return "";
  }
}
async function firstOf(urls: string[]) {
  for (const u of urls) {
    const d = await dataUrl(u);
    if (d) return d;
  }
  return "";
}
async function gatherArt(appid: string, name: string): Promise<Art> {
  // Prefer the pictures Steam is already showing on the game's page.
  const shown: string[] = [];
  try {
    const doc = findSP()?.document;
    for (const img of Array.from(doc?.querySelectorAll("img") || []) as any[]) if (img.src?.includes(`/${appid}/`)) shown.push(img.src);
  } catch {}
  const pickShown = (re: RegExp) => shown.filter((u) => re.test(u));
  const cdn = (f: string) => [
    `https://steamloopback.host/assets/${appid}/${f}`,
    `https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/${appid}/${f}`,
    `https://cdn.cloudflare.steamstatic.com/steam/apps/${appid}/${f}`,
  ];
  const art: Art = {
    hero: await firstOf([...pickShown(/hero/i), ...cdn("library_hero.jpg")]),
    logo: await firstOf([...pickShown(/logo/i), ...cdn("logo.png")]),
    capsule: await firstOf([...pickShown(/600x900|capsule/i), ...cdn("library_600x900.jpg")]),
    header: await firstOf([...cdn("header.jpg")]),
    name,
  };
  log(`art: ${appid} hero=${art.hero.length} logo=${art.logo.length} capsule=${art.capsule.length} header=${art.header.length}`);
  return art;
}
const split = (d: string) => {
  const m = /^data:image\/(\w+);base64,(.*)$/.exec(d);
  return m ? { ext: m[1] === "jpeg" ? "jpg" : m[1], b64: m[2] } : null;
};
const setArt = (type: number, d: string) => {
  const s = split(d);
  if (!s || !SteamClient.Apps.SetCustomArtworkForApp) return false;
  SteamClient.Apps.SetCustomArtworkForApp(SHORTCUT, s.b64, s.ext, type);
  return true;
};

// Dress the TailRemote shortcut as the game, so Steam's own launch screen and its
// Steam menu (Resume game / Exit game) show the game, as with Remote Play.
async function dress(appid: string, art: Art, iconHash: string, gameOv?: any) {
  clearTimeout(tidying); // the last stream's clean-up would undress this one
  dressedAt = Date.now();
  for (let i = 0; undressing && i < 50; i++) await sleep(100);
  try {
    let rec = JSON.parse(localStorage.getItem(DRESS) || "null");
    if (!rec) {
      const b = await artBackup();
      const ov = (window as any).appStore?.GetAppOverviewByAppID?.(SHORTCUT);
      const times: any = {};
      for (const k of TIMES) if (ov && k in ov) times[k] = ov[k];
      rec = { name: ov?.display_name || "TailRemote", icon: b.icon, times };
      log(`dress: saved the shortcut's own name "${rec.name}", ${b.files} art files, icon ${b.icon === null ? "unknown" : "saved"}`);
    }
    rec.game = appid;
    localStorage.setItem(DRESS, JSON.stringify(rec));
    if (art.name) SteamClient.Apps.SetShortcutName?.(SHORTCUT, art.name);
    const done = [
      setArt(0, art.capsule) && "capsule",
      setArt(1, art.hero) && "hero",
      setArt(2, art.logo) && "logo",
      setArt(3, art.header) && "header",
    ].filter(Boolean);
    // The game's icon: the one Steam's own library shows (GetIconURLForApp), else its
    // community icon on Steam's CDNs (the old path no longer serves some games).
    const icons: string[] = [];
    try {
      const u = (window as any).appStore?.GetIconURLForApp?.(gameOv);
      if (u) icons.push(u);
    } catch {}
    if (iconHash)
      for (const h of ["shared.fastly.steamstatic.com/community_assets/images", "shared.cloudflare.steamstatic.com/community_assets/images", "cdn.cloudflare.steamstatic.com/steamcommunity/public/images"])
        icons.push(`https://${h}/apps/${appid}/${iconHash}.jpg`);
    let icon = "";
    for (const u of icons) {
      icon = await dataUrl(u);
      if (split(icon)) {
        log(`dress: icon from ${u.split("/").slice(2, 3)[0]}`);
        break;
      }
    }
    if (icons.length) {
      // The Steam menu draws the shortcut's icon from its overview; swap that in memory,
      // and set the shortcut's icon file too when its own can be put back.
      const sc = (window as any).appStore?.GetAppOverviewByAppID?.(SHORTCUT);
      const ic = split(icon);
      if (!ic) log(`dress: icon download failed (${icons.join(" ")})`);
      if (ic) dressedIcon = ic.b64;
      if (sc && ic) {
        if (!saved) saved = { icon_data: sc.icon_data, icon_data_format: sc.icon_data_format, icon_hash: sc.icon_hash };
        try {
          sc.icon_data = ic.b64;
          sc.icon_data_format = ic.ext;
          keepIcon(ic);
          done.push("menu icon");
        } catch (e) {
          log(`dress: menu icon ${e}`);
        }
      }
      if (iconHash && rec.icon !== null && SteamClient.Apps.SetShortcutIcon) {
        const p = await saveIcon(appid, iconHash).catch(() => "");
        if (p) {
          SteamClient.Apps.SetShortcutIcon(SHORTCUT, p);
          try {
            SteamClient.Apps.RequestIconDataForApp?.(SHORTCUT);
          } catch {}
          done.push("icon file");
        }
      } else log(`dress: shortcut icon file left alone (own icon ${rec.icon === null ? "unknown" : "saved"})`);
    }
    log(`dress: shortcut now shows ${art.name || appid} (${done.join(", ") || "name only"})`);
  } catch (e) {
    log(`dress: failed ${e}`);
  }
}
let dressedIcon = ""; // the game icon put on the shortcut while dressed
let saved: any = null; // the shortcut's icon fields in Steam's memory, while dressed
// Steam refreshes the shortcut's overview (and its icon) after the rename and art changes,
// which put TailRemote's icon back: keep the game's icon in place while dressed.
let iconTimer = 0;
function keepIcon(ic: { b64: string; ext: string } | null) {
  clearInterval(iconTimer);
  iconTimer = 0;
  if (!ic) return;
  let fixes = 0;
  iconTimer = setInterval(() => {
    try {
      const sc = (window as any).appStore?.GetAppOverviewByAppID?.(SHORTCUT);
      if (sc && sc.icon_data !== ic.b64) {
        sc.icon_data = ic.b64;
        sc.icon_data_format = ic.ext;
        if (++fixes <= 3 || fixes % 20 === 0) log(`icon: Steam reset the shortcut's icon, set the game's again (${fixes})`);
      }
    } catch {}
  }, 500) as unknown as number;
}
// Steam's Recent games shelf sorts by these times: put the game first again, and TailRemote back where it was.
const TIMES = ["rt_recent_activity_time", "rt_last_time_played", "rt_last_time_locally_played"];
function bumpRecent(appid: string, prev: any) {
  try {
    const s = (window as any).appStore;
    const g = s?.GetAppOverviewByAppID?.(Number(appid));
    const sc = s?.GetAppOverviewByAppID?.(SHORTCUT);
    const now = Math.floor(Date.now() / 1000);
    for (const k of TIMES) {
      if (g && k in g) g[k] = now;
      if (sc && prev && k in prev) sc[k] = prev[k];
    }
    log(`recent: ${appid} marked as just played${g ? "" : " (overview not found)"}`);
  } catch (e) {
    log(`recent: ${e}`);
  }
}
// Back to the game's own page, as Remote Play does, before TailRemote's art comes back.
function backToGame() {
  try {
    const rec = JSON.parse(localStorage.getItem(DRESS) || "null");
    if (!rec?.game) return;
    // Steam opens TailRemote's own page when the shortcut closes; step back past it to the
    // game's page instead of adding another, so one Back leaves the game as usual.
    setTimeout(() => {
      try {
        const h = (window as any).SteamUIStore?.WindowStore?.GamepadUIMainWindowInstance?.m_history;
        const cur = h?.location?.pathname || "";
        if (cur.endsWith(`/library/app/${rec.game}`)) log(`exit: already on ${rec.game}'s page`);
        else if (cur.endsWith(`/library/app/${SHORTCUT}`) && (h?.goBack || Navigation.NavigateBack)) {
          h?.goBack ? h.goBack() : Navigation.NavigateBack();
          log(`exit: stepped back from TailRemote's page to ${rec.game}'s`);
        } else {
          Navigation.Navigate(`/library/app/${rec.game}`);
          log(`exit: opened ${rec.game}'s page (was on ${cur || "unknown"})`);
        }
      } catch (e) {
        log(`exit: navigate ${e}`);
      }
    }, 700);
  } catch (e) {
    log(`exit: navigate ${e}`);
  }
}
let undressing = false;
async function undress(why: string) {
  const rec = JSON.parse(localStorage.getItem(DRESS) || "null");
  if (!rec || undressing) return;
  undressing = true;
  try {
    log(`undress: ${why}`);
    SteamClient.Apps.SetShortcutName?.(SHORTCUT, rec.name);
    const orig = await artOriginal().catch(() => ({}) as Record<string, string>);
    for (const t of [0, 1, 2, 3]) {
      const d = (orig as any)[String(t)];
      if (d) setArt(t, d);
      else SteamClient.Apps.ClearCustomArtworkForApp?.(SHORTCUT, t);
    }
    if (rec.icon !== null && rec.icon !== undefined) SteamClient.Apps.SetShortcutIcon?.(SHORTCUT, rec.icon);
    keepIcon(null);
    const sc = (window as any).appStore?.GetAppOverviewByAppID?.(SHORTCUT);
    if (sc && saved) Object.assign(sc, saved);
    saved = null;
    if (rec.game) bumpRecent(rec.game, rec.times);
    localStorage.removeItem(DRESS);
    await artDone();
    log(`undress: shortcut is "${rec.name}" again`);
  } catch (e) {
    log(`undress: failed ${e}`);
  } finally {
    undressing = false;
  }
}
// Undress once the shortcut has stopped for good: not when another game has just been put on it.
let tidying = 0;
let dressedAt = 0;
function undressLater(why: string, ms: number) {
  clearTimeout(tidying);
  tidying = setTimeout(() => {
    if (shortcutRunning() === true) return; // its own end comes
    if (Date.now() - dressedAt < 6000) undressLater(why, 3000); // about to start
    else void undress(why);
  }, ms) as unknown as number;
}
const shortcutRunning = () => {
  try {
    const r = (window as any).SteamUIStore?.RunningApps;
    return Array.isArray(r) ? r.some((a: any) => a?.appid === SHORTCUT) : null;
  } catch {
    return null;
  }
};

// ---------- Steam's launch questions on the PC, in the Deck's own Remote Play dialogs ----------
// the PC's Steam stops a launch for a EULA or a launch option: the host sends the details,
// the Deck shows Steam's own streaming dialog (streamingStore, as Remote Play does), and the
// answer Steam's dialog would send to the streaming host is caught and sent to the PC instead.
const TR_VERSION = "1.25.0";
const SWRAP = ["AcceptStreamingEULA", "StreamingSetLaunchOption", "StreamingContinueStreamGame", "CancelStreamGame", "StreamingCancelStreamGame", "StreamingSetCloudConflictResolution"];
// the PC's cloud-save times from Steam's action details: any number field named like local/remote time.
function cloudTimes(d: any): { local: number; remote: number } | null {
  let local = 0,
    remote = 0;
  const walk = (o: any, depth: number) => {
    if (!o || typeof o !== "object" || depth > 4) return;
    for (const k of Object.keys(o)) {
      const v = o[k];
      if (typeof v === "number" && v > 1e9) {
        const t = v > 1e12 ? Math.round(v / 1000) : v;
        if (/remote|cloud|server/i.test(k)) remote = remote || t;
        else if (/local|client/i.test(k)) local = local || t;
      } else if (typeof v === "object") walk(v, depth + 1);
    }
  };
  walk(d, 0);
  return local && remote ? { local, remote } : null;
}
let promptUndo: (() => void) | null = null;
let promptClose: (() => void) | null = null; // closes a dialog still open when its launch ends
let promptKey = "";
function dialogText(): string {
  try {
    const W = (window as any).SteamUIStore?.WindowStore;
    for (const w of [W?.ActiveWindowInstance, W?.GamepadUIMainWindowInstance]) {
      const d = w?.BrowserWindow?.document;
      const m = Array.from(d?.querySelectorAll?.(".ModalPosition, [class*=ModalPosition], [class*=ModalDialog], [role=dialog]") || []).filter((e: any) => e.getClientRects().length) as any[];
      if (m.length) return String(m[m.length - 1].innerText || "").slice(0, 300);
    }
    return "";
  } catch {
    return "";
  }
}
// Steam's own words, in the Deck's language ("Select Launch Option (%1$s)", "Play %1$s").
function steamText(token: string, arg = ""): string {
  try {
    const v = (window as any).LocalizationManager?.m_mapTokens?.get?.(token.replace(/^#/, ""));
    if (typeof v === "string") return v.replace(/%1\$s/g, arg);
  } catch {}
  return token.startsWith("#") ? "" : token;
}
// Steam's launch-option question for a streamed game. Steam's hidden streaming call for it shows
// nothing, so the Deck draws the same dialog Steam uses for its own launch options.
function LaunchOptionModal(props: { name: string; options: any[]; onPick: (n: number) => void; onCancel: () => void; closeModal?: () => void }) {
  const opts = props.options.map((o: any, i: number) => {
    const n = Number(o.nIndex ?? i);
    const label = steamText(String(o.strDescription || ""), String(o.strGameName || props.name)) || String(o.strGameName || `Option ${n + 1}`);
    return { n, label };
  });
  return (
    <ModalRoot onCancel={() => (props.onCancel(), props.closeModal?.())}>
      <DialogHeader>{steamText("#LaunchOptionsDialog_SelectHeader", props.name) || `Select Launch Option (${props.name})`}</DialogHeader>
      <DialogBody>
        <div style={{ marginBottom: "16px" }}>{steamText("#LaunchOptionsDialog_MakeSelection", props.name) || `Make a selection to launch ${props.name}`}</div>
        <Focusable style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
          {opts.map((o) => (
            <DialogButton key={o.n} onClick={() => (props.onPick(o.n), props.closeModal?.())}>
              {o.label}
            </DialogButton>
          ))}
        </Focusable>
      </DialogBody>
    </ModalRoot>
  );
}
async function showPrompt(p: any, test = false) {
  const key = String(p.key || "test");
  const appid = Number(p.appid);
  const ss = (window as any).streamingStore;
  const S = (window as any).SteamClient?.Streaming;
  promptUndo?.();
  promptKey = key;
  const fail = async (why: string) => {
    log(`prompt: Deck dialog failed (${why}); @HOST's screen instead`);
    promptUndo?.();
    if (!test) await promptState(key, "failed", why).catch(() => false);
    if (!test) resumeShortcut();
  };
  if (!ss || !S) return fail("no streamingStore");
  const orig: Record<string, any> = {};
  let done = false;
  let accepted = 0;
  let timer: any = 0;
  let modalClose: (() => void) | null = null; // the Deck's own dialog, when Steam's can't be shown
  const undo = () => {
    clearTimeout(timer);
    for (const n of SWRAP) {
      if (n in orig) S[n] = orig[n];
    }
    if (promptUndo === undo) promptUndo = null;
  };
  promptUndo = undo;
  promptClose = () => {
    promptClose = null;
    if (done) return;
    done = true; // the launch is over: answer nothing, only take the dialog off the screen
    if (modalClose) {
      modalClose();
      log(`prompt: ${p.request} dialog closed, the launch ended`);
      setTimeout(undo, 1500);
      return;
    }
    try {
      const d = findSP()?.document;
      const dlg = Array.from(d?.querySelectorAll?.("[role=dialog], [class*=ModalPosition]") || []).filter((e: any) => e.getClientRects().length).pop() as any;
      // Steam draws its dialog buttons as plain elements: the innermost one that reads "Cancel".
      const btn = Array.from(dlg?.querySelectorAll?.("*") || [])
        .filter((b: any) => /^cancel$/i.test(String(b.innerText || "").trim()))
        .pop() as any;
      btn?.click?.();
      log(`prompt: ${p.request} dialog closed, the launch ended`);
    } catch (e) {
      log(`prompt: close ${e}`);
    }
    setTimeout(undo, 1500);
  };
  const finish = async (kind: string, value = "") => {
    if (done) return;
    done = true;
    undo();
    log(`prompt: ${p.request} answered on the Deck: ${kind} ${value}`);
    if (test) {
      (window as any).__trPromptTest = { kind, value, at: Date.now() };
      return;
    }
    const ok = await promptAnswer(key, kind, String(value)).catch(() => false);
    if (!ok) log("prompt: answer not sent; @HOST's screen instead");
    if (kind !== "cancel") resumeShortcut(); // back to TailRemote's launch screen
  };
  for (const n of SWRAP) orig[n] = S[n];
  S.AcceptStreamingEULA = (...a: any[]) => {
    accepted++;
    log(`prompt: EULA accepted on the Deck ${JSON.stringify(a).slice(0, 120)}`);
    clearTimeout(timer);
    timer = setTimeout(() => finish("eula"), 2500); // Steam may not send Continue after the last EULA
  };
  S.StreamingSetLaunchOption = (n: any) => finish("option", String(Number(n) || 0));
  S.StreamingSetCloudConflictResolution = (_a: any, keepLocal: any) => finish("cloud", keepLocal ? "KeepLocal" : "KeepRemote");
  S.StreamingContinueStreamGame = () => finish(p.request === "ShowEula" ? "eula" : "continue", p.request === "ShowEula" ? "" : String(p.request));
  S.CancelStreamGame = () => finish("cancel");
  S.StreamingCancelStreamGame = () => finish("cancel");
  setTimeout(() => {
    if (!done && promptUndo === undo) {
      log("prompt: no answer in 15 min; dialog wrappers removed");
      modalClose?.();
      undo();
    }
  }, 15 * 60 * 1000);
  try {
    Navigation.Navigate(`/library/app/${appid}`); // Steam's UI over the stream, on the game's page as with Remote Play
    await sleep(500);
    if (p.request === "ShowEula") {
      if (typeof ss.StreamingShowEula !== "function") return fail("no StreamingShowEula");
      ss.StreamingShowEula(appid);
    } else if (p.request === "ShowLaunchOption") {
      const opts = Array.isArray(p.options) ? p.options : [];
      if (!opts.length) return fail("no launch options from @HOST");
      const name = (window as any).appStore?.GetAppOverviewByAppID?.(appid)?.display_name || "";
      const m = showModal(<LaunchOptionModal name={name} options={opts} onPick={(n) => finish("option", String(n))} onCancel={() => finish("cancel")} />);
      modalClose = () => m?.Close?.();
    } else if (p.request === "SynchronizingCloud") {
      // Steam's "Cloud Conflict" streaming dialog: keep the PC's local files (local) or Steam Cloud's (remote).
      if (typeof ss.StreamingShowCloudConflict !== "function") return fail("no StreamingShowCloudConflict");
      const t = cloudTimes(p.details) || (test ? { local: Math.floor(Date.now() / 1000) - 3600, remote: Math.floor(Date.now() / 1000) } : null);
      if (!t) return fail(`no cloud times in details ${JSON.stringify(p.details || null).slice(0, 200)}`);
      log(`prompt: cloud conflict local ${t.local} remote ${t.remote}`);
      ss.StreamingShowCloudConflict(appid, appid, host(), t.local, t.remote);
    } else return fail(`unsupported ${p.request}`);
    await sleep(900);
    const txt = dialogText();
    log(`prompt: ${p.request} shown on the Deck${txt ? `: ${txt.replace(/\s+/g, " ").slice(0, 120)}` : " (no dialog text found)"}`);
    if (!test) await promptState(key, "shown", txt.slice(0, 120)).catch(() => false);
  } catch (e) {
    return fail(String(e));
  }
}
async function promptWatch(stop: () => boolean) {
  while (!stop()) {
    try {
      const p = await promptGet();
      if (p && p.key && p.key !== promptKey) await showPrompt(p);
    } catch {}
    await sleep(500);
  }
  promptClose?.();
  promptKey = "";
}

// ---------- Remote Play style launch ----------
let watching = 0;
let userExitAt = 0; // Exit game pressed on the Deck: the stream ending then isn't news
let busy = 0;
let launches = 0;
async function play(appid: string) {
  if (Date.now() - busy < 8000) {
    log(`play: ${appid} already starting`);
    return;
  }
  if (!SHORTCUT && !findShortcut()) {
    log("play: no TailRemote shortcut in the library");
    say("Open TailRemote in the quick menu and press Set up first");
    return;
  }
  busy = Date.now();
  const mine = ++launches;
  setStreaming(true);
  try {
    const ov = (window as any).appStore?.GetAppOverviewByAppID?.(Number(appid));
    const name = ov?.display_name || "";
    log(`play: ${appid} "${name}" requested`);
    const st = await getStatus();
    log(`play: TailRemote state ${st.page}`);
    if (st.page === "viewer") {
      if (st.connected && st.gameRunning && String(st.app || "") === String(appid) && shortcutRunning() === true) {
        log(`play: ${appid} is already streaming, back to it`);
        resumeShortcut();
        return;
      }
      await endStream();
      st.page = "none";
    }
    if (st.page === "picker") {
      // Left open on its list: started afresh, so it comes to the front as this game.
      await endStream();
      st.page = "none";
    }
    if (st.page === "none" && (await clearViewer().catch(() => false))) await sleep(3500);
    busy = Infinity; // waking the PC can take minutes: a second press doesn't start another
    if (st.page === "none" && !(await prepare("game"))) {
      setStreaming(false);
      return;
    }
    busy = Date.now();
    const art = await gatherArt(appid, name);
    art.shortcut = ov?.app_type === 1073741824;
    art.target = hostTarget(appid) || "";
    art.host = host();
    if (art.target) log(`play: ${appid} is @HOST's non-Steam game ${art.target}`);
    if (st.page === "none") await dress(appid, art, ov?.icon_hash || "", ov);
    if (st.page === "none") {
      await sleep(400); // let Steam pick up the art before its launch screen
      runShortcut();
      log("play: started the TailRemote shortcut");
    }
    let playing = true;
    void promptWatch(() => !playing);
    let r = await playApp(appid, { ...art, gain: gain() }).finally(() => (playing = false));
    if (!r.ok && r.why === "busy") {
      const other = (window as any).appStore?.GetAppOverviewByAppID?.(Number(r.running))?.display_name || "another game";
      log(`play: @HOST is running ${r.running} (${other}); asking`);
      Navigation.Navigate(`/library/app/${appid}`); // Steam's UI over TailRemote, on the game's page, as with Remote Play
      await sleep(400);
      const go = await new Promise<boolean>((res) => {
        showModal(
          <ConfirmModal
            strTitle={`Launch ${name || "game"}`}
            strDescription={`${host()} is currently running ${other}. Warning: closing a game may result in losing unsaved data.`}
            strOKButtonText={`Close ${other} and launch ${name || "this game"}`}
            strCancelButtonText="Cancel"
            onOK={() => res(true)}
            onCancel={() => res(false)}
          />,
        );
      });
      log(`play: ${go ? "close and launch" : "cancelled"} chosen`);
      if (!go) {
        await command("exit");
        quitShortcut();
        return;
      }
      if (shortcutRunning() === true) resumeShortcut(); // back to TailRemote's launch screen
      else {
        // The stream was closed while the question was open.
        if (!(await prepare("game"))) {
          setStreaming(false);
          return;
        }
        await dress(appid, art, ov?.icon_hash || "", ov);
        await sleep(400);
        runShortcut();
        log("play: started the TailRemote shortcut again");
      }
      playing = true;
      void promptWatch(() => !playing);
      r = await playApp(appid, { ...art, gain: gain(), force: true }).finally(() => (playing = false));
    }
    log(`play: ${appid} ${r.ok ? "running" : "failed"}: ${r.why}`);
    if (r.why === "left") {
      // Disconnected or exited while it was starting; a newer launch looks after itself.
      if (mine !== launches) return;
      setStreaming(false);
      if ((await getStatus().catch(() => null))?.page === "picker") quitShortcut();
      backToGame();
      return;
    }
    if (!r.ok) setStreaming(false);
    if (!r.ok && r.why === "cancelled") {
      log("play: launch cancelled in Steam's dialog");
      quitShortcut();
      return;
    }
    if (!r.ok) {
      setTimeout(() => quitShortcut(), 1500);
      say(r.why.startsWith("@HOST is asleep") ? `Couldn't wake ${host()}` : r.why.startsWith("launch failed") ? `${host()} couldn't start ${name || "the game"}` : /[.]$|never started|in time/.test(r.why) ? fill(r.why).replace(/[.]$/, "") : `Couldn't start ${name || "the game"} on ${host()}`);
      return;
    }
    clearInterval(watching);
    let streamed = false;
    let missed = 0;
    const runningAt = Date.now();
    watching = setInterval(async () => {
      const s = await getStatus().catch(() => null);
      if (!s) return;
      if (s.page === "viewer") {
        streamed = true;
        missed = 0;
        keepSkin(perfOn()).catch(() => {});
      }
      // No answer from the stream's browser isn't its end (the Deck woke up, or is very busy):
      // while Steam still runs it, wait for it, up to a minute.
      else if (streamed && s.page === "none" && shortcutRunning() === true && ++missed < 20) {
        if (missed === 1) log("play: the stream's browser doesn't answer, waiting for it");
      }
      else if (streamed) {
        clearInterval(watching);
        log(`play: stream ended (${s.page}), returning to the library`);
        setStreaming(false);
        if (Date.now() - runningAt < 20000 && Date.now() - userExitAt > 30000) say(`${name || "The game"} closed on ${host()} right after it started`);
        if (s.page === "picker") quitShortcut();
        backToGame();
        undressLater("stream ended", 4000);
      }
    }, 3000) as unknown as number;
  } catch (e) {
    log(`play: error ${e}`);
  } finally {
    if (mine === launches) busy = 0;
  }
}

// Steam's launch and exit go through SteamClient.Apps; take over both for TailRemote games.
// Steam's exit and app lifetime, for the TailRemote shortcut while it streams a game.
function installHooks(): () => void {
  const a = (window as any).SteamClient?.Apps;
  if (!a?.TerminateApp) {
    log("hooks: SteamClient.Apps missing; Exit game not taken over");
    return () => {};
  }
  const term = a.TerminateApp;
  // "Exit game" in the Steam menu: close the game on the PC too, as Remote Play does.
  a.TerminateApp = function (gid: any, ...rest: any[]) {
    try {
      const id = String(gid);
      if (id === gameId() || id === String(SHORTCUT)) {
        const game = !!localStorage.getItem(DRESS);
        userExitAt = Date.now();
        log(`hooks: Exit game pressed, ${game ? "closing the game on" : "leaving"} @HOST`);
        command(game ? "closeGame" : "leave")
          .catch(() => false)
          .then((ok) => log(`hooks: @HOST close ${ok ? "sent" : "not sent"}`))
          .finally(() => setTimeout(() => term.call(this, gid, ...rest), 1200));
        return;
      }
    } catch (e) {
      log(`hooks: TerminateApp error ${e}`);
    }
    return term.call(this, gid, ...rest);
  };
  let reg: any = null;
  try {
    reg = SteamClient.GameSessions?.RegisterForAppLifetimeNotifications?.((e: any) => {
      if (e?.unAppID === SHORTCUT && !e.bRunning) {
        log("hooks: TailRemote shortcut stopped");
        setStreaming(false);
        clearInterval(watching);
        backToGame();
        undressLater("shortcut stopped", 2500);
      }
    });
  } catch (e) {
    log(`hooks: lifetime watch failed ${e}`);
  }
  log("hooks: Exit game hook installed");
  return () => {
    a.TerminateApp = term;
    try {
      reg?.unregister?.();
    } catch {}
  };
}

// The host PC: its Tailscale name and its Wake-on-LAN address (both learned when left blank).
// ---------- first set-up ----------
type Setup = { launcher: boolean; chrome: boolean; running: string; exe: string; icon: string };
const setupState = callable<[], Setup>("setup_state");
const setupRun = callable<[], string>("setup_run");
const setupArt = callable<[], Record<string, string>>("setup_art");

// The TailRemote entry in the library, made through Steam itself: no restart needed.
async function addShortcut(exe: string, icon: string) {
  if (findShortcut()) return SHORTCUT;
  const A = SteamClient.Apps;
  const id = Number(await A.AddShortcut("TailRemote", `"${exe}"`, "", "")) >>> 0;
  if (!id) throw new Error("Steam didn't add the library entry");
  await sleep(1500); // Steam fills the new entry in first
  A.SetShortcutName?.(id, "TailRemote");
  A.SetShortcutExe?.(id, `"${exe}"`);
  A.SetShortcutStartDir?.(id, `"${exe.replace(/[^/]*$/, "")}"`);
  A.SetShortcutIcon?.(id, icon);
  SHORTCUT = id;
  localStorage.setItem(SHORTCUT_KEY, String(id));
  const art = await setupArt().catch(() => ({}) as Record<string, string>);
  (["grid_p", "hero", "logo", "grid_wide"] as const).forEach((k, type) => art[k] && A.SetCustomArtworkForApp?.(id, art[k], "png", type));
  log(`setup: added TailRemote to the library (${id})`);
  return id;
}
const inLibrary = () => {
  const id = findShortcut();
  return !!id && !!(window as any).appStore?.GetAppOverviewByAppID?.(id);
};

function FirstSetup({ onReady }: { onReady: (ready: boolean) => void }) {
  const [s, setS] = useState<Setup | null>(null);
  const [added, setAdded] = useState(inLibrary());
  const [busy, setBusy] = useState(false);
  const [why, setWhy] = useState("");
  const look = () => setupState().then(setS).catch(() => {});
  useEffect(() => {
    void look();
  }, []);
  useEffect(() => {
    if (!busy && !s?.running) return;
    const t = setInterval(look, 2000);
    return () => clearInterval(t);
  }, [busy, !!s?.running]);
  const ready = !s || (s.launcher && s.chrome && added && !busy && !s.running);
  useEffect(() => onReady(ready), [ready]);
  if (!s || ready) return null;
  const run = async () => {
    setBusy(true);
    setWhy("");
    try {
      const bad = await setupRun();
      if (bad) return setWhy(bad);
      await addShortcut(s.exe, s.icon);
      setAdded(true);
      say("TailRemote is ready");
    } catch (e) {
      log(`setup: ${e}`);
      setWhy(`The library entry couldn't be added: ${e}`);
    } finally {
      await look();
      setBusy(false);
    }
  };
  const working = busy || !!s.running;
  return (
    <PanelSection title="Set up">
      <PanelSectionRow>
        <ButtonItem
          layout="below"
          disabled={working}
          onClick={run}
          description={why || (working ? "You can close this menu; it carries on." : `Adds TailRemote to your library${s.chrome ? "" : " and installs Google Chrome from Flathub, which shows the stream"}`)}
        >
          {working ? `${s.running || "Setting up"}...` : why ? "Try again" : "Set up TailRemote"}
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
}

// ---------- the PC ----------
type Found = { dns: string; name: string; platform: string; steam: boolean; controller: boolean; mine: boolean; helper?: boolean; code?: boolean; ip?: string; port?: number };
type Search = { problem: "" | "missing" | "login" | "stopped"; hosts: Found[]; dns: string; name: string; label: string };
const findHosts = callable<[], Search>("find_hosts");
const chooseHost = callable<[string], { ok: boolean; why?: string; code?: boolean; ip?: string; port?: number }>("use_host");
const useDirect = callable<[string, string, number], { ok: boolean; why?: string }>("use_direct");
const screenMode = callable<[string | null], string>("screen_mode");
const SCREENS = [
  { data: "same", label: "As it is" },
  { data: "match", label: "Match this Deck (1280x800)" },
  { data: "virtual", label: "An extra screen for the Deck" },
];
const PROBLEM = {
  missing: "No PC found. Tailscale isn't installed on this Deck: it connects the Deck and your PC from anywhere (the plugin's page has the steps). At home it works without: turn on Direct Network in TailRemote on the PC.",
  login: "Tailscale isn't signed in on this Deck. Sign in with the same account as on your PC.",
  stopped: "Tailscale is off on this Deck. Turn it on to reach your PC.",
};

const useCode = async (code: string, ip: string, port: number) => {
  const r = await useDirect(code, ip, port).catch(() => null);
  say(r?.ok ? "Connected to it. Its code is remembered" : r?.why || "Couldn't save");
  return !!r?.ok;
};

function HostSettings({ onHost }: { onHost: () => void }) {
  const [found, setFound] = useState<Search | null>(null);
  const [looking, setLooking] = useState(false);
  const [direct, setDirect] = useState<{ name: string; ip: string; port: number } | null>(null);
  const [code, setCode] = useState("");
  const load = () =>
    hostSettings(readLib().name || "", findShortcut())
      .then((x) => {
        setHostSettings(x);
        onHost();
      })
      .catch(() => {});
  const look = async () => {
    setLooking(true);
    setFound(await findHosts().catch(() => null));
    setLooking(false);
    await load();
  };
  useEffect(() => {
    void load().then(look);
  }, []);
  const withCode = async () => {
    if (!direct || !(await useCode(code, direct.ip, direct.port))) return;
    setDirect(null);
    setCode("");
    await look();
  };
  const hosts = found?.hosts || [];
  const now = hosts.find((x) => x.dns === found?.dns);
  const text = looking
    ? "Looking for your PC..."
    : found?.problem
      ? PROBLEM[found.problem]
      : now
        ? now.steam
          ? now.controller
            ? "Ready to stream games"
            : now.platform === "windows"
              ? "Ready to stream games. For controllers, install the ViGEmBus driver on the PC: run the helper's installer again"
              : "Ready to stream games. For controllers, run the helper's installer again on the PC"
          : !now.helper
            ? now.platform === "macos"
              ? "Streams its desktop"
              : "Streams its desktop. For games and controllers, install the TailRemote Deck Helper on the PC: one line, on the plugin's page"
            : "Streams its desktop. Steam isn't installed there"
        : found?.name
          ? `${found.label || found.name} isn't answering: it's off, asleep or TailRemote isn't running there`
          : hosts.length
            ? "Choose your PC"
            : "No PC with TailRemote found. Install TailRemote on it, and sign in to the same Tailscale account there. You can also enter it by hand, under Advanced";
  return (
    <PanelSection title="Your PC">
      {hosts.length > 0 && (
        <PanelSectionRow>
          <DropdownItem
            label="PC"
            strDefaultLabel="Choose..."
            rgOptions={hosts.map((x) => ({ data: x.dns, label: x.name + (x.code ? " (this network, needs its code)" : x.steam ? "" : " (desktop only)") }))}
            selectedOption={found?.dns}
            onChange={async (o: any) => {
              const r = await chooseHost(o.data).catch(() => null);
              if (r?.code) {
                setDirect({ name: hosts.find((x) => x.dns === o.data)?.name || "the PC", ip: r.ip || "", port: r.port || 0 });
                return;
              }
              setDirect(null);
              if (!r?.ok) say(r?.why || "Couldn't save");
              await look();
            }}
          />
        </PanelSectionRow>
      )}
      {direct && (
        <>
          <PanelSectionRow>
            <TextField label={`Code of ${direct.name}`} description="TailRemote shows it on the PC, under Direct Network" value={code} onChange={(e: any) => setCode(e.target.value)} />
          </PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem layout="below" disabled={!code} onClick={withCode}>Connect to it</ButtonItem>
          </PanelSectionRow>
        </>
      )}
      <PanelSectionRow>
        <Field focusable description={text} />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" disabled={looking} onClick={look}>Look again</ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
}

function ByHand({ onSaved }: { onSaved: () => void }) {
  const [h, setH] = useState<{ name: string; mac: string } | null>(null);
  const [ip, setIp] = useState("");
  const [code, setCode] = useState("");
  useEffect(() => {
    hostSettings(readLib().name || "", findShortcut()).then((x) => setH({ name: x.name, mac: x.mac })).catch(() => {});
  }, []);
  if (!h) return null;
  const save = async () => {
    const r = await setHost(h.name, h.mac).catch(() => null);
    say(r?.ok ? "Saved" : r?.why || "Couldn't save");
    if (r?.ok) onSaved();
  };
  return (
    <>
      <PanelSectionRow>
        <TextField label="Tailscale name" value={h.name} onChange={(e: any) => setH({ ...h, name: e.target.value })} />
      </PanelSectionRow>
      <PanelSectionRow>
        <TextField label="Wake-on-LAN address (blank: learned)" value={h.mac} onChange={(e: any) => setH({ ...h, mac: e.target.value })} />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" onClick={save}>Save</ButtonItem>
      </PanelSectionRow>
      <PanelSectionRow>
        <TextField label="Without Tailscale: the PC's address" description="Or the whole link TailRemote shows under Direct Network, as the code" value={ip} onChange={(e: any) => setIp(e.target.value)} />
      </PanelSectionRow>
      <PanelSectionRow>
        <TextField label="Its code" value={code} onChange={(e: any) => setCode(e.target.value)} />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" disabled={!code} onClick={async () => (await useCode(code, ip, 0)) && onSaved()}>Connect without Tailscale</ButtonItem>
      </PanelSectionRow>
    </>
  );
}

const ENGINES = [
  { data: "tailremote", label: "TailRemote" },
  { data: "moonlight", label: "Moonlight (Sunshine on the PC)" },
];
function StreamWith({ streaming, onEngine }: { streaming: boolean; onEngine: (e: Engine) => void }) {
  const [s, setS] = useState<EngineState | null>(null);
  const [busy, setBusy] = useState(false);
  const [why, setWhy] = useState("");
  const look = (to: Engine | null = null) =>
    engineState(to)
      .then((x) => {
        engine = x.engine;
        setS(x);
        onEngine(x.engine);
      })
      .catch((e) => log(`engine: ${e}`));
  useEffect(() => {
    void look();
  }, []);
  const moon = s?.engine === "moonlight";
  const waiting = !!moon && (!s.installed || !s.sunshine || !s.paired);
  useEffect(() => {
    if (!waiting) return;
    const t = setInterval(look, 4000);
    return () => clearInterval(t);
  }, [waiting]);
  if (!s) return null;
  const install = async () => {
    setBusy(true);
    setWhy(await moonInstall().catch((e) => `Moonlight couldn't be installed: ${e}`));
    setBusy(false);
    await look();
  };
  const pair = async () => {
    const r = await moonPair().catch(() => null);
    if (!r?.ok) return say(fill(r?.why || "Couldn't start the pairing").replace(/[.]$/, ""));
    setS({ ...s, pin: r.pin || "", page: r.page || s.page });
    if (shortcutRunning() !== true) runShortcut(); // Moonlight's own pairing screen, with the same PIN
  };
  const text = !s.installed
    ? "Moonlight isn't on this Deck yet"
    : !s.sunshine
      ? `Sunshine isn't answering on ${host()}`
      : s.pin
        ? `Enter the PIN ${s.pin} on ${host()}: open ${s.page} there and sign in to Sunshine`
        : s.paired === false
          ? `Sunshine on ${host()} doesn't know this Deck yet`
          : "Ready. Games start through the helper on the PC, as before";
  return (
    <PanelSection title="Streaming with">
      <PanelSectionRow>
        <DropdownItem label="Program" disabled={streaming || busy} rgOptions={ENGINES} selectedOption={s.engine} onChange={(o: any) => void look(o.data)} />
      </PanelSectionRow>
      {moon && (
        <PanelSectionRow>
          <Field focusable description={why || text} />
        </PanelSectionRow>
      )}
      {moon && !s.installed && (
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy || !!s.running} onClick={install} description="From Flathub. You can close this menu; it carries on">
            {busy || s.running ? "Installing Moonlight..." : "Install Moonlight"}
          </ButtonItem>
        </PanelSectionRow>
      )}
      {moon && s.installed && s.sunshine && s.paired === false && (
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={pair}>{`Pair with ${host()}`}</ButtonItem>
        </PanelSectionRow>
      )}
      {moon && (
        <PanelSectionRow>
          <ToggleField
            label="Even picture"
            description="V-Sync and frame pacing: smoother, with a little more delay. From the next stream on"
            checked={s.smooth}
            onChange={(on: boolean) => {
              setS({ ...s, smooth: on });
              moonSmooth(on).catch(() => say("Couldn't save the stream setting"));
            }}
          />
        </PanelSectionRow>
      )}
    </PanelSection>
  );
}

const auto = (unit: string, ...n: number[]) => [{ data: 0, label: "Automatic" }, ...n.map((d) => ({ data: d, label: `${d}${unit}` }))];
const FPS = auto(" FPS", 60, 30);
const MOON_FPS = auto(" FPS", 90, 60, 30);
const BANDWIDTH = auto(" Mb/s", 50, 30, 20, 15, 10, 5, 3);
const RESOLUTION = [{ data: 0, label: "Automatic" }, ...[["2560x1440", 1440], ["1920x1080", 1080], ["1280x800", 800], ["1280x720", 720], ["960x540", 540], ["640x360", 360]].map(([label, data]) => ({ data: data as number, label: label as string }))];

function Picture({ streaming, moon }: { streaming: boolean; moon: boolean }) {
  const [v, setV] = useState<Limits | null>(null);
  const [screen, setScreen] = useState("same");
  const [perf, setPerf] = useState(perfOn());
  useEffect(() => {
    streamLimits(null).then(setV).catch(() => {});
    screenMode(null).then(setScreen).catch(() => {});
  }, []);
  if (!v) return null;
  const row = (key: keyof Limits, label: string, options: { data: number; label: string }[], description?: string) => (
    <PanelSectionRow>
      <DropdownItem
        label={label}
        description={description}
        rgOptions={options}
        selectedOption={v[key]}
        onChange={(o: any) => {
          setV({ ...v, [key]: o.data });
          streamLimits({ [key]: o.data }).then(setV).catch(() => say("Couldn't save the stream setting"));
        }}
      />
    </PanelSectionRow>
  );
  return (
    <PanelSection title="Picture">
      {!streaming && !moon && (
        <PanelSectionRow>
          <DropdownItem
            label="The PC's screen"
            description={screen === "match" ? "While you stream, if the PC can. On Linux its other screens are off meanwhile, for an even picture; all is put back afterwards" : screen === "virtual" ? "For desktop work: games usually open on the PC's main screen" : undefined}
            rgOptions={SCREENS}
            selectedOption={screen}
            onChange={async (o: any) => setScreen(await screenMode(o.data).catch(() => screen))}
          />
        </PanelSectionRow>
      )}
      {moon ? row("fps", "Frame rate", MOON_FPS, "Automatic: what this Deck's screen does") : row("fps", "Frame rate limit", FPS, "Limits the game itself on Linux PCs with MangoHud")}
      {row("mbps", moon ? "Bandwidth" : "Bandwidth limit", BANDWIDTH, moon ? "Automatic: 30 to 40 Mb/s at home, 15 away" : undefined)}
      {row("height", moon ? "Resolution" : "Resolution limit", RESOLUTION, moon ? "Automatic: this Deck's 1280x800. These count from the next stream" : undefined)}
      <PanelSectionRow>
        <ToggleField
          label="Show the stream's numbers"
          description={moon ? "Moonlight's own, from the next stream on" : "In the corner while you play"}
          checked={perf}
          onChange={(on: boolean) => {
            setPerf(on);
            localStorage.setItem(PERF, on ? "1" : "0");
            perfOverlay(on).catch(() => {});
          }}
        />
      </PanelSectionRow>
    </PanelSection>
  );
}

// What most people never need.
function Advanced({ streaming, moon, onRecord, onHost }: { streaming: boolean; moon: boolean; onRecord: (on: boolean) => void; onHost: () => void }) {
  const [open, setOpen] = useState(false);
  const [byHand, setByHand] = useState(false);
  const [v, setV] = useState<Limits | null>(null);
  const [rec, setRec] = useState(false);
  useEffect(() => {
    streamLimits(null).then(setV).catch(() => {});
    recording(null).then((on) => (setRec(on), onRecord(on))).catch(() => {});
  }, []);
  const toggle = (key: "window" | "mic", label: string, description: string) => (
    <PanelSectionRow>
      <ToggleField
        label={label}
        description={description}
        checked={!!v?.[key]}
        onChange={(on: boolean) => {
          v && setV({ ...v, [key]: on });
          streamSwitch(key, on).then(setV).catch(() => say("Couldn't save the stream setting"));
        }}
      />
    </PanelSectionRow>
  );
  return (
    <PanelSection title="Advanced">
      <PanelSectionRow>
        <ToggleField label="Show advanced settings" checked={open} onChange={setOpen} />
      </PanelSectionRow>
      {open && !moon && toggle("window", "Only the game's window", "For games that don't fill the PC's screen")}
      {open && toggle("mic", "This Deck's microphone", `Linux PCs: ${host()} uses it while you stream. Headphones keep the game's sound out of it`)}
      {open && !moon && (
        <PanelSectionRow>
          <ToggleField
            label="Record streams"
            description={`Games only. Kept on ${host()} to find problems afterwards`}
            checked={rec}
            onChange={(on: boolean) => {
              setRec(on);
              recording(on).then((x) => (setRec(x), onRecord(x))).catch(() => say("Couldn't save the recording setting"));
            }}
          />
        </PanelSectionRow>
      )}
      {open && !streaming && (
        <PanelSectionRow>
          <ToggleField label="Enter the PC by hand" checked={byHand} onChange={setByHand} />
        </PanelSectionRow>
      )}
      {open && !streaming && byHand && <ByHand onSaved={onHost} />}
    </PanelSection>
  );
}

// ---------- any controller connected to the Deck ----------
// Steam reads every kind of controller and gives each a virtual Xbox pad; the backend streams those.
// Steam renumbers them while they are used, and tells nobody, so its list is looked at again and again.
type Pad = { i: number; n: number; vid: number; pid: number; name: string };
const steamPads = (): Pad[] => {
  const list = (window as any).ControllerStore?.m_controllerList;
  const out: Pad[] = [];
  for (const c of Array.from(list || []) as any[]) {
    const own = c?.eControllerType === 4 || (c?.unVendorID === 0x28de && c?.unProductID === 0x1205);
    if (own || !(c?.nXInputIndex >= 0 && c.nXInputIndex < 16)) continue; // no virtual pad: Steam Input is off for it
    out.push({ i: c.nControllerIndex, n: c.nXInputIndex, vid: c.unVendorID, pid: c.unProductID, name: c.strName || "" });
  }
  return out;
};
// Runs fn 10 times a second while TailRemote runs, else once a second. Returns how to stop it.
function watchFast(fn: () => void): () => void {
  let timer = 0;
  const tick = () => {
    timer = setTimeout(tick, shortcutRunning() === false ? 1000 : 100) as unknown as number;
    fn();
  };
  tick();
  return () => clearTimeout(timer);
}
let padsTold = "[]";
const watchPads = () =>
  watchFast(() => {
    let now: Pad[] = [];
    try {
      if (shortcutRunning() === true) now = steamPads();
    } catch {
      return;
    }
    const key = JSON.stringify(now);
    if (key === padsTold) return;
    padsTold = key;
    sendPads(now).catch(() => (padsTold = ""));
  });

const PLAYERS = [
  { data: "auto", label: "Automatic" },
  { data: "one", label: "One player" },
  { data: "two", label: "Two players" },
];

function Controllers() {
  const [mode, setMode] = useState<string | null>(null);
  const [pads, setPads] = useState<Pad[]>([]);
  useEffect(() => {
    padPlayers(null).then(setMode).catch(() => {});
    const look = () => {
      try {
        setPads(steamPads());
      } catch {}
    };
    look();
    const t = setInterval(look, 2000);
    return () => clearInterval(t);
  }, []);
  if (!mode || !pads.length) return null;
  return (
    <PanelSection title="Controllers">
      <PanelSectionRow>
        <Field label="Connected" focusable>{pads.map((p) => p.name || "Controller").join(", ")}</Field>
      </PanelSectionRow>
      <PanelSectionRow>
        <DropdownItem
          label="Deck and controller"
          description="Automatic: whichever you use is player 1; used at the same time, they are two players"
          rgOptions={PLAYERS}
          selectedOption={mode}
          onChange={(o: any) => {
            setMode(o.data);
            padPlayers(o.data).then(setMode).catch(() => say("Couldn't save the controller setting"));
          }}
        />
      </PanelSectionRow>
    </PanelSection>
  );
}

// TailRemote streams one of the PC's screens, and a game or Big Picture can open on another.
type Screen = { id: string; name: string; w: number; h: number; extra: boolean; main: boolean; on: boolean };
const getScreens = callable<[string], Screen[]>("screens");
function Screens() {
  const [list, setList] = useState<Screen[]>([]);
  useEffect(() => {
    let live = true;
    const tick = () => getScreens("").then((x) => live && x.length && setList(x)).catch(() => {});
    tick();
    const t = setInterval(tick, 4000);
    return () => {
      live = false;
      clearInterval(t);
    };
  }, []);
  if (list.length < 2) return null;
  return (
    <PanelSectionRow>
      <DropdownItem
        label={`${host()}'s screen`}
        description="If the game opened on another one"
        rgOptions={list.map((x) => ({ data: x.id, label: `${x.name}${x.main ? ", main" : x.extra ? ", extra" : ""} (${x.w}x${x.h})` }))}
        selectedOption={list.find((x) => x.on)?.id}
        onChange={(o: any) => {
          setList(list.map((x) => ({ ...x, on: x.id === o.data })));
          getScreens(o.data).catch(() => say("Couldn't change the screen"));
        }}
      />
    </PanelSectionRow>
  );
}

function Content() {
  const [st, setSt] = useState<Status>({ page: "none", connected: false, steam: false });
  const [ready, setReady] = useState(true);
  const [, redraw] = useState(0);
  useEffect(() => {
    let live = true;
    const tick = () => getStatus().then((s) => live && setSt(s)).catch(() => {});
    tick();
    const t = setInterval(tick, 2000);
    return () => {
      live = false;
      clearInterval(t);
    };
  }, []);
  const run = (cmd: string, done: string) => async () => {
    if (await command(cmd)) say(done);
    else say("TailRemote isn't streaming");
  };
  const [g, setG] = useState(gain());
  const [stats, setStats] = useState<Stats>(null);
  const [rec, setRec] = useState(false);
  const [pcs, lookAgain] = useState(0);
  const [eng, setEng] = useState<Engine>(engine);
  const moon = eng === "moonlight";
  useEffect(() => {
    if (st.page !== "viewer") return;
    let live = true;
    const tick = () => getStats().then((x) => live && setStats(x)).catch(() => {});
    tick();
    const t = setInterval(tick, 2000);
    return () => {
      live = false;
      clearInterval(t);
    };
  }, [st.page]);
  const num = (v: any, u: string) => (v === undefined || v === null ? "-" : `${v}${u}`);
  const state = st.page === "viewer" ? (st.steam ? `Streaming ${host()} Big Picture` : `Streaming ${host()}`) : st.page === "picker" ? "Open, not streaming" : "Not running";
  const streaming = st.page === "viewer";
  const button = (label: string, onClick: () => unknown, description?: string) => (
    <PanelSectionRow>
      <ButtonItem layout="below" description={description} onClick={onClick}>{label}</ButtonItem>
    </PanelSectionRow>
  );
  const pc = <HostSettings key={pcs} onHost={() => redraw((n) => n + 1)} />;
  return (
    <>
      <FirstSetup onReady={setReady} />
      {!ready && pc}
      {ready && (
        <PanelSection title={state}>
          {streaming && button("Disconnect", run("exit", `Disconnected from ${host()}`))}
          {streaming && !moon && st.steam && button(`${host()} Steam menu`, run("guide", `Opened ${host()}'s Steam menu`))}
          {streaming && st.steam && button(`Close ${host()} game`, run("closeHost", `Asked ${host()} to close the game`))}
          {streaming && !moon && rec && (st.app || st.steam || st.gameRunning) &&
            button("Mark a problem", () => markProblem("").then((ok) => say(ok ? "Marked. Keep playing." : "TailRemote isn't streaming")).catch(() => say("Couldn't mark it")), "Marks this moment in the recording")}
          {streaming && <Screens />}
          {!streaming && button(`Connect to ${host()}`, () => connect(false))}
          {!st.steam && button(`${streaming ? "Change" : "Connect"} to ${host()} Big Picture`, () => connect(true))}
          {st.page === "none" &&
            button(`Wake ${host()}`, async () => {
              const r = await wakeHost().catch(() => null);
              say(!r?.sent ? "Couldn't send the wake signal" : r.online ? `${host()} is already on` : `Wake signal sent to ${host()}`);
            })}
          <PanelSectionRow>
            <SliderField
              label="Volume"
              value={moon ? Math.min(100, g) : g}
              min={0}
              max={moon ? 100 : 300}
              step={10}
              showValue
              onChange={(v: number) => {
                setG(v);
                localStorage.setItem(VOL, String(v));
                setGain(v).then((r) => log(`volume: ${r}`)).catch(() => {});
              }}
            />
          </PanelSectionRow>
          {streaming && !moon && (
            <PanelSectionRow>
              <Field
                focusable
                description={stats?.res ? `${stats.res}, ${stats.fps} FPS, ${num(stats.mbps, " Mb/s")}, ${num(stats.rtt, " ms")}, ${num(stats.loss, "%")} lost` : "Waiting for the stream's numbers"}
              />
            </PanelSectionRow>
          )}
        </PanelSection>
      )}
      {ready && <StreamWith streaming={st.page !== "none"} onEngine={setEng} />}
      {!moon && <Controllers />}
      <Picture streaming={streaming} moon={moon} />
      {ready && st.page === "none" && pc}
      <Advanced streaming={streaming} moon={moon} onRecord={setRec} onHost={() => lookAgain((n) => n + 1)} />
      {st.page !== "none" && <PanelSection>{button("Quit TailRemote", () => quitShortcut())}</PanelSection>}
    </>
  );
}

const Icon = () => (
  <svg width="1em" height="1em" viewBox="0 0 24 24" fill="currentColor">
    <path d="M3 4h18v12H3zM8 20h8v-2H8z" />
  </svg>
);

export default definePlugin(() => {
  log(`plugin: loading ${TR_VERSION}`);
  // Decky keeps an open panel on the version before an update until someone steps back out of it.
  setTimeout(() => {
    try {
      const d = (window as any).DeckyPluginLoader?.deckyState;
      if (d?._activePlugin?.name === "TailRemote") d.setActivePlugin("TailRemote");
    } catch { /* another Decky: the old panel stays until then */ }
  }, 1500);
  const guard = <T,>(name: string, fn: () => T, fallback: T): T => {
    try {
      return fn();
    } catch (e) {
      log(`plugin: ${name} failed: ${e}`);
      return fallback;
    }
  };
  // Choices saved by earlier builds' own menu row: Steam's own menu keeps the choice now.
  for (const k of ["tailremote.playmode", "tailremote.modesReset1914", "tailremote.modesReset1916"]) localStorage.removeItem(k);
  const syncHost = () =>
    hostSettings(readLib().name || "", findShortcut())
      .then((x) => {
        setHostSettings(x);
        engine = x.engine || "tailremote";
      })
      .catch((e) => log(`plugin: host settings ${e}`));
  void syncHost();
  const rp = guard("remote play", () => installRemotePlay((appid) => void play(appid), log), { refresh() {}, dispose() {}, diag: () => null });
  const unHooks = guard("hooks", installHooks, () => {});
  // While a menu of the Deck's own is open, its controls aren't the PC's.
  let menuOpen = false;
  const stopMenuWatch = watchFast(() => {
    const now = !!(window as any).SteamUIStore?.WindowStore?.GamepadUIMainWindowInstance?.MenuStore?.m_eOpenSideMenu;
    if (now !== menuOpen) void deckMenu((menuOpen = now)).catch(() => {});
  });
  // Test hooks: drive and read Big Picture over Steam's DevTools port (tools/trtest.py), so
  // updates can be checked without anyone pressing buttons.
  const hist = () => (window as any).SteamUIStore?.WindowStore?.GamepadUIMainWindowInstance?.m_history;
  const mainBtn = () => {
    const doc = findSP()?.document;
    const arrow = (Array.from(doc?.querySelectorAll('[aria-label="Play from"][role=button]') || []) as HTMLElement[]).find((e) => e.getClientRects().length);
    if (arrow) return (arrow.previousElementSibling as HTMLElement | null) || null;
    // No arrow: Steam's own Play/Stream button on screen, else none.
    return (Array.from(doc?.querySelectorAll("[role=button]") || []) as HTMLElement[]).find((e) => e.getClientRects().length && /^(play|stream|install)/i.test((e.innerText || "").trim())) || null;
  };
  (window as any).TailRemoteTest = {
    version: TR_VERSION,
    prompt: (appid: string, request: string, options?: any[]) => showPrompt({ key: `test${Date.now()}`, appid, request, options }, true),
    promptResult: () => (window as any).__trPromptTest || null,
    promptUndo: () => (promptUndo?.(), true),
    dialog: () => dialogText(),
    stats: () => getStats(),
    perf: (on: boolean) => perfOverlay(on),
    wake: () => wakeHost(),
    peek: () => peekViewer(),
    go: (appid: string) => Navigation.Navigate(`/library/app/${appid}`),
    back: () => (hist()?.goBack ? hist().goBack() : Navigation.NavigateBack()),
    home: () => Navigation.Navigate("/library/home"),
    // Test-only Play target (the PC when on), kept in memory (never saved); clearModes() drops them all.
    mode: (appid: string, on: boolean) => {
      testPicks[String(appid)] = on ? readLib().client || "1" : "0";
      rp.refresh();
      return streamsFromHost(String(appid)) === on;
    },
    clearModes: () => {
      for (const k of Object.keys(testPicks)) delete testPicks[k];
      rp.refresh();
      return true;
    },
    // Why a game's page shows what it shows.
    why: (appid: string) => {
      const ov = (window as any).appStore?.GetAppOverviewByAppID?.(Number(appid));
      const lib = readLib();
      return {
        name: ov?.display_name,
        type: ov?.app_type,
        pcd: (ov?.per_client_data || []).map((c: any) => `${c.clientid}:${c.client_name}:${c.installed}${c.__tr ? ":tr" : ""}`),
        local: ov?.local_per_client_data?.installed,
        sel: ov?.selected_clientid,
        to: target(appid),
        onlyOnHost: onlyOnHost(appid),
        target: hostTarget(appid),
        lib: { age: lib.at ? Math.round((Date.now() - lib.at) / 1000) : null, client: lib.client, ids: Object.keys(lib.ids || {}).length, sc: lib.sc },
        rp: rp.diag(),
        buttons: Array.from(findSP()?.document?.querySelectorAll("[role=button]") || [])
          .filter((e: any) => e.getClientRects().length && /^(play|stream|install|connect|resume)/i.test((e.innerText || "").trim()))
          .map((e: any) => (e.innerText || "").replace(/\s+/g, " ").trim().slice(0, 40)),
      };
    },
    press: async () => {
      let b = mainBtn();
      const ours = (x: HTMLElement | null) => !!x && /^(stream|connect)/i.test((x.innerText || "").trim());
      for (let i = 0; i < 20 && !ours(b); i++) {
        await new Promise((r) => setTimeout(r, 500));
        b = mainBtn();
      }
      if (!b) return "no play button";
      // Only press Stream (Steam's own button, now TailRemote's); never Play, Install or Update.
      if (!ours(b)) return "not Stream: " + (b.innerText || "").replace(/\s+/g, " ").trim();
      b.click();
      return "pressed " + (b.innerText || "").replace(/\s+/g, " ").trim();
    },
    exit: () => (window as any).SteamClient?.Apps?.TerminateApp?.(gameId(), false),
    status: () => getStatus(),
    state: () => {
      const b = mainBtn();
      const st = (window as any).appStore;
      const sc = st?.GetAppOverviewByAppID?.(SHORTCUT);
      let dressed: any = null;
      try { dressed = JSON.parse(localStorage.getItem(DRESS) || "null"); } catch {}
      let recent: any[] = [];
      try {
        recent = (st?.allApps || [])
          .filter((a: any) => a?.rt_recent_activity_time)
          .sort((x: any, y: any) => y.rt_recent_activity_time - x.rt_recent_activity_time)
          .slice(0, 3)
          .map((a: any) => `${a.appid}:${a.display_name}`);
      } catch {}
      return {
        path: hist()?.location?.pathname || "",
        historyLength: hist()?.length,
        button: b ? (b.innerText || "").replace(/\s+/g, " ").trim() : null,
        rp: rp.diag(),
        dressed,
        shortcutRunning: shortcutRunning(),
        shortcutName: sc?.display_name,
        iconIsGame: !!(dressed && dressedIcon && sc?.icon_data === dressedIcon),
        iconTimerOn: iconTimer !== 0,
        recent,
        gain: gain(),
      };
    },
  };
  const stopPads = watchPads();
  // A session that ended while Steam or the plugin was down leaves the shortcut dressed.
  setTimeout(() => {
    if (localStorage.getItem(DRESS) && shortcutRunning() === false) void undress("left over from an earlier session");
  }, 5000);
  return {
    name: "TailRemote",
    titleView: <div className={staticClasses.Title}>TailRemote</div>,
    content: <Content />,
    icon: <Icon />,
    onDismount() {
      clearInterval(watching);
      stopPads();
      stopMenuWatch();
      rp.dispose();
      unHooks();
      promptUndo?.();
      delete (window as any).TailRemoteTest;
      log("plugin: unloaded");
    },
  };
});
