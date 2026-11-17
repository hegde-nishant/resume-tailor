const $ = (id) => document.getElementById(id);
let api = null;
let resumePath = "";
let current = null;      // current session object
let edits = {};          // bullet id -> {use_original, include}
let headDirty = false;

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const mdBold = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, '<b class="hl">$1</b>');
const fmtDate = (iso) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

function show(view) {
  for (const v of ["new", "session", "settings"]) $("view-" + v).classList.toggle("hidden", v !== view);
  if (view !== "session") highlightHistory(null);
}

function banner(el, kind, text) {
  el.className = "banner " + kind;
  el.textContent = text;
  el.classList.toggle("hidden", !text);
}

window.onProgress = (msg) => { $("progress").textContent = msg; };

// ------------------------------------------------------------------ history
async function refreshHistory() {
  const sessions = await api.list_sessions();
  const ul = $("history");
  ul.innerHTML = "";
  if (!sessions.length) {
    ul.innerHTML = '<li class="empty">No applications yet.</li>';
    return;
  }
  for (const s of sessions) {
    const li = document.createElement("li");
    li.dataset.id = s.id;
    li.innerHTML = `<div class="h-co">${esc(s.company || "Unknown company")}</div>
      <div class="h-role">${esc(s.role || "")}</div><div class="h-date">${esc(fmtDate(s.created_at))}</div>`;
    li.onclick = () => openSession(s.id);
    ul.appendChild(li);
  }
  if (current) highlightHistory(current.id);
}

function highlightHistory(id) {
  for (const li of $("history").children) li.classList.toggle("active", li.dataset.id === id);
}

// ------------------------------------------------------------------ new application
function resetNew() {
  $("jd").value = ""; $("company").value = ""; $("role").value = ""; $("url").value = "";
  $("progress").textContent = "";
  banner($("new-error"), "error", "");
  // a new session does not carry over the previous resume file either
  resumePath = ""; $("resume-name").textContent = "No file chosen";
  current = null;
  show("new");
}

async function pickResume() {
  const r = await api.pick_resume();
  if (r) { resumePath = r.path; $("resume-name").textContent = r.name; }
}

async function runTailor() {
  const btn = $("btn-tailor");
  banner($("new-error"), "error", "");
  btn.disabled = true; $("btn-pick").disabled = true;
  $("progress").textContent = "Starting…";
  try {
    const r = await api.tailor({
      jd_text: $("jd").value, company: $("company").value, role: $("role").value,
      url: $("url").value, resume_path: resumePath,
    });
    if (!r.ok) { banner($("new-error"), "error", r.error); $("progress").textContent = ""; return; }
    $("progress").textContent = "";
    await refreshHistory();
    await openSession(r.id);
    $("jd").value = ""; $("company").value = ""; $("role").value = ""; $("url").value = "";
    resumePath = ""; $("resume-name").textContent = "No file chosen";
  } catch (e) {
    banner($("new-error"), "error", "Unexpected error: " + e);
    $("progress").textContent = "";
  } finally {
    btn.disabled = false; $("btn-pick").disabled = false;
  }
}

// ------------------------------------------------------------------ session view
async function openSession(id) {
  await flushEmailSave();
  const s = await api.get_session(id);
  if (!s) { await refreshHistory(); resetNew(); return; }
  renderSession(s);
  show("session");
  highlightHistory(id);
  document.querySelector("main").scrollTo(0, 0);
}

function renderSession(s) {
  current = s; edits = {}; headDirty = false;
  $("s-company").value = s.company; $("s-role").value = s.role;
  const link = s.url ? ` · <a href="#" id="s-link">${esc(s.url)}</a>` : "";
  $("s-meta").innerHTML = `Created ${esc(fmtDate(s.created_at))} · Files: ${esc(s.pdf_name || "")}, ${esc(s.docx_name || "")}${link}`;
  if (s.url) $("s-link").onclick = (e) => { e.preventDefault(); api.open_path(s.url.startsWith("http") ? s.url : "https://" + s.url); };
  $("s-preview").src = s.preview || "";
  $("s-delete").textContent = "Delete session";
  $("s-delete").dataset.armed = "";

  const r = s.result;
  const msgs = [];
  if (!r.fits_one_page) msgs.push("Could not fit on one page even after dropping optional bullets. Exclude more bullets and re-export.");
  if ((r.warnings || []).length) msgs.push("Parsing notes: " + r.warnings.join(" "));
  banner($("s-banner"), msgs.length ? "warn" : "ok", msgs.join(" ") || "Exported. Review the changes on the right; anything you undo is applied when you re-export.");

  renderChanges();
  const so = r.resume.skills_original || r.resume.skills;
  $("s-skills").innerHTML = r.resume.skills.map((c) => {
    const before = so.find((x) => x.category === c.category);
    const changed = before && before.items.join("|") !== c.items.join("|");
    return `<div><b>${esc(c.category)}:</b> ${esc(c.items.join(", "))}${changed ? ' <span class="badge rephrased">reordered</span>' : ""}</div>`;
  }).join("");
  $("s-jd").textContent = s.jd_text;
  renderEmails(r.emails || {});
  $("s-keywords").innerHTML = (r.jd_keywords || []).map((k) => `<span class="kw">${esc(k)}</span>`).join(" ");
  updateReexport();
}

function bulletState(b) {
  const e = edits[b.id] || {};
  return {
    use_original: e.use_original ?? b.use_original,
    include: e.hasOwnProperty("include") ? e.include : b.include,
  };
}

function renderChanges() {
  const resume = current.result.resume;
  const box = $("s-changes");
  box.innerHTML = "";
  for (const section of ["experience", "projects"]) {
    for (const entry of resume[section]) {
      const h = document.createElement("div");
      h.className = "entry";
      h.innerHTML = `${esc(entry.title)} <span>· ${esc(entry.organization)}</span>`;
      box.appendChild(h);
      for (const b of entry.bullets) box.appendChild(bulletCard(b));
    }
  }
}

function bulletCard(b) {
  const st = bulletState(b);
  const changedByUser = !!edits[b.id];
  const div = document.createElement("div");
  div.className = "bullet" + (b.dropped ? " is-dropped" : "");
  const usingOriginal = b.status === "reverted" || st.use_original;
  const shown = usingOriginal ? b.original_bold : b.tailored;
  const badges = [];
  badges.push(`<span class="badge ${b.status}">${{ rephrased: "Rephrased", unchanged: "Unchanged", reverted: "Reverted", added: "New point", rejected: "New point rejected" }[b.status]}</span>`);
  if (b.status === "rephrased" && b.use_original) badges.push('<span class="badge unchanged">Using original</span>');
  if (b.removed) badges.push('<span class="badge dropped">Removed for a new point</span>');
  else if (b.dropped && b.status !== "rejected") badges.push('<span class="badge dropped">Dropped</span>');
  if (changedByUser) badges.push('<span class="badge edited">Pending re-export</span>');

  let html = `<div>${badges.join("")} <span class="rel">relevance ${b.relevance}/10</span></div>
    <div class="txt">${mdBold(shown)}</div>`;
  if (b.status === "rephrased" && !usingOriginal) html += `<div class="orig"><b>Original:</b> ${esc(b.original)}</div>`;
  if (b.status === "rephrased" && usingOriginal) html += `<div class="orig"><b>Suggested rephrase:</b> ${mdBold(b.tailored)}</div>`;
  if (b.status === "reverted") html += `<div class="orig"><b>Rejected rephrase:</b> ${mdBold(b.tailored)}</div><div class="problem">Fact-check: ${esc(b.problem)}</div>`;
  if (b.status === "added" || b.status === "rejected") html += `<div class="orig"><b>Based on:</b> ${esc(b.evidence || "")}</div>`;
  if (b.status === "rejected") html += `<div class="problem">Fact-check: ${esc(b.problem)} Not used; the bullet it would have replaced was kept.</div>`;

  const inc = st.include === true ? "yes" : st.include === false ? "no" : "auto";
  html += `<div class="ctrls">
      ${b.status === "rephrased" ? `<label><input type="checkbox" class="use-orig" ${st.use_original ? "checked" : ""}> Use original wording</label>` : ""}
      <label>Include: <select class="inc">
        <option value="auto" ${inc === "auto" ? "selected" : ""}>${b.removed || b.status === "rejected" ? "Auto (left out)" : "Auto (drop if needed for 1 page)"}</option>
        <option value="yes" ${inc === "yes" ? "selected" : ""}>Always include</option>
        <option value="no" ${inc === "no" ? "selected" : ""}>Exclude</option>
      </select></label></div>`;
  div.innerHTML = html;

  const setEdit = (patch) => {
    const merged = { ...bulletState(b), ...patch };
    if (merged.use_original === b.use_original && merged.include === b.include) delete edits[b.id];
    else edits[b.id] = merged;
    div.replaceWith(bulletCard(b));
    updateReexport();
  };
  const cb = div.querySelector(".use-orig");
  if (cb) cb.onchange = () => setEdit({ use_original: cb.checked });
  const sel = div.querySelector(".inc");
  sel.onchange = () => setEdit({ include: { auto: null, yes: true, no: false }[sel.value] });
  return div;
}

function updateReexport() {
  const n = Object.keys(edits).length;
  const dirty = n > 0 || headDirty;
  $("s-reexport").disabled = !dirty;
  $("s-reexport").textContent = dirty ? `Re-export with my edits${n ? ` (${n})` : ""}` : "Re-export with my edits";
}

async function reexport() {
  const btn = $("s-reexport");
  btn.disabled = true; btn.textContent = "Exporting…";
  const r = await api.apply_changes(current.id, {
    company: $("s-company").value, role: $("s-role").value, bullets: edits,
  });
  if (!r.ok) { banner($("s-banner"), "error", r.error); updateReexport(); return; }
  renderSession(r.session);
  await refreshHistory();
}

async function deleteSession() {
  const btn = $("s-delete");
  if (!btn.dataset.armed) {
    btn.dataset.armed = "1";
    btn.textContent = "Click again to delete";
    setTimeout(() => { if (btn.dataset.armed) { btn.dataset.armed = ""; btn.textContent = "Delete session"; } }, 4000);
    return;
  }
  await api.delete_session(current.id);
  current = null;
  await refreshHistory();
  resetNew();
}

async function saveCopy(kind) {
  const r = await api.save_copy(current.id, kind);
  if (r.ok && r.saved) banner($("s-banner"), "ok", "Saved to " + r.saved);
}

// ------------------------------------------------------------------ emails
const emailBox = (kind) => document.querySelector(`.email-box[data-kind=${kind}]`);
let emailSaveTimer = null;

function renderEmails(em) {
  $("e-recipient").value = em.recipient || "";
  $("e-notes").value = em.notes || "";
  banner($("e-error"), "error", "");
  for (const kind of ["initial", "followup"]) {
    const box = emailBox(kind), d = em[kind];
    box.querySelector(".e-body").classList.toggle("hidden", !d);
    box.querySelector(".e-gen").textContent = d ? "Regenerate" : "Generate";
    box.querySelector(".e-status").textContent = "";
    if (d) {
      box.querySelector(".e-subject").value = d.subject;
      box.querySelector(".e-text").value = d.body;
      banner(box.querySelector(".e-warn"), "warn", d.warning || "");
    }
  }
  const fu = emailBox("followup").querySelector(".e-gen");
  fu.disabled = !em.initial;
  fu.title = em.initial ? "" : "Generate the post-application email first";
}

async function generateEmail(kind) {
  const box = emailBox(kind), btn = box.querySelector(".e-gen");
  const d = (current.result.emails || {})[kind];
  if (d && !btn.dataset.armed) {   // regenerating replaces any edits: confirm with a second click
    btn.dataset.armed = "1"; btn.textContent = "Click again to replace";
    setTimeout(() => { if (btn.dataset.armed) { btn.dataset.armed = ""; btn.textContent = "Regenerate"; } }, 4000);
    return;
  }
  btn.dataset.armed = "";
  await flushEmailSave();
  for (const b of document.querySelectorAll(".e-gen")) b.disabled = true;
  btn.textContent = "Writing…";
  banner($("e-error"), "error", "");
  const r = await api.generate_email(current.id, kind, $("e-recipient").value, $("e-notes").value);
  if (r.ok) {
    current.result.emails = r.emails;
    renderEmails(r.emails);
  } else {
    banner($("e-error"), "error", r.error);
    renderEmails(current.result.emails || {});
  }
  for (const b of document.querySelectorAll(".e-gen")) b.disabled = false;
  if (!(current.result.emails || {}).initial) emailBox("followup").querySelector(".e-gen").disabled = true;
}

let pendingSave = null;

function queueEmailSave(kind) {
  // Snapshot now (session id + values), so switching sessions before the save fires can't misdirect it.
  const em = current.result.emails = current.result.emails || {};
  em.recipient = $("e-recipient").value; em.notes = $("e-notes").value;
  let subject = "", body = "";
  if (kind && em[kind]) {
    const box = emailBox(kind);
    subject = em[kind].subject = box.querySelector(".e-subject").value;
    body = em[kind].body = box.querySelector(".e-text").value;
  }
  if (pendingSave && (pendingSave.sid !== current.id || pendingSave.kind !== kind)) flushEmailSave();
  pendingSave = { sid: current.id, kind, subject, body, recipient: em.recipient, notes: em.notes };
  clearTimeout(emailSaveTimer);
  emailSaveTimer = setTimeout(flushEmailSave, 600);
}

async function flushEmailSave() {
  clearTimeout(emailSaveTimer);
  const p = pendingSave;
  pendingSave = null;
  if (!p) return;
  await api.save_email(p.sid, p.kind || "", p.subject, p.body, p.recipient, p.notes);
  if (p.kind && current && current.id === p.sid) emailBox(p.kind).querySelector(".e-status").textContent = "Saved";
}

async function copyEmail(kind, what) {
  const box = emailBox(kind);
  const text = what === "subject" ? box.querySelector(".e-subject").value : box.querySelector(".e-text").value;
  await api.copy_text(text);
  box.querySelector(".e-status").textContent = what === "subject" ? "Subject copied" : "Email copied";
}

function initEmails() {
  for (const kind of ["initial", "followup"]) {
    const box = emailBox(kind);
    box.querySelector(".e-gen").onclick = () => generateEmail(kind);
    box.querySelector(".e-copy").onclick = () => copyEmail(kind, "body");
    box.querySelector(".e-copy-subj").onclick = () => copyEmail(kind, "subject");
    for (const sel of [".e-subject", ".e-text"]) box.querySelector(sel).oninput = () => {
      box.querySelector(".e-status").textContent = "Editing…";
      queueEmailSave(kind);
    };
  }
  for (const id of ["e-recipient", "e-notes"]) $(id).oninput = () => queueEmailSave(null);
}

// ------------------------------------------------------------------ settings
function renderSettings(st) {
  for (const r of document.querySelectorAll("input[name=engine]")) r.checked = r.value === st.engine;
  $("cli-status").textContent = st.cli_path ? `Claude Code found at ${st.cli_path}` : "Claude Code not found. Install it from claude.com/claude-code, then run `claude` once in Terminal to log in.";
  $("api-key-box").classList.toggle("hidden", st.engine !== "api");
  $("key-status").textContent = st.has_key ? "(saved)" : "(not set)";
  $("model-name").textContent = st.model;
  $("data-dir").textContent = st.data_dir;
}

async function openSettings() {
  renderSettings(await api.get_state());
  $("api-key").value = "";
  banner($("settings-msg"), "ok", "");
  show("settings");
}

async function setEngine(engine) {
  const r = await api.set_engine(engine);
  if (r.ok) renderSettings(r.state);
  banner($("settings-msg"), "ok", "");
  refreshKeyWarning();
}

async function testEngine() {
  const btn = $("btn-test-engine");
  btn.disabled = true; btn.textContent = "Testing…";
  const r = await api.test_engine();
  btn.disabled = false; btn.textContent = "Test connection";
  banner($("settings-msg"), r.ok ? "ok" : "error", r.ok ? "Connected. Claude responded successfully." : r.error);
}

async function saveKey() {
  const btn = $("btn-save-key");
  btn.disabled = true; btn.textContent = "Testing…";
  const r = await api.save_api_key($("api-key").value);
  btn.disabled = false; btn.textContent = "Test & save";
  if (r.ok) { banner($("settings-msg"), "ok", "Key verified and saved."); $("api-key").value = ""; $("key-status").textContent = "(saved)"; }
  else banner($("settings-msg"), "error", r.error);
  refreshKeyWarning();
}

async function clearKey() {
  await api.clear_api_key();
  $("key-status").textContent = "(not set)";
  banner($("settings-msg"), "ok", "Key removed.");
  refreshKeyWarning();
}

async function refreshKeyWarning() {
  const st = await api.get_state();
  $("key-warning-text").textContent = st.engine_problem;
  $("key-warning").classList.toggle("hidden", !st.engine_problem);
}

// ------------------------------------------------------------------ init
async function init() {
  api = window.pywebview.api;
  $("btn-new").onclick = resetNew;
  $("btn-settings").onclick = openSettings;
  $("btn-folder").onclick = () => api.open_data_folder();
  $("btn-pick").onclick = pickResume;
  $("btn-tailor").onclick = runTailor;
  $("btn-save-key").onclick = saveKey;
  $("btn-clear-key").onclick = clearKey;
  $("btn-test-engine").onclick = testEngine;
  for (const r of document.querySelectorAll("input[name=engine]")) r.onchange = () => setEngine(r.value);
  document.querySelectorAll("[data-goto=settings]").forEach((b) => (b.onclick = openSettings));
  $("s-open-pdf").onclick = () => api.open_path(current.pdf_path);
  $("s-open-docx").onclick = () => api.open_path(current.docx_path);
  $("s-reveal").onclick = () => api.reveal_path(current.pdf_path);
  $("s-save-pdf").onclick = () => saveCopy("pdf");
  $("s-save-docx").onclick = () => saveCopy("docx");
  $("s-delete").onclick = deleteSession;
  $("s-reexport").onclick = reexport;
  for (const id of ["s-company", "s-role"]) $(id).oninput = () => { headDirty = true; updateReexport(); };
  initEmails();
  await refreshHistory();
  await refreshKeyWarning();
  show("new");
}

window.addEventListener("pywebviewready", init);
