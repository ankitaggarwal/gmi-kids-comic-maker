"use strict";

/* ComicCraft front-end: hash-routed single page app, no build step.
   Routes: #/ (create)  #/mine (my comics)  #/comic/<id> (progress / result) */

const $ = (sel, el = document) => el.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const app = $("#app");

const STYLE_INFO = {
  american: { emoji: "🦸", name: "American comic", desc: "Bold ink, flat colors, action!" },
  manga: { emoji: "🌸", name: "Manga", desc: "Clean lines, expressive eyes" },
  kids: { emoji: "🖍️", name: "Kids cartoon", desc: "Soft, cute picture-book look" },
};
const LENGTH_INFO = {
  short: { name: "Short", desc: "4 panels · 1 page · ~2 min" },
  medium: { name: "Medium", desc: "8 panels · 2 pages · ~3 min" },
  long: { name: "Long", desc: "12 panels · 3 pages · ~4 min" },
};

let CONFIG = { max_story: 3000 };
let pollTimer = null;
let view = null;            // state of the comic page currently shown
let draft = { story: "", style: "american", length: "short" };

/* ---------------------------------------------------------------- helpers */

async function api(method, path, body) {
  const opts = { method, credentials: "same-origin", headers: { Accept: "application/json" } };
  if (method !== "GET") opts.headers["X-Requested-With"] = "ComicCraft";
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch {
    throw new Error("Can't reach ComicCraft. Check your connection and try again.");
  }
  let data = null;
  try { data = await res.json(); } catch { /* non-JSON */ }
  if (!res.ok) {
    const d = data && data.detail;
    throw new Error(typeof d === "string" ? d : res.status === 422 ? "Please check what you entered." : "Something went wrong. Please try again.");
  }
  return data;
}

function toast(msg, ms = 3500) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { t.hidden = true; }, ms);
}

function fileUrl(id, name, v) {
  return `/api/comics/${id}/files/${encodeURIComponent(name)}${v ? `?v=${encodeURIComponent(v)}` : ""}`;
}

function setNav(active) {
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === active));
}

function stopPolling() {
  clearTimeout(pollTimer);
  pollTimer = null;
}

function saveDraft() {
  try { sessionStorage.setItem("cc_draft", JSON.stringify(draft)); } catch { /* storage unavailable */ }
}

function loadDraft() {
  try {
    const d = JSON.parse(sessionStorage.getItem("cc_draft") || "null");
    if (d && typeof d.story === "string") draft = { ...draft, ...d };
  } catch { /* storage unavailable */ }
}

async function refreshUsage() {
  try {
    const u = await api("GET", "/api/usage");
    $("#usage").textContent = `🎨 ${u.left_today} panels left today`;
  } catch {
    $("#usage").textContent = "";
  }
}

function openModal(html, onReady) {
  $("#modal-body").innerHTML = html;
  $("#modal").hidden = false;
  onReady && onReady($("#modal-body"));
  const first = $("#modal-body").querySelector("textarea, input, button");
  first && first.focus();
}

function closeModal() {
  $("#modal").hidden = true;
  $("#modal-body").innerHTML = "";
}

$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#modal").hidden) closeModal(); });

/* ---------------------------------------------------------------- create */

function renderCreate() {
  setNav("create");
  const styles = Object.entries(STYLE_INFO).map(([k, s]) => `
    <label class="choice">
      <input type="radio" name="style" value="${k}" ${draft.style === k ? "checked" : ""}>
      <span class="title">${s.emoji} ${esc(s.name)}</span><span class="desc">${esc(s.desc)}</span>
    </label>`).join("");
  const lengths = Object.entries(LENGTH_INFO).map(([k, l]) => `
    <label class="choice">
      <input type="radio" name="length" value="${k}" ${draft.length === k ? "checked" : ""}>
      <span class="title">${esc(l.name)}</span><span class="desc">${esc(l.desc)}</span>
    </label>`).join("");

  app.innerHTML = `
    <section class="hero">
      <div>
        <h1>Turn your story into a comic book</h1>
        <p class="muted">Write a few sentences. ComicCraft writes the script, designs your characters,
          draws every panel, letters the speech bubbles and binds it into a PDF.</p>
        <div class="steps"><span class="step">✍️ Story</span><span class="step">🎭 Characters</span>
          <span class="step">🖼️ Panels</span><span class="step">💬 Bubbles</span><span class="step">📕 PDF</span></div>
      </div>
      <div class="hero-art" aria-hidden="true"><span class="speech">Once upon a time… POW! 💥</span></div>
    </section>
    <form class="card" id="create-form" novalidate>
      <div class="field">
        <label for="story">Your story</label>
        <textarea id="story" maxlength="${CONFIG.max_story}" placeholder="Milo is a small orange cat with a red collar. One night he sees the full moon in the sea and thinks it's a giant glowing fish…" required>${esc(draft.story)}</textarea>
        <div class="counter" id="counter"></div>
        <p class="small muted">Tip: name your characters and say what they look like (hair, clothes, colors) for the best results.</p>
      </div>
      <div class="field"><span class="label">Art style</span><div class="choices styles">${styles}</div></div>
      <div class="field"><span class="label">Length</span><div class="choices lengths">${lengths}</div></div>
      <div class="submit-row">
        <button class="btn primary" type="submit" id="go">Make my comic! 💥</button>
        <span class="small muted" id="form-msg"></span>
      </div>
    </form>`;

  const story = $("#story");
  const counter = $("#counter");
  const update = () => {
    const n = story.value.length;
    counter.textContent = `${n} / ${CONFIG.max_story}`;
    counter.classList.toggle("over", n > CONFIG.max_story);
    draft.story = story.value;
    saveDraft();
  };
  story.addEventListener("input", update);
  update();
  app.querySelectorAll("input[name=style]").forEach((r) => r.addEventListener("change", () => { draft.style = r.value; saveDraft(); }));
  app.querySelectorAll("input[name=length]").forEach((r) => r.addEventListener("change", () => { draft.length = r.value; saveDraft(); }));

  $("#create-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = story.value.trim();
    if (text.length < 20) {
      toast("Tell me a little more of the story (at least 20 characters). ✍️");
      story.focus();
      return;
    }
    const go = $("#go");
    go.disabled = true;
    go.textContent = "Starting…";
    try {
      const job = await api("POST", "/api/comics", { story: text, style: draft.style, length: draft.length });
      refreshUsage();
      location.hash = `#/comic/${job.id}`;
    } catch (err) {
      toast(err.message, 6000);
      go.disabled = false;
      go.textContent = "Make my comic! 💥";
    }
  });
}

/* ---------------------------------------------------------------- comic page */

async function renderComicPage(id) {
  setNav("");
  view = { id, data: null, lastDone: null, redrawing: null };
  app.innerHTML = `<div class="card"><span class="spinner"></span> Loading…</div>`;
  await poll();
}

async function poll() {
  if (!view) return;
  const id = view.id;
  let d;
  try {
    d = await api("GET", `/api/comics/${id}`);
  } catch (err) {
    if (!view || view.id !== id) return;
    app.innerHTML = `<div class="card empty"><h2>Hmm…</h2><p>${esc(err.message)}</p><a class="btn yellow" href="#/">Make a comic</a></div>`;
    return;
  }
  if (!view || view.id !== id) return;   // user navigated away
  view.data = d;

  if (d.status === "done") {
    view.lastDone = d;
    view.redrawing = null;
    renderResult(d);
    refreshUsage();
  } else if (d.status === "failed") {
    renderFailed(d);
    refreshUsage();
  } else {
    if (view.lastDone && view.redrawing) renderResult(view.lastDone, d);
    else renderProgress(d);
    pollTimer = setTimeout(poll, 2500);
  }
}

function renderProgress(d) {
  if (!$("#progress-view")) {
    const slots = Array.from({ length: d.panels }, (_, i) =>
      `<div class="slot waiting" data-slot="${i + 1}"><span class="num">${i + 1}</span></div>`).join("");
    app.innerHTML = `
      <div id="progress-view" class="progress-wrap">
        <div class="card">
          <h2><span class="spinner"></span> Creating your comic</h2>
          <ul class="log" id="log"></ul>
          <div class="sheet-card section" id="sheet"><h3>Characters</h3><p class="small muted">Designing…</p></div>
        </div>
        <div>
          <h2 id="p-title">Panels</h2>
          <div class="slots">${slots}</div>
        </div>
      </div>`;
  }
  const steps = d.progress.length ? d.progress : ["⏳ Queued…"];
  $("#log").innerHTML = steps.slice(-8).map((s) => `<li>${esc(s)}</li>`).join("");
  if (d.title) $("#p-title").textContent = d.title;
  if (d.sheet_ready && !$("#sheet img")) {
    $("#sheet").innerHTML = `<h3>Characters</h3><img alt="Character reference sheet" src="${fileUrl(d.id, "character_sheet.jpg")}">`;
  }
  for (const n of d.panels_ready) {
    const slot = app.querySelector(`[data-slot="${n}"]`);
    if (slot && slot.classList.contains("waiting")) {
      slot.classList.remove("waiting");
      slot.insertAdjacentHTML("beforeend", `<img alt="Panel ${n}" src="${fileUrl(d.id, `panel_${n}.jpg`)}">`);
    }
  }
}

function renderResult(d, running) {
  const r = d.result;
  const v = r.version;
  const busy = Boolean(running);
  const style = STYLE_INFO[d.style] || { emoji: "", name: d.style };
  const pages = r.pages.map((p, i) => `
    <figure class="page"><a href="${fileUrl(d.id, p, v)}" target="_blank" rel="noopener">
      <img loading="${i < 2 ? "eager" : "lazy"}" alt="${i === 0 ? "Cover" : `Page ${i}`}" src="${fileUrl(d.id, p, v)}"></a></figure>`).join("");
  const panels = (d.script || []).map((p, i) => {
    const n = i + 1;
    const lines = [p.caption ? `📝 ${esc(p.caption)}` : "", ...p.dialogue.map((x) => `💬 <b>${esc(x.speaker)}:</b> ${esc(x.text)}`)]
      .filter(Boolean).join("<br>") || "<i>No text in this panel</i>";
    const isBusy = busy && view && view.redrawing === n;
    return `
      <div class="panel-card">
        <div class="thumb"><img loading="lazy" alt="Panel ${n}" src="${fileUrl(d.id, `panel_${n}.jpg`, v)}"><span class="num">${n}</span>
          ${isBusy ? `<div class="busy"><span class="spinner"></span></div>` : ""}</div>
        <div class="actions">
          <button class="btn small" data-redo="${n}" ${busy ? "disabled" : ""}>🔁 Redraw</button>
          <button class="btn small" data-edit="${n}" ${busy ? "disabled" : ""}>✏️ Edit text</button>
        </div>
        <div class="lines">${lines}</div>
      </div>`;
  }).join("");

  let banner = "";
  if (busy) banner = `<div class="banner"><span class="spinner"></span> ${esc(running.progress.slice(-1)[0] || "Working…")}</div>`;
  else if (d.error) banner = `<div class="banner error">That didn't work: ${esc(d.error)} Your comic is unchanged.</div>`;

  app.innerHTML = `
    <div class="result-head">
      <div>
        <div class="title-row"><h1>${esc(r.title)}</h1>
          <button class="btn small" id="rename" ${busy ? "disabled" : ""} aria-label="Rename comic">✏️</button></div>
        <span class="tag">${style.emoji} ${esc(style.name)}</span>
        <span class="tag">${esc((LENGTH_INFO[d.length] || {}).name || d.length)} · ${d.panels} panels</span>
      </div>
      <div class="btn-row">
        ${r.pdf ? `<a class="btn yellow" href="${fileUrl(d.id, r.pdf, v)}" download="${esc(r.pdf)}">📕 Download PDF</a>` : ""}
        <button class="btn" id="restyle">🎨 New style</button>
        <a class="btn" href="#/" id="new">➕ New comic</a>
      </div>
    </div>
    ${banner}
    <div class="card feedback">
      <span>How did it turn out?</span>
      <button class="btn small" data-rate="1" aria-label="I love it">👍</button>
      <button class="btn small" data-rate="0" aria-label="Not good">👎</button>
      <span class="small muted">Not happy with a panel? Redraw it or fix its text below.</span>
    </div>
    <section class="section pages">${pages}</section>
    <section class="section">
      <h2>Panels</h2>
      <p class="muted small">Redraw a panel to get a new image (uses 1 panel of your daily limit). Editing text is free and instant.</p>
      <div class="panels-grid">${panels}</div>
    </section>`;

  $("#restyle").addEventListener("click", () => {
    draft = { ...draft, story: d.story, length: d.length };
    saveDraft();
    location.hash = "#/";
    toast("Your story is ready. Pick a new style! 🎨");
  });
  $("#new").addEventListener("click", () => { draft = { ...draft, story: "" }; saveDraft(); });
  $("#rename").addEventListener("click", () => editTitle(d));
  app.querySelectorAll("[data-rate]").forEach((b) => b.addEventListener("click", () => rate(d.id, Number(b.dataset.rate))));
  app.querySelectorAll("[data-redo]").forEach((b) => b.addEventListener("click", () => redraw(d, Number(b.dataset.redo))));
  app.querySelectorAll("[data-edit]").forEach((b) => b.addEventListener("click", () => editPanel(d, Number(b.dataset.edit))));
}

function renderFailed(d) {
  app.innerHTML = `
    <div class="card empty">
      <h2>😵 This comic didn't work out</h2>
      <p>${esc(d.error || "Something went wrong.")}</p>
      <p class="small muted">Nothing was taken from your daily limit.</p>
      <div class="btn-row center"><button class="btn primary" id="retry">Try again</button></div>
    </div>`;
  $("#retry").addEventListener("click", () => {
    draft = { story: d.story, style: d.style, length: d.length };
    saveDraft();
    location.hash = "#/";
  });
}

async function rate(id, rating) {
  try {
    await api("POST", `/api/comics/${id}/feedback`, { rating });
    toast(rating ? "Thanks! Glad you like it 🙌" : "Thanks! Try redrawing a panel or another style 🙏");
  } catch (err) {
    toast(err.message);
  }
}

async function redraw(d, n) {
  try {
    const job = await api("POST", `/api/comics/${d.id}/panels/${n}/redo`);
    view.redrawing = n;
    view.lastDone = d;
    renderResult(d, job);
    stopPolling();
    pollTimer = setTimeout(poll, 2500);
  } catch (err) {
    toast(err.message, 6000);
  }
}

function editPanel(d, n) {
  const p = d.script[n - 1];
  const bubbles = p.dialogue.map((x, k) => `
    <div class="bubble-field"><label for="b${k}">💬 ${esc(x.speaker)} says</label>
      <textarea id="b${k}" maxlength="140">${esc(x.text)}</textarea></div>`).join("");
  openModal(`
    <h2 id="modal-title">Edit text · panel ${n}</h2>
    <div class="bubble-field"><label for="cap">📝 Narration box (leave empty for none)</label>
      <textarea id="cap" maxlength="140">${esc(p.caption || "")}</textarea></div>
    ${bubbles || `<p class="small muted">This panel has no speech bubbles.</p>`}
    <p class="small muted">Clearing a bubble's text removes that bubble. Max 140 characters each.</p>
    <div class="btn-row"><button class="btn primary" id="save">Save</button><button class="btn" id="cancel">Cancel</button></div>`,
  (root) => {
    $("#cancel", root).addEventListener("click", closeModal);
    $("#save", root).addEventListener("click", async () => {
      const btn = $("#save", root);
      btn.disabled = true;
      btn.textContent = "Saving…";
      const dialogue = p.dialogue.map((_, k) => $(`#b${k}`, root).value);
      try {
        const updated = await api("PUT", `/api/comics/${d.id}/text`, { panels: { [n]: { caption: $("#cap", root).value, dialogue } } });
        closeModal();
        view.lastDone = updated;
        renderResult(updated);
        toast("Text updated ✏️");
      } catch (err) {
        toast(err.message, 6000);
        btn.disabled = false;
        btn.textContent = "Save";
      }
    });
  });
}

function editTitle(d) {
  openModal(`
    <h2 id="modal-title">Rename your comic</h2>
    <div class="bubble-field"><label for="t">Title</label><input type="text" id="t" maxlength="60" value="${esc(d.result.title)}"></div>
    <div class="btn-row"><button class="btn primary" id="save">Save</button><button class="btn" id="cancel">Cancel</button></div>`,
  (root) => {
    $("#cancel", root).addEventListener("click", closeModal);
    $("#save", root).addEventListener("click", async () => {
      const title = $("#t", root).value.trim();
      if (!title) return toast("The title can't be empty.");
      $("#save", root).disabled = true;
      try {
        const updated = await api("PUT", `/api/comics/${d.id}/text`, { title });
        closeModal();
        view.lastDone = updated;
        renderResult(updated);
        toast("Renamed ✏️");
      } catch (err) {
        toast(err.message, 6000);
        $("#save", root).disabled = false;
      }
    });
  });
}

/* ---------------------------------------------------------------- my comics */

async function renderMine() {
  setNav("mine");
  app.innerHTML = `<h1>My comics</h1><div class="card"><span class="spinner"></span> Loading…</div>`;
  let list;
  try {
    list = (await api("GET", "/api/comics")).comics;
  } catch (err) {
    app.innerHTML = `<h1>My comics</h1><div class="card empty"><p>${esc(err.message)}</p></div>`;
    return;
  }
  if (!list.length) {
    app.innerHTML = `<h1>My comics</h1><div class="card empty"><h2>No comics yet</h2>
      <p class="muted">Your comics will appear here, saved in this browser.</p><a class="btn primary" href="#/">Make your first comic 💥</a></div>`;
    return;
  }
  const tiles = list.map((c) => {
    const s = STYLE_INFO[c.style] || { emoji: "📖", name: c.style };
    const date = new Date(c.created * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    const cover = c.status === "done"
      ? `<img loading="lazy" alt="" src="${fileUrl(c.id, "cover.jpg")}">`
      : `<span aria-hidden="true">${c.status === "failed" ? "😵" : "⏳"}</span>`;
    const tag = c.status === "done" ? "" : `<span class="tag ${esc(c.status)}">${c.status === "failed" ? "failed" : "in progress"}</span>`;
    return `<a class="tile" href="#/comic/${esc(c.id)}"><div class="cover">${cover}</div>
      <div class="meta"><strong>${esc(c.title || "Untitled comic")}</strong>
      <span class="small muted">${s.emoji} ${esc(s.name)} · ${esc((LENGTH_INFO[c.length] || {}).name || c.length)} · ${esc(date)}</span> ${tag}</div></a>`;
  }).join("");
  app.innerHTML = `<h1>My comics</h1>
    <p class="muted small">Saved in this browser. Clearing your browser data starts a fresh list.</p>
    <div class="gallery">${tiles}</div>`;
}

/* ---------------------------------------------------------------- router */

function route() {
  stopPolling();
  view = null;
  closeModal();
  const h = location.hash || "#/";
  const m = h.match(/^#\/comic\/([0-9a-f]{10})$/);
  if (m) renderComicPage(m[1]);
  else if (h === "#/mine") renderMine();
  else renderCreate();
  app.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

async function boot() {
  loadDraft();
  try { CONFIG = await api("GET", "/api/config"); } catch { /* defaults */ }
  refreshUsage();
  window.addEventListener("hashchange", route);
  route();
}

boot();
