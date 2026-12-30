"use strict";
const TOKEN = new URLSearchParams(location.search).get("t") || "";
const $ = id => document.getElementById(id);
let S = null, BOOT = {models: [], providers: {}, sessions: [], downloads: [], gpu_gb: 0}, LIVE = null, FILES = [], TAB = "Models";
let started = 0, tokens = 0, GROUP = null;
const ROWS = new Map(), HISTORY = [];
let histAt = 0, menuItems = [], menuAt = 0;

function el(tag, props, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (k === "html") n.innerHTML = v;
    else if (v === true) n.setAttribute(k, "");
    else if (v !== false && v != null) n.setAttribute(k, v);
  }
  n.append(...kids.flat().filter(k => k != null && k !== false));
  return n;
}
function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg"), u = document.createElementNS("http://www.w3.org/2000/svg", "use");
  u.setAttribute("href", "#i-" + name); s.append(u); return s;
}
async function api(name, body = {}) {
  let r;
  try {
    r = await fetch("/api/" + name, {method: "POST", headers: {"X-Hearth-Token": TOKEN, "Content-Type": "application/json"},
      body: JSON.stringify({session: S && S.id, ...body})});
  } catch { throw new Error("Hearth has stopped. Start it again."); }
  const d = await r.json();
  if (!r.ok) throw new Error(d.error || "Something went wrong");
  return d.result;
}
const guard = fn => async (...a) => { try { return await fn(...a); } catch (e) { $("modal").open ? toast(e.message) : oops(e.message); } };
let toastTimer = 0;
function toast(text, action, fn) {
  clearTimeout(toastTimer);
  $("toast").replaceChildren(text, ...(action ? [el("button", {onclick: guard(async () => { $("toast").replaceChildren(); await fn(); })}, action)] : []));
  if ($("modal").open) $("modal").append($("toast")); else document.body.append($("toast"));
  toastTimer = setTimeout(() => $("toast").replaceChildren(), 6000);
}
function sure(text, yes) {
  return new Promise(res => {
    const d = $("sure"), done = v => { d.close(); res(v); };
    d.replaceChildren(el("p", {}, text), el("div", {}, el("button", {class: "btn", onclick: () => done(false)}, "Cancel"), el("button", {class: "btn danger", onclick: () => done(true)}, yes)));
    d.oncancel = () => res(false); d.showModal();
  });
}

/* ---------- markdown: everything is escaped first, then a small set of tags is added ---------- */
const esc = s => s.replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
function inline(s) {
  const keep = [], hold = h => "\u0000" + (keep.push(h) - 1) + "\u0000";
  s = esc(s.replace(/\u0000/g, ""));
  s = s.replace(/(`+)(.+?)\1/g, (_, t, c) => hold("<code>" + c.trim() + "</code>"));
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, t, u) => hold(`<a href="${u}" target="_blank" rel="noopener noreferrer">${t}</a>`));
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+[^\s<).,;:!?])/g, (_, a, u) => a + hold(`<a href="${u}" target="_blank" rel="noopener noreferrer">${u}</a>`));
  s = s.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/(^|[\s(])\*([^\s*][^*]*)\*/g, "$1<em>$2</em>").replace(/~~(.+?)~~/g, "<del>$1</del>");
  while (/\u0000\d+\u0000/.test(s)) s = s.replace(/\u0000(\d+)\u0000/g, (_, i) => keep[i]);
  return s;
}
function md(src) {
  const L = src.replace(/\r/g, "").split("\n"); let out = "", i = 0, para = [];
  const flush = () => { if (para.length) out += "<p>" + para.map(inline).join("<br>") + "</p>"; para = []; };
  while (i < L.length) {
    const l = L[i]; let m;
    if ((m = l.match(/^\s*(```+|~~~+)\s*([\w+-]*)/))) {
      flush(); const code = []; i++;
      while (i < L.length && !L[i].trim().startsWith(m[1])) code.push(L[i++]);
      i++; out += `<pre><button type="button" data-copy>Copy</button><code>${esc(code.join("\n"))}</code></pre>`; continue;
    }
    if ((m = l.match(/^(#{1,6})\s+(.*)/))) { flush(); const n = Math.min(4, m[1].length); out += `<h${n}>${inline(m[2])}</h${n}>`; i++; continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(l)) { flush(); i++; continue; }
    if (/^\s*\|.*\|\s*$/.test(l) && /^\s*\|[\s:|-]+\|\s*$/.test(L[i + 1] || "")) {
      flush(); const cells = r => r.trim().slice(1, -1).split("|").map(c => inline(c.trim()));
      out += "<table><tr>" + cells(l).map(c => `<th>${c}</th>`).join("") + "</tr>"; i += 2;
      while (i < L.length && /^\s*\|.*\|\s*$/.test(L[i])) out += "<tr>" + cells(L[i++]).map(c => `<td>${c}</td>`).join("") + "</tr>";
      out += "</table>"; continue;
    }
    if (/^\s*>/.test(l)) { flush(); const q = []; while (i < L.length && /^\s*>/.test(L[i])) q.push(L[i++].replace(/^\s*>\s?/, "")); out += "<blockquote>" + md(q.join("\n")) + "</blockquote>"; continue; }
    if (/^\s*([-*+]|\d+[.)])\s+/.test(l)) {
      flush(); const stack = [];
      while (i < L.length && ((m = L[i].match(/^(\s*)([-*+]|\d+[.)])\s+(.*)/)) || (L[i].trim() && /^\s{2,}/.test(L[i]) && (m = [0])))) {
        if (m.length === 1) { out += "<br>" + inline(L[i++].trim()); continue; }
        const d = m[1].length, t = /\d/.test(m[2]) ? "ol" : "ul";
        while (stack.length > 1 && d < stack[stack.length - 1].d) out += `</li></${stack.pop().t}>`;
        if (!stack.length || d > stack[stack.length - 1].d) { stack.push({d, t}); out += t === "ol" ? `<ol start="${parseInt(m[2])}">` : "<ul>"; } else out += "</li>";
        const box = m[3].match(/^\[([ xX])\]\s+(.*)/);
        out += "<li>" + (box ? (box[1] === " " ? "☐ " : "☑ ") + inline(box[2]) : inline(m[3])); i++;
      }
      while (stack.length) out += `</li></${stack.pop().t}>`; continue;
    }
    if (!l.trim()) flush(); else para.push(l);
    i++;
  }
  flush(); return out;
}
document.addEventListener("click", e => {
  if (e.target.matches("[data-copy]")) { navigator.clipboard.writeText(e.target.nextSibling.textContent); e.target.textContent = "Copied"; }
});

/* ---------- transcript ---------- */
const log = $("log");
let stick = true, lastTop = 0, lastSize = "";
// only a scroll up by the person stops the log from following; layout changes must not
log.addEventListener("scroll", () => {
  const size = log.scrollHeight + "/" + log.clientHeight;
  if (log.scrollHeight - log.scrollTop - log.clientHeight < 60) stick = true;
  else if (log.scrollTop < lastTop - 2 && size === lastSize) stick = false;
  lastTop = log.scrollTop; lastSize = size;
});
const down = () => { if (stick) log.scrollTop = log.scrollHeight; };
new ResizeObserver(down).observe(log);
const add = n => { if ($("main").classList.contains("empty")) { $("main").classList.remove("empty"); grow(); } log.append(n); down(); return n; };
const note = (...t) => { closeGroup(); return add(el("div", {class: "note"}, ...t)); };
const oops = t => { closeGroup(); return add(el("div", {class: "oops", role: "alert"}, t)); };

const base = p => String(p || "").split(/[\\/]/).filter(Boolean).pop() || "";
const plural = (n, one, many) => `${n} ${n === 1 ? one : many || one + "s"}`;
function rel(p) {
  p = String(p || "").replace(/\\/g, "/"); const root = S.cwd.replace(/\\/g, "/") + "/";
  return p.toLowerCase().startsWith(root.toLowerCase()) ? p.slice(root.length) : p;
}
const mcp = n => { const [, s, ...t] = n.split("__"); return t.join("__") + " (" + s + ")"; };
/* what a tool call is called: [while running, afterwards, detail] */
function describe(name, a) {
  a = a || {};
  const f = rel(a.file_path || a.path || "");
  switch (name) {
    case "Read": return ["Reading", "Read", f];
    case "Write": return ["Writing", "Wrote", f];
    case "Edit": return ["Editing", "Edited", f];
    case "Glob": return ["Finding files", "Found files", a.pattern];
    case "Grep": return ["Searching", "Searched", a.pattern + (f ? " in " + f : "")];
    case "Bash": return ["Running", "Ran", a.command];
    case "WebSearch": return ["Searching the web", "Searched the web", a.query];
    case "WebFetch": return ["Opening", "Opened", a.url];
    case "Task": return ["Running agent", "Ran agent", a.description];
    case "Skill": return ["Loading skill", "Loaded skill", a.name || a.query];
    case "TodoWrite": return ["Updating tasks", "Updated tasks", ""];
    case "AskUserQuestion": return ["Asking", "Asked", a.question];
    case "ExitPlanMode": return ["Planning", "Made a plan", ""];
    case "SendFile": return ["Sending", "Sent", f];
    case "RequestFolder": return ["Asking for a folder", "Asked for a folder", a.folder];
  }
  return ["Using", "Used", name.startsWith("mcp__") ? mcp(name) : name];
}
function summary(steps) {
  const c = {}, inc = k => { c[k] = (c[k] || 0) + 1; }; let add_ = 0, del = 0, bad = 0, secs = 0;
  const kinds = {Read: "read", Glob: "search", Grep: "search", Bash: "cmd", WebSearch: "web", WebFetch: "page", Task: "agent", Skill: "skill", Write: "edit", Edit: "edit"};
  const edited = new Set();
  for (const s of steps) {
    if (s.think) { secs += s.secs || 0; continue; }
    const ui = s.ui || {}; if (ui.error) bad++;
    const k = kinds[s.name] || (s.name.startsWith("mcp__") ? "tool" : null);
    if (k === "edit") { if (!ui.error) edited.add(s.args.file_path); add_ += ui.add || 0; del += ui.del || 0; } else if (k) inc(k);
  }
  const only = [...edited].map(base), out = [];
  if (edited.size) out.push(edited.size === 1 ? "edited " + only[0] : "edited " + plural(edited.size, "file"));
  if (c.cmd) out.push("ran " + plural(c.cmd, "command")); if (c.read) out.push("read " + plural(c.read, "file"));
  if (c.search) out.push("searched files"); if (c.web) out.push("searched the web"); if (c.page) out.push("read " + plural(c.page, "web page"));
  if (c.agent) out.push("ran " + plural(c.agent, "agent")); if (c.skill) out.push("used a skill"); if (c.tool) out.push("used " + plural(c.tool, "tool"));
  let t = out.join(", "); if (!t) t = steps.some(s => !s.think) ? "worked on the plan" : secs >= 1 ? `thought for ${span(secs)}` : "thought briefly";
  return [t[0].toUpperCase() + t.slice(1), add_, del, bad];
}
function openGroup() {
  if (GROUP) return GROUP;
  const label = el("span", {}), extra = el("span", {}), steps = el("div", {class: "steps"});
  const box = el("div", {class: "act"}, el("button", {"aria-expanded": "false", onclick: e => e.currentTarget.setAttribute("aria-expanded", box.classList.toggle("open"))}, label, extra, icon("chev")), steps);
  GROUP = {box, label, extra, el: steps, steps: []}; add(box); return GROUP;
}
function refresh(g) {
  const live = g.steps.find(s => s.running);
  g.box.classList.toggle("run", !!live);
  if (live) { const [now, , what] = live.think ? ["Thinking", "", ""] : describe(live.name, live.args); g.label.textContent = now + (what ? " " + String(what).split("\n")[0].slice(0, 90) : ""); g.extra.replaceChildren(); }
  else {
    const [t, a, d, bad] = summary(g.steps); g.label.textContent = t;
    g.extra.replaceChildren(...(a || d ? [el("span", {class: "plus"}, "+" + a), " ", el("span", {class: "minus"}, "−" + d)] : []), ...(bad ? [" ", el("span", {class: "bad"}, plural(bad, "problem"))] : []));
  }
  down();
}
function closeGroup() { if (GROUP) { for (const s of GROUP.steps) if (s.think) s.running = false; refresh(GROUP); if (!GROUP.steps.length) GROUP.box.remove(); } GROUP = null; }
function step(g, s) {
  s.group = g; s.r = el("span", {class: "r"}); s.body = el("div", {});
  const [, was, what] = s.think ? ["", "Thinking", ""] : describe(s.name, s.args);
  s.title = el("b", {}, was);
  s.el = el("div", {class: "step"}, el("button", {onclick: () => s.el.classList.toggle("open")}, icon("chev"), s.title, what ? el("code", {title: String(what)}, String(what).split("\n")[0]) : null, s.r), s.body);
  g.steps.push(s); g.el.append(s.el); return s;
}
function toolStep(call, running) {
  const s = step(openGroup(), {name: call.name, args: call.args || {}, running}); ROWS.set(call.id, s);
  if (call.name === "Bash") s.body.append(el("pre", {class: "out"}, "$ " + (call.args.command || ""))); refresh(s.group); return s;
}
function thinkStep(text, secs, running) {
  const s = step(openGroup(), {think: true, secs, running}); s.text = el("div", {class: "thought"}, text); s.body.append(s.text);
  if (!running) { s.title.textContent = secs >= 1 ? "Thought for " + span(secs) : "Thought"; } refresh(s.group); return s;
}
function diffView(d) {
  return el("div", {class: "diff"}, d.diff.split("\n").map(l => el("div", {class: l[0] === "+" ? "a" : l[0] === "-" ? "d" : l[0] === "@" ? "h" : ""}, l || " ")));
}
function fill(id, ui) {
  const s = ROWS.get(id); if (!s) return; ui = ui || {}; s.ui = ui; s.running = false;
  s.el.classList.toggle("err", !!ui.error);
  if (ui.diff !== undefined && !ui.error) { s.r.replaceChildren(el("span", {class: "plus"}, "+" + ui.add), " ", el("span", {class: "minus"}, "−" + ui.del)); s.body.append(diffView(ui)); }
  else if (ui.summary) s.r.textContent = ui.summary;
  if (ui.links) s.body.append(el("div", {class: "links"}, ui.links.map(l => el("a", {href: l.url, target: "_blank", rel: "noopener noreferrer", title: l.url}, l.title))));
  if (ui.output) s.body.append(s.name === "Task" ? el("div", {class: "md", html: md(ui.output)}) : el("pre", {class: "out"}, ui.output));
  if (!s.body.childNodes.length) s.body.append(el("div", {class: "faint"}, ui.summary || "Done"));
  refresh(s.group);
  if (ui.file) { closeGroup(); add(fileCard(ui.file)); }
}

/* ---------- files in the chat ---------- */
const size = n => n < 1024 ? n + " bytes" : n < 1048576 ? Math.round(n / 1024) + " KB" : (n / 1048576).toFixed(1) + " MB";
const KIND = {html: "Web page", htm: "Web page", md: "Document", txt: "Text", csv: "Table", pdf: "PDF", svg: "Image", png: "Image", jpg: "Image", jpeg: "Image", gif: "Image", webp: "Image", docx: "Word document", xlsx: "Spreadsheet", pptx: "Slides", zip: "Archive"};
const ext = n => (n.match(/\.([^.]+)$/) || [, ""])[1].toLowerCase();
function fileCard(f) {
  const x = ext(f.name), pg = el("div", {class: "pg"}, icon("file"));
  const card = el("div", {class: "fcard"},
    el("button", {class: "open", onclick: () => openFile(f.path)}, el("b", {}, f.name), el("small", {}, f.caption || `${KIND[x] || "Code"}${x ? " · " + x.toUpperCase() : ""} · ${size(f.size)}`)),
    el("button", {class: "btn small", onclick: guard(() => saveFile(f.path))}, "Download"));
  card.prepend(pg);
  if (/^(png|jpe?g|gif|webp|svg|bmp)$/.test(x)) api("file_read", {path: f.path}).then(d => { if (d.image) pg.replaceWith(el("img", {src: d.image, alt: ""})); }, () => {});
  return card;
}
async function saveFile(path) { const r = await api("file_save", {path}); toast(`Saved ${r.name} to Downloads`); }
function showFiles(files) {
  const made = files.filter(f => f.kind !== "changed"), changed = files.filter(f => f.kind === "changed");
  closeGroup();
  for (const f of made.slice(0, 6)) add(fileCard(f));
  const rest = [...made.slice(6), ...changed];
  if (rest.length) add(el("div", {class: "changed"}, rest.map(f => el("button", {title: f.path, onclick: () => openFile(f.path)}, f.name + " ", el("span", {class: "plus"}, "+" + f.add), " ", el("span", {class: "minus"}, "−" + f.del)))));
}
const openFile = guard(async path => {
  const d = await api("file_read", {path}), p = $("pane"), view = el("div", {class: "view"});
  let raw = false;
  const draw = () => {
    if (d.preview && !raw) view.replaceChildren(el("iframe", {src: d.preview, sandbox: "allow-scripts allow-modals", title: d.name}));
    else if (d.image && !raw) view.replaceChildren(el("img", {src: d.image, alt: d.name}));
    else if (d.ext === "md" && !raw) view.replaceChildren(el("div", {class: "md", html: md(d.text || "")}));
    else if (d.ext === "csv" && !raw && d.text) view.replaceChildren(el("table", {class: "sheet"}, csv(d.text).slice(0, 500).map(r => el("tr", {}, r.map(c => el("td", {}, c))))));
    else if (d.text != null) view.replaceChildren(el("div", {class: "code"}, d.text.split("\n").slice(0, 5000).map((l, i) => el("div", {}, el("i", {}, String(i + 1)), l || " "))));
    else view.replaceChildren(el("p", {class: "dim", style: "padding:20px"}, "This kind of file cannot be shown here. Open it in its own program instead."));
  };
  const both = d.text != null && (d.preview || d.image || ["md", "csv"].includes(d.ext));
  const flip = el("button", {class: "btn small", onclick: () => { raw = !raw; flip.textContent = raw ? "Preview" : "Source"; draw(); }}, "Source");
  p.replaceChildren(el("header", {}, el("b", {title: d.path}, d.name), both ? flip : null,
    d.text != null ? el("button", {class: "btn small", onclick: () => { navigator.clipboard.writeText(d.text); toast("Copied"); }}, "Copy") : null,
    el("button", {class: "btn small", onclick: guard(() => saveFile(path))}, "Download"), el("button", {class: "btn small", onclick: guard(() => api("file_open", {path}))}, "Open"),
    el("button", {class: "btn small", onclick: guard(() => api("file_reveal", {path}))}, "Show in folder"),
    el("button", {class: "ico", "aria-label": "Close file", onclick: () => { p.hidden = true; }}, icon("x"))), view);
  draw(); p.hidden = false;
});
function csv(t) {
  const rows = [[]]; let cell = "", q = false;
  for (let i = 0; i < t.length; i++) {
    const c = t[i];
    if (q) { if (c === '"' && t[i + 1] === '"') { cell += c; i++; } else if (c === '"') q = false; else cell += c; }
    else if (c === '"') q = true; else if (c === ",") { rows[rows.length - 1].push(cell); cell = ""; }
    else if (c === "\n") { rows[rows.length - 1].push(cell); cell = ""; rows.push([]); } else if (c !== "\r") cell += c;
  }
  if (cell || rows[rows.length - 1].length) rows[rows.length - 1].push(cell); else rows.pop();
  return rows;
}

function drawMessage(m) {
  if (m.hidden) return;
  if (m.role === "user") {
    closeGroup();
    if (m.summary) return add(el("details", {class: "note"}, el("summary", {}, "Earlier messages were summarized to free up context"), el("div", {class: "thought"}, m.content)));
    let text = m.content; const names = []; text = text.replace(/\n?@"[^"]*[\\/]\.hearth[\\/]uploads[\\/][^"]*"/g, p => { names.push(base(p.replace(/"/g, ""))); return ""; });
    if (m.images) names.push(plural(m.images, "image"));
    return add(el("div", {class: "said"}, el("div", {class: "user"}, text.trim(), names.length ? el("small", {}, names.join(", ")) : null)));
  }
  if (m.role === "tool") return fill(m.tool_call_id, m.ui);
  if (m.thinking) thinkStep(m.thinking, m.think_s);
  if ((m.content || "").trim()) { closeGroup(); add(el("div", {class: "md", html: md(m.content)})); }
}
function drawAll() {
  log.replaceChildren(); ROWS.clear(); LIVE = null; GROUP = null; stick = true; $("pane").hidden = true;
  const shown = S.messages.filter(m => !m.hidden);
  $("main").classList.toggle("empty", !shown.length); hello();
  for (const x of S.messages) {
    drawMessage(x);
    for (const c of x.tool_calls || []) toolStep(c, S.busy);
    if (x.files) showFiles(x.files);
  }
  if (!S.busy) { for (const r of ROWS.values()) r.running = false; closeGroup(); }
  down();
}
function hello() {
  const m = S.model, h = $("hello"), ol = BOOT.providers.ollama;
  const say = (t, p, ...b) => h.replaceChildren(el("h1", {}, t), el("p", {}, p), ...b);
  if (m) return say("What should we work on?", m.tools ? "Everything runs on this computer, with your own models." : "This model can only chat. Choose one with tools to work on files.");
  if (ol && !ol.ok) return say("Ollama is not running", "Hearth needs it to run models.", el("p", {style: "margin-top:14px"}, el("button", {class: "btn main", onclick: startOllama}, "Start Ollama")));
  say("Get your first model", "Hearth can download one that suits your graphics card.", el("p", {style: "margin-top:14px"}, el("button", {class: "btn main", onclick: () => settings("Get models")}, "Get models")));
}
const startOllama = guard(async e => { const b = e.currentTarget; b.disabled = true; b.textContent = "Starting…"; try { Object.assign(BOOT, await api("start_ollama")); } finally { b.disabled = false; b.textContent = "Start Ollama"; } if (!S.model && BOOT.models.length) await fresh(S.cwd); else { health(); hello(); } });

/* ---------- live events ---------- */
let raf = 0, painted = 0, cost = 0;
// about ten times a second, and less often when a long answer takes longer to draw, to leave the processor to the model
function soon() { if (!raf) raf = setTimeout(() => requestAnimationFrame(paint), Math.max(0, painted + Math.max(100, cost * 10) - performance.now())); }
function paint() {
  raf = 0; if (!LIVE) return; const t0 = performance.now();
  if (LIVE.think) { if (!LIVE.t) LIVE.t = thinkStep("", 0, true); LIVE.t.text.textContent = LIVE.think; LIVE.t.text.scrollTop = 1e9; }
  if (LIVE.text.trim()) {
    if (!LIVE.el) { if (LIVE.t) { LIVE.t.running = false; } closeGroup(); LIVE.el = add(el("div", {class: "md"})); }
    LIVE.el.innerHTML = md(LIVE.text);
  }
  down(); painted = performance.now(); cost = painted - t0;
}
function dropLive() {
  if (!LIVE) return; LIVE.el && LIVE.el.remove();
  if (LIVE.t) { const g = LIVE.t.group; g.steps = g.steps.filter(s => s !== LIVE.t); LIVE.t.el.remove(); if (!g.steps.length) { g.box.remove(); if (GROUP === g) GROUP = null; } else { if (LIVE.el) GROUP = g; refresh(g); } }
  LIVE = null;
}
const on = {
  user(e) { S.title = e.title; S.messages.push(e.message); stick = true; dropLive(); drawMessage(e.message); title(); sessions(); },
  begin(e) { if (!e.agent) { dropLive(); LIVE = {text: "", think: ""}; } },
  delta(e) { tokens++; if (e.agent || !LIVE) return; LIVE[e.part] += e.text; soon(); },
  message(e) { if (e.agent) return; dropLive(); S.messages.push(e.message); drawMessage(e.message); },
  tool(e) {
    if (!e.agent) return void toolStep(e.call, true);
    const p = ROWS.get(e.agent); if (!p) return; p.n = (p.n || 0) + 1;
    const [, was, what] = describe(e.call.name, e.call.args); p.r.textContent = plural(p.n, "step"); p.body.append(el("div", {class: "faint"}, `${was} ${String(what || "").split("\n")[0].slice(0, 120)}`)); down();
  },
  result(e) { if (!e.agent) { fill(e.id, e.ui); S.messages.push({role: "tool", tool_call_id: e.id, ui: e.ui}); } },
  files(e) { dropLive(); showFiles(e.files); if (S.messages.length) S.messages[S.messages.length - 1].files = e.files; },
  todos(e) { S.todos = e.todos; todos(); }, mode(e) { S.mode = e.mode; status(); },
  usage(e) { S.used = e.used; S.ctx = e.ctx; S.stats = e.stats; status(); },
  speed(e) {
    note(`Only ${e.pct}% of this model fits in graphics memory at ${k(e.ctx)} context, which makes it much slower.`,
      e.smaller ? el("button", {class: "btn small", onclick: guard(async () => { await put("ctx", e.smaller); toast(`Context set to ${k(e.smaller)}. The model reloads with your next message.`); })}, "Use " + k(e.smaller)) : " Choose a smaller model for more speed.");
  },
  granted(e) { S.granted = e.granted; }, notice(e) { note(e.text); }, error(e) { dropLive(); oops(e.text); }, agent() {},
  ask(e) { S.pending.push(e.ask); ask(); }, asked(e) { S.pending = S.pending.filter(p => p.id !== e.id); ask(); },
  state(e) { const redraw = !S.busy || e.state.messages.length < 3; S = e.state; if (redraw) drawAll(); all(); },
  busy(e) {
    S.busy = e.busy; if (e.busy) { started = Date.now(); tokens = 0; } else {
      dropLive(); for (const r of ROWS.values()) r.running = false; closeGroup();
      if (e.stopped) note("Stopped"); else if (e.seconds > 20) note("Worked for " + span(e.seconds));
      sessions(); for (const t of e.unsent || []) send(t);
    } status(); todos();
  }
};
const everywhere = {
  downloads(e) { BOOT.downloads = e.items; dl(); if ($("modal").open && TAB === "Get models") drawDownloads(); },
  async models(e) { BOOT.models = e.models; BOOT.providers = e.providers; health(); toast("Model installed"); if (S && !S.model) await fresh(S.cwd); if ($("modal").open && TAB === "Models") settings(TAB); },
  update(e) { BOOT.update = e.update; update(); if ($("modal").open && TAB === "Updates") settings(TAB); },
  open_folder: guard(e => fresh(e.folder))
};
function listen() {
  const es = new EventSource("/events?t=" + encodeURIComponent(TOKEN)); let lost = false;
  es.onmessage = m => { for (const e of JSON.parse(m.data)) { if (!e.session) everywhere[e.type] && everywhere[e.type](e); else if (S && e.session === S.id && on[e.type]) on[e.type](e); else if (e.type === "busy" || e.type === "ask") sessions(); } };
  es.onerror = () => { if (!lost) { lost = true; toast("Connection lost, trying again"); } };
  es.onopen = guard(async () => { if (lost && S) { lost = false; S = await api("open"); drawAll(); all(); } });
}

/* ---------- small pieces ---------- */
const k = n => n >= 1e6 ? (n / 1048576).toFixed(0) + "M" : n >= 1000 ? Math.round(n / 1024) + "K" : String(n || 0);
const span = s => s < 60 ? Math.round(s) + "s" : Math.floor(s / 60) + "m " + Math.round(s % 60) + "s";
const short = m => m ? m.name.replace(/^hf\.co\/[^/]+\//, "").replace(/-GGUF(?=:|$)/i, "").replace(/^[^/]+\//, "") : "No model";
const MODES = {default: ["Manual", "Asks before it edits files or runs commands"], acceptEdits: ["Accept edits", "Edits files in the project freely, still asks for commands"], plan: ["Plan", "Looks around and proposes a plan first"], bypassPermissions: ["Bypass permissions", "Never asks. Only for folders you can afford to lose"]};
const THINK = {default: ["Thinking: default", "What the model does by itself"], off: ["Thinking: off", "Fastest answers"], low: ["Thinking: low", ""], medium: ["Thinking: medium", ""], high: ["Thinking: high", "Slowest, most careful"]};
function todos() {
  const open = S.busy && S.todos.some(t => t.status !== "completed");
  $("todos").replaceChildren(...(open ? S.todos.map(t => el("div", {class: t.status}, el("i", {}, {pending: "○", in_progress: "◐", completed: "✓"}[t.status]), t.content)) : []));
}
function title() { $("title").textContent = S.title || ""; document.title = (S.title ? S.title + " - " : "") + "Hearth"; }
function status() {
  const pct = Math.min(100, Math.round(100 * S.used / S.ctx)), c = pct > 75 ? "var(--bad)" : pct > 55 ? "var(--accent)" : "var(--dim)";
  $("mode").className = "pick " + S.mode; $("mode").textContent = MODES[S.mode][0];
  $("model").textContent = short(S.model); $("model").title = S.model ? S.model.name : "";
  $("think").hidden = !(S.model && S.model.thinking); $("think").textContent = S.think === "default" ? "Thinking" : THINK[S.think][0].replace("Thinking: ", "Thinking ");
  $("folder").replaceChildren(icon("folder"), S.cwd === BOOT.home ? "No project folder" : base(S.cwd)); $("folder").title = S.cwd; $("branch").textContent = S.branch || "";
  $("ctx").replaceChildren(el("i", {id: "ring", style: `background:conic-gradient(${c} ${pct}%,var(--raise2) 0)`}), `${pct}% of ${k(S.ctx)}`); $("ctx").title = `${S.used.toLocaleString()} of ${S.ctx.toLocaleString()} tokens used`;
  goButton(); tick();
}
function goButton() {
  const typed = $("in").value.trim() || FILES.length, stopping = S && S.busy && !typed, g = $("go");
  g.className = stopping ? "stop" : ""; g.replaceChildren(icon(stopping ? "stop" : "up")); g.disabled = !stopping && !typed; g.setAttribute("aria-label", stopping ? "Stop" : "Send");
}
function tick() {
  if (!S) return;
  $("tps").textContent = S.busy && !S.pending.length ? `${span((Date.now() - started) / 1000)}${tokens ? ", " + tokens + " tokens" : ""}` : S.stats && S.stats.tps ? S.stats.tps + " tokens/s" : "";
}
setInterval(() => { if (S && S.busy) tick(); }, 1000);
function dl() {
  const r = BOOT.downloads.filter(d => d.state === "running"), t = r.reduce((a, d) => a + d.total, 0);
  $("dl").textContent = r.length ? (t ? Math.floor(100 * r.reduce((a, d) => a + d.done, 0) / t) + "%" : "…") : "";
}
function health() {
  const o = BOOT.providers.ollama || {}, l = BOOT.providers.lmstudio || {}, okay = o.ok || l.ok;
  $("health").className = okay ? "" : "off"; $("health").replaceChildren(el("i", {}), okay ? [o.ok && "Ollama", l.ok && "LM Studio"].filter(Boolean).join(" and ") + " running" : "Start Ollama");
}
$("health").onclick = e => (BOOT.providers.ollama || {}).ok || (BOOT.providers.lmstudio || {}).ok ? settings("Models") : startOllama({currentTarget: $("health")});
const UPDATE = {available: u => "Update to " + u.latest, downloading: u => `Updating… ${u.pct}%`, ready: () => "Restart to update", installing: () => "Restarting…"};
function update() {
  const u = BOOT.update, label = u && (UPDATE[u.state] || (u.state === "error" && u.latest && UPDATE.available));
  $("update").hidden = !label; if (label) $("update").replaceChildren(icon("down"), label(u));
}
$("update").onclick = () => settings("Updates");
const all = () => { title(); status(); todos(); ask(); health(); dl(); };
async function put(key, value) { const st = await api("set", {key, value}); S = {...st, messages: S.messages, busy: S.busy}; all(); hello(); }
const cycle = guard(() => { const o = ["default", "acceptEdits", "plan"]; return put("mode", o[(o.indexOf(S.mode) + 1) % 3]); });

const sessions = guard(async () => { BOOT.sessions = await api("sessions"); drawSessions(); });
function drawSessions() {
  const day = new Date(); day.setHours(0, 0, 0, 0); const t0 = day / 1000, groups = [["Today", t0], ["Yesterday", t0 - 86400], ["Last 7 days", t0 - 6 * 86400], ["Older", 0]], out = []; let left = [...BOOT.sessions];
  for (const [name, from] of groups) {
    const mine = left.filter(s => s.updated >= from); left = left.filter(s => s.updated < from); if (!mine.length) continue;
    out.push(el("h2", {}, name), ...mine.map(s => el("div", {class: "sess" + (S && s.id === S.id ? " on" : "")},
      el("button", {title: s.title + "\n" + s.cwd, onclick: guard(() => openSession(s.id))}, s.busy ? el("i", {class: "live"}) : null, s.title),
      el("button", {class: "ico", "aria-label": "Delete " + s.title, onclick: guard(async () => {
        if (!await sure(`Delete "${s.title}"?\nThe conversation is removed for good. Files it made stay where they are.`, "Delete")) return;
        BOOT.sessions = await api("delete", {session: s.id}); if (S.id === s.id) await fresh(S.cwd); drawSessions();
      })}, icon("x")))));
  }
  $("sessions").replaceChildren(...out);
}
async function openSession(id) { S = await api("open", {session: id}); FILES = []; chips(); drawAll(); all(); drawSessions(); if (innerWidth < 820) document.body.classList.add("noside"); $("in").focus(); }
async function fresh(cwd) { S = await api("new", {cwd}); BOOT.recent = [S.cwd, ...(BOOT.recent || []).filter(r => r !== S.cwd)]; drawAll(); all(); drawSessions(); $("in").focus(); }

/* ---------- menus ---------- */
function pop(anchor, items, up = true) {
  const p = $("pop"); if (!p.hidden && p._for === anchor) { p.hidden = true; return; }
  p._for = anchor; p.replaceChildren(...items.filter(Boolean).map(i => i instanceof Node ? i : el("button", {onclick: guard(async () => { p.hidden = true; await i.pick(); })}, el("div", {}, i.label, i.desc ? el("small", {}, i.desc) : null), i.tag || null, i.on ? icon("check") : null)));
  p.hidden = false; const a = anchor.getBoundingClientRect(), w = p.offsetWidth, h = p.offsetHeight;
  p.style.left = Math.max(8, Math.min(a.left, innerWidth - w - 8)) + "px"; p.style.top = (a.top - h - 6 > 8 ? a.top - h - 6 : Math.min(a.bottom + 6, innerHeight - h - 8)) + "px";
  const f = p.querySelector("button"); f && f.focus({preventScroll: true});
}
document.addEventListener("mousedown", e => { if (!$("pop").hidden && !$("pop").contains(e.target) && !($("pop")._for && $("pop")._for.contains(e.target))) $("pop").hidden = true; });
$("pop").addEventListener("keydown", e => {
  const b = [...$("pop").querySelectorAll("button")], i = b.indexOf(document.activeElement);
  if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); b[(i + (e.key === "ArrowDown" ? 1 : -1) + b.length) % b.length].focus(); }
  if (e.key === "Escape") { e.stopPropagation(); $("pop").hidden = true; $("in").focus(); }
});
const fitTag = f => f === "big" ? el("span", {class: "tag big"}, "slow here") : null;
$("mode").onclick = e => pop(e.currentTarget, ["default", "acceptEdits", "plan", "bypassPermissions"].map(m => ({label: MODES[m][0], desc: MODES[m][1], on: S.mode === m, async pick() {
  if (m === "bypassPermissions" && !await sure("Let the model run any command and change any file without asking?\nLocal models make mistakes. Only do this in a folder you can afford to lose.", "Bypass permissions")) return;
  await put("mode", m); $("in").focus();
}})));
$("model").onclick = e => pop(e.currentTarget, [...BOOT.models.map(m => ({label: short(m), desc: [m.provider === "lmstudio" && "LM Studio", m.params, m.quant, !m.tools && "chat only"].filter(Boolean).join(", "), tag: m.loaded ? el("span", {class: "tag good"}, "loaded") : m.fits === false ? fitTag("big") : null, on: S.model && S.model.name === m.name && S.model.provider === m.provider, async pick() { await put("model", {provider: m.provider, name: m.name}); $("in").focus(); }})), el("hr"), {label: "Get more models…", pick: () => settings("Get models")}]);
$("think").onclick = e => pop(e.currentTarget, Object.entries(THINK).map(([v, [t, d]]) => ({label: t.replace("Thinking: ", "").replace(/^./, c => c.toUpperCase()), desc: d, on: S.think === v, pick: () => put("think", v)})));
$("folder").onclick = e => pop(e.currentTarget, [el("h4", {}, "Work in"), ...(BOOT.recent || []).filter(r => r !== BOOT.home).slice(0, 7).map(r => ({label: base(r), desc: r, on: S.cwd === r, pick: () => fresh(r)})), {label: "No project folder", desc: "Files are kept in " + BOOT.home, on: S.cwd === BOOT.home, pick: () => fresh(BOOT.home)}, el("hr"), {label: "Open a folder…", async pick() { const f = await api("pick_folder"); if (f) await fresh(f); }}]);
$("plus").onclick = e => pop(e.currentTarget, [{label: "Add files or images", pick: () => $("picker").click()}, {label: "Use a skill", pick: () => settings("Skills")}, {label: "Mention a file in the project", pick() { inp.focus(); inp.setRangeText("@", inp.selectionStart, inp.selectionEnd, "end"); inp.dispatchEvent(new Event("input")); }}]);
$("ctx").onclick = () => settings("Context");
$("new").onclick = guard(() => fresh(S.cwd)); $("get").onclick = () => settings("Get models"); $("custom").onclick = () => settings("Models");
$("burger").onclick = () => document.body.classList.toggle("noside");

/* ---------- questions from the agent ---------- */
function ask() {
  const a = S.pending[0], box = $("ask"); box.hidden = !a; $("compose").hidden = !!a;
  if (!a) { if (box._id) { box._id = null; $("in").focus(); } return; }
  if (box._id === a.id) return; box._id = a.id;
  const reply = guard(answer => api("answer", {id: a.id, answer})), opts = [], body = [];
  const input = el("input", {placeholder: a.kind === "question" ? "Or type your own answer" : "Or say what to do instead", "aria-label": "Your reply", onkeydown: e => { if (e.key === "Enter" && input.value.trim()) reply({choice: "no", text: input.value}); }});
  let head, list = false;
  if (a.kind === "permission") {
    const n = a.tool, x = a.args, who = a.agent ? "A subagent wants to " : "Hearth wants to ", p = rel(x.file_path || x.path || "");
    head = who + ({Bash: "run a command", Write: a.diff && a.diff.del ? "rewrite " + p : "create " + p, Edit: "edit " + p, WebFetch: "open a web page", Read: "read " + p, Glob: "look for files in " + p, Grep: "search in " + p}[n] || "use " + (n.startsWith("mcp__") ? mcp(n) : n));
    if (n === "Bash" && x.description) body.push(el("p", {}, x.description));
    if (a.why) body.push(el("p", {}, a.why));
    if (a.diff) body.push(diffView(a.diff)); else if (n === "Bash" || n === "WebFetch" || n.startsWith("mcp__")) body.push(el("pre", {}, n === "Bash" ? x.command : n === "WebFetch" ? x.url : JSON.stringify(x, null, 1)));
    opts.push(["Allow once", {choice: "yes"}, "btn main"]);
    const site = a.rule && a.rule.match(/^WebFetch\(domain:(.*)\)$/), what = a.folder ? `the folder ${base(a.folder)}` : a.can_accept_edits ? "all edits" : site ? site[1] : n.startsWith("mcp__") ? "this tool" : a.rule ? a.rule.replace(/^Bash\((.*?)(:\*)?\)$/, (_, c, star) => star ? c + " commands" : "this command") : null;
    if (what) opts.push([`Allow ${what} for this session`, {choice: "session"}]);
    if (what && !a.can_accept_edits) opts.push([`Always allow in ${a.project}`, {choice: "project"}]);
    opts.push(["Deny", {choice: "no"}]);
  } else if (a.kind === "folder") {
    head = "Hearth wants to use another folder"; if (a.reason) body.push(el("p", {}, a.reason)); body.push(el("pre", {}, a.folder));
    opts.push(["Allow for this session", {choice: "session"}, "btn main"], [`Always allow in ${a.project}`, {choice: "project"}], ["Deny", {choice: "no"}]);
  } else if (a.kind === "plan") {
    head = "Here is the plan. Start on it?"; body.push(el("div", {class: "md", html: md(a.plan)}));
    opts.push(["Start and accept edits", {choice: "session"}, "btn main"], ["Start and ask each time", {choice: "yes"}], ["Keep planning", {choice: "no"}]);
  } else { list = true; head = a.question; for (const o of a.options) opts.push([o, {choice: "yes", text: o}]); }
  box._opts = opts.map(o => () => reply(o[1]));
  box.replaceChildren(el("h3", {}, head), ...body, el("div", {class: list ? "list" : "row"}, opts.map(([t, v, c], i) => el("button", {class: c || "btn", onclick: () => reply(v)}, t, el("kbd", {}, v.choice === "no" && !list ? "Esc" : String(i + 1))))), input);
  const first = box.querySelector(".btn"); (first || input).focus(); closeMenu(); goButton();
}

/* ---------- prompt box ---------- */
const inp = $("in");
const grow = () => { inp.style.height = "auto"; inp.style.height = inp.scrollHeight + "px"; goButton(); };
const PANEL = {model: "Models", context: "Context", rules: "Rules", skills: "Skills", agents: "Agents", mcp: "MCP servers", hooks: "Hooks", plugins: "Plugins", permissions: "Permissions", memory: "Context", help: "Help"};
const send = guard(async (text, images = [], files = []) => {
  const c = text.trim().match(/^\/([\w-]+)\s*$/), name = c && c[1];
  if (name && PANEL[name]) return settings(PANEL[name]);
  if (name === "clear") return fresh(S.cwd);
  if (name === "plan") return put("mode", "plan");
  if (name === "resume") { document.body.classList.remove("noside"); return $("sessions").querySelector("button")?.focus(); }
  if (name === "rewind") {
    const r = await api("rewind"); S = r.state; drawAll(); all(); inp.value = r.text.startsWith("/") ? "" : r.text; grow();
    return toast(r.files.length ? `Took back the last turn and restored ${plural(r.files.length, "file")}. Changes made by commands stay.` : "Took back the last turn");
  }
  if (S.busy) { await api("send", {text, images, files}); return add(el("div", {class: "note"}, "Sent. Hearth reads it after the current step.")); }
  S.busy = true; started = Date.now(); tokens = 0; $("main").classList.remove("empty"); grow(); status();
  try { await api("send", {text, images, files}); } catch (e) { S.busy = false; status(); throw e; }
});
function submit() {
  const t = inp.value; if (!t.trim() && !FILES.length) return;
  HISTORY.push(t); histAt = HISTORY.length; inp.value = ""; closeMenu();
  const im = FILES.filter(f => f.image).map(f => f.data), fs = FILES.filter(f => !f.image).map(({name, data}) => ({name, data})); FILES = []; chips(); grow();
  send(t || (im.length ? "Look at this image." : "Look at this file."), im, fs);
}
const stop = guard(() => api("stop"));
$("go").onclick = () => $("go").className === "stop" ? stop() : submit();
function chips() {
  $("chips").replaceChildren(...FILES.map((f, i) => el("div", {class: "chip"}, f.image ? el("img", {src: "data:image/png;base64," + f.data, alt: ""}) : icon("file"), el("span", {}, f.name), el("button", {"aria-label": "Remove " + f.name, onclick: () => { FILES.splice(i, 1); chips(); }}, "×")))); goButton();
}
const b64 = f => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result.split(",")[1] || ""); r.onerror = () => no(new Error("Could not read " + f.name)); r.readAsDataURL(f); });
const addFiles = guard(async list => {
  for (const f of list) {
    if (f.size > 20e6) { toast(f.name + " is larger than 20 MB. Open its folder as the project instead."); continue; }
    if (f.type.startsWith("image/") && f.type !== "image/svg+xml" && S.model && S.model.vision) {
      const b = await createImageBitmap(f), s = Math.min(1, 1600 / Math.max(b.width, b.height)), c = el("canvas", {width: Math.round(b.width * s), height: Math.round(b.height * s)});
      c.getContext("2d").drawImage(b, 0, 0, c.width, c.height); FILES.push({name: f.name || "image", image: true, data: c.toDataURL("image/png").split(",")[1]});
    } else FILES.push({name: f.name || "file", data: await b64(f)});
  }
  chips(); inp.focus();
});
$("picker").onchange = e => { addFiles([...e.target.files]); e.target.value = ""; };
inp.addEventListener("paste", e => { if (e.clipboardData.files.length) { e.preventDefault(); addFiles([...e.clipboardData.files]); } });
document.addEventListener("dragover", e => { e.preventDefault(); $("box").classList.add("drop"); });
document.addEventListener("dragleave", e => { if (!e.relatedTarget) $("box").classList.remove("drop"); });
document.addEventListener("drop", e => { e.preventDefault(); $("box").classList.remove("drop"); if (e.dataTransfer.files.length) addFiles([...e.dataTransfer.files]); });
const closeMenu = () => { menuItems = []; $("menu").style.display = "none"; };
function drawMenu(items) {
  menuItems = items; menuAt = 0; const m = $("menu"); m.style.display = items.length ? "block" : "none";
  m.replaceChildren(...items.map((it, i) => el("button", {class: i ? "" : "on", role: "option", onmousedown: e => { e.preventDefault(); it.pick(); }}, el("b", {}, it.label), el("span", {}, it.desc || ""))));
}
let fileSeq = 0;
inp.addEventListener("input", async () => {
  grow(); const v = inp.value, before = v.slice(0, inp.selectionStart); let m;
  if ((m = v.match(/^\/([\w:.-]*)$/))) {
    const q = m[1].toLowerCase(), seen = new Set(), rank = c => (c.source === "built-in" ? 2 : 0) + (c.name.toLowerCase().startsWith(q) ? 1 : 0);
    return drawMenu([...S.commands, ...S.skills].filter(c => c.name.toLowerCase().includes(q) && !seen.has(c.name) && seen.add(c.name)).sort((a, b) => rank(b) - rank(a)).slice(0, 40)
      .map(c => ({label: "/" + c.name, desc: c.desc, pick() { const go = c.source === "built-in"; inp.value = "/" + c.name + (go ? "" : " "); closeMenu(); grow(); go ? submit() : inp.focus(); }})));
  }
  if ((m = before.match(/(^|\s)@([\w./\\-]*)$/))) {
    const n = ++fileSeq; let f = []; try { f = await api("files", {q: m[2]}); } catch { return; }
    if (n !== fileSeq) return; const at = before.length - m[2].length;
    return drawMenu(f.map(x => ({label: base(x), desc: x, pick() { const p = /\s/.test(x) ? `"${x}"` : x; inp.value = v.slice(0, at) + p + " " + v.slice(before.length); inp.selectionStart = inp.selectionEnd = at + p.length + 1; closeMenu(); grow(); }})));
  }
  closeMenu();
});
inp.addEventListener("keydown", e => {
  if (menuItems.length) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); const b = $("menu").children; b[menuAt].className = ""; menuAt = (menuAt + (e.key === "ArrowDown" ? 1 : -1) + b.length) % b.length; b[menuAt].className = "on"; b[menuAt].scrollIntoView({block: "nearest"}); return; }
    if ((e.key === "Tab" || e.key === "Enter") && !e.shiftKey) { e.preventDefault(); return menuItems[menuAt].pick(); }
    if (e.key === "Escape") { e.stopPropagation(); return closeMenu(); }
  }
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); }
  else if (e.key === "ArrowUp" && !inp.value.includes("\n") && histAt > 0 && (inp.value === "" || inp.value === HISTORY[histAt])) { e.preventDefault(); inp.value = HISTORY[--histAt]; grow(); }
  else if (e.key === "ArrowDown" && histAt < HISTORY.length && inp.value === HISTORY[histAt]) { e.preventDefault(); inp.value = HISTORY[++histAt] || ""; grow(); }
});
document.addEventListener("keydown", e => {
  if ($("modal").open || $("sure").open) return;
  const asking = !$("ask").hidden, typing = document.activeElement.tagName === "INPUT";
  if (e.key === "Tab" && e.shiftKey && (document.activeElement === inp || document.activeElement === document.body)) { e.preventDefault(); cycle(); }
  else if (e.key === "Escape" && asking) { e.preventDefault(); const no = S.pending[0].kind !== "question"; no ? $("ask")._opts[$("ask")._opts.length - 1]() : stop(); }
  else if (e.key === "Escape" && S && S.busy) { e.preventDefault(); stop(); }
  else if (e.ctrlKey && e.key.toLowerCase() === "n") { e.preventDefault(); fresh(S.cwd); }
  else if (e.ctrlKey && e.key === ",") { e.preventDefault(); settings("Models"); }
  else if (/^[1-9]$/.test(e.key) && asking && !typing && $("ask")._opts[e.key - 1]) { e.preventDefault(); $("ask")._opts[e.key - 1](); }
});

/* ---------- settings ---------- */
const h2 = t => el("h2", {}, t), h3 = t => el("h3", {}, t), p = t => el("p", {}, t);
const sw = (on_, fn, label) => el("button", {class: "sw" + (on_ ? " on" : ""), role: "switch", "aria-checked": String(!!on_), "aria-label": label, onclick: guard(async () => { await fn(); settings(TAB); })});
function listing(kind, items, use) {
  const box = el("div", {}), draw = q => {
    const hit = items.filter(i => (i.name + " " + i.desc).toLowerCase().includes(q.toLowerCase()));
    box.replaceChildren(p(`${hit.length} of ${items.length}`), ...hit.slice(0, 80).map(i => el("button", {class: "card", onclick: () => { $("modal").close(); inp.value = use(i); grow(); inp.focus(); }}, el("div", {class: "t"}, el("b", {}, i.name), el("span", {class: "tag"}, i.source)), el("small", {}, i.desc))));
  };
  draw(""); return [el("input", {placeholder: "Search " + kind, "aria-label": "Search " + kind, oninput: e => draw(e.target.value)}), box];
}
const FIT = {good: ["fits your card", "good"], tight: ["tight fit", "tight"], big: ["too big, slow", "big"], unknown: ["size unknown", ""]};
const fitted = f => el("span", {class: "tag " + FIT[f][1]}, FIT[f][0]);
const busyRef = ref => BOOT.downloads.some(d => d.ref === ref && d.state === "running"), have = ref => BOOT.models.some(m => m.name.toLowerCase() === ref.toLowerCase());
function getButton(ref, gb, f) {
  if (have(ref)) return el("span", {class: "tag good"}, "installed");
  return el("button", {class: "btn small", disabled: busyRef(ref), onclick: guard(async e => {
    e.currentTarget.disabled = true; const b = e.currentTarget;
    if (f === "big" && !await sure(`This model is bigger than your graphics memory, so it will run slowly.\nDownload ${gb} GB anyway?`, "Download")) { b.disabled = false; return; }
    BOOT.downloads = await api("download", {ref, size_gb: gb}); drawDownloads(); dl(); $("mbody").scrollTop = 0;
  })}, `Download ${gb} GB`);
}
function drawDownloads() {
  const box = $("dlbox"); if (!box) return;
  box.replaceChildren(...BOOT.downloads.map(d => el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, d.ref),
    d.state === "running" ? el("button", {class: "btn small", onclick: guard(() => api("download_stop", {ref: d.ref}))}, "Stop") : el("button", {class: "btn small", onclick: guard(() => api("download_dismiss", {ref: d.ref}))}, "Dismiss"),
    d.state === "failed" || d.state === "stopped" ? el("button", {class: "btn small", onclick: guard(() => api("download", {ref: d.ref}))}, "Continue") : null),
    d.state === "running" ? el("div", {class: "prog"}, el("i", {style: `width:${d.total ? 100 * d.done / d.total : 0}%`})) : null,
    el("small", {class: d.state === "failed" ? "bad" : d.state === "done" ? "ok" : ""}, d.state === "running" && d.total ? `${d.status}: ${(d.done / 1e9).toFixed(1)} of ${(d.total / 1e9).toFixed(1)} GB${d.speed ? `, ${(d.speed / 1e6).toFixed(0)} MB/s, about ${span((d.total - d.done) / d.speed)} left` : ""}` : d.status))));
}
const VIEWS = {
  Models() {
    const out = [h2("Models")], m = S.model;
    for (const [id, s] of Object.entries(BOOT.providers)) {
      out.push(h3(s.label)); if (!s.ok) { out.push(p("Not running."), id === "ollama" ? el("button", {class: "btn", onclick: startOllama}, "Start Ollama") : null); continue; }
      const mine = BOOT.models.filter(x => x.provider === id); if (!mine.length) out.push(p("No models installed."));
      for (const x of mine) out.push(el("div", {class: "card" + (m && m.name === x.name && m.provider === id ? " on" : "")},
        el("div", {class: "t"}, el("b", {title: x.name}, short(x)), x.loaded ? el("span", {class: "tag good"}, "loaded" + (x.loaded.gpu_pct != null ? `, ${x.loaded.gpu_pct}% on GPU` : "")) : x.fits === false ? fitted("big") : null,
          m && m.name === x.name && m.provider === id ? el("span", {class: "tag"}, "in use") : el("button", {class: "btn small", onclick: guard(async () => { await put("model", {provider: id, name: x.name}); settings(TAB); })}, "Use"),
          id === "ollama" ? el("button", {class: "ico", "aria-label": "Delete " + x.name, title: "Delete", onclick: guard(async () => { if (!await sure(`Delete ${x.name}?\nThis frees ${x.size_gb} GB. You would have to download it again.`, "Delete")) return; Object.assign(BOOT, await api("remove_model", {name: x.name})); settings(TAB); })}, icon("x")) : null),
        el("small", {}, [x.params, x.quant, x.size_gb && x.size_gb + " GB", x.max_ctx && "up to " + k(x.max_ctx) + " context", x.tools ? "tools" : "chat only", x.thinking && "thinking", x.vision && "images"].filter(Boolean).join(", "))));
    }
    out.push(el("p", {style: "display:flex;gap:8px;margin-top:12px"}, el("button", {class: "btn", onclick: guard(async () => { Object.assign(BOOT, await api("models", {refresh: true})); if (!S.model && BOOT.models.length) await fresh(S.cwd); settings(TAB); })}, "Refresh"), el("button", {class: "btn", onclick: () => settings("Get models")}, "Get more models")));
    if (m) {
      const sizes = [8, 16, 24, 32, 40, 48, 64, 96, 128, 200, 256].map(n => n * 1024).filter(n => n <= (m.max_ctx || 32768)); if (!sizes.includes(S.ctx)) sizes.push(S.ctx);
      out.push(h3("Context size for " + short(m)), p(m.provider === "lmstudio" ? "LM Studio sets this when it loads the model." : "How much the model can keep in mind. Bigger needs more graphics memory, and a model that no longer fits becomes several times slower."),
        el("select", {"aria-label": "Context size", disabled: m.provider === "lmstudio", onchange: e => guard(put)("ctx", +e.target.value)}, sizes.sort((a, b) => a - b).map(n => el("option", {value: n, selected: n === S.ctx}, k(n) + " tokens"))));
    }
    return out;
  },
  "Get models"() {
    const res = el("div", {}), cat = el("div", {}, p("Loading…")), q = el("input", {placeholder: "Search Hugging Face, or type an Ollama name such as qwen3:8b", "aria-label": "Search for models"});
    let seq = 0, timer = 0;
    const row = r => {
      const more = el("div", {}); let open = false;
      return el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, r.id), el("span", {class: "tag"}, k(r.downloads) + " downloads"), el("button", {class: "btn small", onclick: guard(async e => {
        open = !open; e.currentTarget.textContent = open ? "Hide" : "Versions"; if (!open) return more.replaceChildren(); more.replaceChildren(p("Loading…"));
        const d = await api("model_versions", {repo: r.id}); if (!open) return;
        const best = d.versions.find(v => v.fit === "good"); d.versions.sort((a, b) => (a.fit === "big") - (b.fit === "big") || (a.fit === "big" ? a.size_gb - b.size_gb : b.size_gb - a.size_gb));
        more.replaceChildren(p(d.versions.length ? "Bigger versions answer better. Pick the biggest one that fits your card." + (d.vision_gb ? ` Image support adds about ${d.vision_gb} GB.` : "") : "No versions that Ollama can use."), ...d.versions.map(v => el("div", {class: "t", style: "padding:3px 0"}, el("b", {}, v.quant), v === best ? el("span", {class: "tag"}, "best choice") : null, fitted(v.fit), getButton(v.ref, v.size_gb, v.fit))));
      })}, "Versions")), more);
    };
    const find = guard(async () => {
      const n = ++seq, t = q.value.trim(); cat.hidden = !!t; if (!t) return res.replaceChildren(); res.replaceChildren(p("Searching…"));
      const d = await api("model_search", {q: t}); if (n !== seq) return;
      res.replaceChildren(...[d.library && el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, d.library.ref), el("span", {class: "tag"}, "Ollama library"), fitted(d.library.fit), getButton(d.library.ref, d.library.size_gb, d.library.fit))), ...d.repos.map(row), !d.library && !d.repos.length && p("Nothing found.")].filter(Boolean));
    });
    q.oninput = () => { clearTimeout(timer); timer = setTimeout(find, 450); };
    guard(async () => {
      const d = await api("catalog"); BOOT.downloads = d.downloads; drawDownloads();
      cat.replaceChildren(h3("Recommended for coding"), p(d.gpu_gb ? `Your graphics card has ${Math.round(d.gpu_gb)} GB of memory.` : "Hearth could not read your graphics memory, so it cannot tell what fits."),
        ...d.items.map(m => el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, m.title), fitted(m.fit), getButton(m.ref, m.size_gb, m.fit)), el("small", {}, m.why), m.tested ? el("small", {class: "ok"}, m.tested) : null)));
    })();
    return [h2("Get models"), p("Downloads run through Ollama and carry on while you work."), el("div", {id: "dlbox"}), q, res, cat];
  },
  Permissions() {
    const g = S.granted, take = (kind, value) => el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, value), el("button", {class: "btn small", onclick: guard(async () => { const st = await api("forget", {kind, value}); S = {...st, messages: S.messages, busy: S.busy}; settings(TAB); })}, "Remove")));
    const list = (t, kind, items) => items.length ? [h3(t), ...items.map(v => take(kind, v))] : [];
    return [h2("Permissions"), p("Hearth asks before it changes files, runs commands, opens unknown web pages or leaves the project folder. Here is what you have allowed so far."),
      ...list("Allowed this session", "session", g.session), ...list("Always allowed in " + base(S.cwd), "project", g.project), ...list("Extra folders", "folder", g.folders),
      g.session.length + g.project.length + g.folders.length ? null : p("Nothing yet."),
      h3("Mode"), el("select", {"aria-label": "Mode", onchange: e => guard(put)("mode", e.target.value)}, Object.entries(MODES).filter(([m]) => m !== "bypassPermissions" || S.mode === m).map(([m, [t, d]]) => el("option", {value: m, selected: m === S.mode}, `${t}: ${d}`))),
      h3("Rules from Claude Code settings"), p("A project can add rules that ask or deny. Its allow rules are ignored."),
      ...["allow", "ask", "deny"].flatMap(x => S.permissions[x].map(r => el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, r), el("span", {class: "tag"}, x))))), ["allow", "ask", "deny"].some(x => S.permissions[x].length) ? null : p("None.")];
  },
  Internet() {
    const o = [["smart", "Ask about unknown pages", "Searches, and pages from search results or your own messages, open without asking. Hearth asks about any other address."], ["on", "Allow everything", "Never asks. A web page could then trick the model into sending something out."], ["off", "Off", "The model has no web tools. Commands it runs could still use the network, and those ask first."]];
    return [h2("Internet"), p("The model can search the web and read pages. Searches go to Parallel, a free search service that needs no account, so it sees the search words. Your models, files and conversations stay on this computer."),
      el("div", {class: "seg"}, o.map(([v, t, d]) => el("button", {class: "card" + (S.internet === v ? " on" : ""), onclick: guard(async () => { await put("internet", v); settings(TAB); })}, el("b", {}, t), el("small", {}, d))))];
  },
  Context() {
    const box = el("div", {}, p("Counting…"));
    guard(async () => {
      const r = await api("context"), top = Math.max(...r.rows.map(x => x.tokens));
      box.replaceChildren(p(`${r.used.toLocaleString()} of ${r.ctx.toLocaleString()} tokens used. The parts are estimates. Hearth summarizes the conversation by itself at about 78%.`),
        ...r.rows.map(x => el("div", {class: "bar"}, el("span", {title: x.label}, x.label), el("span", {class: "dim"}, x.tokens.toLocaleString()), el("i", {style: `width:${100 * x.tokens / top}%`}))),
        el("button", {class: "btn", onclick: () => { $("modal").close(); send("/compact"); }}, "Summarize now"));
    })();
    return [h2("Context"), box, h3("Memory files"), ...(S.memory.length ? S.memory.map(f => el("div", {class: "card"}, f)) : [p("No CLAUDE.md found. Type /init to write one for this project.")])];
  },
  Rules() {
    const name = el("input", {placeholder: "Rule name", "aria-label": "Rule name"}), text = el("textarea", {placeholder: "For example: Use TypeScript. Never add dependencies without asking.", "aria-label": "Rule text"});
    return [h2("Rules"), p("Extra instructions for the model. Smaller models need stricter guidance, so the built-in set follows the model's size."),
      el("select", {"aria-label": "Built-in ruleset", onchange: async e => { await guard(put)("ruleset", e.target.value); settings(TAB); }}, el("option", {value: "auto", selected: S.ruleset_setting === "auto"}, "Automatic (" + S.rulesets[S.ruleset].label + ")"), Object.entries(S.rulesets).map(([id, r]) => el("option", {value: id, selected: S.ruleset_setting === id}, r.label))),
      el("div", {class: "card", style: "white-space:pre-wrap"}, S.rulesets[S.ruleset].text), h3("Your rules"),
      ...S.rules.map(r => el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, r.name), el("button", {class: "btn small", onclick: () => { name.value = r.name; text.value = r.text; text.focus(); }}, "Edit"), sw(r.on, () => put("rule", r.name), r.name)), el("small", {}, r.text.slice(0, 180)))),
      name, text, el("button", {class: "btn", onclick: guard(async () => { const st = await api("save_rule", {name: name.value, text: text.value}); S = {...st, messages: S.messages, busy: S.busy}; settings(TAB); })}, "Save rule"), p("Saving a rule with no text deletes it.")];
  },
  Skills: () => [h2("Skills"), p("The model loads these when a task fits. Click one to run it yourself."), ...listing("skills", S.skills, i => "/" + i.name + " ")],
  Agents: () => [h2("Agents"), p("Subagents work in their own context and report back."), ...listing("agents", S.agents, i => `Use the ${i.name} agent to `)],
  Plugins: () => [h2("Plugins"), p("These are installed in Claude Code. Switching one off here only affects Hearth."), ...S.plugins.map(x => el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, x.name), x.claude_enabled ? sw(x.on, () => put("plugin", x.key), x.name) : el("span", {class: "tag"}, "off in Claude Code")), el("small", {}, x.on ? `${plural(x.skills, "skill")}, ${plural(x.commands, "command")}, ${plural(x.agents, "agent")}` : "Not loaded"))), S.plugins.length ? null : p("None found.")],
  "MCP servers": () => [h2("MCP servers"), p("Servers run programs on your computer, and their tools take up context. Switch on only what you need."),
    ...S.mcp.map(m => el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, m.name), el("span", {class: "tag"}, m.source), sw(m.on, () => put("trust", m.key), m.name)), el("small", {}, m.what), m.status ? el("small", {class: m.status.startsWith("failed") ? "bad" : "ok"}, m.status + (m.tools.length ? `, ${m.tools.length} tools` : "")) : null)), S.mcp.length ? null : p("None found."), p("Hearth reads Claude Code's servers, .mcp.json in the project, and .hearth/mcp.json in your user folder.")],
  Hooks: () => [h2("Hooks"), p("Hooks run commands by themselves at set moments. They stay off until you allow them here, and switch off again if they change."),
    ...S.hooks.map(g => el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, g.source), el("span", {class: "tag"}, plural(g.items.length, "hook")), sw(g.on, () => put("trust", g.key), g.source)), el("details", {}, el("summary", {class: "dim"}, "Show commands"), g.items.map(i => el("small", {}, `${i.event} ${i.matcher}: ${i.command.slice(0, 240)}`))))), S.hooks.length ? null : p("None found.")],
  Updates() {
    const u = BOOT.update, waiting = ["available", "ready", "error"].includes(u.state) && u.latest;
    return [h2("Updates"), p(`This is Hearth ${u.version}. New versions come from Hearth's page on GitHub.`),
      u.error ? el("div", {class: "oops"}, u.error) : null,
      u.latest ? el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, "Hearth " + u.latest),
        u.installed ? el("button", {class: "btn small", disabled: !waiting, onclick: guard(async () => { BOOT.update = await api("update_begin"); update(); settings(TAB); })}, waiting && u.state !== "ready" ? "Update and restart" : UPDATE[u.state](u))
          : el("a", {class: "btn small", href: u.page, target: "_blank", rel: "noopener"}, "Open on GitHub")),
        el("small", {style: "white-space:pre-wrap"}, u.notes)) : null,
      u.latest && !u.installed ? p("This copy runs from source. Update it with git pull.") : null,
      el("button", {class: "btn", onclick: guard(async () => { BOOT.update = await api("update_check"); update(); settings(TAB); if (!BOOT.update.latest) toast("No newer version found"); })}, "Check now"),
      h3("Automatic checks"), el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, "Look for new versions"), sw(u.auto, async () => { BOOT.update = await api("update_auto", {on: !u.auto}); }, "Look for new versions")), el("small", {}, "When Hearth starts and twice a day. Nothing is installed until you click."))];
  },
  Help: () => [h2("Help"), h3("Keys"), ...[["Enter", "Send. Shift+Enter adds a line"], ["Shift+Tab", "Change the mode"], ["Esc", "Stop, or deny a request"], ["1 to 4", "Answer a request"], ["Ctrl+N", "New session"], ["Ctrl+comma", "Settings"], ["@", "Mention a file"], ["Drop or paste", "Add files and images"]].map(([a, b]) => el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, a), el("span", {class: "dim"}, b)))),
    h3("Commands"), ...S.commands.filter(c => c.source === "built-in").map(c => el("div", {class: "card"}, el("div", {class: "t"}, el("b", {}, "/" + c.name), el("span", {class: "dim"}, c.desc))))]
};
function settings(tab) {
  const same = TAB === tab && $("modal").open, y = $("mbody").scrollTop; TAB = tab;
  $("mnav").replaceChildren(...Object.keys(VIEWS).map(t => el("button", {class: t === tab ? "on" : "", onclick: () => settings(t)}, t)));
  $("mbody").replaceChildren(...VIEWS[tab]().filter(Boolean)); $("pop").hidden = true; if (tab === "Get models") drawDownloads();
  if (!$("modal").open) $("modal").showModal(); $("mbody").scrollTop = same ? y : 0;
}
$("mclose").onclick = () => $("modal").close();
$("modal").addEventListener("mousedown", e => { if (e.target === $("modal")) $("modal").close(); });
$("modal").addEventListener("close", () => { document.body.append($("toast")); inp.focus(); });

/* ---------- start ---------- */
(async () => {
  try {
    Object.assign(BOOT, await api("boot")); listen(); update();
    const go = decodeURIComponent(location.hash.slice(1)); history.replaceState(null, "", location.pathname + location.search);
    const small = matchMedia("(max-width:820px)"), fold = () => document.body.classList.toggle("noside", small.matches);
    small.addEventListener("change", fold); fold();
    await fresh(go || BOOT.home);
  } catch (e) { oops(e.message); }
})();
