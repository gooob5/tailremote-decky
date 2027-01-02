// The plugin updates itself from its releases on GitHub. The backend downloads and checks the file
// (py_modules/trupdate.py); Decky installs it with the calls its own "Install Plugin from ZIP File" makes.
import { callable } from "@decky/api";

export type Update = { auto: boolean; version: string; latest: string; why: string; path: string; sha: string };
export const updateLook = callable<[boolean], Update>("update_look");
export const updateAuto = callable<[boolean], Update>("update_auto");
const updateBegin = callable<[string], boolean>("update_begin");

const NAME = "TailRemote";
const PROMPT = "loader/add_plugin_install_prompt";
const UPDATED = "tailremote.updatedTo";
const INSTALL_UPDATE = 2; // Decky's InstallType.UPDATE
let installing = false;

// Decky's answer to an install request is its "are you sure" dialog. The one for our own request is
// answered here instead; any other plugin's goes to Decky as ever.
export async function askDecky(path: string, version: string, sha: string): Promise<string> {
  const b = (window as any).DeckyBackend;
  const all: Map<string, Set<(...a: any[]) => any>> | undefined = b?.eventListeners;
  const theirs = all?.get?.(PROMPT);
  if (!all || !theirs?.size || typeof b.call !== "function") throw new Error("this Decky Loader is different");
  let id = "";
  const mine = new Set([
    (...a: any[]) => {
      if (a[0] === NAME && a[1] === version && a[3] === sha) id = String(a[2]);
      else for (const f of Array.from(theirs)) void f(...a);
    },
  ]);
  all.set(PROMPT, mine);
  try {
    await b.call("utilities/install_plugin", "file://" + path, NAME, version, sha, INSTALL_UPDATE);
  } finally {
    if (all.get(PROMPT) === mine) all.set(PROMPT, theirs);
  }
  if (!id) throw new Error("Decky Loader didn't take the request");
  return id;
}

// Returns only if the install failed: a successful one unloads this plugin and loads the new one.
export async function install(u: Update, log: (m: string) => void): Promise<void> {
  if (installing) return;
  installing = true;
  const b = (window as any).DeckyBackend;
  try {
    const id = await askDecky(u.path, u.latest, u.sha);
    await updateBegin(u.latest);
    localStorage.setItem(UPDATED, u.latest);
    await b.call("utilities/confirm_plugin_install", id);
  } catch (e) {
    localStorage.removeItem(UPDATED);
    log(`update: ${e}`);
    throw e;
  } finally {
    installing = false;
  }
}

// Updates frozen for this plugin in Decky's own list stay off.
const frozen = () => {
  try {
    return !!(window as any).DeckyPluginLoader.deckyState.publicState().frozenPlugins?.includes(NAME);
  } catch {
    return false;
  }
};

// Once a minute, when the Deck has nothing else to do. The backend asks GitHub every few hours.
export function keepUpdated(version: string, idle: () => boolean, say: (m: string) => void, log: (m: string) => void): () => void {
  const told = localStorage.getItem(UPDATED);
  localStorage.removeItem(UPDATED);
  if (told === version) say(`Updated to ${version}`);
  let stopped = false;
  const tick = async () => {
    if (stopped || installing || !idle() || frozen()) return;
    const u = await updateLook(false);
    // The download took a while: a game may have started meanwhile.
    if (!stopped && u.path && idle()) await install(u, log);
  };
  const run = () => void tick().catch(() => {});
  const first = setTimeout(run, 20000);
  const t = setInterval(run, 60000);
  return () => {
    stopped = true;
    clearTimeout(first);
    clearInterval(t);
  };
}
