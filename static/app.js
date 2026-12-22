"use strict";

const state = {
  filename: null,
  data: null,
  selectedId: null,
  view: "poem",
  checksOpen: false,
  checksError: "",
  sheetUrl: null,
  fatal: null,
};

const $ = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function sourceLabel(source) {
  switch (source) {
    case "sidecar": return "set for this poem";
    case "frontmatter": return "poem frontmatter";
    case "legacy": return "legacy meter field";
    case "default": return "default";
    default: return source || "";
  }
}

function apiUrl(suffix) {
  return "/api/poem/" + encodeURIComponent(state.filename) + suffix;
}

function currentFilename() {
  const match = window.location.pathname.match(/^\/poem\/(.+)$/);
  if (!match) return null;
  try {
    return decodeURIComponent(match[1]);
  } catch (err) {
    return null;
  }
}

function cloneSettings() {
  const s = state.data.settings;
  return {
    form: s.form,
    overrides: JSON.parse(JSON.stringify(s.overrides || {})),
    checks: Object.assign({}, s.checks),
    ignored_rules: [...s.ignored_rules],
    enabled_rules: [...s.enabled_rules],
    ignored_words: [...s.ignored_words],
    removed: [...s.removed],
  };
}

// ── override path helpers ──

function cleanupOverrides(obj) {
  if (typeof obj !== "object" || obj === null || Array.isArray(obj)) return;
  for (const key of Object.keys(obj)) {
    const value = obj[key];
    if (typeof value === "object" && value !== null && !Array.isArray(value)) {
      cleanupOverrides(value);
      if (Object.keys(value).length === 0) delete obj[key];
    }
  }
}

function setOverride(settings, path, value) {
  const parts = path.split(".");
  let obj = settings.overrides;
  for (let i = 0; i < parts.length - 1; i++) {
    const key = parts[i];
    if (typeof obj[key] !== "object" || obj[key] === null || Array.isArray(obj[key])) {
      obj[key] = {};
    }
    obj = obj[key];
  }
  obj[parts[parts.length - 1]] = value;
}

function deleteOverride(settings, path) {
  const parts = path.split(".");
  let obj = settings.overrides;
  for (let i = 0; i < parts.length - 1; i++) {
    const key = parts[i];
    if (typeof obj[key] !== "object" || obj[key] === null || Array.isArray(obj[key])) {
      return;
    }
    obj = obj[key];
  }
  delete obj[parts[parts.length - 1]];
  cleanupOverrides(settings.overrides);
}

function parseNumberList(text) {
  const trimmed = text.trim();
  if (!trimmed) return [];
  return trimmed.split(/[\s,]+/).filter(Boolean).map((tok) => Number(tok));
}

function parseNumber(text) {
  const trimmed = text.trim();
  return trimmed === "" ? 0 : Number(trimmed);
}

function parseSchemes(text) {
  return text.split(/[\s,]+/).filter(Boolean).map((tok) => tok.toUpperCase());
}

// ── server calls ──

async function loadState() {
  let resp;
  try {
    resp = await fetch(apiUrl(""));
  } catch (err) {
    state.fatal = { message: "Could not reach the server: " + err, showList: true };
    renderAll();
    return;
  }
  if (resp.status === 404) {
    state.fatal = { message: "This poem file could not be found.", showList: true };
    renderAll();
    return;
  }
  if (!resp.ok) {
    state.fatal = {
      message: "Could not load this poem (" + resp.status + ").",
      showList: true,
    };
    renderAll();
    return;
  }
  state.data = await resp.json();
  state.fatal = null;
  state.checksError = "";
  if (state.selectedId && !state.data.diagnostics.some((d) => d.id === state.selectedId)) {
    state.selectedId = null;
  }
  renderAll();
}

async function saveSettings(settings) {
  if (!state.data || state.data.read_only) return false;
  let resp;
  try {
    resp = await fetch(apiUrl("/settings"), {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(settings),
    });
  } catch (err) {
    state.checksError = "Could not reach the server: " + err;
    renderAll();
    return false;
  }
  let body = null;
  try {
    body = await resp.json();
  } catch (err) {
    body = null;
  }
  if (!resp.ok) {
    if (resp.status === 404) {
      state.fatal = { message: "This poem file could not be found.", showList: true };
      renderAll();
      return false;
    }
    state.checksError =
      body && body.detail ? String(body.detail) : "Request failed (" + resp.status + ").";
    if (resp.status === 409) {
      await loadState();
    } else {
      renderAll();
    }
    return false;
  }
  state.data = body;
  state.checksError = "";
  if (state.selectedId && !state.data.diagnostics.some((d) => d.id === state.selectedId)) {
    state.selectedId = null;
  }
  renderAll();
  if (state.view === "sheet") refreshSheet();
  return true;
}

// ── selection ──

function selectFinding(id, options) {
  state.selectedId = id;
  const reveal = Boolean(options && options.reveal);
  if (reveal && state.view === "sheet") {
    state.view = "poem";
    renderAll();
  } else {
    renderFindings();
    renderPoem();
    renderDetail();
  }
  if (!reveal) return;
  focusSelectedRow();
  revealFindingLine(id);
}

function focusSelectedRow() {
  const row = $("findings-list").querySelector(".finding-row.selected");
  if (row) row.focus({ preventScroll: true });
}

function poemLines() {
  const lines = [];
  for (const stanza of (state.data && state.data.poem.stanzas) || []) {
    for (const line of stanza.lines) lines.push(line);
  }
  return lines;
}

function lineElement(lineno) {
  for (const node of $("poem-body").querySelectorAll(".poem-line")) {
    if (node.dataset.lineno === String(lineno)) return node;
  }
  return null;
}

function findLineForDiagnostic(d) {
  const lines = poemLines();
  if (d.location) {
    const byLocation = lines.find((line) => line.location === d.location);
    if (byLocation) return byLocation;
  }
  const byNo = lines.find((line) => line.lineno === d.lineno);
  if (byNo) return byNo;
  for (const src of d.source || []) {
    if (!src.location) continue;
    const line = lines.find((item) => item.location === src.location);
    if (line) return line;
  }
  return null;
}

function scrollBehavior() {
  const reduce = Boolean(
    window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
  return reduce ? "auto" : "smooth";
}

function revealFindingLine(id) {
  if (!state.data) return;
  const d = state.data.diagnostics.find((item) => item.id === id);
  if (!d) return;
  const behavior = scrollBehavior();
  const target = findLineForDiagnostic(d);
  const lineEl = target ? lineElement(target.lineno) : null;
  if (!lineEl) {
    const view = $("poem-view");
    if (view) view.scrollIntoView({ block: "start", behavior });
    return;
  }
  lineEl.scrollIntoView({ block: "center", inline: "nearest", behavior });
  lineEl.classList.remove("line-flash");
  void lineEl.offsetWidth;
  lineEl.classList.add("line-flash");
  setTimeout(() => lineEl.classList.remove("line-flash"), 1600);
}

function selectLine(lineno) {
  if (!state.data) return;
  const line = poemLines().find((item) => item.lineno === lineno);
  const location = line ? line.location : null;
  const matches = state.data.diagnostics.filter(
    (d) =>
      d.lineno === lineno ||
      (d.source || []).some((src) => src.location === location)
  );
  if (!matches.length) return;
  const current = matches.findIndex((d) => d.id === state.selectedId);
  const next = matches[(current + 1) % matches.length];
  selectFinding(next.id);
}

function setView(view) {
  state.view = view;
  renderAll();
  if (view === "sheet") refreshSheet();
}

async function refreshSheet() {
  const frame = $("sheet-frame");
  const errorBox = $("sheet-error");
  errorBox.hidden = true;
  errorBox.textContent = "";
  const url = apiUrl("/sheet.pdf?t=" + Date.now());
  let resp;
  try {
    resp = await fetch(url);
  } catch (err) {
    errorBox.hidden = false;
    errorBox.textContent = "Could not load the sheet: " + err;
    return;
  }
  if (!resp.ok) {
    let detail = "Could not make the sheet (" + resp.status + ").";
    try {
      const body = await resp.json();
      if (body && body.detail) detail = String(body.detail);
    } catch (err) {
      // keep the generic message
    }
    errorBox.hidden = false;
    errorBox.textContent = detail;
    if (state.sheetUrl) {
      URL.revokeObjectURL(state.sheetUrl);
      state.sheetUrl = null;
    }
    frame.src = "about:blank";
    return;
  }
  const blob = await resp.blob();
  if (state.sheetUrl) URL.revokeObjectURL(state.sheetUrl);
  state.sheetUrl = URL.createObjectURL(blob);
  frame.src = state.sheetUrl;
}

// ── finding toggles ──

function toggleFinding(id, include) {
  const settings = cloneSettings();
  if (include) {
    settings.removed = settings.removed.filter((x) => x !== id);
  } else if (!settings.removed.includes(id)) {
    settings.removed.push(id);
  }
  saveSettings(settings);
}

function setRule(rule, on) {
  const settings = cloneSettings();
  if (on) {
    settings.ignored_rules = settings.ignored_rules.filter((x) => x !== rule.rule);
    if (rule.default_ignored && !settings.enabled_rules.includes(rule.rule)) {
      settings.enabled_rules.push(rule.rule);
    }
  } else {
    settings.enabled_rules = settings.enabled_rules.filter((x) => x !== rule.rule);
    if (!rule.default_ignored && !settings.ignored_rules.includes(rule.rule)) {
      settings.ignored_rules.push(rule.rule);
    }
  }
  saveSettings(settings);
}

// ── top level rendering ──

function renderAll() {
  if (state.fatal) {
    renderFatal();
    return;
  }
  const data = state.data;
  if (!data) return;
  $("topbar").hidden = false;
  $("layout").hidden = false;

  const notice = $("notice");
  if (data.sidecar_error) {
    notice.hidden = false;
    notice.textContent =
      "Settings are read-only. " + data.sidecar_error +
      ". Repair or remove " + data.sidecar_path + " before saving changes.";
  } else {
    notice.hidden = true;
    notice.textContent = "";
  }

  const formBanner = $("form-error-banner");
  if (data.form_error) {
    formBanner.hidden = false;
    formBanner.textContent =
      "The form could not be loaded: " + data.form_error +
      " Open Checks to choose a valid form.";
  } else {
    formBanner.hidden = true;
    formBanner.textContent = "";
  }

  const langNote = $("language-unavailable");
  if (data.language.status === "unavailable") {
    langNote.hidden = false;
    langNote.textContent =
      "Spelling and grammar checks are unavailable: " +
      (data.language.error || "LanguageTool failed") + ".";
  } else {
    langNote.hidden = true;
    langNote.textContent = "";
  }

  renderTopbar();
  renderView();
  renderPoem();
  renderNotes();
  renderFindings();
  renderDetail();
  renderSummary();
  renderChecks();
}

function renderFatal() {
  const notice = $("notice");
  notice.hidden = false;
  notice.textContent = "";
  notice.appendChild(el("span", null, state.fatal.message + " "));
  if (state.fatal.showList) {
    const link = el("a", null, "Back to the poem list");
    link.href = "/";
    notice.appendChild(link);
  }
  $("topbar").hidden = true;
  $("layout").hidden = true;
  $("checks-panel").hidden = true;
  $("checks-backdrop").hidden = true;
  $("form-error-banner").hidden = true;
}

function renderTopbar() {
  const data = state.data;
  $("poem-title").textContent = data.title || data.file;
  $("byline").textContent = data.author ? "by " + data.author : "";
  const badge = $("form-badge");
  badge.textContent = "";
  if (data.form) {
    badge.appendChild(el("span", "badge", data.form.title));
    badge.appendChild(el("span", "badge-sub", "(" + sourceLabel(data.form.source) + ")"));
  } else if (data.form_error) {
    badge.appendChild(el("span", "badge error", "Form error"));
  }
  const canSheet = Boolean(data.form) && !data.form_error && !data.sidecar_error;
  $("sheet-btn").disabled = !canSheet;
  $("sheet-btn").hidden = state.view === "sheet";
  $("poem-btn").hidden = state.view !== "sheet";
  $("download-link").href = apiUrl("/sheet.pdf?download=1");
}

function renderView() {
  $("poem-view").hidden = state.view !== "poem";
  $("sheet-view").hidden = state.view !== "sheet";
}

// ── poem pane ──

function renderLinePieces(line, selectedRanges, dropped) {
  const frag = document.createDocumentFragment();
  const ranges = selectedRanges || [];
  for (const piece of line.pieces) {
    const hasSource =
      piece.src_start !== null && piece.src_start !== undefined &&
      piece.src_end !== null && piece.src_end !== undefined;
    if (!hasSource) {
      frag.appendChild(el("span", piece.style === "bar" ? "piece bar" : "piece", piece.text));
      continue;
    }
    const a = piece.src_start;
    const b = piece.src_end;
    const bounds = new Set([a, b]);
    for (const [s, e] of ranges) {
      if (s > a && s < b) bounds.add(s);
      if (e > a && e < b) bounds.add(e);
    }
    for (const [s, e] of line.marks) {
      if (s > a && s < b) bounds.add(s);
      if (e > a && e < b) bounds.add(e);
    }
    const sorted = Array.from(bounds).sort((x, y) => x - y);
    for (let i = 0; i < sorted.length - 1; i++) {
      const u = sorted[i];
      const v = sorted[i + 1];
      if (v <= u) continue;
      const text = piece.text.slice(u - a, v - a);
      let cls = "piece";
      if (piece.style === "stress") cls += " stress";
      let markSev = null;
      for (const [s, e, sev] of line.marks) {
        if (s < v && e > u) {
          if (markSev !== "error") markSev = sev;
        }
      }
      if (markSev === "error") cls += " mark-error";
      else if (markSev === "warning") cls += " mark-warning";
      let hl = false;
      for (const [s, e] of ranges) {
        if (s < v && e > u) {
          hl = true;
          break;
        }
      }
      if (hl) cls += dropped ? " hl-dropped" : " hl-selected";
      frag.appendChild(el("span", cls, text));
    }
  }
  return frag;
}

function renderPoem() {
  const data = state.data;
  const structureBox = $("structure-block");
  structureBox.textContent = "";
  for (const ann of data.poem.structure || []) {
    const note = el("div", "structure-note sev-" + ann.severity);
    note.appendChild(el("span", "ann-label", ann.label));
    note.appendChild(el("span", "ann-text", ann.text));
    structureBox.appendChild(note);
  }

  const selected = data.diagnostics.find((d) => d.id === state.selectedId) || null;
  const selectedDropped = selected ? !selected.included : false;
  const rangesByLocation = {};
  if (selected) {
    for (const src of selected.source || []) {
      let ranges = src.spans || [];
      if (!ranges.length) {
        ranges = [[0, src.text.length]];
      }
      rangesByLocation[src.location] = ranges;
    }
  }

  const body = $("poem-body");
  body.textContent = "";
  for (const stanza of data.poem.stanzas || []) {
    const stanzaEl = el("div", "stanza");
    for (const line of stanza.lines) {
      const lineEl = el("div", "poem-line");
      lineEl.dataset.lineno = String(line.lineno);
      lineEl.addEventListener("click", () => selectLine(line.lineno));
      const content = el("div", "line-content");
      content.appendChild(
        renderLinePieces(
          line,
          rangesByLocation[line.location],
          selectedDropped
        )
      );
      lineEl.appendChild(content);
      if (line.annotations && line.annotations.length) {
        const annBox = el("div", "line-annotations");
        for (const ann of line.annotations) {
          const item = el("div", "annotation sev-" + ann.severity);
          item.appendChild(el("span", "ann-label", ann.label));
          item.appendChild(el("span", "ann-text", ann.text));
          annBox.appendChild(item);
        }
        lineEl.appendChild(annBox);
      }
      stanzaEl.appendChild(lineEl);
    }
    body.appendChild(stanzaEl);
  }
}

// ── findings pane ──

function renderFindings() {
  const data = state.data;
  const diags = data.diagnostics || [];
  const included = diags.filter((d) => d.included).length;
  $("findings-count").textContent = diags.length
    ? included + " of " + diags.length + " included"
    : "";
  const list = $("findings-list");
  const listScroll = list.scrollTop;
  list.textContent = "";
  if (!diags.length) {
    list.appendChild(el("p", "empty", "No findings."));
    return;
  }
  const editable = !(data.read_only || data.form_error);
  for (const d of diags) {
    const classes = ["finding-row", "sev-" + d.severity];
    if (!d.included) classes.push("dropped");
    if (d.id === state.selectedId) classes.push("selected");
    const row = el("div", classes.join(" "));
    row.tabIndex = 0;
    row.addEventListener("click", () => selectFinding(d.id, { reveal: true }));
    row.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        selectFinding(d.id, { reveal: true });
      }
    });
    const toggle = el("input", "finding-toggle");
    toggle.type = "checkbox";
    toggle.checked = d.included;
    toggle.disabled = !editable;
    toggle.setAttribute("aria-label", d.included ? "Drop finding" : "Restore finding");
    toggle.addEventListener("click", (ev) => ev.stopPropagation());
    toggle.addEventListener("change", (ev) => {
      ev.stopPropagation();
      toggleFinding(d.id, toggle.checked);
    });
    row.appendChild(toggle);
    row.appendChild(el(
      "span",
      "sev-badge " + d.severity,
      d.severity === "error" ? "ERROR" : "WARN"
    ));
    row.appendChild(el("span", "finding-label", d.label));
    row.appendChild(el("span", "finding-location", d.location));
    row.appendChild(el("span", "finding-text", d.text));
    if (!d.included) row.appendChild(el("span", "dropped-tag", "Dropped"));
    list.appendChild(row);
  }
  list.scrollTop = listScroll;
}

function renderDetail() {
  const box = $("finding-detail");
  const data = state.data;
  const d = data.diagnostics.find((item) => item.id === state.selectedId);
  box.textContent = "";
  if (!d) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const head = el("div", "detail-head");
  head.appendChild(el(
    "span",
    "sev-badge " + d.severity,
    d.severity === "error" ? "ERROR" : "WARN"
  ));
  head.appendChild(el("strong", null, d.label));
  head.appendChild(el("span", "finding-location", d.location));
  box.appendChild(head);
  if (d.rule) box.appendChild(el("div", "detail-rule", "Rule: " + d.rule));
  box.appendChild(el("p", "detail-text", d.text));
  if (d.hint) box.appendChild(el("p", "detail-hint", "Try: " + d.hint));
  for (const src of d.source || []) {
    const lineBox = el("div", "detail-source");
    lineBox.appendChild(el("span", "detail-source-location", src.location + ": "));
    let last = 0;
    const spans = (src.spans || []).slice().sort((a, b) => a[0] - b[0]);
    for (const [start, end] of spans) {
      const s = Math.max(last, Math.min(start, src.text.length));
      const e = Math.max(s, Math.min(end, src.text.length));
      if (s > last) lineBox.appendChild(el("span", null, src.text.slice(last, s)));
      if (e > s) lineBox.appendChild(el("mark", "source-mark", src.text.slice(s, e)));
      last = Math.max(last, e);
    }
    if (last < src.text.length) lineBox.appendChild(el("span", null, src.text.slice(last)));
    box.appendChild(lineBox);
  }
  if (!d.included) box.appendChild(el("p", "detail-dropped", "Dropped as a false positive."));
  const button = el(
    "button",
    "secondary small",
    d.included ? "Drop finding" : "Restore finding"
  );
  button.type = "button";
  button.disabled = !!(data.read_only || data.form_error);
  button.addEventListener("click", () => toggleFinding(d.id, !d.included));
  box.appendChild(button);
}

function renderNotes() {
  const box = $("poem-notes");
  box.textContent = "";
  const notes = state.data.notes || [];
  box.hidden = notes.length === 0;
  for (const note of notes) {
    box.appendChild(el("div", "poem-note", "Note: " + note));
  }
}

function renderSummary() {
  const box = $("summary-rows");
  box.textContent = "";
  for (const row of state.data.summary || []) {
    const item = el("div", "summary-row");
    item.appendChild(el("span", "summary-label", row.label));
    item.appendChild(el("span", "summary-text", row.text));
    box.appendChild(item);
  }
}

// ── checks panel ──

function renderChecks() {
  $("checks-panel").hidden = !state.checksOpen;
  $("checks-backdrop").hidden = !state.checksOpen;
  if (!state.checksOpen || !state.data) return;
  const data = state.data;
  $("checks-error").hidden = !state.checksError;
  $("checks-error").textContent = state.checksError || "";
  renderFormControls();
  renderOverrideControls();
  renderCheckToggles();
  renderRules();
  renderWords();
  $("overrides-reset-all").disabled = !!data.read_only;
}

function renderFormControls() {
  const data = state.data;
  const select = $("form-select");
  select.textContent = "";
  const inherited = data.inherited_form || {};
  const inheritedOpt = el("option");
  inheritedOpt.value = "";
  const inheritedTitle = inherited.title || inherited.name || inherited.spec || "default";
  inheritedOpt.textContent =
    "Inherit: " + inheritedTitle + " (" + sourceLabel(inherited.source) + ")";
  select.appendChild(inheritedOpt);
  const seen = new Set();
  for (const template of data.templates || []) {
    if (seen.has(template.name)) continue;
    seen.add(template.name);
    const opt = el("option");
    opt.value = template.name;
    opt.textContent = template.title + " (" + template.name + ")";
    select.appendChild(opt);
  }
  const pinned = data.settings.form;
  if (pinned && !seen.has(pinned)) {
    const opt = el("option");
    opt.value = pinned;
    opt.textContent = pinned + " (set for this poem)";
    select.appendChild(opt);
  }
  select.value = pinned || "";
  select.disabled = !!data.read_only;
  select.onchange = () => {
    const settings = cloneSettings();
    settings.form = select.value === "" ? null : select.value;
    saveSettings(settings);
  };

  const descBox = $("form-description");
  descBox.textContent = "";
  if (data.form) {
    descBox.appendChild(el(
      "div",
      "form-title",
      data.form.title + " — " + sourceLabel(data.form.source)
    ));
    if (data.form.description) {
      descBox.appendChild(el("div", "form-desc", data.form.description));
    }
  } else if (data.form_error) {
    descBox.appendChild(el("div", "inline-error", data.form_error));
  }
}

function getOverrideSource(path) {
  const sources = state.data.effective.override_sources || {};
  const parts = path.split(".");
  let cur = sources;
  for (const part of parts) {
    if (cur && typeof cur === "object" && part in cur) cur = cur[part];
    else return null;
  }
  return typeof cur === "string" ? cur : null;
}

function addSourceAndReset(top, path, disabled) {
  const source = getOverrideSource(path);
  if (source) {
    top.appendChild(el(
      "span",
      "source-badge",
      source === "sidecar" ? "set for this poem" : "from poem frontmatter"
    ));
  }
  if (source === "sidecar") {
    const reset = el("button", "secondary small", "Reset");
    reset.type = "button";
    reset.disabled = disabled;
    reset.addEventListener("click", () => {
      const settings = cloneSettings();
      deleteOverride(settings, path);
      saveSettings(settings);
    });
    top.appendChild(reset);
  }
}

function formValue(path) {
  const data = state.data;
  if (data.form) {
    const fields = data.form.fields;
    const map = {
      "meter.syllables": fields.meter.syllables,
      "meter.slack": fields.meter.slack,
      "meter.tolerance": fields.meter.tolerance,
      "meter.beats": fields.meter.beats,
      "meter.beat_tolerance": fields.meter.beat_tolerance,
      "meter.iambic": fields.meter.iambic,
      "meter.short_line.every": fields.meter.short_line.every,
      "meter.short_line.syllables": fields.meter.short_line.syllables,
      "rhyme.schemes": fields.rhyme.schemes,
    };
    if (path in map) return map[path];
  }
  const overrides = data.effective.overrides || {};
  const parts = path.split(".");
  let cur = overrides;
  for (const part of parts) {
    if (cur && typeof cur === "object" && part in cur) cur = cur[part];
    else return undefined;
  }
  return cur;
}

function renderStanzaControls(box, disabled) {
  const data = state.data;
  const sizes = new Map();
  if (data.form) {
    for (const stanza of data.form.fields.stanza) {
      sizes.set(String(stanza.size), { min: stanza.min, max: stanza.max });
    }
  }
  const overrideStanza = (data.effective.overrides || {}).stanza;
  if (overrideStanza && typeof overrideStanza === "object") {
    for (const key of Object.keys(overrideStanza)) {
      if (sizes.has(key)) continue;
      const value = overrideStanza[key];
      let min = 0;
      let max = 0;
      if (Array.isArray(value) && value.length === 2) {
        min = Number(value[0]);
        max = Number(value[1]);
      } else if (typeof value === "number") {
        min = value;
        max = value;
      }
      sizes.set(key, { min, max });
    }
  }
  if (!sizes.size) return;
  box.appendChild(el("div", "control-group-title", "Stanza count ranges"));
  const sorted = Array.from(sizes.keys()).sort((a, b) => Number(a) - Number(b));
  for (const key of sorted) {
    const current = sizes.get(key);
    const path = "stanza." + key;
    const wrap = el("div", "control");
    const top = el("div", "control-head");
    top.appendChild(el("label", "control-label", "Stanza length " + key + ": min / max"));
    addSourceAndReset(top, path, disabled);
    wrap.appendChild(top);
    const inputs = el("div", "control-inputs");
    const minInput = el("input", "num");
    minInput.type = "number";
    minInput.min = "0";
    minInput.step = "1";
    minInput.value = String(current.min);
    const maxInput = el("input", "num");
    maxInput.type = "number";
    maxInput.min = "0";
    maxInput.step = "1";
    maxInput.value = String(current.max);
    minInput.disabled = disabled;
    maxInput.disabled = disabled;
    const commit = () => {
      const settings = cloneSettings();
      const lo = parseNumber(minInput.value);
      const hi = parseNumber(maxInput.value);
      setOverride(settings, path, [lo, hi]);
      saveSettings(settings);
    };
    minInput.addEventListener("change", commit);
    maxInput.addEventListener("change", commit);
    inputs.append(minInput, el("span", "range-sep", "to"), maxInput);
    wrap.appendChild(inputs);
    box.appendChild(wrap);
  }
}

const FIELD_CONTROLS = {
  "meter.syllables": { label: "Syllable targets", kind: "numbers", hint: "comma-separated, e.g. 8, 6" },
  "meter.slack": { label: "Slack", kind: "number" },
  "meter.tolerance": { label: "Tolerance", kind: "number" },
  "meter.beats": { label: "Beat targets", kind: "numbers", hint: "comma-separated, e.g. 3, 3, 2, 2, 3" },
  "meter.beat_tolerance": { label: "Beat tolerance", kind: "number" },
  "meter.iambic": { label: "Iambic meter", kind: "bool" },
  "meter.short_line.every": { label: "Short line every N lines", kind: "number" },
  "meter.short_line.syllables": { label: "Short line syllables", kind: "numbers", hint: "comma-separated, e.g. 4, 5" },
  "rhyme.schemes": { label: "Rhyme schemes", kind: "schemes", hint: "comma-separated, e.g. ABAB, ABCB" },
};

function renderOverrideControls() {
  const box = $("overrides-controls");
  box.textContent = "";
  const data = state.data;
  const disabled = !!data.read_only;
  const paths = data.control_fields || [];
  if (!paths.length) {
    box.appendChild(el("p", "muted", "No override controls."));
    return;
  }
  for (const path of paths) {
    if (path === "stanza") {
      renderStanzaControls(box, disabled);
      continue;
    }
    const spec = FIELD_CONTROLS[path];
    if (!spec) continue;
    const value = formValue(path);
    const wrap = el("div", "control");
    const top = el("div", "control-head");
    top.appendChild(el("label", "control-label", spec.label));
    addSourceAndReset(top, path, disabled);
    wrap.appendChild(top);
    let input;
    if (spec.kind === "bool") {
      input = el("input");
      input.type = "checkbox";
      input.checked = Boolean(value);
    } else if (spec.kind === "number") {
      input = el("input", "num");
      input.type = "number";
      input.min = "0";
      input.step = "1";
      input.value = value === undefined || value === null ? "" : String(value);
    } else if (spec.kind === "numbers") {
      input = el("input", "text");
      input.type = "text";
      input.value = Array.isArray(value) ? value.join(", ") : "";
    } else {
      input = el("input", "text");
      input.type = "text";
      input.value = Array.isArray(value) ? value.join(", ") : "";
    }
    input.disabled = disabled;
    input.addEventListener("change", () => {
      const settings = cloneSettings();
      let parsed;
      if (spec.kind === "bool") parsed = input.checked;
      else if (spec.kind === "number") parsed = parseNumber(input.value);
      else if (spec.kind === "numbers") parsed = parseNumberList(input.value);
      else parsed = parseSchemes(input.value);
      setOverride(settings, path, parsed);
      saveSettings(settings);
    });
    wrap.appendChild(input);
    if (spec.hint) wrap.appendChild(el("div", "control-hint", spec.hint));
    box.appendChild(wrap);
  }
}

function renderCheckToggles() {
  const box = $("check-toggles");
  box.textContent = "";
  const data = state.data;
  const labels = {
    length: "Length (stanza shape)",
    meter: "Meter",
    rhyme: "Rhyme",
    spelling: "Spelling and elision",
    grammar: "Grammar",
  };
  for (const key of ["length", "meter", "rhyme", "spelling", "grammar"]) {
    const row = el("label", "check-row");
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = data.settings.checks[key] !== false;
    cb.disabled = !!data.read_only;
    cb.addEventListener("change", () => {
      const settings = cloneSettings();
      settings.checks[key] = cb.checked;
      saveSettings(settings);
    });
    row.appendChild(cb);
    row.appendChild(el("span", null, labels[key]));
    box.appendChild(row);
  }
}

function renderRules() {
  const list = $("rules-list");
  const note = $("language-note");
  list.textContent = "";
  note.textContent = "";
  const data = state.data;
  const unavailable = data.language.status === "unavailable";
  if (unavailable) {
    note.appendChild(el(
      "p",
      "inline-error",
      "Spelling and grammar checks are unavailable: " +
      (data.language.error || "LanguageTool failed")
    ));
  }
  const disabled = unavailable || !!data.read_only;
  list.classList.toggle("disabled-section", disabled);
  if (!data.rules.length) {
    let message = "No rule findings.";
    if (unavailable) message = "Rules unavailable.";
    else if (!data.form) message = "Rules are not available until the form loads.";
    list.appendChild(el("p", "muted", message));
    return;
  }
  for (const rule of data.rules) {
    const row = el("div", "rule-row" + (rule.check_off ? " muted" : ""));
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = !rule.ignored;
    cb.disabled = disabled;
    cb.addEventListener("change", () => setRule(rule, cb.checked));
    row.appendChild(cb);
    row.appendChild(el("span", "rule-id", rule.rule));
    row.appendChild(el("span", "rule-count", String(rule.count)));
    if (rule.default_ignored) row.appendChild(el("span", "tag", "ignored by default"));
    if (rule.check_off) row.appendChild(el("span", "tag", "check is off"));
    list.appendChild(row);
  }
}

function renderWords() {
  const data = state.data;
  const unavailable = data.language.status === "unavailable";
  const disabled = unavailable || !!data.read_only;
  const extraBox = $("words-extra");
  extraBox.textContent = "";
  extraBox.classList.toggle("disabled-section", disabled);
  if (!data.words.extra.length) {
    extraBox.appendChild(el("p", "muted", "No extra ignored words."));
  }
  for (const word of data.words.extra) {
    const row = el("div", "word-row");
    row.appendChild(el("span", "word", word));
    const button = el("button", "secondary small", "Remove");
    button.type = "button";
    button.disabled = disabled;
    button.addEventListener("click", () => {
      const settings = cloneSettings();
      settings.ignored_words = settings.ignored_words.filter((w) => w !== word);
      saveSettings(settings);
    });
    row.appendChild(button);
    extraBox.appendChild(row);
  }
  $("add-word-input").disabled = disabled;
  $("add-word-button").disabled = disabled;
  const defaults = $("default-words-list");
  defaults.textContent = "";
  for (const word of data.words.default) {
    defaults.appendChild(el("span", "word-chip", word));
  }
}

// ── events / init ──

function bindStaticEvents() {
  $("checks-btn").addEventListener("click", () => {
    state.checksOpen = true;
    renderAll();
  });
  $("checks-close").addEventListener("click", () => {
    state.checksOpen = false;
    renderAll();
  });
  $("checks-backdrop").addEventListener("click", () => {
    state.checksOpen = false;
    renderAll();
  });
  $("sheet-btn").addEventListener("click", () => setView("sheet"));
  $("poem-btn").addEventListener("click", () => setView("poem"));
  $("overrides-reset-all").addEventListener("click", () => {
    if (!state.data || state.data.read_only) return;
    const settings = cloneSettings();
    settings.overrides = {};
    saveSettings(settings);
  });
  $("add-word-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    if (!state.data || state.data.read_only) return;
    const input = $("add-word-input");
    const word = input.value.trim().toLowerCase();
    if (!word) return;
    const defaults = (state.data.words && state.data.words.default) || [];
    if (state.data.settings.ignored_words.includes(word) || defaults.includes(word)) {
      input.value = "";
      return;
    }
    const settings = cloneSettings();
    settings.ignored_words.push(word);
    saveSettings(settings).then((ok) => {
      if (ok) input.value = "";
    });
  });
}

function init() {
  state.filename = currentFilename();
  bindStaticEvents();
  if (!state.filename) {
    state.fatal = { message: "No poem was named in the address.", showList: true };
    renderAll();
    return;
  }
  loadState();
}

window.addEventListener("DOMContentLoaded", init);
