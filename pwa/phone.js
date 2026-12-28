// The same abilities that the Android app gives the pages (see MainActivity.java), done by the browser.
// Used when GALN runs as an installed app on a computer, or on an iPhone.

// ---------- the API key: kept encrypted, with a browser key that scripts cannot read out ----------

const store = new Promise((resolve, reject) => {
  const r = indexedDB.open("galn-key", 1);
  r.onupgradeneeded = () => r.result.createObjectStore("s");
  r.onsuccess = () => resolve(r.result);
  r.onerror = () => reject(r.error);
});
const db = async (mode, work) => {
  const t = (await store).transaction("s", mode), q = work(t.objectStore("s"));
  return new Promise((resolve, reject) => { t.oncomplete = () => resolve(q?.result); t.onabort = t.onerror = () => reject(t.error); });
};
async function lock() {
  const have = await db("readonly", (s) => s.get("lock"));
  if (have) return have;
  const made = await crypto.subtle.generateKey({ name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
  await db("readwrite", (s) => s.put(made, "lock"));
  return made;
}
async function save(text) {
  if (!text) { await db("readwrite", (s) => s.delete("key")); return; }
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const data = await crypto.subtle.encrypt({ name: "AES-GCM", iv }, await lock(), new TextEncoder().encode(text));
  await db("readwrite", (s) => s.put({ iv, data }, "key"));
}
async function load() {
  try {
    const k = await db("readonly", (s) => s.get("key"));
    return k ? new TextDecoder().decode(await crypto.subtle.decrypt({ name: "AES-GCM", iv: k.iv }, await lock(), k.data)) : "";
  } catch (e) { console.warn("could not read the key, asking for it again", e); return ""; }
}
let key = await load();

// ---------- updates: the service worker brings a new version in the background; the next opening uses it ----------

const version = async () => (await (await fetch("./version.json", { cache: "no-store" })).json()).version;
let installed = await version().catch(() => 0), ready = 0, checking = false;
const tell = (name) => dispatchEvent(new Event(name));
if ("serviceWorker" in navigator) {
  const first = !navigator.serviceWorker.controller;
  let seen = false;
  navigator.serviceWorker.addEventListener("controllerchange", async () => {
    if (first && !seen) { seen = true; return; } // the very first installation is not an update
    ready = await version().catch(() => installed + 1);
    if (ready !== installed) tell("galn-update"); else ready = 0;
  });
  navigator.serviceWorker.register("./sw.js", { updateViaCache: "none" }).catch((e) => console.warn(e));
}
async function check() {
  checking = true;
  try { await (await navigator.serviceWorker.getRegistration())?.update(); } catch { /* offline; the browser tries again by itself */ }
  setTimeout(() => { checking = false; tell("galn-update"); }, 1500);
}
setInterval(check, 6 * 3600e3);
navigator.storage?.persist?.();

// ---------- installing ----------

let prompter = null;
addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); prompter = e; tell("galn-update"); });
addEventListener("appinstalled", () => { prompter = null; tell("galn-update"); });

// ---------- the bridge ----------

let working = false, opened = "";
addEventListener("beforeunload", (e) => { if (working) e.preventDefault(); }); // closing now would lose the lesson being written

function download(name, text) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "application/json" }));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 60000);
}

window.GalnPhone = {
  web: true,
  standalone: () => matchMedia("(display-mode: standalone)").matches || navigator.standalone === true,
  canInstall: () => !!prompter,
  install: async () => { const p = prompter; prompter = null; await p?.prompt(); tell("galn-update"); },
  getKey: () => key,
  setKey: (k) => { key = k; save(k).catch((e) => console.error(e)); return true; },
  working: (on) => { working = on; },
  share: async (title, text) => {
    if (navigator.share && matchMedia("(pointer: coarse)").matches) { await navigator.share({ title, text }).catch(() => {}); return; }
    await navigator.clipboard.writeText(text);
    return "copied";
  },
  print: () => print(),
  saveFile: download,
  openFile: () => {
    const i = document.createElement("input");
    i.type = "file";
    i.accept = ".json,application/json";
    i.onchange = async () => { opened = await i.files[0].text(); window.galnFile?.(); };
    i.click();
  },
  takeFile: () => { const t = opened; opened = ""; return t; },
  updateState: () => JSON.stringify({ state: ready ? "ready" : checking ? "checking" : "current", installed, version: ready }),
  checkUpdate: check,
  installUpdate: () => location.reload(),
};
