// Storyreel app: one page, routed by the part of the address after "#".
"use strict";

// On a server (e.g. a Hugging Face Space) the page logs in first and keeps its token for this tab.
const HOSTED = document.querySelector('meta[name="hosted"]').content === "1";
let TOKEN = document.querySelector('meta[name="token"]').content;
if (HOSTED) { try { TOKEN = sessionStorage.getItem("storyreel-token") || ""; } catch { TOKEN = ""; } }
const view = document.getElementById("view");
const crumbs = document.getElementById("crumbs");

// -- helpers -------------------------------------------------------------------
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const media = (path) => "/media?path=" + encodeURIComponent(path) + (HOSTED ? "&t=" + TOKEN : "");
const download = (params) => "/download?" + new URLSearchParams({ ...params, t: TOKEN });
const join = (folder, rel) => (rel.startsWith("/") ? rel : folder.replace(/\/$/, "") + "/" + rel);
const fmt = (n) => Number(n).toFixed(2);
const tc = (s) => { const m = Math.floor(s / 60); return `${m}:${(s - m * 60).toFixed(1).padStart(4, "0")}`; };

async function api(method, url, body, headers = {}) {
  const opts = { method, headers: { ...headers } };
  if (HOSTED) opts.headers["X-Storyreel-Token"] = TOKEN;
  if (method !== "GET") {
    opts.headers["X-Storyreel-Token"] = TOKEN;
    if (body instanceof Blob) opts.body = body;
    else { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body || {}); }
  }
  const r = await fetch(url, opts);
  const data = await r.json().catch(() => ({ error: `HTTP ${r.status}` }));
  if (data.login) { login(); throw new Error("log in first"); }
  if (data.reload) { toast(data.error, true); setTimeout(() => location.reload(), 4000); throw new Error(data.error); }
  if (!r.ok || data.error) throw new Error(data.error || `HTTP ${r.status}`);
  if (method !== "GET" && !url.startsWith("/api/git")) setTimeout(() => gitPath && gitRefresh(gitPath), 300);  // a change to save
  return data;
}

let toastTimer;
function toast(msg, isError = false) {
  const t = document.getElementById("toast");
  t.textContent = msg; t.className = "show" + (isError ? " error" : "");
  clearTimeout(toastTimer);
  if (isError) { t.textContent += "  (click to close)"; t.onclick = () => (t.className = ""); }  // errors stay until read
  else toastTimer = setTimeout(() => (t.className = ""), 3000);
}
const fail = (e) => toast(e.message || String(e), true);

// The version of the Storyreel that's running, next to its name (to see that an update took effect).
fetch("/api/overview", { headers: { "X-Storyreel-Token": TOKEN } }).then((r) => r.json()).then((o) => {
  const v = document.getElementById("version"); if (v && o.version) v.textContent = "v" + o.version;
}).catch(() => {});

// Reload: Storyreel starts again (new version, files and settings read afresh), then the page reloads.
document.getElementById("reload").onclick = async (ev) => {
  const b = ev.currentTarget;
  try { await api("POST", "/api/restart", {}); } catch (e) { return fail(e); }
  b.disabled = true; b.textContent = "↻ Reloading…";
  for (let i = 0; i < 60; i++) {
    await new Promise((r) => setTimeout(r, 500));
    try { if ((await fetch("/api/overview", { cache: "no-store", headers: { "X-Storyreel-Token": TOKEN } })).ok) return location.reload(); } catch {}
  }
  b.disabled = false; b.textContent = "↻ Reload"; fail(new Error("Storyreel didn't come back: look at its Terminal window"));
};

function route() {
  const [path, query] = location.hash.slice(1).split("?");
  return { path: path || "/", q: Object.fromEntries(new URLSearchParams(query || "")) };
}
const go = (hash) => (location.hash = hash);
function setCrumbs(items) {
  crumbs.innerHTML = items.map(([label, href]) => (href ? `<a href="${href}">${esc(label)}</a>` : `<span>${esc(label)}</span>`)).join("<span>›</span>");
}
const base = (p) => p.split("/").filter(Boolean).pop();
// A series has no page of its own: its link opens Home at that series' card (its episodes and pages).
const seriesLink = (path) => `#/?series=${encodeURIComponent(path)}`;

async function upload(path, kind, key, file) {
  const url = `/api/upload?path=${encodeURIComponent(path)}&kind=${kind}&key=${encodeURIComponent(key || "")}`;
  return api("POST", url, file, { "X-Filename": encodeURIComponent(file.name) });
}

async function waitJob(id, onLine) {
  let since = 0;
  for (;;) {
    const j = await api("GET", `/api/job?id=${id}&since=${since}`);
    since = j.next; j.lines.forEach((l) => l.trim() && onLine && onLine(l));
    if (j.status !== "running") return j;
    await new Promise((r) => setTimeout(r, 2000));
  }
}

// -- login (only on a server) ---------------------------------------------------
function login() {
  try { sessionStorage.removeItem("storyreel-token"); } catch {}
  TOKEN = "";
  setCrumbs([]);
  view.innerHTML = `<section class="card" style="max-width:420px">
    <h1>Storyreel</h1>
    <form id="login"><label for="pw">Password</label>
      <input id="pw" type="password" autocomplete="current-password" required>
      <p class="small muted">The STORYREEL_PASSWORD you set in this Space's Settings › Secrets.</p>
      <button class="primary" type="submit">Log in</button> <span class="small bad" id="pw-err"></span></form></section>`;
  document.getElementById("pw").focus();
  document.getElementById("login").onsubmit = async (ev) => {
    ev.preventDefault();
    const err = document.getElementById("pw-err"); err.textContent = "";
    const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: document.getElementById("pw").value }) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d.token) { err.textContent = d.error || `HTTP ${r.status}`; return; }
    TOKEN = d.token;
    try { sessionStorage.setItem("storyreel-token", TOKEN); } catch {}
    render();
  };
}

// -- home ----------------------------------------------------------------------
async function home(q = {}) {
  setCrumbs([]);
  const d = await api("GET", "/api/overview");
  const s = d.settings;
  const needed = d.doctor.filter((c) => !c.ok && c.name !== "Transcription");
  const regionOpts = Object.entries(d.regions).map(([k, v]) => `<option value="${k}" ${k === s.region ? "selected" : ""}>${esc(v)} (${k})</option>`).join("");
  view.innerHTML = `
    <h1>Your films</h1>
    <section class="card" aria-labelledby="set-h">
      <h2 id="set-h">Alibaba Model Studio settings</h2>
      <p class="muted small">${d.hosted ? "Saved on this server until it restarts. To keep them, add them in your Space's Settings › Secrets as DASHSCOPE_API_KEY, WAN_WORKSPACE_ID and WAN_REGION." : "Saved only on this computer."} The key, workspace and region must all come from the same region in the Model Studio console.</p>
      <form id="settings">
        <div class="two">
          <div><label for="key">API key ${s.key ? `<span class="ok">(saved: ${esc(s.key)})</span>` : ""}</label>
            <input id="key" type="password" autocomplete="off" placeholder="${s.key ? "leave empty to keep it" : "sk-…"}"></div>
          <div><label for="wsid">Workspace ID</label><input id="wsid" type="text" value="${esc(s.workspace_id)}" placeholder="ws-…"></div>
        </div>
        <label for="region">Region</label><select id="region"><option value="">Choose…</option>${regionOpts}</select>
        <h2 style="margin-top:20px">Writing AI</h2>
        <p class="muted small">Writes the shots, finds characters and places in a story, and is the brain of the assistant. Qwen uses the same key as above; Claude and Gemini are stronger writers and directors (Claude Sonnet 5.5 is a good start; Opus 5.5 for the hardest work). <b>Check</b> still asks Qwen, because only Alibaba's filter can say what Wan will refuse.</p>
        <div class="two">
          <div><label for="llmp">Use</label><select id="llmp">${Object.entries(s.llm_providers).map(([k, v]) => `<option value="${k}" ${k === s.llm_provider ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></div>
          <div><label for="llmm">Model</label><input id="llmm" type="text" list="llm-models" value="${esc(s.llm_model)}"><datalist id="llm-models"></datalist></div>
        </div>
        <div id="oa" ${s.llm_provider === "alibaba" ? "hidden" : ""}><label for="oakey" id="oakey-label"></label>
          <input id="oakey" type="password" autocomplete="off"></div>
        <h2 style="margin-top:20px">Other video models</h2>
        <p class="muted small">Optional. Wan on Model Studio stays the default; an episode can use one of these instead (<b>Video model</b> at the top of its page). Each needs its own account and key.</p>
        <div class="two">${Object.entries({ FAL_KEY: "fal.ai key (Kling, Seedance, Gemini Omni and more)", KLING_API_KEY: "Kling AI API key", GEMINI_API_KEY: "Google Gemini API key" }).map(([k, label]) => `
          <div><label for="vk-${k}">${label} ${(s.video_keys || {})[k] ? `<span class="ok">(saved: ${esc(s.video_keys[k])})</span>` : ""}</label>
            <input id="vk-${k}" data-video-key="${k}" type="password" autocomplete="off" placeholder="${(s.video_keys || {})[k] ? "leave empty to keep it" : "not set"}"></div>`).join("")}</div>
        <div class="row" style="margin-top:12px"><button class="primary" type="submit">Save settings</button>
          <button type="button" id="llm-test">Test the writing AI</button><span class="small muted" id="llm-out"></span></div>
      </form>
    </section>
    <section class="card" aria-labelledby="chk-h">
      <h2 id="chk-h">${d.hosted ? "This server" : "This computer"} ${needed.length ? `<span class="warn">· ${needed.length} to fix</span>` : '<span class="ok">· ready</span>'}</h2>
      <ul class="checks">${d.doctor.map((c) => `<li><span class="${c.ok ? "ok" : c.name === "Transcription" ? "muted" : "bad"}">${c.ok ? "✓" : "✗"}</span> <b>${esc(c.name)}</b> <span class="muted">${esc(c.detail)}</span>${c.fix ? `<div class="small muted">→ ${esc(c.fix)}</div>` : ""}</li>`).join("")}</ul>
    </section>
    ${d.hosted ? `<section class="card" aria-labelledby="zip-h">
      <h2 id="zip-h">Your projects on this server</h2>
      <p class="small muted">Files here are deleted when the Space restarts or goes to sleep. Bring a project as a .zip of its folder (a series with its episodes, or one episode), and take it back with <b>Download (.zip)</b>: everything in it, renders and picks too. Upload that zip next time to go on where you stopped.</p>
      <label for="zip-in">Upload a project (.zip)</label><input id="zip-in" type="file" accept=".zip,application/zip">
      <span class="small muted" id="zip-st"></span></section>` : ""}
    <div class="row" style="justify-content:space-between"><h2>Series</h2><button id="new-series">New series</button></div>
    <p class="muted small">Workspace: ${esc(d.workspace)}</p>
    <div class="grid">${d.series.map((sr) => `
      <section class="card" data-series="${esc(sr.path)}">
        <h2>${esc(sr.title)}</h2>
        <div class="row"><a href="#/bible?path=${encodeURIComponent(sr.path)}">Characters, places and style</a>${d.hosted ? ` <a href="${download({ path: sr.path })}" download>Download (.zip)</a>` : ""}</div>
        <h3 class="small muted" style="margin:12px 0 4px">Episodes</h3>
        <ul>${sr.episodes.map((e) => `<li><a href="#/episode?path=${encodeURIComponent(e.path)}">${esc(e.title)}</a></li>`).join("") || '<li class="muted">none yet</li>'}</ul>
        <button data-new-episode="${esc(sr.path)}">New episode</button>
      </section>`).join("") || '<p class="muted">No series yet. A series holds the characters, places and style that every episode shares.</p>'}</div>
    ${d.episodes.length ? `<h2>Films without a series</h2><ul>${d.episodes.map((e) => `<li><a href="#/episode?path=${encodeURIComponent(e.path)}">${esc(e.title)}</a>${d.hosted ? ` · <a href="${download({ path: e.path })}" download>Download (.zip)</a>` : ""}</li>`).join("")}</ul>` : ""}`;
  const zipIn = document.getElementById("zip-in");
  if (zipIn) zipIn.onchange = async () => {
    const file = zipIn.files[0]; if (!file) return;
    const st = document.getElementById("zip-st"); st.textContent = "uploading…"; zipIn.disabled = true;
    try {
      const r = await api("POST", "/api/import", file, { "X-Filename": encodeURIComponent(file.name) });
      toast(`Added ${base(r.path)}: ${r.series} series, ${r.episodes} episode(s)`); home();
    } catch (e) { fail(e); st.textContent = ""; zipIn.disabled = false; }
  };
  const llmp = document.getElementById("llmp"), llmm = document.getElementById("llmm");
  const fillModels = () => (document.getElementById("llm-models").innerHTML = (s.llm_models[llmp.value] || []).map((m) => `<option value="${m}">`).join(""));
  fillModels();
  const keyNames = { anthropic: "Anthropic API key (Claude Console)", google: "Gemini API key (shared with the Google video model)", openai: "OpenAI API key" };
  const showKey = () => {
    const p = llmp.value, saved = (s.llm_keys || {})[p];
    document.getElementById("oa").hidden = p === "alibaba";
    document.getElementById("oakey-label").innerHTML = `${esc(keyNames[p] || "API key")} ${saved ? `<span class="ok">(saved: ${esc(saved)})</span>` : ""}`;
    const k = document.getElementById("oakey"); k.value = ""; k.placeholder = saved ? "leave empty to keep it" : "not set";
  };
  showKey();
  llmp.onchange = () => { fillModels(); llmm.value = (s.llm_models[llmp.value] || [""])[0]; showKey(); };
  const saveSettings = () => api("POST", "/api/settings", { key: document.getElementById("key").value, workspace_id: document.getElementById("wsid").value,
    region: document.getElementById("region").value, llm_provider: llmp.value, llm_model: llmm.value, llm_key: document.getElementById("oakey").value,
    video_keys: Object.fromEntries([...document.querySelectorAll("[data-video-key]")].map((i) => [i.dataset.videoKey, i.value])) });
  document.getElementById("settings").onsubmit = async (ev) => {
    ev.preventDefault();
    try { await saveSettings(); toast("Settings saved"); home(); } catch (e) { fail(e); }
  };
  document.getElementById("llm-test").onclick = async () => {
    const out = document.getElementById("llm-out"); out.textContent = "asking…";
    try { await saveSettings(); const r = await api("POST", "/api/llm-test", {}); out.innerHTML = `<span class="ok">✓ ${esc(r.model)} answered: ${esc(r.reply)}</span>`; }
    catch (e) { out.innerHTML = `<span class="bad">${esc(e.message)}</span>`; }
  };
  if (q.series) {  // came from a series link: show that series' card
    const card = [...view.querySelectorAll("[data-series]")].find((c) => c.dataset.series === q.series);
    if (card) { card.scrollIntoView({ block: "center" }); card.classList.add("flash"); setTimeout(() => card.classList.remove("flash"), 2000); }
  }
  document.getElementById("new-series").onclick = async () => {
    const name = prompt("Name of the new series");
    if (!name) return;
    try { const r = await api("POST", "/api/series", { name }); go(`#/bible?path=${encodeURIComponent(r.path)}`); } catch (e) { fail(e); }
  };
  view.querySelectorAll("[data-new-episode]").forEach((b) => (b.onclick = async () => {
    const name = prompt("Name of the new episode");
    if (!name) return;
    try { const r = await api("POST", "/api/episode", { name, series: b.dataset.newEpisode }); go(`#/episode?path=${encodeURIComponent(r.path)}`); } catch (e) { fail(e); }
  }));
}

// -- bible: characters, places, style --------------------------------------------
async function bible(q) {
  const b = await api("GET", "/api/bible?path=" + encodeURIComponent(q.path));
  const tab = q.tab || (Object.keys(b.characters).length ? "characters" : "story");
  setCrumbs([["Home", "#/"], [b.title, b.kind === "series" ? seriesLink(b.folder) : null], ["Characters, places and style", null]]);
  const state = { style: b.style, styles: b.styles || {}, characters: b.characters, locations: b.locations };
  const link = (t, label) => `<a href="#/bible?path=${encodeURIComponent(q.path)}&tab=${t}" class="${tab === t ? "on" : ""}">${label}</a>`;

  // For characters, the first picture is the main one: it goes with every shot unless a shot chooses others.
  const photos = (list, onRemove, withMain = false) => `<div class="photos">${(list || []).map((p, i) => `
    <div class="photo"><img src="${media(join(b.folder, p))}" alt="${esc(base(p))}"><button type="button" aria-label="Remove ${esc(base(p))}" data-remove="${onRemove}:${i}">×</button>
      ${withMain ? (i === 0 ? '<span class="badge">Main</span>' : `<button type="button" class="make-main" data-main="${onRemove}:${i}">Make main</button>`) : ""}</div>`).join("")}</div>`;

  function itemCard(kind, key, item) {
    const isChar = kind === "characters";
    return `<section class="card" data-key="${esc(key)}">
      <div class="row" style="justify-content:space-between"><h2>${esc(item.name || key)} <span class="muted small">${esc(key)}</span></h2>
        <button class="danger" data-delete="${kind}:${esc(key)}">Delete</button></div>
      <label>${isChar ? "Name shown in prompts" : "Name"}</label><input type="text" dir="auto" data-field="${kind}:${esc(key)}:name" value="${esc(item.name || "")}">
      <label>${isChar ? "Looks: sent to Wan with every shot (face, hair, build, clothes)" : "Description: sent to Wan with every shot here"}</label>
      <textarea dir="auto" data-field="${kind}:${esc(key)}:description">${esc(item.description || "")}</textarea>
      ${isChar ? `<label>Story: only for the AI writer, never sent to Wan</label><textarea dir="auto" data-field="${kind}:${esc(key)}:story">${esc(item.story || "")}</textarea>` : ""}
      <label>${isChar ? "Reference photos (best: cut out on a plain background, no other people). The main one goes with every shot; a shot can choose others." : "Reference photos of the place"}</label>
      ${photos(item.images, `${kind}:${key}:images`, isChar)}
      <div class="row" style="margin-top:6px"><input type="file" accept="image/*" multiple data-upload="${kind}:${esc(key)}" aria-label="Add photos of ${esc(item.name || key)}">
        <button type="button" data-picture="${isChar ? "character" : "location"}:${esc(key)}">Suggest a picture from the description (about $0.03)</button>
        <span class="small muted" data-picture-out="${esc(key)}"></span></div>
      <div class="row small" style="margin-top:6px;gap:14px">
        ${Object.keys(state.styles).length ? `<label style="margin:0">Draw it in
          <select data-picture-style="${esc(key)}" style="width:auto"><option value="">the series' style</option>${Object.entries(state.styles).map(([k, st]) => `<option value="${esc(k)}">${esc(st.name || k)}</option>`).join("")}</select></label>` : ""}
        ${isChar ? `<label style="margin:0" title="Off: drawn from the text alone, so nothing of the other characters (a prop, their build, their proportions) leaks into this one"><input type="checkbox" data-picture-match="${esc(key)}" checked> match the look of the other characters' pictures</label>
        <label style="margin:0">Draw from a photo of the person (about $0.03) <input type="file" accept="image/*" data-from-photo="${esc(key)}" aria-label="Draw ${esc(item.name || key)} from a photo"></label>` : ""}
      </div>
    </section>`;
  }

  let body = "";
  if (tab === "story") {
    const st = await api("GET", "/api/story?path=" + encodeURIComponent(q.path));
    body = `<section class="card">
      <h2>Find the characters and places in your story</h2>
      <p class="muted small">Paste the story, a diary or a script, in any language. The writing AI suggests characters (how they look, and who they are) and places. You choose which to add; nothing is added on its own.</p>
      <label for="story">The story</label><textarea dir="auto" id="story" style="min-height:220px">${esc(st.story)}</textarea>
      <div class="row" style="margin-top:10px"><button type="button" class="primary" id="find">Find characters and places</button><span class="small muted" id="find-out"></span></div>
    </section><div id="found"></div>`;
  } else if (tab === "style") {
    // The default style, then other styles to try: an episode can choose one of them (on its page),
    // to compare looks before settling on one.
    const other = (k, st) => `<section class="card">
      <div class="row" style="justify-content:space-between"><h2>${esc(st.name || k)} <span class="small muted">· ${esc(k)}</span></h2>
        <button type="button" class="danger" data-delete="styles:${esc(k)}">Delete</button></div>
      <label>Name</label><input type="text" dir="auto" data-field="styles:${esc(k)}:name" value="${esc(st.name || "")}">
      <label>The look of every shot</label><textarea dir="auto" data-field="styles:${esc(k)}:text">${esc(st.text || "")}</textarea>
      <label>Rules added to every shot (empty: the default style's rules)</label><textarea dir="auto" data-field="styles:${esc(k)}:rules">${esc(st.rules || "")}</textarea>
      <label>Style frames</label>${photos(st.images, `styles:${k}:images`)}
      <input type="file" accept="image/*" multiple data-upload="styles:${esc(k)}" aria-label="Add style frames for ${esc(st.name || k)}"></section>`;
    body = `<section class="card">
      <h2>Default style${b.kind === "series" ? " <span class=\"small muted\">· every episode, unless it chooses another below</span>" : ""}</h2>
      <label for="st-text">The look of every shot</label><textarea dir="auto" id="st-text" data-field="style::text">${esc(state.style.text || "")}</textarea>
      <label for="st-rules">Rules added to every shot</label><textarea dir="auto" id="st-rules" data-field="style::rules">${esc(state.style.rules || "")}</textarea>
      <label>Style frames (pictures of the look, without people or objects Wan could copy)</label>
      ${photos(state.style.images, "style::images")}
      <input type="file" accept="image/*" multiple data-upload="style:" aria-label="Add style frames"></section>
      ${b.kind === "series" ? `<div class="row" style="justify-content:space-between;margin:20px 0 8px"><h2>Other styles to try</h2><button type="button" id="add-style">Add a style</button></div>
      <p class="small muted">An episode can use one of these instead of the default (on the episode's page), to compare looks. Each style keeps its own videos and picks, so switching back and forth costs nothing again.</p>
      ${Object.entries(state.styles).map(([k, st]) => other(k, st)).join("") || '<p class="muted">None yet.</p>'}` : ""}`;
  } else {
    const items = state[tab];
    body = `<div class="row" style="margin-bottom:12px"><button id="add">Add ${tab === "characters" ? "a character" : "a place"}</button></div>` +
      (Object.entries(items).map(([k, v]) => itemCard(tab, k, v)).join("") || `<p class="muted">None yet.</p>`);
  }
  view.innerHTML = `<h1>${esc(b.title)}</h1>
    <div class="tabs" role="navigation">${link("story", "From a story")}${link("characters", "Characters")}${link("locations", "Places")}${link("style", "Style")}</div>
    <form id="bible">${body}<div class="sticky-save"><button class="primary" type="submit">Save</button><span class="muted small" id="dirty"></span></div></form>`;

  const form = document.getElementById("bible");
  const markDirty = () => (document.getElementById("dirty").textContent = "unsaved changes");
  const target = (spec) => { const [kind, key] = spec.split(":"); return kind === "style" ? state.style : state[kind][key]; };
  const addStyle = document.getElementById("add-style");
  if (addStyle) addStyle.onclick = () => {
    const name = prompt("Name of the style (e.g. Soft watercolour)"); if (!name) return;
    const key = name.toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "") || prompt("A short key in English letters (e.g. watercolor)");
    if (!key) return;
    state.styles[key] = { name, text: "", rules: "", images: [] };
    save();
  };
  form.addEventListener("input", (ev) => {
    const f = ev.target.dataset.field; if (!f) return;
    const [kind, key, field] = f.split(":"); target(`${kind}:${key}`)[field] = ev.target.value; markDirty();
  });
  form.querySelectorAll("[data-remove]").forEach((btn) => (btn.onclick = () => {
    const [kind, key, field, i] = btn.dataset.remove.split(":");
    target(`${kind}:${key}`)[field].splice(Number(i), 1); save();
  }));
  form.querySelectorAll("[data-main]").forEach((btn) => (btn.onclick = () => {
    const [kind, key, field, i] = btn.dataset.main.split(":");
    const list = target(`${kind}:${key}`)[field];
    list.unshift(...list.splice(Number(i), 1)); save();
  }));
  form.querySelectorAll("[data-upload]").forEach((inp) => (inp.onchange = async () => {
    const [kind, key] = inp.dataset.upload.split(":");
    const upKind = kind === "characters" ? "character" : kind === "locations" ? "location" : "style";  // styles: in refs/style/<key>
    const t = target(`${kind}:${key}`);
    try {
      for (const file of inp.files) { const r = await upload(b.folder, upKind, key, file); (t.images = t.images || []).push(r.path); }
      await save();
    } catch (e) { fail(e); }
  }));
  form.querySelectorAll("[data-delete]").forEach((btn) => (btn.onclick = () => {
    const [kind, key] = btn.dataset.delete.split(":");
    if (!confirm(kind === "styles" ? `Delete the style ${key}? Episodes that use it go back to the default style.`
      : `Delete ${key}? Episodes that use it will stop working until you remove it from their shots.`)) return;
    delete state[kind][key]; save();
  }));
  const add = document.getElementById("add");
  if (add) add.onclick = () => {
    const name = prompt(tab === "characters" ? "Character's name" : "Place's name"); if (!name) return;
    const key = name.toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "") || prompt("A short key in English letters (e.g. mira)");
    if (!key) return;
    state[tab][key] = tab === "characters" ? { name, description: "", story: "", images: [] } : { name, description: "", images: [] };
    save();
  };
  async function save() {
    try { await api("POST", "/api/bible", { path: q.path, ...state }); toast("Saved"); bible(q); } catch (e) { fail(e); }
  }
  form.onsubmit = (ev) => { ev.preventDefault(); save(); };

  form.querySelectorAll("[data-picture]").forEach((btn) => (btn.onclick = async () => {
    const [kind, key] = btn.dataset.picture.split(":");
    const out = form.querySelector(`[data-picture-out="${key}"]`);
    btn.disabled = true; out.textContent = "saving the description…";
    try {
      await api("POST", "/api/bible", { path: q.path, ...state });  // the picture is drawn from what's written now
      const styleSel = form.querySelector(`[data-picture-style="${key}"]`);
      const match = form.querySelector(`[data-picture-match="${key}"]`);
      const job = await api("POST", "/api/picture", { path: q.path, kind, key,
        ...(styleSel ? { style: styleSel.value } : {}), match_others: match ? match.checked : true });
      out.textContent = "drawing… (about half a minute)";
      const done = await waitJob(job.id);
      if (done.status === "done") { toast("Picture added"); bible(q); }
      else { out.innerHTML = `<span class="bad">${esc(done.lines.filter((l) => l.startsWith("error")).pop() || "it didn't work")}</span>`; btn.disabled = false; }
    } catch (e) { fail(e); btn.disabled = false; out.textContent = ""; }
  }));

  // A character drawn from a photo of the real person: the photo goes to Alibaba once, so ask first.
  form.querySelectorAll("[data-from-photo]").forEach((inp) => (inp.onchange = async () => {
    const key = inp.dataset.fromPhoto, file = inp.files[0];
    if (!file) return;
    const name = state.characters[key].name || key;
    if (!confirm(`Send this photo to Alibaba to draw ${name} from it? Do it only if the person in it agreed (and a parent, for anyone under 18). Only the drawing goes with the shots.`)) { inp.value = ""; return; }
    const out = form.querySelector(`[data-picture-out="${key}"]`);
    const styleSel = form.querySelector(`[data-picture-style="${key}"]`);
    inp.disabled = true; out.textContent = "adding the photo…";
    try {
      const up = await upload(b.folder, "character", key, file);
      await api("POST", "/api/bible", { path: q.path, ...state });  // drawn from the looks written now
      const job = await api("POST", "/api/picture-from-photo", { path: q.path, key, photo: up.path,
        ...(styleSel ? { style: styleSel.value } : {}) });
      out.textContent = "drawing from the photo… (about half a minute)";
      const done = await waitJob(job.id);
      if (done.status === "done") { toast("Drawn from the photo: it's the main picture now"); bible(q); }
      else { out.innerHTML = `<span class="bad">${esc(done.lines.filter((l) => l.startsWith("error")).pop() || "it didn't work")}</span>`; inp.disabled = false; }
    } catch (e) { fail(e); inp.disabled = false; out.textContent = ""; }
  }));

  const find = document.getElementById("find");
  if (find) find.onclick = async () => {
    const out = document.getElementById("find-out"); find.disabled = true; out.textContent = "reading the story… (up to a minute)";
    try {
      const r = await api("POST", "/api/extract", { path: q.path, story: document.getElementById("story").value });
      out.textContent = `${r.characters.length} character(s) and ${r.places.length} place(s) found`;
      showFound(r);
    } catch (e) { fail(e); out.textContent = ""; }
    find.disabled = false;
  };
  function showFound(r) {
    const box = document.getElementById("found");
    const card = (group, item, i) => `<section class="card">
      <label class="chip" style="width:max-content"><input type="checkbox" checked data-take="${group}:${i}"> Add ${esc(item.name)} <span class="muted">(${esc(item.key)})</span></label>
      <label>${group === "characters" ? "Looks (sent to Wan)" : "What it looks like (sent to Wan)"}</label>
      <textarea dir="auto" data-edit="${group}:${i}:${group === "characters" ? "looks" : "description"}">${esc(group === "characters" ? item.looks : item.description)}</textarea>
      ${group === "characters" ? `<label>Story (only for the writing AI)</label><textarea dir="auto" data-edit="${group}:${i}:story">${esc(item.story)}</textarea>` : ""}
    </section>`;
    box.innerHTML = (r.characters.length ? `<h2>Characters</h2>${r.characters.map((c, i) => card("characters", c, i)).join("")}` : "")
      + (r.places.length ? `<h2>Places</h2>${r.places.map((p, i) => card("places", p, i)).join("")}` : "")
      + (r.characters.length || r.places.length ? `<div class="sticky-save"><button type="button" class="primary" id="take">Add the ticked ones to the series</button></div>` : '<p class="muted">Nothing new found.</p>');
    box.querySelectorAll("[data-edit]").forEach((el) => (el.oninput = () => { const [g, i, f] = el.dataset.edit.split(":"); r[g][i][f] = el.value; }));
    const take = document.getElementById("take");
    if (take) take.onclick = async () => {
      box.querySelectorAll("[data-take]").forEach((el) => {
        if (!el.checked) return;
        const [g, i] = el.dataset.take.split(":"); const it = r[g][i];
        if (g === "characters") state.characters[it.key] = { name: it.name, description: it.looks, story: it.story, images: [] };
        else state.locations[it.key] = { name: it.name, description: it.description, images: [] };
      });
      try { await api("POST", "/api/bible", { path: q.path, ...state }); toast("Added. Now add a photo, or suggest one, for each."); go(`#/bible?path=${encodeURIComponent(q.path)}&tab=characters`); }
      catch (e) { fail(e); }
    };
  }
}

// -- episode ---------------------------------------------------------------------
async function episode(q) {
  const tab = q.tab || "shots";
  const ep = await api("GET", "/api/episode?path=" + encodeURIComponent(q.path));
  setCrumbs([["Home", "#/"], ...(ep.series ? [[base(ep.series), seriesLink(ep.series)]] : []), [ep.title || base(ep.path), null]]);
  // The format (size and shape) is chosen per run and kept in the address, so every tab uses the same one.
  const fmtq = `${q.res ? "&res=" + q.res : ""}${q.ratio ? "&ratio=" + encodeURIComponent(q.ratio) : ""}`;
  const link = (t, label) => `<a href="#/episode?path=${encodeURIComponent(q.path)}&tab=${t}${fmtq}" class="${tab === t ? "on" : ""}">${label}</a>`;
  const shapes = { "16:9": "16:9 horizontal (YouTube)", "9:16": "9:16 vertical (Reels, TikTok, Shorts)", "1:1": "1:1 square" };
  const fmtBar = tab === "shots" ? "" : `<section class="card"><div class="two">
      <div><label for="fmt-ratio">Shape</label><select id="fmt-ratio">${Object.entries(shapes).map(([k, v]) => `<option value="${k}" ${(q.ratio || ep.ratio) === k ? "selected" : ""}>${esc(v)}${k === ep.ratio ? " · this episode's usual" : ""}</option>`).join("")}</select></div>
      <div><label for="fmt-res">Size</label><select id="fmt-res"><option value="">as the quality below (draft 480P, final 1080P)</option>${["480P", "720P", "1080P"].map((r) => `<option ${q.res === r ? "selected" : ""}>${r}</option>`).join("")}</select></div>
    </div><p class="small muted">The episode stays the same: every shape and size is its own set of videos, with its own picks and its own timeline.</p></section>`;
  view.innerHTML = `<h1>${esc(ep.title || base(ep.path))}</h1>
    ${ep.series ? `<p class="small"><a href="#/bible?path=${encodeURIComponent(ep.series)}">Characters, places and style of the series</a></p>` : ""}
    ${Object.keys(ep.styles || {}).length ? `<div class="row small" style="margin-bottom:12px"><label for="ep-style" style="margin:0">Style of this episode</label>
      <select id="ep-style" style="width:auto"><option value="">The series' default</option>${Object.entries(ep.styles).map(([k, n]) => `<option value="${esc(k)}" ${ep.use_style === k ? "selected" : ""}>${esc(n)}</option>`).join("")}</select>
      <span class="muted">Each style keeps its own videos and picks: try one, compare in Review, switch back.</span></div>` : ""}
    <div class="row small" style="margin-bottom:12px"><label for="ep-backend" style="margin:0">Video model</label>
      <select id="ep-backend" style="width:auto">${Object.entries(ep.backends || {}).map(([k, n]) => `<option value="${esc(k)}" ${ep.backend === k ? "selected" : ""}>${esc(n)}</option>`).join("")}</select>
      <span class="muted">Each model keeps its own videos and picks, and its own prices (shown before you render). Keys go in Settings on the home page.</span></div>
    ${(ep.problems || []).length ? `<section class="card" role="alert"><h2 class="warn">Some shots name what the series doesn't have</h2>
      <ul class="small">${ep.problems.map((pr) => `<li>${esc(pr)}</li>`).join("")}</ul>
      <p class="small muted">Add the missing character or place${ep.series ? ` in <a href="#/bible?path=${encodeURIComponent(ep.series)}">the series' characters, places and style</a>` : ""}, or change those shots below and Save. Videos can be made again once this is fixed.</p></section>` : ""}
    <div class="tabs" role="navigation">${link("shots", "1 · Narration and shots")}${link("render", "2 · Price and render")}${link("review", "3 · Review")}${link("export", "4 · Export")}${link("comic", "Comic")}</div>
    ${fmtBar}<div id="pane"></div>`;
  const epBackend = document.getElementById("ep-backend");
  if (epBackend) epBackend.onchange = async () => {
    try { await api("POST", "/api/episode-backend", { path: q.path, backend: epBackend.value }); toast("Video model changed"); render(); }
    catch (e) { fail(e); }
  };
  const epStyle = document.getElementById("ep-style");
  if (epStyle) epStyle.onchange = async () => {
    try { await api("POST", "/api/episode-style", { path: q.path, style: epStyle.value }); toast("Style changed"); render(); }
    catch (e) { fail(e); }
  };
  if (fmtBar) {
    const refmt = () => { const r = document.getElementById("fmt-ratio").value, s = document.getElementById("fmt-res").value;
      go(`#/episode?path=${encodeURIComponent(q.path)}&tab=${tab}${s ? "&res=" + s : ""}${r && r !== ep.ratio ? "&ratio=" + encodeURIComponent(r) : ""}`); };
    document.getElementById("fmt-ratio").onchange = refmt; document.getElementById("fmt-res").onchange = refmt;
  }
  q.fmt = { resolution: q.res || "", ratio: q.ratio || "" };
  q.fmtq = `&resolution=${q.fmt.resolution}&ratio=${encodeURIComponent(q.fmt.ratio)}`;
  const pane = document.getElementById("pane");
  if (tab === "shots") return shotsPane(pane, ep, q);
  if (tab === "render") return renderPane(pane, ep, q);
  if (tab === "review") return reviewPane(pane, ep, q);
  if (tab === "export") return exportPane(pane, ep, q);
  if (tab === "comic") return comicPane(pane, ep, q);
}

function shotsPane(pane, ep, q) {
  const shots = ep.shots.map((s) => ({ characters: [], pictures: {}, ...s }));
  // The pictures of a character that go with a shot: the shot's own choice, else the default.
  const allPics = (k) => (ep.pictures[k] || []).map((p) => p.name);
  const defaultPics = (k) => (ep.character_pictures === "all" ? allPics(k) : allPics(k).slice(0, 1));
  const chosenPics = (s, k) => (s.pictures[k] && s.pictures[k].length ? s.pictures[k] : defaultPics(k));
  // Wan's prompt is written by the AI from the instruction: now (Generate) or when rendering.
  const promptState = (s) => {
    if (!(s.instruction || "").trim()) return s.action ? "" : "Write an instruction, or use Fill empty shots with AI below.";
    if (s.written_from !== s.instruction) return s.action
      ? "The instruction changed: the AI rewrites this prompt when you render, or press Generate now."
      : "Not written yet: the AI writes it when you render, or press Generate to read it first.";
    return "Written from your instruction. Edit it if you like.";
  };
  // Camera: three dropdowns (framing, angle, movement) that make one "camera" line, e.g.
  // "medium shot, eye level, static". A line that doesn't fit them is kept as written text.
  const CAM = ep.camera_options || { framing: [], angle: [], movement: [] };
  const CAM_KEYS = ["framing", "angle", "movement"];
  const camParts = (camera) => {
    const out = {};
    for (const part of (camera || "").split(",").map((x) => x.trim()).filter(Boolean)) {
      const k = CAM_KEYS.find((key) => CAM[key].some(([term]) => term === part.toLowerCase()));
      if (!k || out[k]) return null;  // not from the lists: written by hand
      out[k] = part.toLowerCase();
    }
    return out;
  };
  const camHtml = (s, i) => {
    const parts = s.camCustom ? null : camParts(s.camera);
    if (!parts) return `<div class="row"><input type="text" dir="auto" id="cam-${i}" data-f="${i}:camera" value="${esc(s.camera || "")}"
        aria-label="${esc(s.id)} camera" style="flex:1"><button type="button" data-camlists="${i}">Choose from lists</button></div>`;
    return `<div class="cam">${CAM_KEYS.map((k) => `<select data-cam="${i}:${k}" aria-label="${esc(s.id)} camera ${k}">
        <option value="">${k}: AI chooses</option>${CAM[k].map(([term, hint]) =>
          `<option value="${esc(term)}" ${parts[k] === term ? "selected" : ""}>${esc(term)} (${esc(hint)})</option>`).join("")}</select>`).join("")}
      <button type="button" class="linkish" data-camown="${i}">Write my own</button></div>`;
  };
  // A scene's place: one dropdown sets it on every shot of the scene (a shot can still differ).
  const scenePlace = (n) => {
    const places = [...new Set(shots.filter((s) => String(s.scene) === String(n)).map((s) => s.location || ""))];
    return places.length === 1 ? places[0] : "__mixed";
  };
  const sceneHead = (n) => {
    const v = scenePlace(n);
    return `<section class="card scene-head"><div class="row"><h2 style="margin:0">Scene ${esc(n)}</h2>
      <label for="scpl-${esc(n)}" class="small" style="margin:0 0 0 auto">Place for the whole scene</label>
      <select id="scpl-${esc(n)}" data-scenepl="${esc(n)}">
        ${v === "__mixed" ? '<option value="__mixed" selected>(different places)</option>' : ""}
        <option value="" ${v === "" ? "selected" : ""}>(none)</option>
        ${Object.entries(ep.locations).map(([k, name]) => `<option value="${esc(k)}" ${v === k ? "selected" : ""}>${esc(name)}</option>`).join("")}
      </select></div></section>`;
  };
  // Every character in the shot shows what goes to Wan: their pictures (a choice when there are several),
  // or a note that they have none.
  const picsHtml = (s, i) => s.characters.map((k) => {
    const pics = ep.pictures[k] || [];
    const who = esc(ep.characters[k] || k);
    if (!(k in ep.characters)) return `<div class="pic-row"><span class="small">${who} <span class="bad">isn't in the series: add them under Characters, or untick them above</span></span></div>`;
    if (!pics.length) return `<div class="pic-row"><span class="small">${who} <span class="warn">no picture: Wan only has the description (add one under Characters)</span></span></div>`;
    if (pics.length === 1) return `<div class="pic-row"><span class="small">${who} <span class="muted">(the only picture)</span></span>
      <div class="photos"><span class="pic on"><img src="${media(pics[0].path)}" alt="${esc(pics[0].name)}"><span class="badge">Main</span></span></div></div>`;
    const on = chosenPics(s, k);
    return `<div class="pic-row"><span class="small">${who}${s.pictures[k] ? "" : ' <span class="muted">(default)</span>'}</span>
      <div class="photos">${ep.pictures[k].map((p, n) => `<label class="pic ${on.includes(p.name) ? "on" : ""}">
        <input type="checkbox" data-pic="${i}:${esc(k)}:${n}" ${on.includes(p.name) ? "checked" : ""} aria-label="Use ${esc(p.name)} for ${esc(ep.characters[k] || k)} in ${esc(s.id)}">
        <img src="${media(p.path)}" alt="">${n === 0 ? '<span class="badge">Main</span>' : ""}</label>`).join("")}</div></div>`;
  }).join("");
  // A subtitle file, if there is one, is what you'd split from.
  const preferred = ep.sources.find((f) => /\.(srt|vtt)$/i.test(f));
  const sourceOpts = ep.sources.map((f) => `<option ${f === preferred ? "selected" : ""}>${esc(f)}</option>`).join("");
  // A character the shot names but the series doesn't have stays ticked, marked, so it can be unticked.
  const charChips = (s, i) => Object.entries(ep.characters).map(([k, name]) =>
    `<label class="chip"><input type="checkbox" data-char="${i}:${esc(k)}" ${s.characters.includes(k) ? "checked" : ""}>${esc(name)}</label>`).join("")
    + s.characters.filter((k) => !(k in ep.characters)).map((k) =>
    `<label class="chip bad" title="Not in the series: add them under Characters, or untick here and Save"><input type="checkbox" data-char="${i}:${esc(k)}" checked>${esc(k)} (missing)</label>`).join("");
  const locOpts = (s) => `<option value="">(none)</option>` + Object.entries(ep.locations).map(([k, name]) =>
    `<option value="${esc(k)}" ${s.location === k ? "selected" : ""}>${esc(name)}</option>`).join("")
    + (s.location && !(s.location in ep.locations) ? `<option value="${esc(s.location)}" selected>${esc(s.location)} (missing: not in the series)</option>` : "");
  const subtitleFiles = ep.sources.filter((f) => /\.(srt|vtt)$/i.test(f));
  // Planning with an outside AI chat: copy the instructions, paste the answer back.
  function outsideCard() {
    return `<section class="card">
      <h2>Plan the shots with another AI</h2>
      <p class="small muted">With ChatGPT, Claude, Gemini or any AI chat. It decides which subtitle lines make each shot, the scenes, who is in each shot, the place, the camera and what happens; the lines keep their timing.</p>
      ${subtitleFiles.length ? `
        ${subtitleFiles.length > 1 ? `<label for="out-src">Subtitle file</label><select id="out-src">${subtitleFiles.map((f) => `<option>${esc(f)}</option>`).join("")}</select>` : `<input type="hidden" id="out-src" value="${esc(subtitleFiles[0])}">`}
        <div class="row" style="margin-top:8px"><button type="button" id="out-copy">1 · Copy the instructions</button><span class="small muted" id="out-copied"></span></div>
        <textarea id="out-text" rows="6" readonly hidden aria-label="The instructions to copy"></textarea>
        <label for="out-answer">2 · Paste them into the AI chat, then paste its whole answer here</label>
        <textarea id="out-answer" rows="5" dir="ltr" placeholder='{"shots": [...]}'></textarea>
        <div class="row" style="margin-top:8px"><button type="button" class="primary" id="out-make">3 · Make the shots</button></div>
        <div id="out-notes" class="small" aria-live="polite"></div>`
      : '<p class="small">Add an .srt subtitle file of the recording first (DaVinci: Timeline › Create Subtitles from Audio, or a site such as TurboScribe), then come back here.</p>'}
    </section>`;
  }
  pane.innerHTML = `
    <section class="card">
      <h2>Narration</h2>
      ${ep.audio_url ? `<audio controls src="${media(ep.audio_url)}" style="width:100%"></audio><p class="small muted">${esc(ep.audio_file)}</p>` : '<p class="muted">No recording yet. Add the episode\'s narration (or an .srt subtitle file).</p>'}
      <label for="rec">Add a recording or an .srt file</label><input id="rec" type="file" accept="audio/*,.srt,.vtt,.m4a,.wav,.mp3">
      <label for="script">The text you read (optional): splitting takes the narration lines from it, and only their timing from the recording</label>
      <textarea dir="auto" id="script" rows="5" placeholder="Paste the text of the recording here, or load a .txt file">${esc(ep.script || "")}</textarea>
      <div class="row" style="margin-top:6px"><button type="button" id="save-script">Save the text</button>
        <label class="small" for="script-file">or load a .txt file</label><input id="script-file" type="file" accept=".txt,text/plain">
        <span class="small muted" id="script-st"></span></div>
      ${ep.sources.length ? `<div class="two"><div><label for="src">Split into shots from</label><select id="src">${sourceOpts}</select></div>
        <div><label for="lang">Language spoken</label><select id="lang"><option value="">detect</option><option value="he">Hebrew</option><option value="en">English</option></select></div></div>
        <label class="chip" id="per-line-wrap" style="margin-top:10px"><input type="checkbox" id="per-line" checked> One shot per subtitle line (an .srt you divided yourself)</label>
        <div class="row" style="margin-top:10px"><button id="split">Split into shots</button><span class="small muted">Shots break where sentences end, 4–10 seconds each. Transcribing a recording takes a few minutes the first time.</span></div>
        <div id="split-progress" class="small" aria-live="polite" style="margin-top:8px"></div>` : ""}
    </section>
    ${outsideCard()}
    <form id="shots">
      ${shots.map((s, i) => `${i === 0 || String(s.scene) !== String(shots[i - 1].scene) ? sceneHead(s.scene) : ""}<section class="card shot" data-i="${i}">
        <div class="head"><span class="id">${esc(s.id)}</span>
          <label class="small muted" style="margin:0">scene <input type="number" min="1" step="1" aria-label="${esc(s.id)} scene" data-f="${i}:scene" value="${esc(s.scene ?? 1)}" style="width:60px"></label>
          <input type="number" step="0.01" aria-label="${esc(s.id)} start (seconds)" data-f="${i}:start" value="${s.start}" style="width:90px"> –
          <input type="number" step="0.01" aria-label="${esc(s.id)} end (seconds)" data-f="${i}:end" value="${s.end}" style="width:90px">
          <span class="muted small">${fmt(s.end - s.start)} s</span>
          <button type="button" class="danger" data-del="${i}" style="margin-left:auto">Delete shot</button></div>
        <label for="txt-${i}">Narration: the words heard during this shot (from your recording; the AI reads it, Wan doesn't)</label><textarea dir="auto" id="txt-${i}" data-f="${i}:text" rows="2">${esc(s.text || "")}</textarea>
        <label for="own-${i}">Your own photo or video instead of generating (optional: a file path from the episode folder, e.g. ../01_Photos/dror_grandpa.jpg)</label>
        <input type="text" dir="ltr" id="own-${i}" data-f="${i}:own" value="${esc(s.own || "")}" placeholder="leave empty to generate this shot with Wan">
        ${s.own ? '<p class="small muted">This shot uses your file as it is: it costs nothing and goes on the DaVinci timeline at export (a photo gets a slow push-in). The fields below are not used.</p>' : ""}
        <label>Characters in the shot</label><div class="chips">${charChips(s, i) || '<span class="muted small">Add characters to the series first.</span>'}</div>
        <div data-pics="${i}">${picsHtml(s, i)}</div>
        <div class="two"><div><label for="loc-${i}">Place (its description and photo go to Wan)</label><select id="loc-${i}" data-f="${i}:location">${locOpts(s)}</select></div>
          <div><label>Camera: how the shot is filmed</label><div data-camwrap="${i}">${camHtml(s, i)}</div></div></div>
        <label for="ins-${i}">Instruction: what happens in this shot (any language)</label>
        <textarea dir="auto" id="ins-${i}" data-f="${i}:instruction" rows="2">${esc(s.instruction || "")}</textarea>
        <div class="row" style="margin-top:6px"><button type="button" data-gen="${i}">Generate prompt for Wan</button>
          <span class="small muted" data-st="${i}">${esc(promptState(s))}</span></div>
        <label for="act-${i}">Prompt for Wan (English, written by the AI)</label>
        <textarea dir="auto" id="act-${i}" data-f="${i}:action">${esc(s.action || "")}</textarea>
      </section>`).join("") || '<p class="muted">No shots yet: split the narration above, or add a shot.</p>'}
      <div class="sticky-save"><button class="primary" type="submit">Save shots</button>
        <button type="button" id="add-shot">Add a shot</button>
        <button type="button" id="direct">Fill empty shots with AI</button>
        <span class="muted small" id="dirty"></span></div>
    </form>`;
  const dirty = () => (document.getElementById("dirty").textContent = "unsaved changes");
  const form = document.getElementById("shots");
  form.addEventListener("input", (ev) => {
    const el = ev.target;
    if (el.dataset.scenepl !== undefined) {
      if (el.value === "__mixed") return;
      shots.forEach((s, j) => {
        if (String(s.scene) !== el.dataset.scenepl) return;
        s.location = el.value || null;
        const sel = form.querySelector(`#loc-${j}`); if (sel) sel.value = el.value;
        form.querySelector(`.shot[data-i="${j}"]`).classList.add("changed");
      });
      const mixed = el.querySelector('option[value="__mixed"]'); if (mixed) mixed.remove();
      return dirty();
    }
    if (el.dataset.f) { const [i, f] = el.dataset.f.split(":"); const s = shots[i]; s[f] = el.type === "number" ? Number(el.value) : el.value;
      if (f === "location") { const head = form.querySelector(`[data-scenepl="${s.scene}"]`);
        if (head) head.outerHTML = sceneHead(s.scene).match(/<select[\s\S]*<\/select>/)[0]; }
      if (f === "action" && (s.instruction || "").trim()) s.written_from = s.instruction;  // a prompt edited by hand is kept
      if (f === "action" || f === "instruction") form.querySelector(`[data-st="${i}"]`).textContent = promptState(s);
      dirty(); el.closest(".shot").classList.add("changed"); }
    if (el.dataset.char) { const [i, k] = el.dataset.char.split(":"); const list = shots[i].characters;
      el.checked ? list.includes(k) || list.push(k) : (list.splice(list.indexOf(k), 1), delete shots[i].pictures[k]);
      form.querySelector(`[data-pics="${i}"]`).innerHTML = picsHtml(shots[i], i); dirty(); el.closest(".shot").classList.add("changed"); }
    if (el.dataset.cam) { const [i] = el.dataset.cam.split(":"); const s = shots[i];
      const wrap = form.querySelector(`[data-camwrap="${i}"]`);
      s.camera = CAM_KEYS.map((k) => wrap.querySelector(`[data-cam="${i}:${k}"]`).value).filter(Boolean).join(", ");
      dirty(); el.closest(".shot").classList.add("changed"); }
    if (el.dataset.pic) { const [i, k, n] = el.dataset.pic.split(":"); const s = shots[i]; const card = el.closest(".shot");
      const name = allPics(k)[Number(n)];
      let picked = chosenPics(s, k).filter((x) => x !== name);
      if (el.checked) picked = allPics(k).filter((x) => x === name || picked.includes(x));  // keep the bible's order
      if (!picked.length) { toast("Keep at least one picture"); picked = [name]; }
      const same = picked.length === defaultPics(k).length && picked.every((x, j) => x === defaultPics(k)[j]);
      if (same) delete s.pictures[k]; else s.pictures[k] = picked;
      form.querySelector(`[data-pics="${i}"]`).innerHTML = picsHtml(s, i); dirty(); card.classList.add("changed"); }
  });
  form.querySelectorAll("[data-del]").forEach((b) => (b.onclick = () => { const i = Number(b.dataset.del);
    if (confirm(`Delete ${shots[i].id}?`)) { shots.splice(i, 1); save(); } }));
  document.getElementById("add-shot").onclick = () => {
    const last = shots[shots.length - 1];
    const nums = shots.map((s) => parseInt(String(s.id).replace(/\D/g, ""), 10)).filter((n) => !isNaN(n));
    const id = "S" + String((nums.length ? Math.max(...nums) : 0) + 1).padStart(2, "0");
    const start = last ? last.end : 0;
    shots.push({ id, start, end: start + 5, scene: (last ? Number(last.scene) || 0 : 0) + 1, characters: [], text: "", action: "", camera: "" });
    save();
  };
  form.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-camown],[data-camlists]"); if (!b) return;
    const i = b.dataset.camown ?? b.dataset.camlists; const s = shots[i];
    if (b.dataset.camlists !== undefined) {
      if (s.camera && !camParts(s.camera) && !confirm("Replace the camera text with choices from the lists?")) return;
      if (!camParts(s.camera)) s.camera = "";
      s.camCustom = false;
    } else s.camCustom = true;
    form.querySelector(`[data-camwrap="${i}"]`).innerHTML = camHtml(s, i);
    if (s.camCustom) form.querySelector(`#cam-${i}`).focus();
    dirty();
  });
  form.querySelectorAll("[data-gen]").forEach((b) => (b.onclick = async () => {
    const s = shots[Number(b.dataset.gen)];
    b.disabled = true; form.querySelector(`[data-st="${b.dataset.gen}"]`).textContent = "writing… (up to a minute)";
    try {
      await api("POST", "/api/shots", { path: q.path, shots: shots.map(({ camCustom, ...s }) => s) });  // the instruction as it is on screen
      await api("POST", "/api/prompts", { path: q.path, shots: [s.id], again: true });
      toast(`Wrote ${s.id}'s prompt`); episode(q);
    } catch (e) { b.disabled = false; form.querySelector(`[data-st="${b.dataset.gen}"]`).textContent = ""; fail(e); }
  }));
  document.getElementById("direct").onclick = async () => {
    try { toast("Asking the AI writer…"); const r = await api("POST", "/api/direct", { path: q.path });
      toast(`Filled ${r.changed.length} shot(s)`); episode(q); } catch (e) { fail(e); }
  };
  async function save() {
    try { await api("POST", "/api/shots", { path: q.path, shots: shots.map(({ camCustom, ...s }) => s) }); toast("Shots saved"); episode(q); } catch (e) { fail(e); }
  }
  form.onsubmit = (ev) => { ev.preventDefault(); save(); };
  document.getElementById("rec").onchange = async (ev) => {
    try { for (const f of ev.target.files) await upload(q.path, "audio", "", f); toast("Added"); episode(q); } catch (e) { fail(e); }
  };
  const split = document.getElementById("split");
  // Splitting runs in the background: the button stays busy and a line shows how far it got,
  // also after the page is reopened, so it isn't pressed again.
  async function followSplit(id) {
    const out = document.getElementById("split-progress");
    if (split) { split.disabled = true; split.textContent = "Splitting…"; }
    const t0 = Date.now(); let last = "Starting…";
    const show = () => { if (out) out.innerHTML = `<span class="spinner" aria-hidden="true"></span> ${esc(last)} <span class="muted">· ${Math.floor((Date.now() - t0) / 60000)}:${String(Math.floor((Date.now() - t0) / 1000) % 60).padStart(2, "0")} so far</span>`; };
    show(); const tick = setInterval(show, 1000);
    try {
      const j = await waitJob(id, (l) => { last = l; show(); });
      clearInterval(tick);
      if (j.status === "done") { toast(last); episode(q); return; }
      if (out) out.textContent = ""; fail(new Error(last));
    } catch (e) { clearInterval(tick); if (out) out.textContent = ""; fail(e); }
    if (split) { split.disabled = false; split.textContent = "Split into shots"; }
  }
  const outCopy = document.getElementById("out-copy");
  if (outCopy) outCopy.onclick = async () => {
    try {
      const r = await api("POST", "/api/outside", { path: q.path, source: document.getElementById("out-src").value });
      const box = document.getElementById("out-text"); box.value = r.text;
      try { await navigator.clipboard.writeText(r.text); document.getElementById("out-copied").textContent = "copied: paste it into the AI chat"; }
      catch { box.hidden = false; box.select(); document.getElementById("out-copied").textContent = "select all the text below and copy it (Cmd+C)"; }
    } catch (e) { fail(e); }
  };
  const outMake = document.getElementById("out-make");
  if (outMake) outMake.onclick = async () => {
    const answer = document.getElementById("out-answer").value;
    if (!answer.trim()) return fail(new Error("paste the AI's answer first"));
    if (shots.length && !confirm("This replaces all the shots in this episode. Continue?")) return;
    outMake.disabled = true;
    try {
      const r = await api("POST", "/api/outside-import", { path: q.path, source: document.getElementById("out-src").value, answer });
      toast(`Made ${r.shots.length} shots` + (r.notes.length ? " (see the notes)" : ""));
      await episode(q);
      const notes = document.getElementById("out-notes");
      if (notes && r.notes.length) notes.innerHTML = "<b>Notes:</b><ul>" + r.notes.map((n) => `<li>${esc(n)}</li>`).join("") + "</ul>";
    } catch (e) { fail(e); outMake.disabled = false; }
  };
  const scriptBox = document.getElementById("script");
  const saveScript = () => api("POST", "/api/script", { path: q.path, text: scriptBox.value });
  scriptBox.addEventListener("input", () => (document.getElementById("script-st").textContent = "unsaved"));
  document.getElementById("save-script").onclick = async () => {
    try { await saveScript(); ep.script = scriptBox.value; document.getElementById("script-st").textContent = "saved"; } catch (e) { fail(e); }
  };
  document.getElementById("script-file").onchange = async (ev) => {
    const f = ev.target.files[0]; if (!f) return;
    scriptBox.value = await f.text(); document.getElementById("save-script").click();
  };
  if (split) split.onclick = async () => {
    const force = shots.length > 0;
    if (force && !confirm("This replaces all the shots in this episode. Continue?")) return;
    split.disabled = true;
    try {
      if (scriptBox.value !== (ep.script || "")) { await saveScript(); ep.script = scriptBox.value; }  // the text as on screen
      const j = await api("POST", "/api/split", { path: q.path, source: document.getElementById("src").value, language: document.getElementById("lang").value, force,
        per_line: document.getElementById("per-line").checked });
      followSplit(j.id);
    } catch (e) { fail(e); split.disabled = false; }
  };
  // "One shot per subtitle line" applies to subtitle files only.
  const srcSel = document.getElementById("src");
  const showPerLine = () => { const w = document.getElementById("per-line-wrap"); if (w && srcSel) w.hidden = !/\.(srt|vtt)$/i.test(srcSel.value); };
  if (srcSel) { srcSel.onchange = showPerLine; showPerLine(); }
  if (ep.running && ep.running.kind === "split") followSplit(ep.running.id);
  else if (ep.running && split) { split.disabled = true; split.title = "Wait until the videos are made"; }
}

async function renderPane(pane, ep, q) {
  pane.innerHTML = `<section class="card">
      <div class="two"><div><label for="pass">Quality</label><select id="pass">${ep.passes.map((p) => `<option value="${p}">${p === "draft" ? "draft: try things out" : p === "final" ? "final: only the takes you picked" : p}</option>`).join("")}</select></div>
        <div><label for="only">Only these shots (optional, e.g. S03,S07)</label><input id="only" type="text"></div></div>
      <label for="takes">Takes per shot (more takes = more choice, more cost)</label><input id="takes" type="number" min="1" max="5" placeholder="as set for this quality">
      <div class="row" style="margin-top:12px"><button id="price">Check the price</button></div>
    </section><div id="plan"></div><div id="job"></div>`;
  const opts = () => ({ pass: document.getElementById("pass").value, shots: document.getElementById("only").value.split(",").map((s) => s.trim().toUpperCase()).filter(Boolean), takes: document.getElementById("takes").value });
  document.getElementById("price").onclick = async () => {
    const o = opts();
    try {
      const p = await api("GET", `/api/plan?path=${encodeURIComponent(q.path)}&pass=${o.pass}&shots=${o.shots.join(",")}&takes=${o.takes}${q.fmtq}`);
      const rows = p.items.map((i) => `<tr><td>${esc(i.shot)}</td><td class="num">${i.take}</td><td>${{ cached: "done", resume: "running", new: "new", waits: "new (after the previous shot)", blocked: "blocked", own: "your photo" }[i.status] || i.status}</td>
        <td class="num">${i.seconds ?? ""}</td><td class="num">${i.status === "cached" ? "" : fmt(i.estimate)}</td>
        <td>${i.note ? `<span class="warn small">${esc(i.note)}</span>` : ""}${i.prompt ? `<details><summary class="small">text sent to Wan</summary><pre class="prompt">${esc(i.prompt)}</pre></details>` : ""}</td></tr>`).join("");
      const over = p.budget && p.total > p.budget;
      document.getElementById("plan").innerHTML = `<section class="card"><table><thead><tr><th>Shot</th><th class="num">Take</th><th>Status</th><th class="num">Seconds</th><th class="num">Price (${esc(p.currency)})</th><th></th></tr></thead><tbody>${rows}</tbody></table>
        <p>${p.new} new video(s) at ${esc(p.resolution)}, ${esc(p.ratio)}: about <b>${fmt(p.total)} ${esc(p.currency)}</b>${p.backend === "fake" ? " (practice mode: free placeholder clips)" : ""}.
        ${over ? `<span class="warn">Over this episode's budget of ${p.budget}; only the first videos that fit will be made.</span>` : ""}</p>
        ${p.new ? `<button class="primary" id="go">Make ${p.new} video(s) for about ${fmt(p.total)} ${esc(p.currency)}</button>`
          : p.items.every((i) => i.status === "own")
          ? `<p class="ok">Nothing to make: ${p.items.length > 1 ? "these shots use" : "this shot uses"} your own photo or video. Wan isn't used and it costs nothing; <b>4 · Export</b> puts ${p.items.length > 1 ? "them" : "it"} on the DaVinci timeline (a photo gets a slow push-in).</p>`
          : `<p class="ok">Everything is already made: these shots already have a take of exactly this text and pictures.</p>
             <p class="small muted">To try again with the same text, make another take (the old ones stay, and you pick in Review). If you changed something in the files, press ↻ Reload first.${p.own ? " Shots marked “your photo” are never made: Export puts them on the timeline." : ""}</p>
             <button id="more">Make one more take of each</button>`}</section>`;
      const moreBtn = document.getElementById("more");
      if (moreBtn) moreBtn.onclick = () => {
        // one take more than the highest take each shot has now
        document.getElementById("takes").value = Math.min(5, Math.max(1, ...p.items.filter((i) => i.status !== "own").map((i) => i.take)) + 1);
        document.getElementById("price").click();
      };
      const goBtn = document.getElementById("go");
      if (goBtn) goBtn.onclick = async () => {
        if (!confirm(`Make ${p.new} video(s) for about ${fmt(p.total)} ${p.currency}?`)) return;
        goBtn.disabled = true;
        try { const job = await api("POST", "/api/render", { path: q.path, pass: o.pass, shots: o.shots, takes: o.takes, ...q.fmt }); follow(job.id); } catch (e) { fail(e); goBtn.disabled = false; }
      };
    } catch (e) { fail(e); }
  };
  async function follow(id) {
    const box = document.getElementById("job");
    box.innerHTML = `<section class="card"><div class="row"><h2 style="margin:0">Making the videos <span id="jstat" class="muted small">running…</span></h2>
        <button type="button" class="danger" id="stop" style="margin-left:auto">Stop</button></div><div class="log" id="log" aria-live="polite"></div>
      <p class="small muted">You can leave this page open; four shots are made at a time. If you close the app, start it again and render again: running shots are collected, not paid twice.</p></section>`;
    document.getElementById("stop").onclick = async (ev) => {
      if (!confirm("Stop making the videos?\n\nShots not sent yet won't be made, and shots still waiting in Alibaba's queue are cancelled (not charged). Shots Alibaba already started finish there and are charged; render again later to collect them.")) return;
      ev.currentTarget.disabled = true; document.getElementById("jstat").textContent = "stopping…";
      try { await api("POST", "/api/stop", { id }); } catch (e) { fail(e); }
    };
    let since = 0;
    const tick = async () => {
      try {
        const j = await api("GET", `/api/job?id=${id}&since=${since}`);
        since = j.next; const log = document.getElementById("log");
        if (!log) return;
        log.textContent += j.lines.map((l) => l + "\n").join(""); log.scrollTop = log.scrollHeight;
        if (j.status === "running") return setTimeout(tick, 2000);
        document.getElementById("jstat").textContent = j.status === "done" ? "finished" : j.status === "stopped" ? "stopped" : "stopped with an error";
        const stop = document.getElementById("stop"); if (stop) stop.remove();
        if (j.status === "done" || j.status === "stopped") box.querySelector("section").insertAdjacentHTML("beforeend", `<a href="#/episode?path=${encodeURIComponent(q.path)}&tab=review${q.res ? "&res=" + q.res : ""}${q.ratio ? "&ratio=" + encodeURIComponent(q.ratio) : ""}">Review the takes →</a>`);
      } catch (e) { fail(e); }
    };
    tick();
  }
}

async function reviewPane(pane, ep, q) {
  const pass = q.pass || "draft";
  const t = await api("GET", `/api/takes?path=${encodeURIComponent(q.path)}&pass=${pass}${q.fmtq}`);
  const keepFmt = `${q.res ? "&res=" + q.res : ""}${q.ratio ? "&ratio=" + encodeURIComponent(q.ratio) : ""}`;
  pane.innerHTML = `${ep.passes.length > 1 ? `<div class="tabs">${ep.passes.map((p) => `<a href="#/episode?path=${encodeURIComponent(q.path)}&tab=review&pass=${p}${keepFmt}" class="${p === pass ? "on" : ""}">${p}</a>`).join("")}</div>` : ""}
    <section class="card"><div class="row">${HOSTED ? "" : '<button type="button" id="edit-folder">Show the DaVinci folder</button>'}
      <span class="small muted"><b>Use this take</b> saves it in the episode's <b>edit</b> folder as the shot's clip (S03.mp4), in place of the old one, so DaVinci's timeline shows it. ${HOSTED ? "To get the clips, use <b>4 · Export</b>." : "Nothing to download: the browser's own download always goes to Downloads."}</span></div></section>
    ${ep.audio_url ? `<audio id="narr" src="${media(ep.audio_url)}" preload="auto"></audio>` : ""}
    ${t.shots.map((s) => `<section class="card">
      <div class="row"><b>${esc(s.id)}</b><span class="muted small">${tc(s.start)}–${tc(s.end)}</span></div>
      <div dir="auto">${esc(s.text)}</div><div class="muted small">${esc(s.action)}</div>
      ${s.error ? `<p class="bad small">Last attempt failed: ${esc(s.error)}</p>` : ""}
      <div class="takes">${s.takes.map((k) => `<div class="take ${k.key === s.chosen ? "chosen" : ""}">
        <video controls controlslist="nodownload" preload="metadata" src="${media(k.file)}"></video>
        <div class="row" style="margin-top:6px"><span class="small muted" title="take ${k.take} of this version">render ${k.number}</span>
          <button data-play="${s.start}:${s.end}">Play with narration</button>
          ${k.key === s.picked ? `<span class="ok small">✓ in the DaVinci folder as ${esc(s.id)}.mp4</span>` : `<button data-pick="${esc(s.id)}:${k.key}" title="Saves this take as ${esc(s.id)}.mp4 in the episode's edit folder, where DaVinci's timeline takes it from">Use this take: save to the DaVinci folder</button>`}</div>
        ${k.key === s.chosen && k.key !== s.picked ? '<div class="small muted">used in the export until you pick one</div>' : ""}</div>`).join("")
        || `<p class="muted">No take of this version yet.${s.older ? ` ${s.older} older take(s) exist: <button data-keep="${esc(s.id)}">Keep the old take</button>` : ""}</p>`}</div>
    </section>`).join("")}`;
  const narr = document.getElementById("narr"); let stopAt = null;
  if (narr) narr.addEventListener("timeupdate", () => { if (stopAt !== null && narr.currentTime >= stopAt) { narr.pause(); stopAt = null; } });
  pane.querySelectorAll("[data-play]").forEach((b) => (b.onclick = () => {
    const [start, end] = b.dataset.play.split(":").map(Number); const v = b.closest(".take").querySelector("video");
    v.currentTime = 0; v.muted = true; v.play(); if (narr) { narr.currentTime = start; stopAt = end; narr.play(); }
  }));
  pane.querySelectorAll("[data-pick]").forEach((b) => (b.onclick = async () => {
    const [shot, key] = b.dataset.pick.split(":");
    try {
      const r = await api("POST", "/api/pick", { path: q.path, shot, pass, key, ...q.fmt });
      if (r.edit_file) toast(`${shot}: saved as ${r.edit_file}, in place of the old one; DaVinci's timeline shows the new take`);
      reviewPane(pane, ep, q);
    } catch (e) { fail(e); }
  }));
  const editFolder = document.getElementById("edit-folder");
  if (editFolder) editFolder.onclick = async () => {
    try { const r = await api("POST", "/api/edit-folder", { path: q.path, ...q.fmt }); toast(`Opened ${r.folder}`); } catch (e) { fail(e); }
  };
  pane.querySelectorAll("[data-keep]").forEach((b) => (b.onclick = async () => {
    try { await api("POST", "/api/keep", { path: q.path, shots: [b.dataset.keep], ...q.fmt }); reviewPane(pane, ep, q); } catch (e) { fail(e); }
  }));
}

// -- comics mode: the episode as a comic book, one drawn panel per shot --------------------------
async function comicPane(pane, ep, q) {
  const c = await api("GET", "/api/comic?path=" + encodeURIComponent(q.path));
  const drawn = c.panels_list.filter((p) => p.file).length;
  pane.innerHTML = `<section class="card">
      <h2>The episode as a comic book</h2>
      <p class="small muted">Each shot becomes one drawn panel, from its action, with the characters' main pictures, the place and the style frames as references, so the cast stays the same. The narration of the shot is its caption, set by Storyreel (models write Hebrew badly), so no text is drawn in the pictures. About $${fmt(c.price_each)} a panel; a refused panel isn't charged.</p>
      <p>${drawn} of ${c.panels} panels drawn. ${c.draw.length ? `<b>${c.draw.length}</b> to draw (new or changed shots): about <b>${fmt(c.total)} USD</b>.` : "All panels are up to date."}</p>
      <div class="row">
        ${c.draw.length ? `<button class="primary" id="comic-draw">Draw ${c.draw.length} panel(s) for about ${fmt(c.total)} USD</button>` : ""}
        ${c.page ? `<a class="button" href="${media(c.page)}" target="_blank" rel="noopener">Open the comic (Print › Save as PDF)</a>` : ""}
        ${drawn ? `<button id="comic-page">Update the captions</button>` : ""}
        <span class="small muted" id="comic-out"></span></div>
    </section>
    <div class="grid">${c.panels_list.map((p) => `<section class="card">
      <div class="row" style="justify-content:space-between"><b>${esc(p.id)}</b>
        ${p.file ? `<button type="button" class="small" data-again="${esc(p.id)}">Draw again (~$${fmt(c.price_each)})</button>` : '<span class="muted small">not drawn yet</span>'}</div>
      ${p.file ? `<img src="${media(p.file)}" alt="panel ${esc(p.id)}" style="width:100%;border:2px solid #111;margin-top:6px">` : ""}
      ${p.redraw ? '<p class="small warn">The shot changed since this was drawn.</p>' : ""}
      <p class="small" dir="auto">${esc(p.text || p.instruction || "")}</p></section>`).join("")}</div>`;
  const out = document.getElementById("comic-out");
  const draw = async (body, price) => {
    if (!confirm(`Draw ${price.n} panel(s) for about ${fmt(price.total)} USD? This is charged to your Model Studio account.`)) return;
    try {
      const job = await api("POST", "/api/comic-draw", { path: q.path, ...body });
      out.textContent = "drawing…";
      const done = await waitJob(job.id, (l) => (out.textContent = l));
      toast(done.status === "done" ? "Panels drawn" : "Some panels weren't drawn: see the message");
      comicPane(pane, ep, q);
    } catch (e) { fail(e); }
  };
  const all = document.getElementById("comic-draw");
  if (all) all.onclick = () => draw({}, { n: c.draw.length, total: c.total });
  pane.querySelectorAll("[data-again]").forEach((b) => (b.onclick = () => draw({ shots: [b.dataset.again], again: true }, { n: 1, total: c.price_each })));
  const pg = document.getElementById("comic-page");
  if (pg) pg.onclick = async () => {
    try { await api("POST", "/api/comic-page", { path: q.path }); toast("Comic page updated"); comicPane(pane, ep, q); } catch (e) { fail(e); }
  };
}

function exportPane(pane, ep, q) {
  pane.innerHTML = `<section class="card"><h2>Export to DaVinci Resolve</h2>
    <p>Makes a timeline with every shot at its time, the take you picked (or take 1), and the narration underneath. Each shape and size gets its own timeline file.</p>
    <p class="small muted">The clips go into the episode's <b>edit</b> folder with fixed names (S01.mp4, S02.mp4…). Export once and import the timeline into DaVinci; after that, when you fix a shot and pick its new take in Review, its file there is replaced and DaVinci shows the new take. No need to export again. (If DaVinci still shows the old picture, right-click the clip in the Media Pool › Relink, or reopen the project.)</p>
    <button class="primary" id="exp">Make the timeline</button><div id="out"></div>
    ${HOSTED ? `<p style="margin-top:12px"><a class="button" href="${download({ kind: "davinci", path: q.path, ...q.fmt })}" download>Download for DaVinci (.zip)</a></p>
      <p class="small muted">The timeline with every clip, the narration and the music it uses, in one folder. Unzip it and import the timeline in DaVinci (File › Import › Timeline…); a README inside says what to do if a clip shows as offline.</p>` : ""}</section>
    <section class="card"><h2>A finished video file (no DaVinci)</h2>
    <p>Joins the shots into one video with the narration (and the music) under it, ready to watch or send: each shot's take, your own photos, and black where a shot has no take yet. For titles, colour or a sound mix, use the timeline above.</p>
    <label class="small"><input type="checkbox" id="mov-subs"> Add the subtitles (from the narration's .srt; viewers can switch them on)</label>
    <div class="row" style="margin-top:8px"><button id="mov">Make the video file</button><span class="small muted" id="mov-st"></span></div><div id="mov-out"></div></section>`;
  document.getElementById("mov").onclick = async (ev) => {
    const btn = ev.currentTarget, st = document.getElementById("mov-st");
    btn.disabled = true; st.textContent = "working…";
    try {
      const { id } = await api("POST", "/api/movie", { path: q.path, subtitles: document.getElementById("mov-subs").checked, ...q.fmt });
      const j = await waitJob(id, (l) => (st.textContent = l));
      if (j.status !== "done") throw new Error(j.lines.slice(-1)[0] || "the video wasn't made");
      const r = j.result; st.textContent = "";
      document.getElementById("mov-out").innerHTML = `<p class="ok">Saved: ${esc(r.file)}</p>
        <video src="${media(r.file)}" controls style="max-width:100%;margin-top:8px"></video>
        <p><a href="${media(r.file)}" download="${esc(r.name)}">Download a copy</a></p>
        ${r.notes.length ? `<ul class="small warn">${r.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>` : ""}`;
    } catch (e) { fail(e); st.textContent = ""; }
    btn.disabled = false;
  };
  document.getElementById("exp").onclick = async () => {
    try {
      const r = await api("POST", "/api/export", { path: q.path, ...q.fmt });
      document.getElementById("out").innerHTML = `<p class="ok">Saved: ${esc(r.file)}</p>
        <p>In DaVinci Resolve: <b>File › Import › Timeline…</b> and choose this file. <a href="${media(r.file)}" download="${esc(r.name)}">Download a copy</a></p>
        ${r.notes.length ? `<ul class="small warn">${r.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>` : ""}`;
    } catch (e) { fail(e); }
  };
}

// -- the assistant: a chat that builds the film with the writing AI -----------------
// The model works through the app's own actions; anything that costs money comes back as a
// proposal with its price, and only the Approve button here starts it.
const asPanel = document.getElementById("assistant");
const asLog = document.getElementById("as-log");
const asText = document.getElementById("as-text");
let asFiles = [];  // attached, not sent yet: {file, kind, name}

function asShow(open) {
  asPanel.hidden = !open;
  document.body.classList.toggle("as-open", open);
  document.getElementById("assistant-open").setAttribute("aria-expanded", String(open));
  try { localStorage.setItem("storyreel-assistant", open ? "1" : ""); } catch {}
  if (open) { asLoad(); asText.focus(); }
}

function asDraw(messages) {
  asLog.innerHTML = messages.length ? messages.map((m) => {
    if (m.role === "proposal") {
      const price = `${fmt(m.total)} ${esc(m.currency)}`;
      const state = m.status === "waiting"
        ? `<div class="row" style="margin-top:8px"><button type="button" class="primary" data-approve="${esc(m.id)}">Approve · אישור (${price})</button>
             <button type="button" data-decline="${esc(m.id)}">Not now · לא עכשיו</button></div>`
        : m.status === "approved"
          ? `<p class="small as-progress" data-job="${esc(m.job || "")}" data-videos="${Number(m.videos) || 0}" data-state="${esc(m.job_status || "")}">${asProgressText(m.job_status)}</p>`
          : `<p class="small muted">✗ Not now · לא עכשיו</p>`;
      const where = m.kind === "render" ? `<a class="small" href="#/episode?path=${encodeURIComponent(m.path)}&tab=review">Review the videos · לצפייה בסרטונים</a>`
        : `<a class="small" href="#/bible?path=${encodeURIComponent(m.path)}">See the picture · לצפייה בתמונה</a>`;
      return `<div class="as-proposal ${esc(m.status)}"><div dir="auto">💰 ${esc(m.title)}</div>${state}${m.status === "approved" ? where : ""}</div>`;
    }
    const files = (m.files || []).length ? `<div class="files">📎 ${m.files.map((f) => esc(f.split("-").slice(1).join("-") || f)).join(", ")}</div>` : "";
    return `<div class="as-msg ${m.role}" dir="auto">${asMarkup(m.text)}${files}</div>`;
  }).join("") : `<p class="muted small" dir="auto">Hi! Tell me about the film you want to make: whose story is it, who is in it, and what happens.<br>שלום! ספרו לי על הסרט שאתם רוצים לעשות: של מי הסיפור, מי מופיע בו ומה קורה.</p>`;
  asLog.scrollTop = asLog.scrollHeight;
  asLog.querySelectorAll(".as-progress[data-job]").forEach(asFollow);
  asLog.querySelectorAll("[data-approve]").forEach((b) => (b.onclick = async () => {
    b.disabled = true;
    try {
      const r = await api("POST", "/api/assistant/approve", { id: b.dataset.approve });
      asDraw(r.messages);
      toast("Started · התחיל");
    } catch (e) { b.disabled = false; fail(e); }
  }));
  asLog.querySelectorAll("[data-decline]").forEach((b) => (b.onclick = async () => {
    try { asDraw((await api("POST", "/api/assistant/decline", { id: b.dataset.decline })).messages); } catch (e) { fail(e); }
  }));
}

// What the assistant writes: plain text, with **bold** shown as bold.
const asMarkup = (text) => esc(text).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");

// An approved run, followed until it ends: how many videos are ready, how long it has taken.
const asWatching = new Map();  // job id -> what the run said last
function asProgressText(state, ready = 0, total = 0, secs = 0, last = "") {
  if (state === "done") return `<span class="ok">✓ <bdi>Ready · מוכן</bdi>${total ? ` · <bdi>${ready}/${total}</bdi>` : ""}</span>`;
  if (state === "error" || state === "stopped") return `<span class="bad">✗ ${state === "stopped" ? "Stopped · נעצר" : "Failed · נכשל"}</span> <span class="muted">${esc(last)}</span>`;
  if (state === "running" || state === "") {
    const t = secs ? ` · ${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}` : "";
    return `<span class="spinner"></span> <bdi>Working · בעבודה</bdi>${total ? ` · <bdi>${ready}/${total}</bdi>` : ""}${t ? ` · <bdi>${t.slice(3)}</bdi>` : ""}`;
  }
  return `<span class="ok">✓ Approved · אושר</span>`;
}
async function asFollow(el) {
  const id = el.dataset.job, total = Number(el.dataset.videos) || 0;
  if (!id) { el.innerHTML = asProgressText("approved"); return; }
  if (el.dataset.state === "done" || el.dataset.state === "error") return;
  let w = asWatching.get(id);
  if (w) { el.innerHTML = asProgressText(w.state, w.ready, total, w.secs, w.last); if (w.polling) return; }
  w = w || { state: "running", ready: 0, secs: 0, last: "", since: 0, start: Date.now() };
  w.polling = true; asWatching.set(id, w);
  for (;;) {
    let j;
    try { j = await api("GET", `/api/job?id=${id}&since=${w.since}`); }
    catch { w.polling = false; const live = asLog.querySelector(`.as-progress[data-job="${id}"]`); if (live) live.innerHTML = asProgressText("approved") + ` <span class="muted">(see the Render tab · בלשונית הרינדור)</span>`; return; }
    w.since = j.next;
    j.lines.forEach((l) => { if (/ done → | cached → /.test(l)) w.ready += 1; if (l.trim()) w.last = l.trim(); });
    w.state = j.status; w.secs = Math.round((Date.now() - w.start) / 1000);
    const live = asLog.querySelector(`.as-progress[data-job="${id}"]`);  // the panel may have been redrawn
    if (live) live.innerHTML = asProgressText(w.state, w.ready, total, w.secs, w.last);
    if (j.status !== "running") {
      w.polling = false;
      toast(j.status === "done" ? "Ready · מוכן ✓" : `✗ ${w.last}`, j.status !== "done");
      if (j.status === "done") render();  // the page shows the new takes
      return;
    }
    await new Promise((r) => setTimeout(r, 3000));
  }
}

async function asLoad() {
  try { asDraw((await api("GET", "/api/assistant")).messages); } catch (e) { fail(e); }
}

function asDrawFiles() {
  const box = document.getElementById("as-files");
  box.innerHTML = asFiles.map((f, i) => `<span class="pill">📎 ${esc(f.name)} <button type="button" class="small" data-unattach="${i}" aria-label="Remove">✕</button></span>`).join("");
  box.querySelectorAll("[data-unattach]").forEach((b) => (b.onclick = () => { asFiles.splice(Number(b.dataset.unattach), 1); asDrawFiles(); }));
}

document.getElementById("assistant-open").onclick = () => asShow(asPanel.hidden);
document.getElementById("as-close").onclick = () => asShow(false);
document.getElementById("as-reset").onclick = async () => {
  if (!confirm("Start a new conversation? Your film's files stay. · להתחיל שיחה חדשה? הקבצים של הסרט נשארים.")) return;
  try { asDraw((await api("POST", "/api/assistant/reset", {})).messages); } catch (e) { fail(e); }
};
// Photos and recordings reach the chat three ways: 📎, pasted into the text box, or dropped on the panel.
async function asAttach(files) {
  for (const file of files) {
    // A pasted screenshot comes as "image.png": give it a name that says when it was pasted.
    const name = file.name && file.name !== "image.png" ? file.name
      : `pasted-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.${(file.type.split("/")[1] || "png").replace("jpeg", "jpg")}`;
    try {
      const r = await api("POST", "/api/assistant/attach", file, { "X-Filename": encodeURIComponent(name) });
      asFiles.push({ ...r, name });
    } catch (e) { fail(e); }
  }
  asDrawFiles();
}
const asUsable = (f) => /^(image|audio)\//.test(f.type) || /\.(srt|vtt|m4a)$/i.test(f.name || "");
document.getElementById("as-file").onchange = async (ev) => { await asAttach([...ev.target.files]); ev.target.value = ""; };
asText.addEventListener("paste", (ev) => {
  const files = [...(ev.clipboardData?.files || [])].filter(asUsable);
  if (!files.length) return;  // plain text pastes as usual
  ev.preventDefault();
  asAttach(files);
});
asPanel.addEventListener("dragover", (ev) => { if ([...ev.dataTransfer.types].includes("Files")) { ev.preventDefault(); asPanel.classList.add("as-drop"); } });
asPanel.addEventListener("dragleave", (ev) => { if (!asPanel.contains(ev.relatedTarget)) asPanel.classList.remove("as-drop"); });
asPanel.addEventListener("drop", (ev) => {
  asPanel.classList.remove("as-drop");
  const files = [...ev.dataTransfer.files].filter(asUsable);
  if (!files.length) return;
  ev.preventDefault();
  asAttach(files);
});
asText.addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); document.getElementById("as-form").requestSubmit(); }
});
document.getElementById("as-form").onsubmit = async (ev) => {
  ev.preventDefault();
  const text = asText.value.trim();
  if (!text && !asFiles.length) return;
  const send = document.getElementById("as-send");
  send.disabled = true; asText.disabled = true;
  const files = asFiles.map((f) => f.file);
  asLog.insertAdjacentHTML("beforeend", `<div class="as-msg user" dir="auto">${esc(text)}${files.length ? `<div class="files">📎 ${asFiles.map((f) => esc(f.name)).join(", ")}</div>` : ""}</div><p class="muted small" id="as-wait"><span class="spinner"></span> Working on it… · עובד על זה…</p>`);
  asLog.scrollTop = asLog.scrollHeight;
  try {
    const r = await api("POST", "/api/assistant", { text, files, page: location.hash || "#/" });
    asText.value = ""; asFiles = []; asDrawFiles();
    asDraw(r.messages);
    if (r.changed) render();  // the page shows what the assistant changed
  } catch (e) {
    document.getElementById("as-wait")?.remove(); fail(e);
  } finally { send.disabled = false; asText.disabled = false; asText.focus(); }
};
try { if (localStorage.getItem("storyreel-assistant") === "1" && !(HOSTED && !TOKEN)) asShow(true); } catch {}

// -- save to GitHub: one button, for people who don't use git ----------------------
// On main it makes a new branch (main changes only through a merge on GitHub); on any other
// branch it saves there. The button says how many changes are waiting.
const gitBtn = document.getElementById("git-save");
let gitPath = null;
async function gitRefresh(path) {
  gitPath = path || null;
  if (!gitPath) { gitBtn.hidden = true; return; }
  try {
    const g = await api("GET", "/api/git?path=" + encodeURIComponent(gitPath));
    if (gitPath !== path) return;  // the page changed meanwhile
    gitBtn.hidden = !(g.repo && g.remote);
    const waiting = (g.changes || 0) + (g.unpushed ? 1 : 0);
    gitBtn.textContent = waiting ? `☁ Save to GitHub · ${g.changes || 0} changed` : "☁ Saved on GitHub ✓";
    gitBtn.classList.toggle("primary", waiting > 0);
    gitBtn.dataset.branch = g.branch || "";
    gitBtn.dataset.onMain = g.on_main ? "1" : "";
  } catch { gitBtn.hidden = true; }
}
gitBtn.onclick = async () => {
  const where = gitBtn.dataset.onMain
    ? "Your changes go to GitHub as a new version (a new branch); main stays as it is until it's merged there.\nהשינויים יישמרו ב־GitHub כגרסה חדשה (branch חדש); main לא משתנה עד שממזגים."
    : `Your changes go to GitHub, to the version "${gitBtn.dataset.branch}".\nהשינויים יישמרו ב־GitHub, בגרסה "${gitBtn.dataset.branch}".`;
  if (!confirm(where)) return;
  gitBtn.disabled = true; const label = gitBtn.textContent; gitBtn.textContent = "☁ Saving… · שומר…";
  try {
    let r;
    try { r = await api("POST", "/api/git/save", { path: gitPath }); }
    catch (e) {
      // A save that would delete several characters or places stops first: send it only if that's meant.
      if (!/would delete/.test(e.message) || !confirm(e.message + "\n\nSend it anyway? · לשלוח בכל זאת?")) throw e;
      r = await api("POST", "/api/git/save", { path: gitPath, force: true });
    }
    if (!r.saved) toast("Nothing new to save · אין שינויים חדשים");
    else toast(`Saved to GitHub ✓ (${r.files} file${r.files === 1 ? "" : "s"}, branch ${r.branch})${r.skipped.length ? ` · too big, left out: ${r.skipped.join(", ")}` : ""}`);
  } catch (e) { gitBtn.textContent = label; fail(e); }
  finally { gitBtn.disabled = false; gitRefresh(gitPath); }
};

// -- router ----------------------------------------------------------------------
async function render() {
  const { path, q } = route();
  if (HOSTED && !TOKEN) return login();
  gitRefresh(path === "/bible" || path === "/episode" ? q.path : null);
  try {
    if (path === "/bible") await bible(q);
    else if (path === "/episode") await episode(q);
    else await home(q);
    view.focus({ preventScroll: true });
  } catch (e) {
    view.innerHTML = `<div class="card"><p class="bad">${esc(e.message)}</p><a href="#/">Back to your films</a></div>`;
  }
}
window.addEventListener("hashchange", render);
render();
