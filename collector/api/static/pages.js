/* Symbol search, watchlists, templates and Add New Report (scope 3, 6, 7, 8, 10).
   Uses the helpers of index.html: $, esc, get, send, toast, ask, go, REPORTS, loadReports. */

/* ---------------- shared: schedule editor ---------------- */
const DAY_CHOICES = [["trading", "Trading days"], ["weekdays", "Weekdays"], ["daily", "Every day"], ["mon", "Monday"], ["tue", "Tuesday"],
  ["wed", "Wednesday"], ["thu", "Thursday"], ["fri", "Friday"], ["sat", "Saturday"], ["sun", "Sunday"]];
const EXP_RULES = [["nearest", "Nearest expiration"], ["weekly", "Next weekly"], ["monthly", "Next monthly"], ["0dte", "0 DTE (today only)"],
  ["dte:1-7", "1–7 days out"], ["dte:7-14", "7–14 days out"], ["dte:30-60", "30–60 days out"], ["custom", "Custom rule…"]];
const MONEYNESS = [["allRows", "All strikes"], ["5", "5 strikes +/-"], ["10", "Near the money"], ["20", "20 strikes +/-"], ["50", "50 strikes +/-"]];

function schedEditor(id, s, allowDefault, defaultText) {
  s = s || null;
  const kind = !s ? (allowDefault ? "default" : "manual") : s.manual ? "manual" : s.every != null ? "every" : s.post_close != null ? "post_close" : "at";
  const days = s && s.days ? (Array.isArray(s.days) ? s.days[0] : s.days) : "trading";
  const every = s && s.every != null ? parseInt(s.every) * (/h$/.test(String(s.every)) ? 60 : 1) : 30;
  const opt = (v, l, cur) => `<option value="${v}" ${cur === v ? "selected" : ""}>${l}</option>`;
  return `<div class="egrid" id="${id}" data-sched>
    <div class="ef"><label>When</label><select data-s="kind" onchange="schedToggle('${id}')">
      ${allowDefault ? opt("default", "Template default" + (defaultText ? ` (${esc(defaultText)})` : ""), kind) : ""}
      ${opt("at", "At fixed times", kind)}${opt("every", "Every N minutes in a window", kind)}${opt("post_close", "Minutes after the close", kind)}${opt("manual", "Manual only", kind)}</select></div>
    <div class="ef" data-k="at,every,post_close"><label>Days</label><select data-s="days">${DAY_CHOICES.map(([v, l]) => opt(v, l, days)).join("")}</select></div>
    <div class="ef" data-k="at"><label>Times (Eastern), comma separated</label><input data-s="at" value="${esc(s && (s.at || s.pre_market) ? [].concat(s.at || s.pre_market).join(", ") : "09:45, 15:45")}"><div class="hint">Central = Eastern − 1 hour</div></div>
    <div class="ef" data-k="every"><label>Every (minutes)</label><input data-s="every" type="number" min="5" step="5" value="${every}"><div class="hint">60 = hourly, 120 = every two hours</div></div>
    <div class="ef" data-k="every"><label>Window</label><input data-s="window" list="windowNames2" value="${esc(s && s.window || "09:45-16:15")}">
      <datalist id="windowNames2"><option value="premarket"><option value="regular"><option value="after_hours"><option value="overnight"><option value="extended"></datalist></div>
    <div class="ef" data-k="post_close"><label>Minutes after the close</label><input data-s="post" type="number" min="0" value="${s && s.post_close != null ? parseInt(String(s.post_close).replace(/\D/g, "")) : 30}"></div>
    <div class="ef" data-k="at,every,post_close"><label>Days of the month (optional)</label><input data-s="md" placeholder="e.g. 1, 15, last" value="${esc((s && s.month_days || []).map(x => x === -1 ? "last" : x).join(", "))}"></div>
  </div>`;
}
function schedToggle(id) {
  const box = $(id); if (!box) return;
  const k = box.querySelector('[data-s="kind"]').value;
  box.querySelectorAll("[data-k]").forEach(el => el.hidden = !el.dataset.k.split(",").includes(k));
}
function schedRead(id) {
  const box = $(id), v = n => box.querySelector(`[data-s="${n}"]`).value.trim();
  const k = v("kind");
  if (k === "default") return null;
  if (k === "manual") return {manual: true};
  const d = v("days"), s = {days: ["trading", "weekdays", "daily"].includes(d) ? d : [d]};
  if (k === "at") s.at = v("at").split(",").map(x => x.trim()).filter(Boolean);
  if (k === "every") { s.every = parseInt(v("every")); s.window = v("window"); }
  if (k === "post_close") s.post_close = parseInt(v("post"));
  const md = v("md").split(",").map(x => x.trim().toLowerCase()).filter(Boolean).map(x => x === "last" ? -1 : parseInt(x));
  if (md.length) s.month_days = md;
  return s;
}
function paramsEditor(id, supports, defaults) {
  if (!supports.length) return "";
  const exp = (defaults || {}).expiration || "nearest", mon = (defaults || {}).moneyness || "allRows";
  const known = EXP_RULES.some(([v]) => v === exp);
  return `<div class="egrid" id="${id}" style="margin-top:12px">
    ${supports.includes("expiration") ? `<div class="ef"><label>Expiration</label>
      <select data-p="exp" onchange="this.parentElement.querySelector('[data-p=expc]').hidden = this.value !== 'custom'">${EXP_RULES.map(([v, l]) => `<option value="${v}" ${(known ? exp : "custom") === v ? "selected" : ""}>${l}</option>`).join("")}</select>
      <input data-p="expc" placeholder="dte:3-10 or fixed:2026-12-18" value="${known ? "" : esc(exp)}" ${known ? "hidden" : ""} style="margin-top:6px">
      <div class="hint">Chosen from the page's own list each time, so it rolls over as contracts expire.</div></div>` : ""}
    ${supports.includes("moneyness") ? `<div class="ef"><label>Strike range</label><select data-p="mon">${MONEYNESS.map(([v, l]) => `<option value="${v}" ${mon === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>` : ""}
  </div>`;
}
function paramsRead(id) {
  const box = $(id); if (!box) return {};
  const out = {}, e = box.querySelector("[data-p=exp]"), m = box.querySelector("[data-p=mon]");
  if (e) out.expiration = e.value === "custom" ? box.querySelector("[data-p=expc]").value.trim() : e.value;
  if (m) out.moneyness = m.value;
  return out;
}
const quotaLine = r => `<div class="qbox ${r.fits ? "" : "bad"}">Planned downloads per trading day: <b>${r.planned_before} → ${r.planned_after}</b> (${r.added >= 0 ? "+" : ""}${r.added}) of ${r.limit} for the schedule · ${r.fits ? `${r.left_after} left` : `<b>${-r.left_after} over the limit</b>; lower-priority reports would be skipped`}</div>`;

/* ---------------- page loading ---------------- */
const _loadPageBase = loadPage;
loadPage = async function () {
  await _loadPageBase();
  try {
    if (PAGE === "symbols") symInit();
    if (PAGE === "watchlists") await wlLoad();
    if (PAGE === "templates") await tplLoad();
    if (PAGE === "addreport") await arInit();
  } catch (e) { /* offline */ }
};
let TEMPLATES = [], SYM = null, WLS = [], WSEL = null, TSEL = null;
async function templates() { TEMPLATES = await get("/api/templates"); $("n-templates").textContent = TEMPLATES.length || ""; return TEMPLATES; }

/* ---------------- symbol search ---------------- */
function symInit() { if (!SYM) $("symQ").focus(); }
async function symSearch() {
  const q = $("symQ").value.trim(); if (!q) return;
  $("symResult").innerHTML = `<div class="empty">Looking up ${esc(q.toUpperCase())} on Barchart… (no downloads used)</div>`;
  try { SYM = await get(`/api/symbols/search?q=${encodeURIComponent(q)}&refresh=${$("symRefresh").checked}`); }
  catch (e) { $("symResult").innerHTML = `<div class="issue bad"><span>${esc(e.message)}</span></div>`; return; }
  if (!SYM.found) { $("symResult").innerHTML = `<div class="issue bad"><span>${esc(SYM.message)}</span></div>`; return; }
  if (!WLS.length) WLS = await get("/api/watchlists").catch(() => []);
  symRender();
}
function symRender() {
  const s = SYM.symbol, cats = [...new Set(SYM.templates.map(t => t.category))];
  const mine = (REPORTS || []).filter(r => r.symbol === s.symbol);
  $("symResult").innerHTML = `
    <div class="panel symcard"><div class="big">${esc(s.symbol)}</div><div><div style="font-size:17px;font-weight:600">${esc(s.name)}</div>
      <div class="muted">${esc(s.asset_type)} · ${SYM.templates.filter(t => t.available).length} of ${SYM.templates.length} templates available · ${s.pages.length} pages on Barchart · looked up ${dhm(s.resolved_at)}</div></div></div>
    <div class="split" style="margin-top:16px;grid-template-columns:minmax(0,1.2fr) minmax(0,1fr)">
      <div class="pane"><div class="pane-body" style="padding:16px 18px">
        ${cats.map(c => `<div class="tgroup"><h4>${esc(c)}</h4>${SYM.templates.filter(t => t.category === c).map(t => `
          <label class="titem ${t.available ? "" : "na"}"><input type="checkbox" data-t="${t.id}" ${t.available ? "" : "disabled"} onchange="symSelChanged()">
            <div><div class="tn">${esc(t.name)} ${t.enabled ? `<span class="tag" style="color:var(--ok)">scheduled</span>` : t.report_id ? `<span class="tag">saved, off</span>` : ""}</div>
              <div class="td">${t.available ? esc(t.description) : esc(t.reason)}</div>
              ${t.available ? `<div class="td">${esc(t.methods.join(" + ").toUpperCase())} · default: ${esc(t.schedule_text)}</div>` : ""}</div>
            <div class="muted num" style="text-align:right">${t.available ? `${t.downloads_per_day}/day` : "n/a"}</div></label>`).join("")}</div>`).join("")}
        ${SYM.other_pages.length ? `<details style="margin-top:14px"><summary class="muted">Other pages Barchart has for ${esc(s.symbol)} (no template yet)</summary>
          <div style="margin-top:8px;display:flex;flex-wrap:wrap;gap:6px">${SYM.other_pages.map(p => `<button class="link" onclick="tplFromPage('${esc(p)}')">${esc(p)}</button>`).join("")}</div>
          <div class="hint">Click one to make a template for it.</div></details>` : ""}
      </div></div>
      <div class="pane"><div class="pane-body" style="padding:16px 18px">
        <h3 style="margin:0 0 8px">Selected reports: <span id="symCount">0</span></h3>
        <div id="symParams"></div>
        <h4 style="margin:18px 0 8px">Schedule</h4>
        ${schedEditor("symSched", null, true, "each template's own")}
        <div class="ef" style="margin-top:12px"><label>Priority</label><select id="symPri"><option value="">Template default</option>${[1,2,3,4,5,6,7,8,9].map(p => `<option>${p}</option>`).join("")}</select></div>
        <div id="symQuota" style="margin-top:14px"></div>
        <div class="actions" style="margin-top:14px">
          <button onclick="symDownload()">Download selected now</button>
          <button class="primary" onclick="symSchedule()">Schedule selected</button></div>
        <h4 style="margin:22px 0 8px">Save to a watchlist</h4>
        <div class="actions"><select id="symWl">${WLS.map(w => `<option value="${w.id}">${esc(w.name)}</option>`).join("")}<option value="new">New watchlist…</option></select>
          <button onclick="symToWatchlist()">Add ${esc(s.symbol)}</button></div>
        ${mine.length ? `<h4 style="margin:22px 0 8px">${esc(s.symbol)} reports already set up</h4><div class="list">${mine.map(r => `<div style="padding:6px 0"><a href="#reports" onclick="setTimeout(() => selectReport('${r.id}'), 400)">${esc(r.name)}</a> <span class="muted">${r.enabled ? esc(r.schedule_text) : "off"}</span></div>`).join("")}</div>` : ""}
      </div></div>
    </div>`;
  schedToggle("symSched"); symSelChanged();
}
function symSelected() { return [...document.querySelectorAll("#symResult [data-t]:checked")].map(e => e.dataset.t); }
function symSelChanged() {
  const sel = symSelected(), ts = SYM.templates.filter(t => sel.includes(t.id));
  $("symCount").textContent = sel.length;
  const sup = [...new Set(ts.flatMap(t => t.supports))];
  const defaults = ts.find(t => t.supports.length) ? ts.find(t => t.supports.length).params : {};
  if ($("symParams").dataset.sup !== sup.join()) { $("symParams").innerHTML = paramsEditor("symP", sup, defaults); $("symParams").dataset.sup = sup.join(); }
  $("symQuota").innerHTML = sel.length ? `<div class="muted">Download now uses ${ts.reduce((n, t) => n + (t.methods.includes("csv") ? 1 : 0), 0)} download(s). Click “Schedule selected” to see the daily impact first.</div>` : "";
}
function symBody(dry) {
  return {templates: symSelected(), params: paramsRead("symP"), schedule: schedRead("symSched"),
          priority: $("symPri").value ? parseInt($("symPri").value) : null, dry_run: dry};
}
async function symDownload() {
  const b = symBody(false); if (!b.templates.length) return toast("Select at least one report", true);
  try { const r = await send("POST", `/api/symbols/${encodeURIComponent(SYM.symbol.symbol)}/download`, {templates: b.templates, params: b.params});
        toast(`${r.job_ids.length} collection(s) queued (${r.downloads} download${r.downloads === 1 ? "" : "s"}). See Activity.`); REPORTS = await get("/api/reports"); }
  catch (e) { toast(e.message, true); }
}
async function symSchedule() {
  const b = symBody(true); if (!b.templates.length) return toast("Select at least one report", true);
  try {
    const dry = await send("POST", `/api/symbols/${encodeURIComponent(SYM.symbol.symbol)}/schedule`, b);
    $("symQuota").innerHTML = quotaLine(dry);
    if (!await ask("Schedule these reports?", `${dry.reports.map(r => `${r.name}: ${r.schedule}`).join("\n")}\n\nDownloads per trading day: ${dry.planned_before} → ${dry.planned_after} (+${dry.added}) of ${dry.limit}.`, "Schedule")) return;
    await send("POST", `/api/symbols/${encodeURIComponent(SYM.symbol.symbol)}/schedule`, {...b, dry_run: false});
    toast("Scheduled"); REPORTS = await get("/api/reports"); await symSearch(); refresh();
  } catch (e) { toast(e.message, true); }
}
async function symToWatchlist() {
  let id = $("symWl").value;
  try {
    if (id === "new") { const name = prompt("Name of the new watchlist"); if (!name) return; id = (await send("POST", "/api/watchlists", {name})).id; }
    const r = await send("POST", `/api/watchlists/${id}/members`, {text: SYM.symbol.symbol});
    WLS = await get("/api/watchlists"); toast(r.added.length ? `${SYM.symbol.symbol} added to the watchlist` : "Not added: " + r.unknown.join(", "), !r.added.length); symRender();
  } catch (e) { toast(e.message, true); }
}

/* ---------------- watchlists ---------------- */
async function wlLoad() {
  [WLS] = await Promise.all([get("/api/watchlists"), TEMPLATES.length ? TEMPLATES : templates()]);
  $("n-watchlists").textContent = WLS.length || "";
  $("wlList").innerHTML = WLS.length ? WLS.map(w => `<div class="ritem ${w.enabled ? "" : "off"} ${w.id === WSEL ? "sel" : ""}" onclick="WSEL=${w.id};wlLoad()">
      <div><div style="font-weight:600">${esc(w.name)}</div><div class="muted">${w.members.length} symbols · ${w.templates.length} templates · ${w.downloads_per_day}/day</div></div></div>`).join("")
    : `<div class="empty">No watchlists yet.</div>`;
  wlRender();
}
function wlRender() {
  const w = WLS.find(x => x.id === WSEL);
  if (!w) { $("wlBody").innerHTML = `<div class="empty">Select or create a watchlist.</div>`; return; }
  const tname = id => (TEMPLATES.find(t => t.id === id) || {name: id}).name;
  $("wlBody").innerHTML = `<div style="padding:16px 18px">
    <div class="actions" style="justify-content:space-between"><div><h3 style="margin:0">${esc(w.name)}</h3><div class="muted">${w.report_count} reports · ${w.downloads_per_day} downloads per trading day</div></div>
      <div class="actions"><label class="switch"><input type="checkbox" ${w.enabled ? "checked" : ""} onchange="wlPatch({enabled:this.checked})"><span></span></label>
        <button onclick="wlRename()">Rename</button><a href="/api/watchlists/${w.id}/export.csv" download="${esc(w.name)}.csv"><button>Export CSV</button></a>
        <button class="danger" onclick="wlDelete()">Delete</button></div></div>
    <h4 style="margin:20px 0 8px">Symbols</h4>
    ${w.members.length ? `<table class="mtable"><tr><th>On</th><th>Symbol</th><th>Name</th><th></th></tr>${w.members.map(m => `<tr>
      <td><input type="checkbox" ${m.enabled ? "checked" : ""} onchange="wlMember('${esc(m.symbol)}', this.checked)"></td><td><b>${esc(m.symbol)}</b></td><td class="muted">${esc(m.name || "")}</td>
      <td style="text-align:right"><button class="link" onclick="wlRemove('${esc(m.symbol)}')">Remove</button></td></tr>`).join("")}</table>` : `<div class="muted">No symbols yet.</div>`}
    <div class="ef" style="margin-top:12px"><label>Add symbols (paste a list, or import a CSV with a Symbol column)</label>
      <textarea id="wlPaste" placeholder="SPY, QQQ, IWM, DIA&#10;VIX TLT HYG"></textarea>
      <div class="actions" style="margin-top:8px"><button class="primary" onclick="wlAdd()">Add symbols</button>
        <button onclick="$('wlFile').click()">Import CSV…</button><input type="file" id="wlFile" accept=".csv,.txt" hidden onchange="wlFileRead(this)">
        <label class="muted" style="display:flex;gap:6px;align-items:center"><input type="checkbox" id="wlReplace"> replace the current list</label></div>
      <div class="hint">Each symbol is looked up on Barchart (no downloads used); unknown symbols are listed and skipped.</div></div>
    <h4 style="margin:22px 0 8px">Templates applied to every symbol</h4>
    ${w.templates.length ? `<table class="mtable"><tr><th>Template</th><th>Options</th><th>Schedule</th><th></th></tr>${w.templates.map(t => `<tr>
      <td><b>${esc(tname(t.template_id))}</b></td><td class="muted">${esc(Object.entries(t.params).map(([k, v]) => `${k} ${v}`).join(", ") || "–")}</td>
      <td class="muted">${t.schedule ? esc(JSON.stringify(t.schedule).replace(/[{}"]/g, "").replace(/,/g, ", ")) : "template default"}</td>
      <td style="text-align:right"><button class="link" onclick='wlUnapply(${JSON.stringify(t.template_id)}, ${JSON.stringify(JSON.stringify(t.params))})'>Remove</button></td></tr>`).join("")}</table>` : `<div class="muted">No templates yet.</div>`}
    <div class="panel pad" style="margin-top:12px"><div class="egrid"><div class="ef"><label>Apply a template</label>
      <select id="wlTpl" onchange="wlTplChanged()">${TEMPLATES.map(t => `<option value="${t.id}">${esc(t.name)}</option>`).join("")}</select></div>
      <div class="ef"><label>Priority</label><select id="wlPri"><option value="">Template default</option>${[1,2,3,4,5,6,7,8,9].map(p => `<option>${p}</option>`).join("")}</select></div></div>
      <div id="wlParams"></div><div style="margin-top:12px" id="wlSchedBox"></div>
      <div id="wlQuota" style="margin-top:12px"></div>
      <div class="actions" style="margin-top:12px"><button onclick="wlApply(true)">Check downloads</button><button class="primary" onclick="wlApply(false)">Apply to all symbols</button></div></div>
    <h4 style="margin:22px 0 8px">Download now</h4>
    <div class="actions"><button onclick="wlDownload()">Download every report of this watchlist now</button><span class="muted">uses one download per CSV report and symbol</span></div>
  </div>`;
  wlTplChanged();
}
function wlTplChanged() {
  const t = TEMPLATES.find(x => x.id === $("wlTpl").value); if (!t) return;
  $("wlParams").innerHTML = paramsEditor("wlP", t.supports, t.params);
  $("wlSchedBox").innerHTML = schedEditor("wlSched", null, true, t.schedule_text); schedToggle("wlSched");
  $("wlQuota").innerHTML = "";
}
async function wlCreate() {
  const name = $("wlNew").value.trim(); if (!name) return;
  try { WSEL = (await send("POST", "/api/watchlists", {name})).id; $("wlNew").value = ""; await wlLoad(); } catch (e) { toast(e.message, true); }
}
async function wlPatch(body) { await send("PATCH", `/api/watchlists/${WSEL}`, body); await wlLoad(); }
async function wlRename() { const n = prompt("New name"); if (n) await wlPatch({name: n}).catch(e => toast(e.message, true)); }
async function wlDelete() {
  const w = WLS.find(x => x.id === WSEL);
  if (!await ask("Delete watchlist?", `${w.name} and its ${w.report_count} scheduled reports will be removed. Files already collected are kept.`, "Delete")) return;
  await send("DELETE", `/api/watchlists/${WSEL}`); WSEL = null; await wlLoad();
}
async function wlAdd(text) {
  text = text || $("wlPaste").value; if (!text.trim()) return;
  toast("Looking up symbols on Barchart…");
  try { const r = await send("POST", `/api/watchlists/${WSEL}/members`, {text, replace: $("wlReplace").checked});
        toast(`${r.added.length} added` + (r.unknown.length ? `; not found: ${r.unknown.join(", ")}` : ""), !!r.unknown.length); await wlLoad(); }
  catch (e) { toast(e.message, true); }
}
function wlFileRead(input) { const f = input.files[0]; if (!f) return; f.text().then(t => wlAdd(t)); input.value = ""; }
async function wlMember(sym, on) { await send("PATCH", `/api/watchlists/${WSEL}/members/${encodeURIComponent(sym)}`, {enabled: on}); await wlLoad(); }
async function wlRemove(sym) { await send("DELETE", `/api/watchlists/${WSEL}/members/${encodeURIComponent(sym)}`); await wlLoad(); }
async function wlApply(dry) {
  const body = {template_id: $("wlTpl").value, params: paramsRead("wlP"), schedule: schedRead("wlSched"),
                priority: $("wlPri").value ? parseInt($("wlPri").value) : null, dry_run: true};
  try {
    const r = await send("POST", `/api/watchlists/${WSEL}/templates`, body);
    $("wlQuota").innerHTML = quotaLine(r) + (r.skipped.length ? `<div class="hint">Not available for: ${esc(r.skipped.join(", "))}</div>` : "");
    if (dry) return;
    if (!await ask("Apply template to the watchlist?", `Downloads per trading day: ${r.planned_before} → ${r.planned_after} (+${r.added}) of ${r.limit}.`, "Apply")) return;
    await send("POST", `/api/watchlists/${WSEL}/templates`, {...body, dry_run: false}); toast("Applied"); await wlLoad(); refresh();
  } catch (e) { toast(e.message, true); }
}
async function wlUnapply(tid, params) { await send("DELETE", `/api/watchlists/${WSEL}/templates/${tid}?params=${encodeURIComponent(params)}`); await wlLoad(); }
async function wlDownload() {
  const w = WLS.find(x => x.id === WSEL);
  if (!await ask("Download now?", `Every report of ${w.name} for every switched-on symbol is collected now.`, "Download")) return;
  try { const r = await send("POST", `/api/watchlists/${WSEL}/download`); toast(`${r.job_ids.length} collection(s) queued, ${r.downloads} download(s)`); } catch (e) { toast(e.message, true); }
}

/* ---------------- templates ---------------- */
async function tplLoad() {
  await templates();
  $("tplList").innerHTML = TEMPLATES.map(t => `<div class="ritem ${t.id === TSEL ? "sel" : ""}" onclick="tplEdit('${t.id}')">
      <div><div style="font-weight:600">${esc(t.name)} ${t.verified ? `<span class="tag" style="color:var(--ok)">verified</span>` : ""}</div>
      <div class="muted">${esc(t.category)} · ${esc(t.page || t.url)} · ${esc(t.methods.join("+").toUpperCase())} · ${esc(t.schedule_text)}</div></div></div>`).join("") || `<div class="empty">No templates.</div>`;
  if (TSEL !== null) tplRender(TEMPLATES.find(t => t.id === TSEL) || null);
}
function tplEdit(id) { TSEL = id; tplLoad(); if (id === null) tplRender(null); }
function tplFromPage(page) { go("templates"); setTimeout(() => { TSEL = null; tplRender({page, name: page.replace(/[-/]/g, " ").replace(/\b\w/g, c => c.toUpperCase()), id: page.replace(/[^a-z0-9]+/g, "_")}); }, 300); }
function tplRender(t) {
  const isNew = !t || !TEMPLATES.some(x => x.id === t.id);
  t = t || {};
  const chk = (name, v, list) => `<label><input type="checkbox" data-${name}="${v}" ${(list || []).includes(v) ? "checked" : ""}> ${v}</label>`;
  $("tplBody").innerHTML = `<div style="padding:16px 18px"><h3 style="margin:0 0 14px">${isNew ? "New template" : esc(t.name)}</h3>
    <div class="egrid">
      <div class="ef"><label>Name</label><input id="tName" value="${esc(t.name || "")}"></div>
      <div class="ef"><label>Id</label><input id="tId" value="${esc(t.id || "")}" placeholder="lowercase_with_underscores"></div>
      <div class="ef"><label>Category</label><select id="tCat">${["options", "technical", "fundamental", "futures", "news", "other"].map(c => `<option ${t.category === c ? "selected" : ""}>${c}</option>`).join("")}</select></div>
      <div class="ef"><label>Symbol page</label><input id="tPage" value="${esc(t.page || "")}" placeholder="e.g. technical-analysis"><div class="hint">/{type}/quotes/{symbol}/<b>page</b> — or leave empty and give a URL below</div></div>
      <div class="ef full"><label>URL pattern (instead of a page)</label><input id="tUrl" value="${esc(t.url || "")}" placeholder="https://www.barchart.com/...{symbol}..."></div>
      <div class="ef full"><label>Description</label><textarea id="tDesc">${esc(t.description || "")}</textarea></div>
      <div class="ef full"><label>For symbol types</label><div class="checks">${["stock", "etf", "index", "future", "forex", "crypto"].map(v => chk("at", v, t.asset_types || ["stock", "etf", "index"])).join("")}</div></div>
      <div class="ef full"><label>Collect</label><div class="checks">${[["csv", "Original CSV (download)"], ["text", "Text and tables (JSON)"], ["png", "Screenshot (PNG)"]].map(([v, l]) => `<label><input type="checkbox" data-m="${v}" ${(t.methods || ["csv"]).includes(v) ? "checked" : ""}> ${l}</label>`).join("")}</div></div>
      <div class="ef full"><label>Page options</label><div class="checks">${chk("sp", "expiration", t.supports)}${chk("sp", "moneyness", t.supports)}</div></div>
      <div class="ef"><label>Screenshot region (CSS selector)</label><input id="tShot" value="${esc((t.capture || {}).screenshot_selector || "")}" placeholder="empty = main table"></div>
      <div class="ef"><label>Text regions (CSS selectors, comma separated)</label><input id="tText" value="${esc(((t.capture || {}).text_selectors || []).join(", "))}" placeholder="empty = every table"></div>
      <div class="ef"><label>Priority</label><select id="tPri">${[1,2,3,4,5,6,7,8,9].map(p => `<option ${(t.priority || 3) === p ? "selected" : ""}>${p}</option>`).join("")}</select></div>
    </div>
    <h4 style="margin:18px 0 8px">Default schedule for new symbols</h4>${schedEditor("tSched", t.schedule || {at: ["09:45"], days: "trading"}, false)}
    <div class="actions" style="margin-top:16px"><button class="primary" onclick="tplSave(${isNew ? "null" : `'${t.id}'`})">Save template</button>
      ${isNew ? "" : `<button class="danger" onclick="tplDelete('${t.id}')">Delete</button>`}<span class="muted" id="tMsg"></span></div></div>`;
  schedToggle("tSched");
}
async function tplSave(original) {
  const all = sel => [...document.querySelectorAll(`#tplBody [${sel}]:checked`)].map(e => e.getAttribute(sel));
  const t = {id: $("tId").value.trim(), name: $("tName").value.trim(), category: $("tCat").value, description: $("tDesc").value.trim(),
             asset_types: all("data-at"), methods: all("data-m"), supports: all("data-sp"), priority: parseInt($("tPri").value),
             schedule: schedRead("tSched"), capture: {}};
  if ($("tPage").value.trim()) t.page = $("tPage").value.trim(); else t.url = $("tUrl").value.trim();
  if ($("tShot").value.trim()) t.capture.screenshot_selector = $("tShot").value.trim();
  const tx = $("tText").value.split(",").map(x => x.trim()).filter(Boolean); if (tx.length) t.capture.text_selectors = tx;
  const old = TEMPLATES.find(x => x.id === original); if (old) { t.params = old.params; t.steps = old.steps; t.verified = old.verified; }
  try { await send("POST", "/api/templates", {template: t, original_id: original}); TSEL = t.id; toast("Template saved"); await tplLoad(); }
  catch (e) { $("tMsg").innerHTML = `<span class="s-bad">${esc(e.message)}</span>`; }
}
async function tplDelete(id) {
  if (!await ask("Delete template?", "It can only be deleted when no symbol or watchlist uses it.", "Delete")) return;
  try { await send("DELETE", `/api/templates/${id}`); TSEL = null; $("tplBody").innerHTML = `<div class="empty">Deleted.</div>`; await tplLoad(); } catch (e) { toast(e.message, true); }
}

/* ---------------- add new report ---------------- */
const ACTIONS = [["goto", "Go to URL"], ["fill", "Enter text / symbol"], ["click", "Click"], ["select", "Choose dropdown value"],
  ["select_expiration", "Select expiration (rule)"], ["wait", "Wait for"], ["press", "Press key"], ["scroll", "Scroll to"]];
let AR = null;
async function arInit() {
  if (!REPORTS.length) REPORTS = await get("/api/reports");
  const custom = REPORTS.filter(r => r.source === "register" && (r.asset_class === "custom" || r.page_type === "steps"));
  $("arLoad").innerHTML = `<option value="">Edit an existing custom report…</option>` + custom.map(r => `<option value="${r.id}">${esc(r.name)}</option>`).join("");
  if (!AR) arNew();
}
function arNew() {
  AR = {id: null, name: "", url: "https://www.barchart.com/", methods: ["csv"], steps: [], capture: {}, schedule: {manual: true}, priority: 3, enabled: false, asset_class: "custom", description: ""};
  arRender();
}
function arLoad(id) { const r = REPORTS.find(x => x.id === id); if (!r) return; AR = JSON.parse(JSON.stringify(r)); arRender(); }
function arRender() {
  const r = AR, c = r.capture || {};
  $("arForm").innerHTML = `<div style="padding:16px 18px">
    <h3 style="margin:0 0 14px">${r.id ? "Edit " + esc(r.name) : "New report"}</h3>
    <div class="egrid">
      <div class="ef"><label>Name</label><input id="arName" value="${esc(r.name)}" placeholder="e.g. Market Breadth"></div>
      <div class="ef"><label>Category</label><input id="arCat" value="${esc(r.asset_class || "custom")}" list="arCats"><datalist id="arCats">${GROUPS.map(([k]) => `<option value="${k}">`).join("")}<option value="custom"></datalist></div>
      <div class="ef full"><label>Page address</label><input id="arUrl" value="${esc(r.url)}"></div>
      <div class="ef full"><label>Description</label><textarea id="arDesc">${esc(r.description || "")}</textarea></div>
      <div class="ef full"><label>Collect</label><div class="checks">${[["csv", "Original CSV (uses a download)"], ["text", "Text and tables (JSON)"], ["png", "Screenshot (PNG)"]].map(([v, l]) => `<label><input type="checkbox" data-arm="${v}" ${r.methods.includes(v) ? "checked" : ""}> ${l}</label>`).join("")}</div>
        <div class="hint">Any combination. Text and screenshots are not counted as downloads (change in Settings if Barchart counts them).</div></div>
    </div>
    <h4 style="margin:18px 0 8px">Steps before collecting <span class="muted" style="font-weight:400">(run in order; selectors are CSS, several can be separated by “ || ”)</span></h4>
    <div id="arSteps">${(r.steps || []).map((s, i) => arStepRow(s, i)).join("")}</div>
    <button onclick="arAddStep()"><svg class="ico" style="width:15px;height:15px"><use href="#i-plus"/></svg>Add step</button>
    <div class="hint">Examples: Choose dropdown <code>select[name="viewName"]</code> = <code>technical</code>; Enter text <code>input[name="symbol"]</code> = <code>{symbol}</code>; Wait for <code>table</code>; Select expiration <code>weekly</code>.</div>
    <h4 style="margin:18px 0 8px">What to capture</h4>
    <div class="egrid">
      <div class="ef"><label>Screenshot region</label><input id="arShot" value="${esc(c.screenshot_selector || "")}" placeholder="CSS selector; empty = main table"></div>
      <div class="ef"><label>Download link (if unusual)</label><input id="arDl" value="${esc(c.download_selector || "")}" placeholder="empty = Barchart's download button"></div>
      <div class="ef"><label>Tables from regions</label><input id="arText" value="${esc((c.text_selectors || []).join(", "))}" placeholder="empty = every table on the page"></div>
      <div class="ef"><label>Text blocks</label><input id="arBlocks" value="${esc((c.text_blocks || []).join(", "))}" placeholder="regions saved as text lines"></div>
    </div>
    <h4 style="margin:18px 0 8px">Schedule</h4>${schedEditor("arSched", r.schedule, false)}
    <div class="egrid" style="margin-top:12px">
      <div class="ef"><label>Priority</label><select id="arPri">${[1,2,3,4,5,6,7,8,9].map(p => `<option ${r.priority === p ? "selected" : ""}>${p}</option>`).join("")}</select></div>
      <div class="ef"><label>Collection</label><div class="checks"><label><input type="checkbox" id="arOn" ${r.enabled ? "checked" : ""}> Switched on</label></div></div>
    </div>
    ${r.id ? `<div class="actions" style="margin-top:16px"><button onclick="arDuplicate()">Duplicate</button><a href="/api/reports/${r.id}/export" download="${r.id}.yaml"><button>Export YAML</button></a><button class="danger" onclick="arDelete()">Delete</button></div>` : ""}
  </div>`;
  schedToggle("arSched");
}
function arStepRow(s, i) {
  const sel = Array.isArray(s.selector) ? s.selector.join(" || ") : (s.selector || "");
  const val = s.url || s.value || s.label || (s.seconds ? String(s.seconds) : "") || "";
  return `<div class="steprow" data-step="${i}">
    <select data-f="action">${ACTIONS.map(([v, l]) => `<option value="${v}" ${s.action === v ? "selected" : ""}>${l}</option>`).join("")}</select>
    <input data-f="selector" placeholder="selector or visible text" value="${esc(sel || s.text || "")}">
    <input data-f="value" placeholder="value / URL / seconds / rule" value="${esc(val)}">
    <label class="muted" style="font-size:13px"><input type="checkbox" data-f="optional" ${s.optional ? "checked" : ""}> optional</label>
    <span><button class="link" onclick="arMoveStep(${i},-1)">↑</button><button class="link" onclick="arMoveStep(${i},1)">↓</button><button class="link" onclick="arDelStep(${i})">✕</button></span></div>`;
}
function arReadSteps() {
  return [...document.querySelectorAll("#arSteps [data-step]")].map(row => {
    const f = n => row.querySelector(`[data-f="${n}"]`), a = f("action").value, sel = f("selector").value.trim(), val = f("value").value.trim();
    const s = {action: a}; if (f("optional").checked) s.optional = true;
    const sels = sel.split("||").map(x => x.trim()).filter(Boolean);
    const looksCss = /[#.\[\]=:>]|^(table|select|input|button|a|div|img|bc-[a-z-]+)\b/.test(sel);
    if (a === "goto") s.url = val;
    else if (a === "select_expiration") s.value = val || sel;
    else if (a === "wait") { if (sel) s.selector = sels.length > 1 ? sels : sels[0]; if (val) s.seconds = parseFloat(val); }
    else if (a === "click" && sel && !looksCss) s.text = sel;
    else { if (sel) s.selector = sels.length > 1 ? sels : sels[0]; if (val) s.value = val; }
    if (a === "select" && val && !/^[\w.-]+$/.test(val)) { delete s.value; s.label = val; }
    return s;
  });
}
function arSync() {
  const checked = sel => [...document.querySelectorAll(sel)].filter(e => e.checked);
  AR.name = $("arName").value.trim(); AR.asset_class = $("arCat").value.trim() || "custom"; AR.url = $("arUrl").value.trim();
  AR.description = $("arDesc").value.trim(); AR.methods = checked("[data-arm]").map(e => e.dataset.arm);
  AR.steps = arReadSteps(); AR.schedule = schedRead("arSched"); AR.priority = parseInt($("arPri").value); AR.enabled = $("arOn").checked;
  const list = id => $(id).value.split(",").map(x => x.trim()).filter(Boolean);
  AR.capture = {}; if ($("arShot").value.trim()) AR.capture.screenshot_selector = $("arShot").value.trim();
  if ($("arDl").value.trim()) AR.capture.download_selector = $("arDl").value.trim();
  if (list("arText").length) AR.capture.text_selectors = list("arText");
  if (list("arBlocks").length) AR.capture.text_blocks = list("arBlocks");
}
function arAddStep() { arSync(); AR.steps.push({action: "wait", selector: "table"}); arRender(); }
function arDelStep(i) { arSync(); AR.steps.splice(i, 1); arRender(); }
function arMoveStep(i, d) { arSync(); const j = i + d; if (j < 0 || j >= AR.steps.length) return; [AR.steps[i], AR.steps[j]] = [AR.steps[j], AR.steps[i]]; arRender(); }
function arBody() {
  const keep = ["name", "asset_class", "url", "description", "methods", "steps", "capture", "schedule", "priority", "enabled", "views", "view_params"];
  const b = Object.fromEntries(keep.filter(k => AR[k] !== undefined && AR[k] !== null).map(k => [k, AR[k]]));
  b.page_type = AR.page_type && AR.page_type !== "steps" && AR.id ? AR.page_type : "steps";
  if (b.page_type === "steps") b.view_url_param = false;
  return b;
}
async function arSave(test) {
  arSync();
  if (!AR.name) return toast("Give the report a name", true);
  try {
    const url = AR.id ? `/api/reports/${AR.id}` : "/api/reports", method = AR.id ? "PUT" : "POST";
    const dry = await send(method, url, {report: arBody(), dry_run: true});
    $("arMsg").innerHTML = `Per trading day: <b>${dry.planned_before} → ${dry.planned_after}</b> of ${dry.limit}`;
    const r = await send(method, url, {report: arBody(), dry_run: false});
    AR.id = AR.id || r.id; toast("Report saved"); REPORTS = await get("/api/reports"); await arInit(); AR = JSON.parse(JSON.stringify(REPORTS.find(x => x.id === AR.id))); arRender();
    if (test) { const t = await send("POST", `/api/reports/${AR.id}/test`); toast(`Test collection queued (${t.downloads} download${t.downloads === 1 ? "" : "s"}). See Activity and Files.`); }
  } catch (e) { $("arMsg").innerHTML = `<span class="s-bad">${esc(e.message)}</span>`; }
}
async function arPreview() {
  arSync();
  $("arPreviewBody").innerHTML = `<div class="empty">Opening the page in the collector's browser… (no downloads used)</div>`;
  try {
    const p = await send("POST", "/api/preview", {url: AR.url, steps: AR.steps, screenshot_selector: (AR.capture || {}).screenshot_selector || null});
    const c = p.controls;
    $("arPreviewBody").innerHTML = `<div style="padding:16px 18px"><h3 style="margin:0">${esc(p.title)}</h3><div class="muted">${esc(p.url)}</div>
      <div class="kv" style="margin-top:12px"><div>Download button</div><div>${c.download ? "found" : "not found (use text or screenshot)"}</div>
        <div>Tables / data grids</div><div>${c.tables} / ${c.grids}</div><div>Expiration list</div><div>${c.expiration ? "yes" : "no"}</div>
        <div>Screenshot region</div><div>${esc(p.region)}</div></div>
      ${c.selects.length ? `<h4 style="margin:16px 0 6px">Dropdowns</h4>${c.selects.map(s => `<div style="margin-bottom:6px"><code>${esc(s.selector || "(no name)")}</code> <span class="muted">${esc(s.options.slice(0, 8).map(o => o.value + (o.label && o.label !== o.value ? " = " + o.label : "")).join(" · "))}</span></div>`).join("")}` : ""}
      ${p.sections.length ? `<h4 style="margin:16px 0 6px">Tables found (text capture)</h4>${p.sections.map(s => `<div style="margin-bottom:6px"><b>${esc(s.heading || "(no heading)")}</b> <span class="muted">${s.type}, ${s.row_count} rows${s.columns && s.columns.length ? ": " + esc(s.columns.slice(0, 6).join(", ")) : ""}</span></div>`).join("")}` : ""}
      <img class="prevshot" src="data:image/png;base64,${p.screenshot}"></div>`;
  } catch (e) { $("arPreviewBody").innerHTML = `<div class="issue bad"><span>${esc(e.message)}</span></div>`; }
}
async function arDuplicate() { try { const r = await send("POST", `/api/reports/${AR.id}/duplicate`); REPORTS = await get("/api/reports"); await arInit(); arLoad(r.id); toast("Duplicated (switched off)"); } catch (e) { toast(e.message, true); } }
async function arDelete() {
  if (!await ask("Delete report?", `${AR.name} is removed from reports.yaml (a backup is kept). Files already collected are kept.`, "Delete")) return;
  try { await send("DELETE", `/api/reports/${AR.id}`); REPORTS = await get("/api/reports"); AR = null; await arInit(); toast("Deleted"); } catch (e) { toast(e.message, true); }
}
function arImport() { $("arFile").click(); }
async function arImportFile(input) {
  const f = input.files[0]; if (!f) return; const text = await f.text(); input.value = "";
  try { const dry = await send("POST", "/api/reports/import", {text, dry_run: true});
        if (!await ask("Import reports?", `${dry.imported.join(", ")}\n\nThey are imported switched off.`, "Import")) return;
        const r = await send("POST", "/api/reports/import", {text}); REPORTS = await get("/api/reports"); await arInit(); toast(`Imported: ${r.imported.join(", ")}`); }
  catch (e) { toast(e.message, true); }
}
templates().catch(() => {});
get("/api/watchlists").then(w => { WLS = w; $("n-watchlists").textContent = w.length || ""; }).catch(() => {});
