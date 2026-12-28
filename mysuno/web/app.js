"use strict";

/* ===================== утилиты ===================== */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtTime = (sec) => {
  sec = Math.max(0, Math.round(sec || 0));
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
};
const fmtSize = (b) => (b >= 2 ** 20 ? `${(b / 2 ** 20).toFixed(1)} МБ` : `${Math.max(1, Math.round(b / 1024))} КБ`);
const plural = (n, one, few, many) => {
  const m10 = n % 10, m100 = n % 100;
  return m10 === 1 && m100 !== 11 ? one : m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20) ? few : many;
};
const fmtDate = (ts) => new Date(ts * 1000).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });

/* Значки кнопок в строках треков: контурные, цвет берут у кнопки */
const ICONS = {
  like: "M7 10v12M15 5.9 14 10h5.8a2 2 0 0 1 1.9 2.6l-2.3 8a2 2 0 0 1-1.9 1.4H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.8a2 2 0 0 0 1.8-1.1L12 2a3.1 3.1 0 0 1 3 3.9Z",
  reuse: "M20 12a8 8 0 1 1-2.4-5.7L20 8.6M20 3.6v5h-5",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5",
  check: "M5 12.5 10 17.5 19.5 7",
  close: "M6.5 6.5l11 11M17.5 6.5l-11 11",
  edit: "M4 20l1-4.5L16.5 4 20 7.5 8.5 19 4 20Z",
  folder: "M3 19V5h6l2.2 3H21v11H3Z",
  bolt: "M13 2.5 4.5 13.5H11l-1 8 8.5-11H12l1-8Z",
  grip: "M9 5.5h.01M9 12h.01M9 18.5h.01M15 5.5h.01M15 12h.01M15 18.5h.01",
  download: "M12 4v11M7 10.5l5 5 5-5M5 20h14",
};
const icon = (name) => `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="${ICONS[name]}"/></svg>`;

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {} };
  if (opts.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  const res = await fetch("/api" + path, init);
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const j = await res.json();
      const d = j.detail;
      msg = typeof d === "string" ? d : Array.isArray(d) ? d.map((e) => e.msg).join("; ") : JSON.stringify(d);
    } catch { /* нет тела */ }
    throw new Error(msg);
  }
  return res.json();
}

/* ===================== состояние ===================== */
const S = {
  presets: null, settings: null, engine: null,
  folders: [], totals: { total: 0, unfiled: 0 }, currentFolder: "*", libAge: 0,   // "*" — все треки, "" — без папки, иначе путь папки
  libRev: null, selected: new Set(), selAnchor: null, openDetails: new Set(), dragging: null,
  tracks: [], trackCache: {}, jobs: [], paused: false, prevJobStatus: {},
  queue: [], queueIdx: -1, playingId: null, unheard: new Set(),   // unheard — треки очереди, которые ещё не послушали
  genres: new Set(), moods: new Set(), vocal: "auto", voice: new Set(),
};

/* ===================== диалоги ===================== */
/* Модальный диалог. Не полагается на событие dialog.close (в части webview оно не приходит):
   результат берётся из submit формы, кнопки «Отмена» и клавиши Esc. */
function dialog({ title, text = "", input = null, ok = "OK", cancel = "Отмена", danger = false }) {
  return new Promise((resolve) => {
    const dlg = document.createElement("dialog");
    dlg.innerHTML = `<form class="dlg">
      <h3>${esc(title)}</h3>${text ? `<p>${esc(text)}</p>` : ""}
      ${input !== null ? `<input type="text" class="dlg-input" maxlength="120" value="${esc(input)}">` : ""}
      <div class="form-actions">
        <button type="submit" class="btn ${danger ? "danger" : "primary"}">${esc(ok)}</button>
        <button type="button" class="btn dlg-cancel">${esc(cancel)}</button>
      </div></form>`;
    document.body.appendChild(dlg);
    let done = false;
    const finish = (val) => {
      if (done) return;
      done = true;
      try { dlg.close(); } catch { /* уже закрыт */ }
      dlg.remove();
      resolve(val);
    };
    const field = $(".dlg-input", dlg);
    $("form", dlg).addEventListener("submit", (e) => { e.preventDefault(); finish(field ? field.value : true); });
    $(".dlg-cancel", dlg).addEventListener("click", () => finish(null));
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); finish(null); });
    dlg.addEventListener("keydown", (e) => { if (e.key === "Escape") finish(null); });
    dlg.addEventListener("close", () => finish(null));
    dlg.showModal();
    if (field) { field.focus(); field.select(); }
  });
}

/* ===================== вкладки ===================== */
function showView(name) {
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.view === name));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
  if (name === "library") loadLibrary();
  if (name === "settings") loadSettingsView();
  try { localStorage.setItem("view", name); } catch { /* ok */ }
}
$("#tabs").addEventListener("click", (e) => {
  const b = e.target.closest(".tab");
  if (b) showView(b.dataset.view);
});

/* ===================== «Создать» ===================== */
const chipsHtml = (items) => items.map((i) => `<button type="button" class="chip" data-id="${esc(i.id)}">${esc(i.label)}</button>`).join("");

/* Предупреждения о противоречивых тегах: модель плохо их совмещает */
function renderTagWarnings() {
  const c = S.presets.conflicts, { genres, moods } = S, box = $("#tagWarn");
  const gl = Object.fromEntries(S.presets.genres.map((g) => [g.id, g.label]));
  const ml = Object.fromEntries(S.presets.moods.map((m) => [m.id, m.label]));
  const out = [];
  for (const [a, b] of c.genres) if (genres.has(a) && genres.has(b)) out.push(`Жанры «${gl[a]}» и «${gl[b]}» плохо сочетаются`);
  for (const [a, b] of c.moods) if (moods.has(a) && moods.has(b)) out.push(`Настроения «${ml[a]}» и «${ml[b]}» противоречат друг другу`);
  if (genres.size > c.max_genres) out.push(`Выбрано жанров: ${genres.size} — надёжнее не больше ${c.max_genres}`);
  box.hidden = out.length === 0;
  box.innerHTML = out.map((t) => `<div>⚠ ${esc(t)}</div>`).join("");
}

/* ===================== жанры в тексте описания: «+жанр» ===================== */
/* Жанр выбирается прямо в поле описания: «+» открывает список жанров, он сужается по мере набора. В тексте жанр остаётся
   токеном «+Rock»; при отправке токены вырезаются из описания и уходят списком genres. */
const reEsc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
let genreTokenRe = null, genreByLabel = null;

function genreTokens() {
  if (!genreTokenRe) {
    const labels = S.presets.genres.map((g) => g.label).sort((a, b) => b.length - a.length).map(reEsc);
    genreTokenRe = new RegExp(`(^|[\\s,;(])\\+(${labels.join("|")})(?=$|[\\s,.;:!?)])`, "giu");
    genreByLabel = Object.fromEntries(S.presets.genres.map((g) => [g.label.toLowerCase(), g]));
  }
  return genreTokenRe;
}

/* текст поля → { genres, prompt }: prompt — описание без токенов (его переводят и отдают модели) */
function parseGenres(text) {
  const genres = [];
  const cut = text.replace(genreTokens(), (all, pre, label) => {
    const { id } = genreByLabel[label.toLowerCase()];
    if (!genres.includes(id)) genres.push(id);
    return pre;
  });
  // убираем «дыры» на месте токенов: двойные пробелы, пробел перед знаком, «, .» и висящие запятые по краям
  const prompt = cut.replace(/[ \t]+/g, " ").replace(/ *\n */g, "\n").replace(/ +([,.;:!?])/g, "$1")
    .replace(/[,;]+(?=[,.;:!?])/g, "").replace(/^[\s,;.]+|[\s,;]+$/g, "");
  return { genres, prompt };
}

/* запрос → текст поля: токены жанров перед описанием */
function genresToText(req) {
  if (typeof req.prompt_text === "string") return req.prompt_text;   // сохранённое состояние формы — как было набрано
  const label = Object.fromEntries(S.presets.genres.map((g) => [g.id, g.label]));
  return [...(req.genres || []).filter((g) => label[g]).map((g) => "+" + label[g]), req.prompt].filter(Boolean).join(" ");
}

/* убрать токен жанра из текста */
function removeGenreToken(text, id) {
  return text.replace(genreTokens(), (all, pre, label) => (genreByLabel[label.toLowerCase()].id === id ? pre : all))
    .replace(/[ \t]{2,}/g, " ").replace(/^ +/, "");
}

/* по алфавиту: сначала латинские названия, за ними русские */
function byAlphabet(items) {
  const cyr = (s) => /^[а-яё]/i.test(s);
  return [...items].sort((a, b) => cyr(a.label) - cyr(b.label) || a.label.localeCompare(b.label, "ru", { sensitivity: "base" }));
}

/* Координаты каретки в textarea (зеркальный div с теми же стилями) — список жанров открывается под ней */
function caretXY(ta, pos) {
  const cs = getComputedStyle(ta), m = document.createElement("div");
  for (const p of ["boxSizing", "width", "fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing", "wordSpacing",
    "paddingTop", "paddingRight", "paddingBottom", "paddingLeft", "borderTopWidth", "borderRightWidth", "borderBottomWidth",
    "borderLeftWidth", "tabSize"]) m.style[p] = cs[p];
  Object.assign(m.style, { position: "absolute", visibility: "hidden", whiteSpace: "pre-wrap", overflowWrap: "break-word", top: "0", left: "-9999px" });
  m.textContent = ta.value.slice(0, pos);
  const span = document.createElement("span");
  span.textContent = "​";
  m.appendChild(span);
  document.body.appendChild(m);
  const r = ta.getBoundingClientRect();
  const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.45;
  const xy = { x: r.left + span.offsetLeft - ta.scrollLeft, y: r.top + span.offsetTop - ta.scrollTop, lh };
  m.remove();
  return xy;
}

/* Автодополнение жанров в поле описания; onChange — после каждого изменения текста */
function genreAutocomplete(ta, onChange) {
  const box = document.createElement("div");
  box.className = "gac";
  box.hidden = true;
  box.setAttribute("role", "listbox");
  document.body.appendChild(box);
  let ctx = null;   // { start, items, idx }

  // ближайший к каретке «+», стоящий в начале строки или после пробела; между ним и кареткой — запрос
  function findContext() {
    const pos = ta.selectionStart;
    if (pos !== ta.selectionEnd) return null;
    const before = ta.value.slice(0, pos);
    for (let i = pos - 1; i >= 0 && i >= pos - 32; i--) {
      const ch = before[i];
      if (ch === "\n") return null;
      if (ch === "+" && (i === 0 || /[\s,;(]/.test(before[i - 1]))) {
        const q = before.slice(i + 1);
        return /^\s/.test(q) ? null : { start: i, q: q.toLowerCase() };   // «текст + текст» — обычный плюс, не жанр
      }
    }
    return null;
  }

  function matches(q) {
    const taken = parseGenres(ta.value).genres;
    const scored = [];
    for (const g of byAlphabet(S.presets.genres)) {
      if (taken.includes(g.id)) continue;
      const label = g.label.toLowerCase(), alias = (g.alias || "").toLowerCase();
      let score = -1;
      if (!q || label.startsWith(q)) score = 0;
      else if (label.split(/[\s-]+/).some((w) => w.startsWith(q)) || alias.split(/\s+/).some((w) => w.startsWith(q)) || g.id.startsWith(q)) score = 1;
      else if (label.includes(q) || alias.includes(q)) score = 2;
      if (score >= 0) scored.push([score, g]);
    }
    return scored.sort((a, b) => a[0] - b[0]).map((x) => x[1]);
  }

  function render() {
    box.innerHTML = `<div class="gac-head">Добавить жанр</div>` +
      ctx.items.map((g, i) => `<div class="gac-item${i === ctx.idx ? " on" : ""}" role="option" data-i="${i}">` +
        `<span class="gac-sign">+</span>${esc(g.label)}${g.alias ? `<em>${esc(g.alias)}</em>` : ""}</div>`).join("");
    place();
  }

  function place() {
    const xy = caretXY(ta, ctx.start);
    box.hidden = false;
    const w = box.offsetWidth, h = box.offsetHeight;
    const left = Math.max(8, Math.min(xy.x - 4, innerWidth - w - 8));
    let top = xy.y + xy.lh + 4;
    if (top + h > innerHeight - 90) top = Math.max(8, xy.y - h - 4);   // снизу плеер — тогда открываем вверх
    box.style.left = left + "px";
    box.style.top = top + "px";
    const on = $(".gac-item.on", box);
    if (on) on.scrollIntoView({ block: "nearest" });
  }

  function update() {
    const c = findContext();
    const items = c ? matches(c.q) : [];
    if (!c || !items.length) { close(); return; }
    const keep = ctx && ctx.start === c.start ? ctx.items[ctx.idx] : null;
    ctx = { start: c.start, items, idx: Math.max(0, keep ? items.indexOf(keep) : 0) };
    render();
  }

  function close() { ctx = null; box.hidden = true; }

  function choose(g) {
    const head = ta.value.slice(0, ctx.start), rest = ta.value.slice(ta.selectionStart), spaced = /^\s/.test(rest);
    const token = `+${g.label}${spaced ? "" : " "}`;
    ta.value = head + token + rest;
    const caret = head.length + token.length + (spaced ? 1 : 0);
    ta.setSelectionRange(caret, caret);
    close();
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    ta.focus();
  }

  ta.addEventListener("input", () => { onChange(); update(); });
  ta.addEventListener("click", update);
  ta.addEventListener("keyup", (e) => { if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) update(); });
  ta.addEventListener("keydown", (e) => {
    if (!ctx) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      ctx.idx = (ctx.idx + (e.key === "ArrowDown" ? 1 : -1) + ctx.items.length) % ctx.items.length;
      render();
    } else if (e.key === "Enter" || e.key === "Tab") {
      e.preventDefault();
      choose(ctx.items[ctx.idx]);
    } else if (e.key === "Escape") {
      e.preventDefault();
      close();
    }
  });
  ta.addEventListener("blur", () => setTimeout(close, 150));
  ta.addEventListener("scroll", () => { if (ctx) render(); });
  window.addEventListener("resize", () => { if (ctx) render(); });
  document.addEventListener("scroll", () => { if (ctx) render(); }, true);
  box.addEventListener("mousedown", (e) => {
    e.preventDefault();   // фокус остаётся в поле
    const it = e.target.closest(".gac-item");
    if (it && ctx) choose(ctx.items[Number(it.dataset.i)]);
  });
  box.addEventListener("mousemove", (e) => {
    const it = e.target.closest(".gac-item");
    if (it && ctx && Number(it.dataset.i) !== ctx.idx) { ctx.idx = Number(it.dataset.i); $$(".gac-item", box).forEach((x, i) => x.classList.toggle("on", i === ctx.idx)); }
  });
}

/* Строка под полем: выбранные жанры с крестиком — убрать токен из текста */
function renderGenreLine() {
  $("#f-genreLine").innerHTML = S.presets.genres.filter((g) => S.genres.has(g.id)).map((g) => `<span class="gchip">+${esc(g.label)}` +
    `<button type="button" data-gdel="${esc(g.id)}" title="Убрать">✕</button></span>`).join("")
    || `<span class="hint">Наберите <b>+</b>, чтобы добавить жанр</span>`;
}
$("#f-genreLine").addEventListener("click", (e) => {
  const b = e.target.closest("[data-gdel]"), ta = $("#f-prompt");
  if (!b) return;
  ta.value = removeGenreToken(ta.value, b.dataset.gdel);
  ta.dispatchEvent(new Event("input", { bubbles: true }));
});

/* ===================== сворачиваемые поля ===================== */
/* .fold[data-fold] — заголовок сворачивает тело; состояние запоминается; в свёрнутом виде .fold-sum показывает выбор
   (.always — и в развёрнутом: длительность видна, пока двигают ползунок) */
function initFolds() {
  $$(".fold").forEach((f) => {
    let collapsed = false;
    try { collapsed = localStorage.getItem("fold:" + f.dataset.fold) === "1"; } catch { /* ok */ }
    setFold(f, collapsed, false);
    $(".fold-head", f).addEventListener("click", () => setFold(f, !f.classList.contains("collapsed")));
  });
}
function setFold(f, collapsed, remember = true) {
  f.classList.toggle("collapsed", collapsed);
  $(".fold-body", f).hidden = collapsed;
  $(".fold-head", f).setAttribute("aria-expanded", String(!collapsed));
  if (remember) { try { localStorage.setItem("fold:" + f.dataset.fold, collapsed ? "1" : "0"); } catch { /* ok */ } }
}
/* «Рок, Джаз» / «не выбрано» — подписи выбранных чипов по порядку пресета */
function setChipSummary(el, items, set) {
  const names = items.filter((i) => set.has(i.id)).map((i) => i.label);
  el.textContent = names.length ? names.join(", ") : "не выбрано";
  el.classList.toggle("none", !names.length);
  el.title = el.textContent;
}

/* Характеристики голоса: группы чипов под выбором вокала. В группе с одним выбором новый чип заменяет прежний,
   голоса другого пола скрываются (мужской бас женским вокалом не споёт) */
function initVoice() {
  const box = $("#voiceGroups");
  box.innerHTML = S.presets.voices.map((g) => `<div class="voice-group"><span>${esc(g.label)}</span><div class="chips">${chipsHtml(g.items)}</div></div>`).join("");
  box.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    const id = chip.dataset.id, group = S.presets.voices.find((g) => g.items.some((i) => i.id === id)), on = S.voice.has(id);
    if (!group.many) group.items.forEach((i) => S.voice.delete(i.id));
    on ? S.voice.delete(id) : S.voice.add(id);
    syncChips();
  });
}
function syncVoice() {
  const sex = { male: "m", female: "f" }[S.vocal], items = S.presets.voices.flatMap((g) => g.items);
  for (const i of items) if (sex && i.only && i.only !== sex) S.voice.delete(i.id);
  $('[data-fold="voice"]').hidden = S.vocal === "none";
  for (const chip of $$("#voiceGroups .chip")) {
    const only = items.find((i) => i.id === chip.dataset.id).only;
    chip.hidden = !!(sex && only && only !== sex);
    chip.classList.toggle("on", S.voice.has(chip.dataset.id));
  }
  setChipSummary($("#voiceSum"), items, S.voice);
}

/* Подсказка по разметке текста: щелчок вставляет тег. Разделы — отдельной строкой, знаки и скобки — в место курсора */
function initLyricGuide() {
  const g = S.presets.guide, area = $("#f-lyrics");
  $("#lyricGuideBody").innerHTML = g.groups.map((gr) => `<div class="lg-group"><h4>${esc(gr.title)}</h4>${gr.note ? `<p class="hint">${esc(gr.note)}</p>` : ""}${
    gr.items.map((i) => `<div class="lg-item"><button type="button" class="lg-tag ${esc(i.source)}" data-insert="${esc(i.insert)}" title="Вставить в текст · ${esc(g.sources[i.source])}">${
      i.insert === "\u0301" ? "а\u0301" : esc(i.insert)}</button><span>${esc(i.label)}${i.note ? `<em>${esc(i.note)}</em>` : ""}</span></div>`).join("")}</div>`).join("")
    + `<p class="hint">${esc(g.avoid)}</p><p class="hint"><i class="lg-dot rare"></i> Пунктирная рамка: ${esc(g.sources.rare)}. Остальное взято из руководства и 200 примеров авторов модели.</p>`;
  $("#lyricGuideBody").addEventListener("click", (e) => {
    const b = e.target.closest("[data-insert]");
    if (!b || area.disabled) return;
    let text = b.dataset.insert;
    const at = area.selectionStart ?? area.value.length, before = area.value.slice(0, at);
    if (text.startsWith("[")) {
      const lead = !before.trim() ? "" : before.endsWith("\n\n") ? "" : before.endsWith("\n") ? "\n" : "\n\n";
      text = lead + text + "\n";
    }
    area.focus();
    area.setRangeText(text, at, area.selectionEnd ?? at, "end");
    area.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

const setTo = (set, ids) => { set.clear(); ids.forEach((id) => set.add(id)); };

/* жанры берутся из токенов в поле описания */
const syncGenres = () => setTo(S.genres, parseGenres($("#f-prompt").value).genres);

function syncChips() {
  setChipSummary($("#moodSum"), S.presets.moods, S.moods);
  renderTagWarnings();
  renderGenreLine();
  $$("#moodChips .chip").forEach((c) => c.classList.toggle("on", S.moods.has(c.dataset.id)));
  $$("#vocalSeg button").forEach((b) => b.classList.toggle("on", b.dataset.id === S.vocal));
  $("#vocalSum").textContent = S.presets.vocals.find((v) => v.id === S.vocal)?.label ?? "";
  syncVoice();
  $("#f-lyrics").disabled = S.vocal === "none";
  fitForm();
}

function initCreate() {
  const p = S.presets;
  $("#f-duration").max = S.settings.max_duration;
  restoreAdv();
  for (const sel of [...Object.values(ADV_FIELDS), ...Object.values(ADV_CHECKS)]) {
    $(sel).addEventListener("change", () => {
      if (sel === "#f-folder") S.prefFolder = $(sel).value;
      saveAdv();
    });
  }
  genreAutocomplete($("#f-prompt"), () => { syncGenres(); syncChips(); });
  $("#moodChips").innerHTML = chipsHtml(p.moods);
  $("#moodChips").addEventListener("click", (e) => {
    const c = e.target.closest(".chip");
    if (!c) return;
    S.moods.has(c.dataset.id) ? S.moods.delete(c.dataset.id) : S.moods.add(c.dataset.id);
    syncChips();
  });
  initVoice();
  initLyricGuide();
  $("#vocalSeg").innerHTML = p.vocals.map((v) => `<button type="button" data-id="${esc(v.id)}">${esc(v.label)}</button>`).join("");
  $("#vocalSeg").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (b) { S.vocal = b.dataset.id; syncChips(); }
  });
  syncChips();
  $("#genForm").addEventListener("submit", onGenerate);
}

$("#lyricsFixBtn").addEventListener("click", async () => {
  const area = $("#f-lyrics"), warn = $("#lyricsWarn");
  if (!area.value.trim()) { warn.textContent = "Поле пустое"; return; }
  try {
    const r = await api("/lyrics/normalize", { method: "POST", body: { text: area.value } });
    area.value = r.text;
    warn.style.color = r.warnings.length ? "var(--warn)" : "var(--good)";
    warn.textContent = r.warnings.length ? r.warnings.join(" · ") : "Текст готов: теги секций и интервалы в порядке";
  } catch (err) { warn.style.color = "var(--bad)"; warn.textContent = err.message; }
});

/* Расширенные параметры запоминаются при каждом изменении и подставляются в новые композиции */
const MODEL_RANGES = { flash_penalty: "#f-flashPenalty", flash_window: "#f-flashWindow", flash_temperature: "#f-flashTemp",
  flash_top_p: "#f-flashTopP", flash_top_k: "#f-flashTopK" };
const ADV_FIELDS = {
  seed: "#f-seed", steps: "#f-steps", bpm: "#f-bpm", format: "#f-format", folder: "#f-folder", count: "#f-count",
  key: "#f-key", meter: "#f-meter", ...MODEL_RANGES, flash_language: "#f-flashLang",
};
const ADV_CHECKS = { flash_score: "#f-flashScore", fade_end: "#f-fade" };

/* Тональность трека может быть записана иначе, чем в списке («B♭ minor»): приводим, а незнакомую добавляем */
function setKey(value) {
  const el = $("#f-key"), v = String(value || "").replace("♭", "b").trim();
  if (v && ![...el.options].some((o) => o.value === v)) el.add(new Option(v, v));
  el.value = v;
}

function saveAdv() {
  const v = {};
  for (const [k, sel] of Object.entries(ADV_FIELDS)) v[k] = $(sel + "-auto")?.checked ? "" : $(sel).value;
  for (const [k, sel] of Object.entries(ADV_CHECKS)) v[k] = $(sel).checked;
  try { localStorage.setItem("advanced", JSON.stringify(v)); } catch { /* ok */ }
}
function restoreAdv() {
  let v = {};
  try { v = JSON.parse(localStorage.getItem("advanced")) || {}; } catch { /* ok */ }
  for (const [k, sel] of Object.entries(ADV_FIELDS)) {
    if (v[k] === undefined) continue;
    if (k === "folder") S.prefFolder = v[k];   // папки ещё не загружены — применит fillFolderSelect
    else if (k === "format") setSeg(sel, v[k]);
    else setOpt(sel, v[k]);
  }
  for (const [k, sel] of Object.entries(ADV_CHECKS)) if (v[k] !== undefined) $(sel).checked = !!v[k];
}

function setDefaultFolder(path) {
  S.prefFolder = path || "";
  fillFolderSelect();
  saveAdv();
}

/* Папки деревом: вложенность показана отступом */
const folderOptions = (cur) => `<option value="">Без папки</option>` + S.folders.map((f) =>
  `<option value="${esc(f.path)}"${f.path === cur ? " selected" : ""}>${"\u2003".repeat(f.depth)}${esc(f.name)}</option>`).join("");

function fillFolderSelect() {
  const el = $("#f-folder"), cur = S.prefFolder ?? el.value;
  el.innerHTML = folderOptions("");
  el.value = S.folders.some((f) => f.path === cur) ? cur : "";   // удалённая папка → «Без папки»
}

/* Папку переименовали или перенесли — выбранная в форме папка идёт следом */
function folderRenamed(from, to) {
  const fix = (v) => (v === from ? to : v && v.startsWith(from + "/") ? to + v.slice(from.length) : v);
  S.currentFolder = fix(S.currentFolder);
  S.prefFolder = fix(S.prefFolder ?? $("#f-folder").value);
}

/* ===== расширенные параметры: ползунки с подписью значения, чекбоксы «авто», переключатели ===== */
const randomSeed = () => Math.floor(Math.random() * 2 ** 32);

/* Поле с чекбоксом «авто» (#id-auto) недоступно, пока тот отмечен; подпись ползунка — data-val="id" */
function syncOpt(el) {
  const auto = $(`#${el.id}-auto`);
  el.disabled = !!(auto && auto.checked);
  const lbl = $(`[data-val="${el.id}"]`);
  if (lbl) lbl.textContent = el.disabled ? "" : el.value;
}
/* Значение необязательного параметра: null/"" — отметить «авто» */
function setOpt(sel, v) {
  const el = $(sel), auto = $(sel + "-auto"), empty = v == null || v === "";
  if (auto) auto.checked = empty;
  if (!empty) el.value = v;
  syncOpt(el);
}
/* Переключатель (data-seg="#id") над скрытым полем со значением */
function setSeg(sel, v) {
  $(sel).value = v ?? "";
  $$(`[data-seg="${sel}"] button`).forEach((b) => b.classList.toggle("on", b.dataset.v === $(sel).value));
}

function initAdvControls() {
  for (const el of $$(".adv-grid input[type=range]")) { el.addEventListener("input", () => syncOpt(el)); syncOpt(el); }
  for (const auto of $$(".adv-head .auto input")) {
    const el = $("#" + auto.id.replace(/-auto$/, ""));
    auto.addEventListener("change", () => {
      if (!auto.checked && el.value === "") el.value = randomSeed();   // seed: пустое поле → случайное число
      syncOpt(el);
      el.dispatchEvent(new Event("change"));   // → сохранение настроек
    });
    syncOpt(el);
  }
  $("#f-dice").addEventListener("click", () => {
    setOpt("#f-seed", randomSeed());
    $("#f-seed").dispatchEvent(new Event("change"));
  });
  for (const seg of $$("[data-seg]")) seg.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    setSeg(seg.dataset.seg, b.dataset.v);
    $(seg.dataset.seg).dispatchEvent(new Event("change"));
  });
}

const numOrNull = (id) => {
  if ($(id + "-auto")?.checked) return null;
  const v = $(id).value.trim();
  return v === "" ? null : Number(v);
};

/* ===================== «Взять ноты» ===================== */
/* Ноты лежат в поле #f-score, их можно править; score.source — имя файла, из которого они взяты. info — главное о них,
   его считает сервер; null — ещё не посчитано или в нотах ошибка (error). */
const score = { source: "", info: null, error: "", key: "", timer: null, taking: null };
const scoreText = () => $("#f-score").value.trim();

function setScore(text, source) {
  stopTaking();
  $("#f-score").value = text || "";
  score.source = text ? source || "" : "";
  score.error = "";
}

/* Ноты уже не нужны: пользователь отменил, выбрал другой файл или загрузил в форму другую песню */
function stopTaking() {
  if (!score.taking) return;
  score.taking.abort.abort();
  score.taking = null;
  api("/notes", { method: "DELETE" }).catch(() => {});
}

async function takeScore(file) {
  stopTaking();
  const taking = score.taking = { name: file.name, abort: new AbortController() };
  score.error = "";
  fitForm();
  let res = null, error = "";
  try {
    const answer = await fetch(`/api/notes?name=${encodeURIComponent(file.name)}`, { method: "POST", body: file, signal: taking.abort.signal });
    const data = await answer.json().catch(() => ({}));
    if (answer.ok) res = data; else error = typeof data.detail === "string" ? data.detail : answer.statusText;
  } catch { error = "Нет связи с сервером"; }
  if (score.taking !== taking) return;   // за это время ноты отменили или заменили
  score.taking = null;
  if (res) setScore(res.score, res.source);   // при ошибке прежние ноты остаются
  score.error = error && `«${file.name}»: ${error}`;
  fitForm();
  scheduleUiSave();
}

/* Показывает, что с нотами; параметры, которые теперь решают они, недоступны */
function syncScore() {
  const text = scoreText(), taking = score.taking, hint = $("#f-scoreHint");
  if (text !== score.key) {
    Object.assign(score, { key: text, info: null });
    clearTimeout(score.timer);
    if (text) score.timer = setTimeout(measureScore, 300);
    else score.source = "";
  }
  const info = score.info, name = $("#f-scoreName");
  name.classList.toggle("busy", !!taking);
  name.textContent = name.title = taking ? taking.name : text ? score.source || "Ноты без названия" : "";
  $("#f-scorePick").textContent = text && !taking ? "Другой файл…" : "Выбрать файл…";
  const clear = $("#f-scoreClear");
  clear.hidden = !text && !taking;
  clear.title = taking ? "Отменить" : "Убрать ноты";
  $("#f-scoreBox").hidden = !text;
  for (const el of $$(".score-ruled")) el.inert = !!text;
  hint.classList.toggle("err", !!score.error && !taking);
  hint.textContent = taking ? "Записываю мелодию и аккорды — обычно около минуты…"
    : score.error || (!text ? "Мелодия и аккорды из готовой песни (MP3, FLAC, WAV, OGG) или нот .abc."
      : !score.info ? "" : [fmtTime(info.seconds), `${info.bpm} BPM`, info.keyscale, info.metre].filter(Boolean).join(" · ")
        + ". Длину, темп, тональность и размер песни задают ноты."
        + (S.vocal === "none" || !hasWords($("#f-lyrics").value) ? " Мелодию голоса сыграют инструменты."
          : info.vocal_notes ? ` Нот в партии голоса: ${info.vocal_notes} — хорошо, если слогов в тексте примерно столько же.` : ""));
}

async function measureScore() {
  const key = score.key;
  let info = null, error = "";
  try { info = await api("/notes/info", { method: "POST", body: { score: key } }); } catch (err) { error = err.message; }
  if (key !== score.key) return;
  Object.assign(score, { info, error });
  fitForm();
}

$("#f-scorePick").addEventListener("click", () => $("#f-scoreFile").click());
$("#f-scoreFile").addEventListener("change", (e) => {
  const file = e.target.files[0];
  if (file) takeScore(file);
  e.target.value = "";                    // тот же файл можно выбрать ещё раз
});
$("#f-scoreClear").addEventListener("click", () => {
  if (score.taking) stopTaking(); else setScore("");
});
$("#f-score").addEventListener("input", () => { score.error = ""; });

async function onGenerate(e) {
  e.preventDefault();
  const msg = $("#formMsg");
  msg.className = "form-msg"; msg.textContent = "";
  if (score.taking) {
    msg.className = "form-msg err"; msg.textContent = "Подождите: ноты ещё не готовы";
    return;
  }
  const body = createFormState();
  saveAdv();   // параметры этой композиции — по умолчанию для следующих
  $("#genBtn").disabled = true;
  // N композиций = N отдельных задач: seed пустой — у каждой свой случайный, задан — seed, seed+1, …
  const count = Number($("#f-count").value) || 1;
  try {
    let job;
    for (let i = 0; i < count; i++) {
      const seed = body.seed == null ? null : (body.seed + i) % 2 ** 32;
      job = await api("/generate", { method: "POST", body: { ...body, seed } });
      revealJob = job.id;
      if (count > 1) msg.textContent = `Добавлено ${i + 1} из ${count}…`;
    }
    msg.className = "form-msg ok";
    msg.innerHTML = `${count > 1 ? `Добавлено задач в очередь: ${count}` : "Задача добавлена в очередь"}<span id="queueSize"></span>`;   // число допишет renderQueueState
    if (job.warnings && job.warnings.length) {
      msg.className = "form-msg"; msg.style.color = "var(--warn)";
      msg.append(". Замечания: " + job.warnings.join(" · "));
    } else { msg.style.color = ""; }
    pollNow();
  } catch (err) {
    msg.className = "form-msg err"; msg.textContent = err.message;
  } finally {
    $("#genBtn").disabled = false;
  }
}

/* Содержимое формы «Создать» в виде запроса генерации (оно же сохраняется как состояние формы) */
function createFormState() {
  const text = $("#f-prompt").value;
  return {
    title: $("#f-title").value.trim(),
    ...parseGenres(text),
    prompt_text: text,   // как набрано, с токенами жанров — для восстановления формы
    moods: [...S.moods],
    vocal: S.vocal, voice: [...S.voice],
    lyrics: S.vocal === "none" ? "" : $("#f-lyrics").value.trim(),
    duration: Number($("#f-duration").value),
    duration_mode: $("#f-durMode").value,
    fade_end: $("#f-fade").checked,
    keyscale: $("#f-key").value,
    timesignature: $("#f-meter").value || null,
    ...Object.fromEntries(Object.entries(MODEL_RANGES).map(([k, sel]) => [k, numOrNull(sel)])),
    flash_language: $("#f-flashLang").value,
    flash_score: $("#f-flashScore").checked,
    score: scoreText(), score_source: scoreText() ? score.source : "",
    steps: numOrNull("#f-steps"),
    seed: numOrNull("#f-seed"),
    bpm: numOrNull("#f-bpm"),
    format: $("#f-format").value || null,
    folder: $("#f-folder").value,
  };
}

function applyRequestToForm(req) {
  $("#f-title").value = req.title || "";
  $("#f-prompt").value = genresToText(req);
  syncGenres();
  setTo(S.moods, req.moods || []);
  S.vocal = req.vocal || "auto";
  setTo(S.voice, req.voice || []);
  $("#f-lyrics").value = req.lyrics || "";
  $("#f-duration").value = req.duration || $("#f-duration").defaultValue;
  setSeg("#f-durMode", req.duration_mode || "about");
  $("#f-fade").checked = req.fade_end !== false;
  setKey(req.keyscale);
  $("#f-meter").value = req.timesignature || "";
  for (const [k, sel] of Object.entries(MODEL_RANGES)) setOpt(sel, req[k]);
  $("#f-flashLang").value = req.flash_language || "";
  $("#f-flashScore").checked = !!req.flash_score;
  setScore(req.score, req.score_source);
  setOpt("#f-steps", req.steps); setOpt("#f-seed", req.seed); setOpt("#f-bpm", req.bpm);
  setSeg("#f-format", req.format);
  if (req.folder !== undefined) {
    S.prefFolder = req.folder || "";
    fillFolderSelect();   // удалённая папка → «Без папки»
  }
  syncChips();
}

/* ===== сброс формы «Создать» ===== */
const FORM_DEFAULTS = { folder: "" };   // остальное applyRequestToForm подставляет само
let formUndo = null;   // форма до сброса или загрузки JSON и сразу после: вернуть можно, пока в ней ничего не изменили

/* Всё содержимое формы как набрано: текст песни виден и при «Без вокала» */
const formSnapshot = () => ({ ...createFormState(), title: $("#f-title").value, lyrics: $("#f-lyrics").value, count: $("#f-count").value });

function fillForm(form, { count = $("#f-count [selected]").value, loaded = null } = {}) {
  formUndo = null;
  for (const el of $$("#genForm .adv-grid input[type=range], #f-seed")) el.value = el.defaultValue;
  $("#f-count").value = count;   // до applyRequestToForm: от числа композиций зависит оценка времени
  applyRequestToForm(form);
  $("#f-loaded").hidden = loaded === null;
  if (loaded !== null) $("#f-loaded .lf-text").innerHTML = loaded;
  $("#formMsg").textContent = $("#lyricsWarn").textContent = "";
  saveAdv();
}

/* Заменяет содержимое формы так, чтобы его можно было вернуть. После сброса возвращать нечего, кроме того, что было до него */
function replaceForm(form, opts = {}, empty = false) {
  const { count, ...now } = formSnapshot(), box = $("#f-loaded");
  const before = formUndo?.empty ? formUndo.before : { form: now, count, loaded: box.hidden ? null : $(".lf-text", box).innerHTML };
  fillForm(form, opts);
  formUndo = { before, empty, after: JSON.stringify(formSnapshot()) };
  hideStaleUndo();
}

function hideStaleUndo() {
  if (formUndo && JSON.stringify(formSnapshot()) !== formUndo.after) formUndo = null;
  $("#f-undo").hidden = !formUndo;
}

$("#f-reset").addEventListener("click", () => replaceForm(FORM_DEFAULTS, {}, true));
$("#f-undo").addEventListener("click", () => {
  if (formUndo) fillForm(formUndo.before.form, formUndo.before);
});

/* ===== параметры песни в JSON: выгрузка и загрузка (как писать такой файл — docs/song-json.md) ===== */
$("#f-export").addEventListener("click", () => {
  const { prompt_text, count, ...form } = formSnapshot();   // prompt_text выводится из остального
  saveText(JSON.stringify({ ...form, count: Number(count) }, null, 2) + "\n", form.title, "json", "application/json");
});

/* Сохраняет текст файлом «название.расширение» */
function saveText(text, title, extension, type) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([text], { type }));
  link.download = `${title.replace(/[\\/:*?"<>|\s]+/g, " ").trim() || "Песня"}.${extension}`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}

/* Чего в файле нет, то становится значением по умолчанию. Кроме числа композиций, формата и папки: они не о самой
   песне и остаются как в форме */
function loadSong({ form: song, notes, saved }) {
  const { format, folder, count } = formSnapshot();
  const { count: newCount = count, ...form } = { format, folder, ...song };
  replaceForm(form, { count: String(newCount), loaded: `<div>Загружены параметры из JSON${form.title ? `: «${esc(form.title)}»` : ""}</div>`
    + (saved ? `<div>Сохранено: ${esc(saved)}</div>` : "") + notes.map((n) => `<div>⚠ ${esc(n)}</div>`).join("") });
  scheduleUiSave();
}

$("#f-import").addEventListener("click", () => {
  const dlg = document.createElement("dialog");
  dlg.innerHTML = `<form class="dlg json">
    <h3>Загрузить параметры из JSON</h3>
    <p>Вставьте текст (он сохранится в папку songs под названием песни) или выберите файл. Содержимое формы заменится, вернуть его можно кнопкой «Вернуть». Число вариантов и композиций, формат и папка останутся как есть, если их нет в файле.</p>
    <textarea spellcheck="false" placeholder='{ "title": "…", "genres": ["rock"], "lyrics": "…" }'></textarea>
    <input type="file" accept=".json,.txt,application/json" hidden>
    <span class="form-msg err"></span>
    <div class="form-actions">
      <button type="submit" class="btn primary">Загрузить</button>
      <button type="button" class="btn dlg-file">Выбрать файл…</button>
      <button type="button" class="btn dlg-cancel">Отмена</button>
    </div></form>`;
  document.body.appendChild(dlg);
  const area = $("textarea", dlg), file = $("input", dlg), msg = $(".form-msg", dlg), ok = $("[type=submit]", dlg);
  const close = () => { try { dlg.close(); } catch { /* уже закрыт */ } dlg.remove(); };
  let fromFile = null;   // текст выбранного файла: его, в отличие от вставленного, сохранять в songs незачем
  const load = async () => {
    if (ok.disabled) return;   // уже загружается
    msg.textContent = "";
    if (!area.value.trim()) { msg.textContent = "Вставьте текст или выберите файл"; return; }
    ok.disabled = true;
    try {
      const song = await api("/song-file", { method: "POST", body: { text: area.value, save: area.value !== fromFile } });
      if (dlg.isConnected) { loadSong(song); close(); }   // иначе за это время нажали «Отмена»
    } catch (err) { msg.textContent = err.message; }
    ok.disabled = false;
  };
  $("form", dlg).addEventListener("submit", (e) => { e.preventDefault(); load(); });
  $(".dlg-file", dlg).addEventListener("click", () => file.click());
  file.addEventListener("change", async () => {
    if (!file.files[0]) return;
    area.value = await file.files[0].text();   // при ошибке текст можно поправить прямо здесь
    fromFile = area.value;                     // переносы строк поле приводит к \n, поэтому берём из него
    file.value = "";                           // тот же файл можно выбрать ещё раз
    load();
  });
  $(".dlg-cancel", dlg).addEventListener("click", close);
  dlg.addEventListener("cancel", (e) => { if (e.target === dlg) { e.preventDefault(); close(); } });   // отмена выбора файла тоже всплывает сюда
  dlg.showModal();
  area.focus();
});

/* ===================== трек → редактор со всеми параметрами ===================== */
const posNum = (v) => (Number(v) > 0 ? Math.round(Number(v)) : null);
const realKey = (k) => (k && !/^(n\/?a|none|unknown)$/i.test(String(k).trim()) ? String(k).trim() : "");

const reuseButton = (attr) => `<button class="btn icon" ${attr}="reuse" title="Загрузить в редактор со всеми параметрами этой композиции">${icon("reuse")}</button>`;

const MODEL = "ace-music-v1-flash";
const isForeign = (t) => !!t.model && t.model !== MODEL;   // трек прежних моделей, вернувшийся из корзины или с другого компьютера

/* Тот же запрос с тем же seed даёт точную копию. Если копия невозможна, в форму вместо seed идут темп и
   тональность, которые выбрала модель: новые песни выйдут ближе к треку */
function loadTrack(t) {
  const known = !!t.params.request, req = known ? { ...t.params.request } : { prompt: t.prompt };
  const generation = t.params.generation || {}, ace = generation.ace || {}, sung = (t.lyrics || "").trim();
  // До появления мягкой длительности она была жёстким пределом, конец не обрабатывался, а длинное описание обрезалось
  const old = known && req.duration_mode === undefined;
  const cut = old && (t.caption || "").length > 400, exact = known && !cut && !isForeign(t);
  if (exact) Object.assign(req, { seed: t.seed ?? ace.seed }, old ? { duration_mode: "exact", fade_end: false } : {});
  else Object.assign(req, { seed: null, bpm: posNum(req.bpm) || posNum(ace.bpm), keyscale: realKey(req.keyscale) || realKey(ace.keyscale) });
  if (exact) $("#f-count").value = "1";   // вторая композиция получила бы другой seed
  if (isForeign(t)) req.steps = null;
  // Ноты сочинила сама модель: песня по ним повторит мелодию, но для точной копии модель должна сочинить их заново
  const own = !req.score && typeof generation.score === "string" && !!generation.score;
  if (own) Object.assign(req, { score: generation.score, score_source: t.location.split(/[\\/]/).pop() });
  applyRequestToForm({
    ...req, vocal: req.instrumental ? "none" : req.vocal, keyscale: realKey(req.keyscale),
    lyrics: req.lyrics || (sung.startsWith("[Instrumental]") ? "" : sung),   // текст, который реально спет
  });
  showView("create");
  const facts = [exact ? `seed ${req.seed}` : "", posNum(ace.bpm) ? `BPM ${posNum(ace.bpm)}` : ""].filter(Boolean).join(" · ");
  $("#f-loaded .lf-text").innerHTML = `<div>Загружены параметры${req.score ? " и ноты" : ""} трека «${esc(t.title)}»${facts ? `: ${esc(facts)}` : ""}</div><div>${exact && own
    ? "Песня повторит его мелодию, но прозвучит немного иначе. Точная копия получится, если убрать ноты: модель сочинит их заново с тем же seed. Чтобы получить другую песню на ту же мелодию, очистите seed."
    : exact ? "С seed этого трека получится точно он. Чтобы получить новую песню, очистите seed."
    : `Точно повторить этот трек нельзя: ${isForeign(t) ? "он сделан другой моделью" : !known ? "в файле нет его исходных параметров" : "его длинное описание тогда обрезалось, а теперь модель читает его целиком"}. Получатся новые песни в том же духе.`}</div>`;
  $("#f-loaded").hidden = false;
}

$("#f-loadedClose").addEventListener("click", () => { $("#f-loaded").hidden = true; });

/* ===================== очередь ===================== */
/* Одна строка — одна задача или готовый трек. Перерисовываются только изменившиеся части строки: так не теряются нажатия,
   фокус и подсказки, пока идёт опрос. Что играет и сколько прозвучало, поверх неё показывают markPlaying и showProgress. */
const jobRows = new Map();   // ключ строки → её разметка
let revealJob = null;        // задача, к которой прокрутить список: новые встают в самый низ

function renderJobs() {
  if (queueDrag) return;     // строки под рукой не меняем — перерисуются, когда её отпустят
  const rows = S.jobs.flatMap((j) => (j.status === "done" ? [] : [[j.id, jobRow(j)]])
    .concat(j.track_ids.map((id) => S.trackCache[id]).filter(Boolean).map((t) => [t.id, queueTrackRow(t, j)])));
  const box = $("#jobList"), keys = [...jobRows.keys()];
  if (rows.length && rows.length === keys.length && rows.every(([key], i) => key === keys[i])) {
    rows.forEach(([key, html], i) => { if (jobRows.get(key) !== html) patchRow(box.children[i], html); });
  } else {
    box.innerHTML = rows.map(([, html]) => html).join("") || `<p class="muted">Пока пусто. Заполните форму и нажмите «Сгенерировать».</p>`;
  }
  jobRows.clear();
  rows.forEach(([key, html]) => jobRows.set(key, html));
  const at = S.queueSrc === "jobs" ? queueTracks().findIndex((t) => t.id === S.playingId) : -1;
  if (at >= 0) S.queueIdx = at;   // если трек уберут из очереди, прослушивание продолжится с этого места
  markPlaying();
  const card = $(".queue-card"), fresh = revealJob && $(`[data-job="${revealJob}"]`, box);
  if (fresh) {
    revealJob = null;
    if (card.scrollHeight > card.clientHeight) fresh.scrollIntoView({ block: "nearest" });
  }
}

function patchRow(row, html) {
  const tpl = document.createElement("template");
  tpl.innerHTML = html;
  const next = tpl.content.firstElementChild;
  row.className = next.className;
  [...next.children].forEach((el, i) => { if (row.children[i].outerHTML !== el.outerHTML) row.children[i].replaceWith(el); });
}

const GRIP = `<span class="q-grip" title="Перетащите, чтобы изменить место в очереди">${icon("grip")}</span>`;

/* Задача без готового трека: идёт, ждёт или остановилась */
function jobRow(j) {
  const pct = Math.round(j.progress * 100), running = j.status === "running", stopped = !running && j.status !== "queued";
  const mark = running ? `<span class="q-ring" style="--p:${pct}%">${pct}</span>`
    : stopped && j.kind === "generate" ? `<button class="q-retry" data-retry="${esc(j.id)}" title="Сгенерировать заново с теми же параметрами" aria-label="Сгенерировать заново">${icon("reuse")}</button>`
      : `<span class="q-ring wait"></span>`;
  const state = j.urgent ? "Начнётся вне очереди" : running && j.elapsed ? `${j.stage} · ${fmtTime(j.elapsed)}` : j.status === "interrupted" ? "Прервано перезапуском" : j.stage;
  const close = running ? "Остановить" : stopped ? "Убрать из очереди" : "Отменить";
  const now = `Запустить немедленно\n${S.paused ? "Очередь остановлена: сгенерируется только эта песня" : "Текущая песня сначала закончится, затем начнётся эта"}`;
  return `<div class="q-row ${esc(j.status)}${j.urgent ? " urgent" : ""}" data-job="${esc(j.id)}">
    ${j.kind === "generate" ? GRIP : "<span></span>"}
    ${mark}
    <div class="q-main"><span class="q-title" title="${esc(j.title)}">${esc(j.title)}</span><span class="q-meta" title="${esc(j.error || j.stage)}">${esc(j.error || state)}</span></div>
    <div class="q-actions">${j.status === "queued" && j.kind === "generate" && !j.urgent ? `<button class="btn icon" data-now="${esc(j.id)}" title="${now}" aria-label="Запустить немедленно">${icon("bolt")}</button>` : ""}${running && j.kind !== "generate" ? "" : `<button class="btn icon danger" data-dismiss="${esc(j.id)}" title="${close}" aria-label="${close}">${icon("close")}</button>`}</div>
  </div>`;
}

function queueTrackRow(t, j) {
  const fresh = S.unheard.has(t.id), took = j.elapsed ? fmtTime(j.elapsed) : "";
  return `<div class="q-row q-track${fresh ? " unheard" : ""}" data-track="${esc(t.id)}" data-job="${esc(j.id)}">
    ${GRIP}
    <button class="playbtn" data-qact="play" title="Воспроизвести / пауза">▶</button>
    <div class="q-main" data-qact="play" title="${esc(t.title)}\nСоздан ${fmtDate(t.created_at)}${took ? `, генерация заняла ${took}` : ""}${fresh ? "\nЕщё не послушан" : ""}">
      <span class="q-title">${esc(t.title)}</span>
      <span class="q-meta"><span class="q-time" data-duration="${fmtTime(t.duration)}">${fmtTime(t.duration)}</span>${took ? ` · создан за ${took}` : ""}</span>
    </div>
    <div class="q-actions">
      ${fresh ? `<button class="btn icon heard" data-qact="heard" title="Послушано" aria-label="Послушано">${icon("check")}</button>` : ""}
      ${rateButtons(t)}
      ${reuseButton("data-qact")}
      <button class="btn icon danger" data-qact="del" title="Удалить в корзину">${icon("trash")}</button>
    </div>
    <div class="q-seek" title="Перемотать"><i></i></div>
  </div>`;
}

/* ---- порядок: строку тащат за ручку слева, соседние освобождают ей место ---- */
let queueDrag = null;    // {row, grab, y, before}: before — строка, перед которой встать, null — в конец
let queueOrder = 0;      // растёт с каждой перестановкой: ответ опроса, отправленного раньше, показал бы прежний порядок

$("#jobList").addEventListener("pointerdown", (e) => {
  const grip = e.target.closest(".q-grip");
  if (!grip || e.button || queueDrag) return;
  e.preventDefault();
  const row = grip.closest(".q-row");
  grip.setPointerCapture(e.pointerId);
  queueDrag = { row, grab: e.clientY - row.getBoundingClientRect().top, y: e.clientY, before: row.nextElementSibling };
  row.classList.add("dragging");
  document.body.classList.add("q-dragging");
  requestAnimationFrame(dragFrame);
});
$("#jobList").addEventListener("pointermove", (e) => { if (queueDrag) queueDrag.y = e.clientY; });
$("#jobList").addEventListener("pointerup", (e) => { if (queueDrag) { queueDrag.y = e.clientY; dragQueueRow(); endDrag(true); } });
$("#jobList").addEventListener("pointercancel", () => endDrag(false));
document.addEventListener("keydown", (e) => { if (e.key === "Escape") endDrag(false); });

function dragFrame() {
  if (!queueDrag) return;
  scrollUnderDrag();
  dragQueueRow();
  requestAnimationFrame(dragFrame);
}

/* У края списка он прокручивается сам: на широком экране — карточка очереди, на узком — страница */
function scrollUnderDrag() {
  const card = $(".queue-card"), own = card.scrollHeight > card.clientHeight;
  const r = own ? card.getBoundingClientRect() : { top: 60, bottom: innerHeight - 80 }, edge = 44;
  const over = Math.min(0, queueDrag.y - r.top - edge) + Math.max(0, queueDrag.y - r.bottom + edge);
  if (over) (own ? card : window).scrollBy(0, Math.max(-14, Math.min(14, over / 3)));
}

/* Строка едет за мышкой, остальные расступаются. Места считаем по offsetTop: он не зависит от сдвигов */
function dragQueueRow() {
  const { row, grab, y } = queueDrag, box = $("#jobList"), rows = [...box.children], home = rows.indexOf(row), height = row.offsetHeight;
  const place = (r) => r.offsetTop - box.offsetTop, center = (r) => place(r) + r.offsetHeight / 2;
  const top = Math.max(0, Math.min(box.offsetHeight - height, y - grab - box.getBoundingClientRect().top));
  let to = rows.findIndex((r, i) => (i < home ? top < center(r) : i > home && top + height < center(r)));
  if (to < 0) to = rows.length;
  queueDrag.before = rows[to === home ? home + 1 : to] || null;
  rows.forEach((r, i) => {
    const shift = i === home ? top - place(row) : i >= to && i < home ? height + 2 : i > home && i < to ? -height - 2 : 0;
    r.style.transform = shift ? `translateY(${shift}px)` : "";
  });
}

function endDrag(drop) {
  if (!queueDrag) return;
  const { row, before } = queueDrag, moved = drop && before !== row.nextElementSibling;
  queueDrag = null;
  row.classList.remove("dragging");
  document.body.classList.remove("q-dragging");
  $$("#jobList > .q-row").forEach((r) => { r.style.transform = ""; });
  if (moved) moveJob(row.dataset.job, before && before.dataset.job); else renderJobs();
}

async function moveJob(id, before) {
  const job = S.jobs.find((j) => j.id === id);
  if (!job || id === before) return renderJobs();
  S.jobs = S.jobs.filter((j) => j !== job);
  const at = S.jobs.findIndex((j) => j.id === before);
  S.jobs.splice(at < 0 ? S.jobs.length : at, 0, job);
  renderJobs();   // сразу, не дожидаясь сервера
  queueOrder++;
  try { await api(`/jobs/${id}/move`, { method: "POST", body: { before } }); } catch (err) { alert(err.message); }
  queueOrder++;
  pollNow();
}

/* ---- очистка списка: уходят прослушанные треки, кроме того, который играет или стоит на паузе ---- */
const clearable = () => queueTracks().filter((t) => !S.unheard.has(t.id) && (t.id !== S.playingId || audio.ended));

$("#queueClear").addEventListener("click", async () => {
  try { await api("/queue/clear", { method: "POST", body: { track_ids: clearable().map((t) => t.id) } }); } catch (err) { alert(err.message); }
  pollNow();
});

/* ---- остановка очереди и время её завершения (под кнопкой «Сгенерировать») ---- */
function renderQueueState() {
  const songs = S.jobs.filter((j) => j.cost), running = songs.find((j) => j.status === "running");
  const urgent = songs.filter((j) => j.urgent), waiting = songs.length - (running ? 1 : 0) - (S.paused ? urgent.length : 0), stopping = Boolean(running?.stopping);
  const left = (list) => list.reduce((sum, j) => sum + secondsLeft(j), 0);

  const size = $("#queueSize");
  if (size) size.textContent = songs.length ? ` (всего песен в очереди: ${songs.length})` : "";

  const finishing = S.paused && Boolean(running) && !stopping;
  const button = (action, enabled, title, mark = "") => {
    const b = $(`[data-queue=${action}]`);
    b.disabled = !enabled;
    b.className = `btn icon ${mark}`;
    if (b.title !== title) b.title = title;
  };
  button("stop", running ? !(S.paused && stopping) : !S.paused && waiting,
    "Остановить очередь сразу\nТекущая песня прервётся и после возобновления начнётся заново");
  button("finish", running && !S.paused,
    "Доделать песню и остановиться\nТекущая песня догенерируется, остальные останутся ждать", finishing ? "on" : "");
  button("resume", S.paused, finishing ? "Не останавливать очередь\nПосле текущей песни начнётся следующая" : "Возобновить очередь", S.paused ? "go" : "");

  let text = "";
  if (!S.paused) text = songs.length ? `Очередь закончится примерно ${clockIn(left(songs))}` : "";
  else if (urgent.length) text = `Очередь остановится после песен, запущенных вручную, примерно ${clockIn(left(running && !stopping ? [running, ...urgent] : urgent))}${waiting ? `. Останется ждать песен: ${waiting}` : ""}`;
  else if (stopping) text = "Останавливаю очередь…";
  else if (running) text = `Очередь остановится после текущей песни, примерно ${clockIn(left([running]))}${waiting ? `. Останется ждать песен: ${waiting}` : ""}`;
  else text = waiting ? `Очередь остановлена. Ждёт песен: ${waiting}, это примерно ${humanTime(left(songs))} работы` : "Очередь остановлена: новые песни будут ждать возобновления";
  const info = $("#queueInfo");
  info.hidden = !text;
  info.classList.toggle("paused", S.paused);
  if (info.textContent !== text) info.textContent = text;
}

/* Сколько ещё считать задачу, с. В начале верим оценке по прошлым песням, к концу — тому, как идёт эта */
function secondsLeft(j) {
  const total = estimateSeconds(j.cost);
  if (j.status !== "running") return total;
  return j.stopping && !S.paused ? 0 : (1 - j.progress) * ((1 - j.progress) * total + j.elapsed);
}

/* «в 14:35 (через 40 мин)»; для далёкого времени минуты округляются до пяти — точнее оценка всё равно не бывает */
function clockIn(sec) {
  const step = (sec > 1800 ? 5 : 1) * 60000, end = new Date(Math.ceil((Date.now() + sec * 1000) / step) * step);
  const midnight = (d) => new Date(d).setHours(0, 0, 0, 0), days = Math.round((midnight(end) - midnight(Date.now())) / 86400000);
  const day = days === 0 ? "" : days === 1 ? "завтра " : `${end.toLocaleDateString("ru-RU", { day: "numeric", month: "long" })} `;
  return `${day}в ${end.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" })} (через ${humanTime(sec)})`;
}

$("#queueCtl").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-queue]");
  if (!b) return;
  try { await api(`/queue/${b.dataset.queue}`, { method: "POST" }); } catch (err) { alert(err.message); }
  pollNow();
});

/* ---- «послушано»: трек звучал не меньше HEARD_SECONDS (перемотка не считается) или нажата ✓ ---- */
const HEARD_SECONDS = 5;
const heardHere = new Set();   // отмечены на этой странице: опрос мог уйти раньше, чем отметка дошла до сервера
const listened = {};           // трек → сколько секунд прозвучало

/* Пока сервер продолжает считать трек непослушанным, отметка отправляется снова — перезапуск сервера её не потеряет */
function syncUnheard() {
  const ids = S.jobs.flatMap((j) => j.unheard || []);
  ids.filter((id) => heardHere.has(id)).forEach(sendHeard);
  S.unheard = new Set(ids.filter((id) => !heardHere.has(id)));
}

const sendHeard = (id) => api(`/tracks/${id}/heard`, { method: "POST" }).catch(() => { /* повторит следующий опрос */ });

function markHeard(id) {
  if (!S.unheard.delete(id)) return;
  heardHere.add(id);
  sendHeard(id);
  renderJobs();
}

let lastPosition = null;
function countListening() {
  const id = S.playingId, now = audio.currentTime, heard = lastPosition === null || audio.seeking ? 0 : now - lastPosition;
  lastPosition = audio.seeking ? null : now;
  if (!S.unheard.has(id) || heard <= 0) return;
  listened[id] = (listened[id] || 0) + heard;
  if (listened[id] >= Math.min(HEARD_SECONDS, (audio.duration || Infinity) * 0.9)) markHeard(id);
}

/* ===================== оценки и удаление треков (общие для очереди и вкладки «Треки») ===================== */
function rateButtons(t) {
  const r = t.rating || 0;
  return `<button class="btn icon rate like${r === 1 ? " on" : ""}" data-qact="like" title="${r === 1 ? "Снять лайк" : "Нравится"}">${icon("like")}</button>` +
    `<button class="btn icon rate dislike${r === -1 ? " on" : ""}" data-qact="dislike" title="${r === -1 ? "Снять дизлайк" : "Не нравится — убрать из очереди и скрыть в «Треках»"}">${icon("like")}</button>`;
}

async function rateTrack(t, value) {
  const rating = (t.rating || 0) === value ? 0 : value;   // повторное нажатие снимает оценку
  try {
    const upd = await api(`/tracks/${t.id}`, { method: "PATCH", body: { rating } });
    S.trackCache[t.id] = upd;
  } catch (err) { alert(err.message); return; }
  pollNow();
  if ($("#view-library").classList.contains("active")) loadLibrary();
}

function deleteTrack(t) { return deleteTracks([t]); }

async function deleteTracks(list) {
  const many = list.length > 1;
  const ok = await dialog({ title: many ? `Удалить ${countTracks(list.length)}?` : "Удалить трек?", ok: "Удалить", danger: true,
    text: `${many ? "Файлы будут перемещены" : `«${list[0].title}» будет перемещён`} в корзину Windows. Восстановите ${many ? "их" : "его"} оттуда — `
      + `${many ? "треки вернутся" : "трек вернётся"} на место вместе с параметрами и оценкой.` });
  if (!ok) return;
  await forEachTrack(list, async (t) => {
    await api(`/tracks/${t.id}`, { method: "DELETE" });
    delete S.trackCache[t.id];
    S.selected.delete(t.id);
    if (S.playingId === t.id) stopPlayer();
  });
}

/* Операция над несколькими треками: ошибки собираются в одно сообщение, список обновляется один раз */
async function forEachTrack(list, action) {
  const errors = [];
  for (const t of list) {
    try { await action(t); } catch (err) { errors.push(list.length > 1 ? `«${t.title}»: ${err.message}` : err.message); }
  }
  if (errors.length) alert(errors.slice(0, 8).join("\n") + (errors.length > 8 ? `\n… и ещё ${errors.length - 8}` : ""));
  pollNow();
  if ($("#view-library").classList.contains("active")) await loadLibrary();
}

const countTracks = (n) => `${n} ${plural(n, "трек", "трека", "треков")}`;

function stopPlayer() {
  audio.pause(); audio.removeAttribute("src"); S.playingId = null; $("#pTitle").textContent = "Ничего не играет";
}

/* общий обработчик кнопок трека: like / dislike / del / reuse / heard; true — если клик обработан */
function trackAction(act, t) {
  if (act === "like") { rateTrack(t, 1); return true; }
  if (act === "dislike") { rateTrack(t, -1); return true; }
  if (act === "del") { deleteTrack(t); return true; }
  if (act === "reuse") { loadTrack(t); return true; }
  if (act === "heard") { markHeard(t.id); return true; }
  return false;
}

$("#jobList").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-qact]");
  if (btn) {
    const t = S.trackCache[btn.closest("[data-track]").dataset.track];
    if (!t) return;
    if (btn.dataset.qact !== "play") trackAction(btn.dataset.qact, t);
    else if (S.playingId === t.id && audio.src) audio.paused ? audio.play() : audio.pause();
    else playTrack(t, queueTracks(), "jobs");
    return;
  }
  const seek = e.target.closest(".q-track.playing .q-seek");
  if (seek && audio.duration) {
    const r = seek.getBoundingClientRect();
    audio.currentTime = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)) * audio.duration;
    return;
  }
  const d = e.target.closest("[data-dismiss], [data-retry], [data-now]");
  if (d) {
    const { dismiss, retry, now } = d.dataset;
    queueOrder++;
    try {
      await (dismiss ? api(`/jobs/${dismiss}`, { method: "DELETE" }) : api(`/jobs/${retry || now}/${retry ? "retry" : "run-now"}`, { method: "POST" }));
      if (now) revealJob = now;   // она переехала к текущей
    } catch (err) { alert(err.message); }
    queueOrder++;
    pollNow();
  }
});

/* ===================== polling ===================== */
let pollTimer = null;
function pollNow() { clearTimeout(pollTimer); poll(); }

async function poll() {
  let busy = false;
  try {
    const order = queueOrder, data = await api("/jobs");
    if (order !== queueOrder) return pollNow();
    if (!S.jobs.length) revealJob = (data.jobs.find((j) => j.status === "running") || data.jobs.find((j) => j.status === "queued" || j.unheard.length))?.id;
    S.engine = data.engine;
    const finishedNow = data.jobs.some((j) => j.status === "done" && S.prevJobStatus[j.id] && S.prevJobStatus[j.id] !== "done");
    S.jobs = data.jobs;
    S.paused = data.paused;
    S.jobs.forEach((j) => (S.prevJobStatus[j.id] = j.status));
    busy = S.jobs.some((j) => j.status === "running" || (j.status === "queued" && (!S.paused || j.urgent)));
    if (finishedNow || S.libRev === null || S.jobs.some((j) => (j.track_ids || []).some((id) => !S.trackCache[id]))) await refreshTrackCache();
    if (data.library_revision !== S.libRev) await libraryChanged(data.library_revision);
    syncUnheard();
    renderJobs();
    renderQueueState();
    renderEngineBadge();
    if (finishedNow && $("#view-library").classList.contains("active")) loadLibrary();
    if ($("#view-settings").classList.contains("active")) renderEngineInfo();
  } catch { /* сервер недоступен — повторим */ }
  const live = !document.hidden && $("#view-library").classList.contains("active");
  clearTimeout(pollTimer);
  pollTimer = setTimeout(poll, busy ? 1000 : live ? 1500 : 3000);
}

/* Треки изменились — здесь, в другой вкладке браузера или прямо на диске */
async function libraryChanged(rev) {
  if (S.dragging) return;   // не перерисовываем список под рукой — подхватим на следующем опросе
  const first = S.libRev === null;
  S.libRev = rev;
  if (first) return;
  await refreshTrackCache();
  S.cacheRev = rev;
  if (S.playingId) {
    const t = S.trackCache[S.playingId];
    if (t) $("#pTitle").textContent = t.title; else stopPlayer();
  }
  if ($("#view-library").classList.contains("active")) await loadLibrary();
  else { S.folders = (await api("/folders")).folders; fillFolderSelect(); }
}

async function refreshTrackCache() {
  const { tracks } = await api("/tracks");
  S.trackCache = Object.fromEntries(tracks.map((t) => [t.id, t]));
  measurePace(tracks);
}

/* ===================== счётчик описания, оценка времени, предупреждения ===================== */
/* Счётчик под описанием. Считает сервер токенизатором самой модели: предел относится к итоговому английскому тексту
   (перевод + жанры + настроение + голос), а не к набранному. Запрос один за раз; пока он идёт, запоминается последнее состояние. */
const hasWords = (lyrics) => /[\p{L}\p{N}_]/u.test(lyrics.replace(/\[[^\]]*\]/g, ""));   // теги в скобках — не слова
const tokenCount = {};
function countTokens() {
  const { prompt, genres, moods, vocal, voice, lyrics } = createFormState();
  const body = { prompt, genres, moods, vocal, voice, lyrics: lyrics.slice(0, 8000) };
  // от текста песни важны только его длина (общий предел) и есть ли в нём слова (без них нет и голоса)
  const words = hasWords(body.lyrics);
  const key = JSON.stringify([{ ...body, lyrics: [body.lyrics.length, words] }, S.settings.translate]);
  if (key === tokenCount.key) return;
  Object.assign(tokenCount, { key, body });
  clearTimeout(tokenCount.timer);
  tokenCount.timer = setTimeout(sendTokenCount, 500);
}

async function sendTokenCount() {
  if (tokenCount.busy) return;       // ответ придёт — отправится свежее состояние
  const { key, body } = tokenCount;
  tokenCount.busy = true;
  let res = null;
  try { res = await api("/caption", { method: "POST", body }); } catch { /* сервер перезапускается: счётчик подождёт */ }
  tokenCount.busy = false;
  if (key !== tokenCount.key) { clearTimeout(tokenCount.timer); tokenCount.timer = setTimeout(sendTokenCount, 100); return; }
  if (res) showTokenCount(res); else tokenCount.key = null;
}

function showTokenCount(r) {
  const box = $("#f-tokens"), lost = $("#f-tokensLost");
  const byTokens = r.tokens === null ? 0 : r.tokens / r.tokens_limit, byChars = r.chars_limit ? r.chars / r.chars_limit : 2;
  const fill = r.chars ? Math.max(byTokens, byChars) : 0;
  box.hidden = !r.chars;
  box.classList.toggle("near", fill > 0.9 && fill <= 1);
  box.classList.toggle("over", fill > 1);
  $("i", box).style.width = `${Math.min(100, Math.round(fill * 100))}%`;
  $(".token-text", box).textContent = (r.tokens === null ? "" : `Токены: ${r.tokens} из ${r.tokens_limit} · `) + `символы: ${r.chars} из ${r.chars_limit}`;
  box.title = "Сколько займёт описание, которое получит модель: перевод на английский вместе с жанрами, настроением и голосом. "
    + `Лишнее модель отбрасывает.\n\nОписание для модели:\n${r.caption}`;
  lost.hidden = fill <= 1;
  lost.textContent = fill <= 1 ? "" : `⚠ Не поместится: «${r.lost.length > 160 ? r.lost.slice(0, 160) + "…" : r.lost}»`;
}

/* Обновляет всё, что зависит от содержимого формы: подписи длительности, счётчик описания, предупреждения */
function fitForm() {
  if (!S.presets) return;
  hideStaleUndo();
  const mode = $("#f-durMode").value, dur = $("#f-duration"), wordless = S.vocal === "none" || !$("#f-lyrics").value.trim();
  syncScore();
  const ruled = scoreText() && mode !== "exact";     // длину задают ноты
  dur.disabled = mode === "auto" || !!ruled;
  $("#durLabel").textContent = ruled ? (score.info ? `по нотам, ${fmtTime(songSeconds())}` : "по нотам") : mode === "auto" ? "решит модель" : (mode === "about" ? "около " : "") + fmtTime(dur.value);
  $("#f-durHint").textContent = ruled ? "Песня длится столько, сколько ноты. «Точно» оборвёт её на заданной секунде."
    : mode === "auto" ? `Модель выберет длину по ${wordless ? "описанию" : "тексту"} и структуре песни.`
    : mode === "exact" ? "Не длиннее указанного: если текст не помещается, часть слов не прозвучит."
      : wordless ? "Пожелание: модель закончит музыку примерно к этому времени."
        : "Пожелание: главное — чтобы прозвучал весь текст, поэтому песня может стать длиннее или короче. Нужна длиннее — добавьте текст или проигрыши.";
  countTokens();
  const warn = formWarnings(), box = $("#f-warn");
  box.hidden = !warn.length;
  box.innerHTML = warn.map((t) => `<div>⚠ ${esc(t)}</div>`).join("");
}

/* Длительность будущей песни, с: с нотами её задают они, в пределах лимита из настроек */
function songSeconds() {
  const byForm = $("#f-durMode").value === "exact" || !score.info;
  return byForm ? Number($("#f-duration").value) : Math.min(S.settings.max_duration, score.info.seconds);
}

const AUTO_STEPS = 16;       // сколько шагов модель делает при «авто»
const SLOW_SECONDS = 600;    // с какой длительности счёта предупреждать

/* Примерное время счёта, с: на каждую секунду песни — постоянная часть (LM, декодер) и цена шага диффузии.
   Замеры на RTX 5070 Ti; поправку на эту видеокарту и на то, что песни со словами выходят длиннее заказанного, даёт pace. */
function estimateSeconds(cost) {
  return rawSeconds(cost, S.engine?.plan?.flash_engine) * (pace[cost.sung] ?? pace[!cost.sung] ?? 1);
}

function rawSeconds({ duration, steps }, engine) {
  steps = steps || AUTO_STEPS;
  if (steps > 30) steps = (steps + 1) / 2;   // дальше считает солвер ab3: один вызов модели на шаг, а не два (flash.sampler)
  const [base, step] = engine === "wsl" ? [0.185, 0.0047] : [0.36, 0.0092];
  return (duration || 60) * (base + step * steps);
}

/* Во сколько раз последние песни считались дольше формулы: медиана, отдельно со словами (true) и без (false); без загрузки модели.
   Прежние треки, выбранные из нескольких (batch), не годятся: их время — на всю пачку */
const pace = {}, PACE_TRACKS = 10;
function measurePace(tracks) {
  const recent = tracks.filter((t) => t.params.stages?.generate_music > 0 && t.params.plan?.flash_engine && t.params.request && !(t.params.request.batch > 1))
    .sort((a, b) => b.created_at - a.created_at);
  for (const sung of [true, false]) {
    const ratios = recent.filter((t) => isSung(t.params.request) === sung).slice(0, PACE_TRACKS)
      .map((t) => t.params.stages.generate_music / rawSeconds(t.params.request, t.params.plan.flash_engine)).sort((a, b) => a - b);
    pace[sung] = ratios[Math.floor(ratios.length / 2)];
  }
}

const isSung = (request) => hasWords(request.lyrics || "") && !request.instrumental && request.vocal !== "none";

function humanTime(sec) {
  const min = Math.max(1, Math.round(sec / 60));
  return min < 60 ? `${min} мин` : `${Math.floor(min / 60)} ч${min % 60 ? ` ${min % 60} мин` : ""}`;
}

function formWarnings() {
  const out = [], steps = numOrNull("#f-steps") ?? AUTO_STEPS, duration = songSeconds();
  const count = Number($("#f-count").value), sung = isSung({ lyrics: $("#f-lyrics").value, vocal: S.vocal });
  const total = estimateSeconds({ duration, steps, sung }) * count;
  if (total >= SLOW_SECONDS) {
    const what = [count > 1 ? `композиций: ${count}` : "", `длительность ${fmtTime(duration)}`, `шагов: ${steps}`];
    const light = estimateSeconds({ duration, steps: Math.min(steps, AUTO_STEPS), sung });
    out.push(`Это займёт примерно ${humanTime(total)} (${what.filter(Boolean).join(", ")}).`
      + (total > light * 1.5 ? ` Одна композиция${steps > AUTO_STEPS ? " с шагами «авто»" : ""} — около ${humanTime(light)}` : ""));
  }
  if (steps > 32) out.push(`Шагов: ${steps}. Модель рассчитана на ${AUTO_STEPS}: по замерам звук почти не меняется, а ждать дольше`);
  else if (steps < 8) out.push(`Шагов: ${steps}. Модель рассчитана на ${AUTO_STEPS}, при таком числе звук может выйти грубым`);
  if (score.info) {
    if (score.info.seconds > duration + 1) out.push(`Ноты длятся ${fmtTime(score.info.seconds)}, а песня — ${fmtTime(duration)}: конец не прозвучит`);
    if (sung && !score.info.vocal_notes) out.push("В этих нотах нет мелодии для голоса: слова могут не прозвучать");
  }
  const bpm = scoreText() ? null : numOrNull("#f-bpm");
  if (bpm && (bpm < 60 || bpm > 180)) out.push(`BPM ${bpm}: модель увереннее держит темп 60–180`);
  if (S.vocal !== "none" && $("#f-prompt").value.trim().length + $("#f-lyrics").value.trim().length > 3800) {
    out.push("Описание и текст песни вместе близки к пределу модели в 4096 символов: генерация может не запуститься");
  }
  return out;
}

function renderEngineBadge() {
  const b = $("#engineBadge"), e = S.engine;
  if (!e) return;
  b.className = "engine-badge " + e.state;
  const labels = { unloaded: "Модель не загружена", loading: "Загрузка модели…", ready: "Модель готова", error: "Ошибка модели" };
  b.textContent = e.fatal ? "Сбой видеокарты — перезапустите run.bat" : labels[e.state] || e.state;
  b.title = e.error || "";
}

/* ===================== плеер ===================== */
const audio = $("#audio");
let seeking = false;

/* Готовые треки очереди в порядке списка, сверху вниз, — её плейлист */
function queueTracks() {
  return S.jobs.flatMap((j) => (j.track_ids || []).map((id) => S.trackCache[id]).filter((t) => t && t.rating !== -1));
}

/* src = "jobs": играем очередь — её список пересобирается на каждом переходе (треки появляются и удаляются) */
function playTrack(track, list, src = null) {
  S.queueSrc = src;
  S.queue = list && list.length ? list : [track];
  S.queueIdx = S.queue.findIndex((t) => t.id === track.id);
  S.playingId = track.id;
  lastPosition = null;
  audio.src = `/api/tracks/${track.id}/audio`;
  $("#pTitle").textContent = track.title;
  audio.play().catch(() => {});
  markPlaying();
}
function markPlaying() {
  $$(".track, .q-track").forEach((r) => {
    const on = (r.dataset.id || r.dataset.track) === S.playingId;
    r.classList.toggle("playing", on);
    $(".playbtn", r).textContent = on && !audio.paused ? "⏸" : "▶";
    const time = $(".q-time", r);
    if (time && !on) time.textContent = time.dataset.duration;
  });
  showProgress();
  $$("[data-qp=play]").forEach((b) => (b.textContent = S.queueSrc === "jobs" && !audio.paused ? "⏸" : "▶"));
  $("#queueClear").disabled = !clearable().length;
}

/* Ход играющего трека в его строке очереди */
function showProgress() {
  const row = $(".q-track.playing");
  if (!row || !audio.duration) return;
  $(".q-seek > i", row).style.width = `${(audio.currentTime / audio.duration) * 100}%`;
  $(".q-time", row).textContent = `${fmtTime(audio.currentTime)} / ${fmtTime(audio.duration)}`;
}

/* Включает следующий непослушанный трек очереди: ниже играющего, а если там таких нет — сверху; false — все послушаны */
function playUnheard() {
  const list = queueTracks(), at = list.findIndex((t) => t.id === S.playingId);
  const from = S.queueSrc !== "jobs" ? 0 : at >= 0 ? at + 1 : Math.max(0, S.queueIdx);   // убранный трек: на его месте уже следующий
  const t = [...list.slice(from), ...list.slice(0, from)].find((x) => S.unheard.has(x.id) && x.id !== S.playingId);
  if (t) playTrack(t, list, "jobs");
  return !!t;
}

/* Соседний трек. Очередь ходит по кругу, если переключают вручную (loop) */
function step(delta, loop = true) {
  const jobs = S.queueSrc === "jobs";
  if (jobs) {
    S.queue = queueTracks();
    const k = S.queue.findIndex((t) => t.id === S.playingId);
    if (k >= 0) S.queueIdx = k;
    else if (delta > 0) S.queueIdx--;   // игравший трек убрали из очереди: на его месте уже следующий
  }
  if (!S.queue.length) return;
  let i = S.queueIdx + delta;
  if (jobs && loop) i = i < 0 ? S.queue.length - 1 : i >= S.queue.length ? 0 : i;
  while (S.queue[i] && !S.trackCache[S.queue[i].id]) i += delta;   // удалённые файлы пропускаем
  if (i >= 0 && i < S.queue.length) playTrack(S.queue[i], S.queue, S.queueSrc);
}
$("#pPlay").addEventListener("click", () => { if (audio.src) audio.paused ? audio.play() : audio.pause(); });
$("#pPrev").addEventListener("click", () => step(-1));
$("#pNext").addEventListener("click", () => step(1));
/* Кнопки в шапке очереди: пока играет не очередь — любая запускает её со следующего непослушанного трека, а если всё послушано — с первого */
$$("[data-qp]").forEach((b) => b.addEventListener("click", () => {
  if (S.queueSrc !== "jobs" || !audio.src || audio.ended) {
    const list = queueTracks();
    if (!playUnheard() && list.length) playTrack(list[0], list, "jobs");
  } else if (b.dataset.qp === "play") audio.paused ? audio.play() : audio.pause();
  else step(b.dataset.qp === "next" ? 1 : -1);
}));
audio.addEventListener("play", () => { $("#pPlay").textContent = "⏸"; markPlaying(); });
audio.addEventListener("pause", () => { $("#pPlay").textContent = "▶"; markPlaying(); });
audio.addEventListener("ended", () => (S.queueSrc === "jobs" && playUnheard()) || step(1, false));
audio.addEventListener("seeking", () => { lastPosition = null; });
audio.addEventListener("loadedmetadata", () => ($("#pDur").textContent = fmtTime(audio.duration)));
audio.addEventListener("timeupdate", () => {
  $("#pCur").textContent = fmtTime(audio.currentTime);
  if (!seeking && audio.duration) $("#pSeek").value = Math.round((audio.currentTime / audio.duration) * 1000);
  countListening();
  showProgress();
});
$("#pSeek").addEventListener("input", () => { seeking = true; });
$("#pSeek").addEventListener("change", () => {
  if (audio.duration) audio.currentTime = (Number($("#pSeek").value) / 1000) * audio.duration;
  seeking = false;
});
$("#pVol").addEventListener("input", () => (audio.volume = Number($("#pVol").value)));
audio.volume = 0.9;

/* ===================== «Треки» ===================== */
/* Файловый менеджер папки tracks/: папки и названия — ровно те, что на диске. Правки в Проводнике видны здесь
   через секунду-две (libraryChanged), правки здесь сразу меняют файлы. */
async function loadLibrary() {
  const rating = encodeURIComponent($("#libRating").value || "visible");
  const load = () => Promise.all([
    api(`/folders?rating=${rating}`),
    api(`/tracks?folder=${encodeURIComponent(S.currentFolder)}&q=${encodeURIComponent($("#libSearch").value)}&rating=${rating}`),
  ]);
  let [f, t] = await load();
  if (S.currentFolder && S.currentFolder !== "*" && !f.folders.some((x) => x.path === S.currentFolder)) {
    S.currentFolder = "*";   // папку удалили или переименовали на диске
    [f, t] = await load();
  }
  if (S.cacheRev !== f.revision) { await refreshTrackCache(); S.cacheRev = f.revision; }   // по кэшу считаются счётчики фильтра времени
  S.libRev = f.revision;
  S.folders = f.folders; S.totals = { total: f.total, unfiled: f.unfiled }; S.libRoot = f.root;
  S.tracks = sortTracks(t.tracks.filter((x) => isRecent(x)));
  if (S.libAge) countRecent(f);
  S.tracks.forEach((x) => (S.trackCache[x.id] = x));
  const shown = new Set(S.tracks.map((x) => x.id));
  for (const set of [S.selected, S.openDetails]) for (const id of [...set]) if (!shown.has(id)) set.delete(id);
  fillFolderSelect();
  renderAgeFilter();
  renderFolders();
  renderTracks();
}

const SORTS = {
  new: null,   // порядок сервера: новые сверху
  old: (a, b) => a.created_at - b.created_at,
  name: (a, b) => a.title.localeCompare(b.title, "ru", { numeric: true, sensitivity: "base" }),
  long: (a, b) => (b.duration || 0) - (a.duration || 0),
  size: (a, b) => b.size - a.size,
};
function sortTracks(list) {
  const cmp = SORTS[$("#libSort").value];
  return cmp ? [...list].sort(cmp) : list;
}

/* Фильтр по времени генерации: готовые промежутки от текущего момента, в часах */
const AGES = [[1, "1 час"], [2, "2 часа"], [3, "3 часа"], [6, "6 часов"], [12, "12 часов"], [24, "1 день"], [48, "2 дня"], [72, "3 дня"],
  [168, "Неделя"], [336, "2 недели"], [720, "Месяц"], [2160, "3 месяца"], [4320, "Полгода"], [8760, "Год"]];
const isRecent = (t, hours = S.libAge) => !hours || t.created_at >= Date.now() / 1000 - hours * 3600;
const RATED = { all: () => true, visible: (r) => r >= 0, liked: (r) => r === 1, disliked: (r) => r === -1, unrated: (r) => !r };   // как на сервере

/* Все треки, подходящие под фильтр оценки */
const ratedTracks = () => Object.values(S.trackCache).filter((t) => RATED[$("#libRating").value](t.rating || 0));

/* Счётчики папок с сервера времени не учитывают — пересчитываем по кэшу */
function countRecent(f) {
  const recent = ratedTracks().filter((t) => isRecent(t)), inFolder = (path) => recent.filter((t) => t.folder === path).length;
  S.totals = { total: recent.length, unfiled: inFolder("") };
  S.folders = f.folders.map((x) => ({ ...x, count: inFolder(x.path) }));
}

/* Пустые промежутки недоступны, а те, что длиннее уже охватившего все треки, не показываются: они ничего не меняют */
function renderAgeFilter() {
  const list = ratedTracks(), buttons = [];
  let covered = false;
  for (const [hours, name] of AGES) {
    const n = list.filter((t) => isRecent(t, hours)).length, on = S.libAge === hours;
    if (!covered || on) {
      buttons.push(`<button type="button" data-age="${hours}" class="${on ? "on" : ""}" aria-pressed="${on}"${n || on ? "" : " disabled"} title="${n || on ? "Созданные за этот срок, считая от текущего момента" : "За этот срок треков нет"}">${name}${n ? `<span class="cnt">${n}</span>` : ""}</button>`);
    }
    if (n === list.length) covered = true;
  }
  $("#libAge").innerHTML = `<button type="button" data-age="0" class="${S.libAge ? "" : "on"}" aria-pressed="${!S.libAge}">За всё время</button>` + buttons.join("");
  $("#libAge").hidden = !Object.keys(S.trackCache).length;
}
$("#libAge").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  S.libAge = Number(b.dataset.age);
  S.selected.clear();
  try { sessionStorage.setItem("libAge", S.libAge); } catch { /* ok */ }   // до закрытия вкладки: завтра «последний час» был бы пуст
  loadLibrary();
});
setInterval(() => {   // время идёт: треки выходят из выбранного промежутка сами
  if (document.hidden || S.dragging || !$("#view-library").classList.contains("active") || !S.libRoot) return;
  if (S.tracks.some((t) => !isRecent(t))) loadLibrary(); else renderAgeFilter();
}, 30000);

function renderFolders() {
  const def = $("#f-folder").value;
  const row = (path, name, cnt, depth, real) => `
    <li data-path="${esc(path)}" class="${S.currentFolder === path ? "active" : ""}" style="--depth:${depth}"${real ? ` draggable="true"` : ""} title="${esc(real ? path : name)}">
      <span class="ficon">${path === "*" ? "♫" : real ? "📁" : "🗋"}</span>
      <span class="name">${esc(name)}${real && path === def ? ` <span class="def" title="Новые песни сохраняются сюда (меняется в «Расширенных параметрах»)">★</span>` : ""}</span>
      ${real ? `<button class="fbtn" data-act="sub" title="Новая папка внутри">＋</button><button class="fbtn" data-act="rename" title="Переименовать">✎</button><button class="fbtn" data-act="del" title="Удалить папку">✕</button>` : ""}
      <span class="cnt">${cnt}</span>
    </li>`;
  $("#folderList").innerHTML = row("*", "Все треки", S.totals.total, 0, false) + row("", "Без папки", S.totals.unfiled, 0, false)
    + S.folders.map((f) => row(f.path, f.name, f.count, f.depth, true)).join("");
  $("#libTitle").textContent = S.currentFolder === "*" ? "Все треки" : S.currentFolder ? S.currentFolder.split("/").join(" › ") : "Без папки";
  $("#libReveal").title = `Открыть в Проводнике: ${S.libRoot}`;
}

$("#folderList").addEventListener("click", async (e) => {
  const li = e.target.closest("li");
  if (!li) return;
  const path = li.dataset.path, name = path.split("/").pop();
  switch (e.target.closest("[data-act]")?.dataset.act) {
    case "sub": newFolder(path); break;
    case "rename": {
      const to = await dialog({ title: "Переименовать папку", input: name, ok: "Сохранить" });
      if (to) changeFolder(path, { name: to });
      break;
    }
    case "del": {
      const inside = S.folders.filter((f) => f.path === path || f.path.startsWith(path + "/"));
      const all = (await api("/folders")).folders.filter((f) => inside.some((i) => i.path === f.path)).reduce((n, f) => n + f.count, 0);
      const ok = await dialog({ title: "Удалить папку?", ok: "Удалить", danger: true,
        text: `«${name}»${all ? ` и всё её содержимое (${countTracks(all)}, включая скрытые дизлайки)` : ""} — в корзину Windows. Оттуда папку можно восстановить целиком.` });
      if (!ok) break;
      try { await api(`/folders?path=${encodeURIComponent(path)}`, { method: "DELETE" }); } catch (err) { alert(err.message); }
      loadLibrary(); pollNow();
      break;
    }
    default:
      S.currentFolder = path;
      S.selected.clear();
      loadLibrary();
  }
});

async function changeFolder(path, patch) {
  try {
    const r = await api("/folders", { method: "PATCH", body: { path, ...patch } });
    folderRenamed(path, r.path);
  } catch (err) { alert(err.message); }
  await loadLibrary();
  saveAdv();
}

async function newFolder(parent = "") {
  const name = await dialog({ title: parent ? `Новая папка в «${parent.split("/").pop()}»` : "Новая папка", input: "", ok: "Создать" });
  if (!name) return;
  try {
    const f = await api("/folders", { method: "POST", body: { name, parent } });
    S.folders.push(f);
    setDefaultFolder(f.path);   // новая папка — по умолчанию для новых песен
  } catch (err) { alert(err.message); }
  loadLibrary();
}
$("#newFolderBtn").addEventListener("click", () => newFolder());
$("#libReveal").addEventListener("click", async () => {
  try { await api("/folders/reveal", { method: "POST", body: { folder: S.currentFolder === "*" ? "" : S.currentFolder } }); } catch (err) { alert(err.message); }
});

let searchTimer = null;
try {
  const age = Number(sessionStorage.getItem("libAge"));
  if (AGES.some(([h]) => h === age)) S.libAge = age;
} catch { /* ok */ }
$("#libSearch").addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadLibrary, 250); });
for (const [sel, key, def] of [["#libRating", "libRating", "visible"], ["#libSort", "libSort", "new"]]) {
  try { $(sel).value = localStorage.getItem(key) || def; } catch { /* ok */ }
  if (!$(sel).value) $(sel).value = def;
  $(sel).addEventListener("change", () => {
    try { localStorage.setItem(key, $(sel).value); } catch { /* ok */ }
    loadLibrary();
  });
}

function renderTracks() {
  const box = $("#trackList");
  if (!S.tracks.length) {
    box.innerHTML = `<div class="empty">${$("#libSearch").value.trim() ? "Ничего не найдено." : S.libAge ? "За выбранное время здесь нет треков." : "Здесь пока нет треков. Сюда можно положить и свои файлы — через Проводник."}</div>`;
    syncSelection();
    return;
  }
  const showFolder = S.currentFolder === "*" || $("#libSearch").value.trim();
  box.innerHTML = S.tracks.map((t) => `
    <div class="track${t.rating === -1 ? " disliked" : ""}" data-id="${esc(t.id)}" draggable="true">
      <button class="playbtn" data-act="play">▶</button>
      <div class="t-main" title="Щелчок — подробности, двойной — слушать">
        <div class="t-title">${esc(t.title)}${t.external ? `<span class="badge" title="Файл создан не в MySuno: параметров генерации у него нет">свой файл</span>` : ""}${t.pending ? `<span class="badge warn" title="Файл занят другой программой. Оценка и метаданные сохранены и запишутся в него, как только он освободится">ждёт записи</span>` : ""}</div>
        <div class="t-meta">${showFolder && t.folder ? `📁 ${esc(t.folder)} · ` : ""}${fmtTime(t.duration)} · ${esc(t.fmt.toUpperCase())} · ${fmtDate(t.created_at)}${t.caption || t.prompt ? ` · ${esc(t.caption || t.prompt)}` : ""}</div>
      </div>
      <div class="t-actions">
        ${rateButtons(t).replaceAll("data-qact", "data-act")}
        <select data-act="move" title="Переместить в папку">${folderOptions(t.folder)}</select>
        <button class="btn icon" data-act="rename" title="Переименовать файл (F2)">${icon("edit")}</button>
        ${t.external ? "" : reuseButton("data-act")}
        <button class="btn icon" data-act="reveal" title="Показать в Проводнике">${icon("folder")}</button>
        <a class="btn icon" href="/api/tracks/${esc(t.id)}/download" title="Скачать (метаданные внутри файла)" download>${icon("download")}</a>
        <button class="btn icon danger" data-act="del" title="Удалить в корзину (Del)">${icon("trash")}</button>
      </div>
    </div>`).join("");
  for (const id of S.openDetails) { const row = trackRow(id); if (row) row.appendChild(detailsBox(S.trackCache[id])); }
  syncSelection();
  markPlaying();
}

const trackRow = (id) => $(`#trackList .track[data-id="${CSS.escape(id)}"]`);

/* ---- выделение: щелчок, Ctrl+щелчок, Shift+щелчок, Ctrl+A ---- */
const selectedTracks = () => S.tracks.filter((t) => S.selected.has(t.id));

function syncSelection() {
  $$("#trackList .track").forEach((r) => r.classList.toggle("selected", S.selected.has(r.dataset.id)));
  const n = S.selected.size;
  $("#libBulk").hidden = n < 2;
  $("#libBulkCount").textContent = `Выбрано: ${countTracks(n)}`;
  $("#libBulkMove").innerHTML = `<option value="*">Переместить в…</option>` + folderOptions(null);
}

function selectTrack(id, e) {
  const ids = S.tracks.map((t) => t.id);
  if (e.shiftKey && S.selAnchor && ids.includes(S.selAnchor)) {
    const [a, b] = [ids.indexOf(S.selAnchor), ids.indexOf(id)].sort((x, y) => x - y);
    if (!e.ctrlKey) S.selected.clear();
    ids.slice(a, b + 1).forEach((x) => S.selected.add(x));
  } else {
    if (e.ctrlKey || e.metaKey) S.selected.has(id) ? S.selected.delete(id) : S.selected.add(id);
    else { S.selected.clear(); S.selected.add(id); }
    S.selAnchor = id;
  }
  syncSelection();
}

function playFromLibrary(t) {
  if (S.playingId === t.id && audio.src) audio.paused ? audio.play() : audio.pause();
  else playTrack(t, S.tracks);
}

async function renameTrack(t) {
  const title = await dialog({ title: "Переименовать трек", input: t.title, ok: "Сохранить" });
  if (title && title !== t.title) await forEachTrack([t], () => api(`/tracks/${t.id}`, { method: "PATCH", body: { title } }));
}

function moveTracks(list, folder) {
  return forEachTrack(list.filter((t) => t.folder !== folder), (t) => api(`/tracks/${t.id}`, { method: "PATCH", body: { folder } }));
}

$("#trackList").addEventListener("click", async (e) => {
  const row = e.target.closest(".track");
  if (!row) { S.selected.clear(); syncSelection(); return; }
  if (e.target.closest(".track-details") || e.target.closest("a, select")) return;
  const btn = e.target.closest("[data-act]"), t = S.trackCache[row.dataset.id];
  if (!btn) {
    selectTrack(t.id, e);
    if (!e.ctrlKey && !e.metaKey && !e.shiftKey) toggleDetails(row, t);   // второй щелчок двойного вернёт всё как было
    return;
  }
  switch (btn.dataset.act) {
    case "play": playFromLibrary(t); break;
    case "rename": renameTrack(t); break;
    case "reveal": try { await api(`/tracks/${t.id}/reveal`, { method: "POST" }); } catch (err) { alert(err.message); } break;
    default: trackAction(btn.dataset.act, t);
  }
});
$("#trackList").addEventListener("dblclick", (e) => {
  const row = e.target.closest(".track");
  if (row && !e.target.closest("button, a, select, .track-details")) playTrack(S.trackCache[row.dataset.id], S.tracks);
});
$("#trackList").addEventListener("change", (e) => {
  const sel = e.target.closest("select[data-act=move]");
  if (sel) moveTracks([S.trackCache[sel.closest(".track").dataset.id]], sel.value);
});
$("#libBulkMove").addEventListener("change", (e) => { if (e.target.value !== "*") moveTracks(selectedTracks(), e.target.value); });
$("#libBulkDel").addEventListener("click", () => deleteTracks(selectedTracks()));
$("#libBulkClear").addEventListener("click", () => { S.selected.clear(); syncSelection(); });

/* ---- клавиши файлового менеджера ---- */
document.addEventListener("keydown", (e) => {
  if (!$("#view-library").classList.contains("active") || $("dialog[open]") || e.target.closest("input, textarea, select, button, a, summary")) return;
  const list = selectedTracks();
  if (e.key === "a" && (e.ctrlKey || e.metaKey) || e.code === "KeyA" && (e.ctrlKey || e.metaKey)) S.tracks.forEach((t) => S.selected.add(t.id));
  else if (e.key === "Escape") S.selected.clear();
  else if (e.key === "Delete" && list.length) deleteTracks(list);
  else if (e.key === "F2" && list.length === 1) renameTrack(list[0]);
  else if (e.key === "Enter" && list.length === 1) playTrack(list[0], S.tracks);
  else if (e.key === " " && list.length === 1) toggleDetails(trackRow(list[0].id), list[0]);
  else if ((e.key === "ArrowDown" || e.key === "ArrowUp") && S.tracks.length) {
    const i = S.tracks.findIndex((t) => t.id === S.selAnchor), n = S.tracks.length;
    const next = S.tracks[i < 0 ? 0 : Math.min(n - 1, Math.max(0, i + (e.key === "ArrowDown" ? 1 : -1)))];
    S.selected.clear(); S.selected.add(next.id); S.selAnchor = next.id;
    trackRow(next.id)?.scrollIntoView({ block: "nearest" });
  } else return;
  e.preventDefault();
  syncSelection();
});

/* ---- перетаскивание треков и папок на папку ---- */
$("#view-library").addEventListener("dragstart", (e) => {
  const row = e.target.closest?.(".track"), li = e.target.closest?.("#folderList li");
  if (row) {
    if (!S.selected.has(row.dataset.id)) { S.selected.clear(); S.selected.add(row.dataset.id); S.selAnchor = row.dataset.id; syncSelection(); }
    S.dragging = { tracks: selectedTracks() };
  } else if (li) S.dragging = { folder: li.dataset.path };
  else return;
  e.dataTransfer.effectAllowed = "move";
  e.dataTransfer.setData("text/plain", S.dragging.folder ?? S.dragging.tracks.map((t) => t.title).join("\n"));
});
const dropTarget = (e) => {
  const li = e.target.closest("li");
  if (!S.dragging || !li || li.dataset.path === "*") return null;
  const path = li.dataset.path, from = S.dragging.folder;
  return from !== undefined && (path === from || path.startsWith(from + "/")) ? null : li;   // папку нельзя вложить в себя
};
$("#folderList").addEventListener("dragover", (e) => {
  const li = dropTarget(e);
  $$("#folderList li.drop").forEach((x) => x !== li && x.classList.remove("drop"));
  if (li) { e.preventDefault(); li.classList.add("drop"); }
});
$("#folderList").addEventListener("drop", (e) => {
  const li = dropTarget(e), what = S.dragging;
  S.dragging = null;
  $$("#folderList li.drop").forEach((x) => x.classList.remove("drop"));
  if (!li) return;
  e.preventDefault();
  if (what.folder === undefined) moveTracks(what.tracks, li.dataset.path);
  else if (what.folder.split("/").slice(0, -1).join("/") !== li.dataset.path) changeFolder(what.folder, { parent: li.dataset.path });
});
document.addEventListener("dragend", () => { S.dragging = null; $$("#folderList li.drop").forEach((x) => x.classList.remove("drop")); });

/* Фактические параметры, с которыми модель сделала трек */
function genText(p) {
  const a = p.generation && p.generation.ace;
  if (!a) return "";
  const parts = [`шагов ${a.inference_steps}`];
  if (a.sampler) parts.push(`солвер ${a.sampler}`);
  if (a.engine === "wsl") parts.push("движок WSL2");
  if (a.loops) parts.push(`проходов языковой модели ${a.loops}`);
  const bpm = posNum(a.bpm), key = realKey(a.keyscale);
  if (bpm) parts.push(`BPM ${bpm}`);
  if (key) parts.push(`тональность ${key}`);
  if (a.timesignature) parts.push(`размер ${a.timesignature}/${String(a.timesignature) === "6" ? 8 : 4}`);
  return `<div>Параметры: ${esc(parts.join(" · "))}</div>${lengthText(p.request || {}, a)}`;
}

/* Почему песня такой длины и как она закончилась, а ещё — параметры, изменённые относительно «авто» */
function lengthText(req, a) {
  const len = [], e = a.ending || {}, own = req.duration_mode === "auto";
  if (a.duration_natural) {
    len.push(own ? "длину выбрала модель" : `пожелание ${fmtTime(a.duration_wanted)}`, `тексту нужно около ${fmtTime(a.duration_natural)}`, `план ${fmtTime(a.duration)}`);
  }
  if (e.extended) len.push(`тексту или концовке не хватило ${fmtTime(e.extended)} — песня пересчитана длиннее`);
  if (e.shortened) len.push(`за ${fmtTime(e.shortened)} куплеты пошли по второму кругу — песня пересчитана короче`);
  if (e.trimmed) len.push(`текст допет на ${fmtTime(e.words_end)}, повтор куплетов отрезан (${Math.round(e.trimmed)} с)`);
  else if (e.sung < 1) len.push(`прозвучало ${Math.round(e.sung * 100)}% текста`);
  if (e.fade) len.push(`${e.cut ? "музыка упёрлась в предел длины" : "музыка обрывалась"} — затухание ${e.fade} с`);
  else if (e.tail_db !== undefined) len.push(e.abrupt ? "конец обрывается" : "закончилась сама");
  const names = { flash_penalty: "штраф за повторы", flash_window: "окно повторов", flash_temperature: "температура музыки", flash_top_p: "top-p",
    flash_top_k: "top-k", flash_language: "язык" };
  const changed = Object.entries(names).filter(([k]) => req[k] != null && req[k] !== "").map(([k, n]) => `${n} ${req[k]}`);
  if (req.flash_score && !req.score) changed.push("сначала ноты");
  return (len.length ? `<div>Длина: ${esc(len.join(" · "))}</div>` : "") + (changed.length ? `<div>Изменено: ${esc(changed.join(" · "))}</div>` : "");
}

function toggleDetails(row, t) {
  const ex = $(".track-details", row);
  if (ex) { ex.remove(); S.openDetails.delete(t.id); return; }
  S.openDetails.add(t.id);
  row.appendChild(detailsBox(t));
}

/* Ноты (ABC), по которым сыграна песня: взятые из файла или сочинённые моделью («Сначала сочинить ноты») */
function scoreDetails(p) {
  const score = p.generation && p.generation.score;
  if (typeof score !== "string" || !score) return "";
  return `<details class="all-params"><summary>Ноты, по которым сыграна песня (ABC)</summary>
    <button type="button" class="btn" data-save-score title="Файл .abc открывают нотные редакторы, например EasyABC">Скачать .abc</button>
    <pre>${esc(score)}</pre></details>`;
}

/* Модель оставляет заголовок T: пустым — подписываем ноты названием песни */
const saveScore = (t) => saveText(t.params.generation.score.replace(/^T:[ \t]*$/m, () => `T:${t.title}`) + "\n", t.title, "abc", "text/vnd.abc");

/* Всё это прочитано из самого файла; значения экранируем — файл мог прийти откуда угодно */
function detailsBox(t) {
  const p = t.params || {};
  const div = document.createElement("div");
  div.className = "track-details";
  div.innerHTML = `
    <div>Файл: ${esc(t.location)} · ${fmtSize(t.size)}</div>
    ${t.external ? `<div>Файл создан не в MySuno — параметров генерации нет.${t.caption ? ` Жанр: ${esc(t.caption)}` : ""}</div>` : `
    <div>Запрос: ${esc(t.prompt || "—")}</div>
    <div>Описание для модели: ${esc(t.caption || "—")}</div>`}
    ${t.external ? "" : `<div>Seed: ${esc(t.seed ?? "—")} · генерация ${esc(t.gen_seconds ?? "?")} с</div>`}
    ${isForeign(t) ? `<div>Модель: ${esc(t.model)}</div>` : ""}
    ${genText(p)}
    ${t.lyrics ? `<pre>${esc(t.lyrics)}</pre>` : ""}
    ${p.request?.score_source ? `<div>Ноты взяты из файла: ${esc(p.request.score_source)}</div>` : ""}
    ${scoreDetails(p)}
    ${t.external ? "" : `<details class="all-params"><summary>Все параметры генерации (хранятся внутри файла)</summary><pre>${esc(JSON.stringify(p, null, 2))}</pre></details>`}`;
  $("[data-save-score]", div)?.addEventListener("click", () => saveScore(t));
  return div;
}

/* ===================== состояние формы на сервере ===================== */
/* Всё, что введено в «Создать», сохраняется в data/ui_state.json (через ~0.8 с после изменения и при закрытии страницы)
   и подставляется при открытии — переживает перезапуск сервера и смену браузера. */
let uiSaveTimer = null, uiRestoring = true, uiLastSaved = "";

const uiStateNow = () => JSON.stringify({ create: createFormState() });
function saveUiState(keepalive = false) {
  clearTimeout(uiSaveTimer);
  if (uiRestoring) return;
  const body = uiStateNow();
  if (body === uiLastSaved) return;
  uiLastSaved = body;
  fetch("/api/ui-state", { method: "PUT", body, keepalive, headers: { "Content-Type": "application/json" } })
    .catch(() => { uiLastSaved = ""; });
}
function scheduleUiSave() {
  clearTimeout(uiSaveTimer);
  uiSaveTimer = setTimeout(saveUiState, 800);
}

async function restoreUiState() {
  try {
    const st = await api("/ui-state");
    if (st.create) applyRequestToForm(st.create);
  } catch { /* нет состояния — значения по умолчанию */ }
  uiRestoring = false;
  uiLastSaved = uiStateNow();
  for (const ev of ["input", "change", "click"]) $("#view-create").addEventListener(ev, scheduleUiSave);
  window.addEventListener("pagehide", () => saveUiState(true));
  document.addEventListener("visibilitychange", () => { if (document.hidden) saveUiState(true); });
}

/* ===================== «Настройки» ===================== */
const SETTING_FIELDS = {
  flash_engine: "#s-flashEngine", flash_loops: "#s-loops", offload: "#s-offload", audio_format: "#s-format", max_duration: "#s-maxdur",
};
const NUMBER_SETTINGS = new Set(["max_duration", "flash_loops"]);
const SETTING_CHECKS = { translate: "#s-translate", preload: "#s-preload" };

/* Форма «Создать» зависит от настроек: предел длительности, перевод описания */
function useSettings(settings) {
  S.settings = settings;
  $("#f-duration").max = settings.max_duration;
  fitForm();
}

async function loadSettingsView() {
  useSettings(await api("/settings"));
  for (const [k, sel] of Object.entries(SETTING_FIELDS)) $(sel).value = S.settings[k];
  for (const [k, sel] of Object.entries(SETTING_CHECKS)) $(sel).checked = !!S.settings[k];
  const info = await api("/info");
  S.engine = info.engine;
  renderHardware(info.hardware);
  renderEngineInfo();
}

function renderHardware(h) {
  const g = (h.gpus || [])[0];
  $("#hwInfo").innerHTML = `
    <dt>Процессор</dt><dd>${esc(h.cpu_name)} (${h.cores} ядер / ${h.threads} потоков)</dd>
    <dt>ОЗУ</dt><dd>${h.ram_gb} ГБ</dd>
    <dt>Видеокарта</dt><dd>${g ? `${esc(g.name)} · ${g.vram_gb} ГБ (свободно ${g.free_gb ?? "?"})` : "не найдена — нужна видеокарта NVIDIA с CUDA"}</dd>
    <dt>PyTorch</dt><dd>${esc(h.torch)}${h.cuda_version ? ` · CUDA ${esc(h.cuda_version)}` : ""}</dd>`;
}

function renderEngineInfo() {
  const e = S.engine;
  if (!e) return;
  const p = e.plan;
  const labels = { unloaded: "не загружена", loading: "загружается…", ready: "готова", error: "ошибка" };
  $("#engineInfo").innerHTML = `Состояние: <b>${esc(labels[e.state] || e.state)}</b>` +
    (p ? `<br>Движок <code>${p.flash_engine === "wsl" ? "WSL2" : "Windows"}</code> · языковая модель на <code>${p.backend === "vllm" ? "vLLM" : "CUDA Graphs"}</code>` +
      `<br>Проходов языковой модели <code>${esc(p.flash_loops)}</code> · экономия видеопамяти <code>${p.offload ? "да" : "нет"}</code>` : "") +
    (e.load_seconds ? `<br>Загрузка ${e.load_seconds} с${e.warmup_seconds ? `, прогрев ${e.warmup_seconds} с` : ""}` : "") +
    (p && p.flash_note ? `<br><span style="color:var(--bad)">WSL2 не запустилась, работает вариант для Windows. ${esc(p.flash_note)}</span>` : "") +
    (e.error ? `<br><span style="color:var(--bad)">${esc(e.error)}</span>` : "");
}

$("#settingsForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = $("#settingsMsg");
  const patch = {};
  for (const [k, sel] of Object.entries(SETTING_CHECKS)) patch[k] = $(sel).checked;
  for (const [k, sel] of Object.entries(SETTING_FIELDS)) patch[k] = NUMBER_SETTINGS.has(k) ? Number($(sel).value) : $(sel).value;
  try {
    useSettings(await api("/settings", { method: "PUT", body: patch }));
    msg.className = "form-msg ok"; msg.textContent = "Сохранено. Применится при следующей генерации.";
  } catch (err) { msg.className = "form-msg err"; msg.textContent = err.message; }
});

$("#loadBtn").addEventListener("click", async () => {
  try { await api("/engine/load", { method: "POST" }); } catch (err) { alert(err.message); }
  showView("create"); pollNow();
});
$("#unloadBtn").addEventListener("click", async () => {
  try { S.engine = await api("/engine/unload", { method: "POST" }); } catch (err) { alert(err.message); }
  renderEngineInfo(); renderEngineBadge();
});

/* ===================== старт ===================== */
(async function init() {
  [S.presets, S.settings] = await Promise.all([api("/presets"), api("/settings")]);
  initAdvControls();
  initCreate();
  initFolds();
  try { const f = await api("/folders"); S.folders = f.folders; fillFolderSelect(); } catch { /* ok */ }
  await restoreUiState();
  for (const ev of ["input", "change", "click"]) $("#view-create").addEventListener(ev, fitForm);   // событие всплывает сюда после обработчиков полей
  let view = "create";
  try { view = localStorage.getItem("view") || "create"; } catch { /* ok */ }
  showView($(`#view-${view}`) ? view : "create");
  poll();
})();
