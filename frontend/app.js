/* ChangeFlow Production Frontend — Folder-First Workspace
 * Zero hardcoded PCNs, zero canned dropdowns, zero fixed team arrays, zero mock AI.
 */

const SUB_VIEWS = [
  "Overview & Live Ledger",
  "Original Files",
  "Plant Impact & Budget",
  "Shop-Floor & Readings",
  "Approvals & Tasks",
  "Cutover & Audit",
];

const AUTH_TOKEN_KEY = "deltaledger_jwt";

const state = {
  user: null,
  token: localStorage.getItem(AUTH_TOKEN_KEY) || "",
  role: "Read-Only Auditor",
  actorId: "anonymous",
  route: { type: "inbox", caseId: null, sub: "Overview & Live Ledger", memberId: "Unassigned", dataFile: null },
  expanded: { teamRoot: false, activeRoot: true, dataRoot: true, archiveRoot: false, cases: {} },
  inbox: [],
  cases: [],
  plantDataTables: [],
  playbooks: [],
  employees: [],
  slaRules: [],
  openPos: [],
  bomAml: [],
  selectedFileByCase: {},
  selectedInboxId: null,
  inboxComposerOpen: false,
  inboxWrapLines: true,
  editingCell: null,
  noteComposerOpen: false,
  pendingInboxObjectId: null,
  currentSessionId: null,
  aiSessions: [],
  backgroundJobs: [],
  copilotHistory: [],
};

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(msg, tone = "info") {
  const box = document.getElementById("toast-box");
  const el = document.createElement("div");
  const cls =
    tone === "ok"
      ? "bg-emerald-900 text-emerald-50 border-emerald-700"
      : tone === "warn"
      ? "bg-amber-900 text-amber-50 border-amber-700"
      : "bg-slate-900 text-white border-slate-700";
  el.className = `pointer-events-auto px-3.5 py-2.5 rounded-lg border shadow-lg text-xs font-medium fade-in ${cls}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

let _inFlightRequests = 0;
function _setGlobalLoading(delta) {
  _inFlightRequests = Math.max(0, _inFlightRequests + delta);
  const bar = document.getElementById("top-progress-bar");
  if (bar) bar.classList.toggle("hidden", _inFlightRequests === 0);
}

async function withButtonLoading(btn, fn) {
  if (!btn) return fn();
  if (btn.disabled) return;
  const origHtml = btn.innerHTML;
  const origWidth = btn.offsetWidth;
  btn.disabled = true;
  if (origWidth) btn.style.minWidth = `${origWidth}px`;
  btn.classList.add("opacity-75", "cursor-not-allowed");
  btn.innerHTML = `<span class="inline-flex items-center justify-center gap-1.5"><svg class="w-3 h-3 animate-spin" viewBox="0 0 24 24" fill="none"><circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle><path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v4a4 4 0 00-4 4H4z"></path></svg><span>${esc(btn.textContent.trim())}</span></span>`;
  try {
    return await fn();
  } finally {
    btn.disabled = false;
    btn.style.minWidth = "";
    btn.classList.remove("opacity-75", "cursor-not-allowed");
    btn.innerHTML = origHtml;
  }
}

async function api(path, opts = {}) {
  const headers = new Headers(opts.headers || {});
  if (state.token) {
    headers.set("Authorization", `Bearer ${state.token}`);
  }
  if (opts.body && !(opts.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), opts.timeoutMs || 20000);
  _setGlobalLoading(1);
  try {
    const res = await fetch(path, { ...opts, headers, cache: "no-store", signal: opts.signal || ctrl.signal });
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try {
        const err = await res.json();
        msg = err.detail || msg;
      } catch (_) {}
      if (res.status === 401 && !path.startsWith("/api/auth/")) {
        state.token = "";
        state.user = null;
        localStorage.removeItem(AUTH_TOKEN_KEY);
        renderAuthUI();
        openAuthModal("signin");
      } else {
        showToast(msg, "warn");
      }
      throw new Error(msg);
    }
    return await res.json();
  } catch (err) {
    if (err && err.name === "AbortError") {
      const msg = "Request timed out — please retry.";
      showToast(msg, "warn");
      throw new Error(msg);
    }
    throw err;
  } finally {
    clearTimeout(timer);
    _setGlobalLoading(-1);
  }
}

async function refreshWorkspace() {
  const data = await api("/api/workspace");
  state.inbox = data.inbox || [];
  state.cases = data.cases || [];
  state.plantDataTables = data.plant_data_tables || [];
  state.playbooks = data.playbooks || [];
  state.employees = data.employees || [];
  state.slaRules = data.sla_rules || [];
  state.openPos = data.open_pos || [];
  state.bomAml = data.bom_aml || [];

  if (!state.route.dataFile && state.plantDataTables.length) {
    state.route.dataFile = state.plantDataTables[0].table_name;
  }
  renderAll();
}

function getCase(id) {
  return state.cases.find((c) => c.case_id === id);
}

function getEmployeeName(id) {
  if (!id || id === "Unassigned") return "Unassigned";
  const e = state.employees.find((x) => x.employee_id === id);
  return e ? `${e.name} (${e.role})` : id;
}

function allTasks(onlyOpen = false) {
  const out = [];
  state.cases.forEach((c) =>
    c.tasks.forEach((t) => {
      if (!onlyOpen || !t.done) out.push({ ...t, case_id: c.case_id });
    })
  );
  return out;
}

function allApprovals() {
  return state.cases.flatMap((c) => c.approvals || []);
}

function navigate(next) {
  state.route = { ...state.route, ...next };
  if (state.route.type === "case" && state.route.caseId) {
    const c = getCase(state.route.caseId);
    if (c) {
      if (c.status === "archived") state.expanded.archiveRoot = true;
      else state.expanded.activeRoot = true;
      state.expanded.cases[c.case_id] = true;
    }
  }
  if (state.route.type === "team_member") state.expanded.teamRoot = true;
  if (state.route.type === "plant_data") state.expanded.dataRoot = true;
  document.getElementById("folder-sidebar").classList.add("-translate-x-full");
  document.getElementById("mobile-backdrop").classList.add("hidden");
  renderAll();
}

function renderBreadcrumbs() {
  const bar = document.getElementById("breadcrumb-bar");
  const r = state.route;
  const crumbs = [];
  if (r.type === "inbox") crumbs.push({ label: "Inbox", active: true });
  else if (r.type === "my_work") crumbs.push({ label: "My Work", active: true });
  else if (r.type === "team_overview") crumbs.push({ label: "Team & Pending", active: true });
  else if (r.type === "team_member") {
    crumbs.push({ label: "Team & Pending", action: () => navigate({ type: "team_overview" }) });
    crumbs.push({ label: getEmployeeName(r.memberId), active: true });
  } else if (r.type === "active_list") crumbs.push({ label: "Active PCNs", active: true });
  else if (r.type === "playbooks") crumbs.push({ label: "Playbooks & Rules", active: true });
  else if (r.type === "archive_list") crumbs.push({ label: "Completed Archive", active: true });
  else if (r.type === "plant_data") {
    crumbs.push({ label: "Plant Data", action: () => navigate({ type: "plant_data", dataFile: r.dataFile }) });
    crumbs.push({ label: r.dataFile || "Tables", active: true });
  } else if (r.type === "case") {
    const c = getCase(r.caseId);
    crumbs.push({
      label: c && c.status === "archived" ? "Completed Archive" : "Active PCNs",
      action: () => navigate({ type: c && c.status === "archived" ? "archive_list" : "active_list" }),
    });
    crumbs.push({
      label: c ? c.folder_name : r.caseId,
      action: () => navigate({ type: "case", caseId: r.caseId, sub: "Overview & Live Ledger" }),
    });
    crumbs.push({ label: r.sub, active: true });
  }
  bar.innerHTML = crumbs
    .map(
      (cr, i) =>
        (i > 0 ? `<span class="text-slate-300 mx-0.5">/</span>` : "") +
        (cr.active
          ? `<span class="font-semibold text-slate-900 truncate">${esc(cr.label)}</span>`
          : `<button data-crumb="${i}" class="hover:text-blue-700 hover:underline truncate">${esc(cr.label)}</button>`)
    )
    .join("");
  bar.querySelectorAll("[data-crumb]").forEach((b) =>
    b.addEventListener("click", () => crumbs[Number(b.getAttribute("data-crumb"))].action())
  );
}

function renderSidebar() {
  const tree = document.getElementById("folder-tree");
  document.getElementById("sidebar-user-tag").textContent = state.role;
  const r = state.route;
  const activeCases = state.cases.filter((c) => c.status === "active");
  const archivedCases = state.cases.filter((c) => c.status === "archived");
  const totalOpen = allTasks(true).length;
  const myTasks = allTasks(true).filter((t) => state.role === "CCB Admin" || t.owner_id === state.actorId);
  const teamMembers = [{ employee_id: "Unassigned", name: "Unassigned", role: "Triage" }, ...state.employees];

  tree.innerHTML = `
    <button data-nav-root="inbox" class="w-full flex items-center justify-between gap-2 px-2.5 py-2 rounded-lg text-left transition ${r.type === "inbox" ? "bg-blue-50 text-blue-800 font-semibold" : "text-slate-700 hover:bg-slate-100"}">
      <span class="truncate text-xs">Inbox</span>
      ${state.inbox.length > 0 ? `<span class="px-1.5 py-0.5 rounded-full bg-blue-600 text-white text-[10px] font-bold">${state.inbox.length}</span>` : `<span class="text-[10px] text-slate-400">0</span>`}
    </button>

    <button data-nav-root="my_work" class="w-full flex items-center justify-between gap-2 px-2.5 py-2 rounded-lg text-left transition ${r.type === "my_work" ? "bg-blue-50 text-blue-800 font-semibold" : "text-slate-700 hover:bg-slate-100"}">
      <span class="truncate text-xs">My Work</span>
      ${myTasks.length > 0 ? `<span class="px-1.5 py-0.5 rounded-full bg-rose-600 text-white text-[10px] font-bold">${myTasks.length}</span>` : `<span class="text-[10px] text-emerald-600 font-medium">Clear</span>`}
    </button>

    <div>
      <div class="flex items-center gap-1 px-1.5 py-1.5 rounded-lg transition ${r.type === "team_overview" ? "bg-blue-50 text-blue-800 font-semibold" : "text-slate-700 hover:bg-slate-100"}">
        <button data-toggle-root="teamRoot" class="p-0.5 text-slate-400 hover:text-slate-700" aria-label="Expand Team"><svg class="w-3.5 h-3.5 transition-transform ${state.expanded.teamRoot ? "rotate-90" : ""}" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M9 5l7 7-7 7"/></svg></button>
        <button data-nav-root="team_overview" class="flex-1 flex items-center justify-between gap-2 text-left min-w-0"><span class="truncate text-xs">Team & Pending</span><span class="text-[10px] text-slate-400 mono">${totalOpen}</span></button>
      </div>
      ${state.expanded.teamRoot ? `<div class="ml-4 pl-2 border-l border-slate-200 mt-0.5 space-y-0.5">${teamMembers.map((m) => {
        const cnt = allTasks(true).filter((t) => t.owner_id === m.employee_id).length;
        const act = r.type === "team_member" && r.memberId === m.employee_id;
        return `<button data-open-member="${esc(m.employee_id)}" class="w-full flex items-center justify-between gap-1.5 px-2 py-1 rounded-md text-left text-[11px] transition ${act ? "bg-blue-50 text-blue-800 font-semibold" : "text-slate-600 hover:bg-slate-100"}"><span class="truncate">${esc(m.name)}</span>${cnt > 0 ? `<span class="px-1.5 rounded-full text-[10px] font-semibold bg-slate-100 text-slate-600">${cnt}</span>` : ""}</button>`;
      }).join("")}</div>` : ""}
    </div>

    <div>
      <div class="flex items-center gap-1 px-1.5 py-1.5 rounded-lg transition ${r.type === "active_list" ? "bg-blue-50 text-blue-800 font-semibold" : "text-slate-700 hover:bg-slate-100"}">
        <button data-toggle-root="activeRoot" class="p-0.5 text-slate-400 hover:text-slate-700" aria-label="Expand Active PCNs"><svg class="w-3.5 h-3.5 transition-transform ${state.expanded.activeRoot ? "rotate-90" : ""}" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M9 5l7 7-7 7"/></svg></button>
        <button data-nav-root="active_list" class="flex-1 flex items-center justify-between gap-2 text-left min-w-0"><span class="truncate text-xs">Active PCNs</span><span class="text-[10px] text-slate-400 mono">${activeCases.length}</span></button>
      </div>
      ${state.expanded.activeRoot ? `<div class="ml-4 pl-2 border-l border-slate-200 mt-0.5 space-y-0.5">${activeCases.map((c) => {
        const exp = !!state.expanded.cases[c.case_id];
        const isThis = r.type === "case" && r.caseId === c.case_id;
        return `<div>
          <div class="flex items-center gap-1 px-1.5 py-1.5 rounded-md ${isThis ? "bg-slate-100 text-slate-900 font-medium" : "text-slate-700 hover:bg-slate-50"}">
            <button data-toggle-case="${esc(c.case_id)}" class="p-0.5 text-slate-400 hover:text-slate-700"><svg class="w-3 h-3 transition-transform ${exp ? "rotate-90" : ""}" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M9 5l7 7-7 7"/></svg></button>
            <button data-open-case="${esc(c.case_id)}" class="flex-1 text-left truncate text-xs">${esc(c.folder_name)}</button>
          </div>
          ${exp ? `<div class="ml-4 pl-2 border-l border-slate-200 mt-0.5 space-y-0.5">${SUB_VIEWS.map((sub) => {
            const actSub = isThis && r.sub === sub;
            return `<button data-open-sub="${esc(c.case_id)}::${esc(sub)}" class="w-full flex items-center justify-between gap-1.5 px-2 py-1 rounded-md text-left text-[11px] transition ${actSub ? "bg-blue-50 text-blue-800 font-semibold" : "text-slate-600 hover:bg-slate-100"}"><span class="truncate">${esc(sub)}</span></button>`;
          }).join("")}</div>` : ""}
        </div>`;
      }).join("")}</div>` : ""}
    </div>

    <div>
      <div class="flex items-center gap-1 px-1.5 py-1.5 rounded-lg transition ${r.type === "plant_data" ? "bg-blue-50 text-blue-800 font-semibold" : "text-slate-700 hover:bg-slate-100"}">
        <button data-toggle-root="dataRoot" class="p-0.5 text-slate-400 hover:text-slate-700"><svg class="w-3.5 h-3.5 transition-transform ${state.expanded.dataRoot ? "rotate-90" : ""}" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M9 5l7 7-7 7"/></svg></button>
        <button data-nav-root="plant_data" class="flex-1 flex items-center justify-between gap-2 text-left min-w-0"><span class="truncate text-xs">Plant Data</span><span class="text-[10px] text-slate-400 mono">${state.plantDataTables.length}</span></button>
      </div>
      ${state.expanded.dataRoot ? `<div class="ml-4 pl-2 border-l border-slate-200 mt-0.5 space-y-0.5">${state.plantDataTables.map((df) => `<button data-open-datafile="${esc(df.table_name)}" class="w-full text-left truncate px-2 py-1 rounded-md text-[11px] ${r.type === "plant_data" && r.dataFile === df.table_name ? "bg-blue-50 text-blue-800 font-semibold" : "text-slate-600 hover:bg-slate-100"}">${esc(df.table_name)}</button>`).join("")}</div>` : ""}
    </div>

    <button data-nav-root="playbooks" class="w-full flex items-center justify-between gap-2 px-2.5 py-2 rounded-lg text-left transition ${r.type === "playbooks" ? "bg-blue-50 text-blue-800 font-semibold" : "text-slate-700 hover:bg-slate-100"}">
      <span class="truncate text-xs">Playbooks & Rules</span>
      <span class="text-[10px] text-slate-400 mono">${state.playbooks.length}</span>
    </button>

    <div>
      <div class="flex items-center gap-1 px-1.5 py-1.5 rounded-lg transition ${r.type === "archive_list" ? "bg-blue-50 text-blue-800 font-semibold" : "text-slate-700 hover:bg-slate-100"}">
        <button data-toggle-root="archiveRoot" class="p-0.5 text-slate-400 hover:text-slate-700"><svg class="w-3.5 h-3.5 transition-transform ${state.expanded.archiveRoot ? "rotate-90" : ""}" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M9 5l7 7-7 7"/></svg></button>
        <button data-nav-root="archive_list" class="flex-1 flex items-center justify-between gap-2 text-left min-w-0"><span class="truncate text-xs">Completed Archive</span><span class="text-[10px] text-slate-400 mono">${archivedCases.length}</span></button>
      </div>
      ${state.expanded.archiveRoot ? `<div class="ml-4 pl-2 border-l border-slate-200 mt-0.5 space-y-0.5">${archivedCases.map((c) => `<button data-open-case="${esc(c.case_id)}" class="w-full text-left truncate px-2 py-1 rounded-md text-[11px] ${r.type === "case" && r.caseId === c.case_id ? "bg-blue-50 text-blue-800 font-semibold" : "text-slate-600 hover:bg-slate-100"}">${esc(c.folder_name)}</button>`).join("")}</div>` : ""}
    </div>
  `;

  tree.querySelectorAll("[data-nav-root]").forEach((b) =>
    b.addEventListener("click", () => {
      const t = b.getAttribute("data-nav-root");
      navigate(t === "plant_data" ? { type: "plant_data", dataFile: state.route.dataFile } : { type: t });
    })
  );
  tree.querySelectorAll("[data-toggle-root]").forEach((b) =>
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      const k = b.getAttribute("data-toggle-root");
      state.expanded[k] = !state.expanded[k];
      renderSidebar();
    })
  );
  tree.querySelectorAll("[data-open-member]").forEach((b) =>
    b.addEventListener("click", () => navigate({ type: "team_member", memberId: b.getAttribute("data-open-member") }))
  );
  tree.querySelectorAll("[data-toggle-case]").forEach((b) =>
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = b.getAttribute("data-toggle-case");
      state.expanded.cases[id] = !state.expanded.cases[id];
      renderSidebar();
    })
  );
  tree.querySelectorAll("[data-open-case]").forEach((b) =>
    b.addEventListener("click", () => navigate({ type: "case", caseId: b.getAttribute("data-open-case"), sub: "Overview & Live Ledger" }))
  );
  tree.querySelectorAll("[data-open-sub]").forEach((b) =>
    b.addEventListener("click", () => {
      const [caseId, sub] = b.getAttribute("data-open-sub").split("::");
      navigate({ type: "case", caseId, sub });
    })
  );
  tree.querySelectorAll("[data-open-datafile]").forEach((b) =>
    b.addEventListener("click", () => navigate({ type: "plant_data", dataFile: b.getAttribute("data-open-datafile") }))
  );
}

// ---------- INBOX VIEW (SPLIT-PANE TRIAGE & DOCUMENT EDITOR) ----------
function renderInboxView(pane) {
  const canEdit = state.role !== "Read-Only Auditor";
  const activeCases = state.cases.filter((c) => c.status === "active");
  const selected =
    state.inbox.find((x) => x.object_id === state.selectedInboxId) || state.inbox[0] || null;
  if (selected && state.selectedInboxId !== selected.object_id) {
    state.selectedInboxId = selected.object_id;
  }
  const showComposer = state.inboxComposerOpen || state.inbox.length === 0;

  const clsBadge = (cls) => {
    if (cls === "SILENT_ALERT") return "bg-rose-50 text-rose-700 border-rose-200";
    if (cls === "AMENDMENT") return "bg-amber-50 text-amber-800 border-amber-200";
    if (cls === "NEW_PCN") return "bg-indigo-50 text-indigo-700 border-indigo-200";
    return "bg-blue-50 text-blue-700 border-blue-200";
  };

  const renderLineNumberedDoc = (text) => {
    const raw = text || "";
    if (!raw.trim()) {
      return `<div class="p-6 text-center text-xs text-slate-400 mono">(Empty or binary file — no extractable text)</div>`;
    }
    const lines = raw.split(/\r?\n/);
    return `
      <div class="overflow-x-auto max-h-[380px] overflow-y-auto bg-slate-950 text-slate-100 rounded-b-xl text-[12px] leading-5 mono">
        <table class="w-full border-collapse">
          <tbody>
            ${lines
              .map(
                (ln, idx) => `
              <tr class="hover:bg-slate-900/80">
                <td class="select-none text-right pr-3 pl-3 py-0.5 text-slate-500 border-r border-slate-800 w-10 align-top">${idx + 1}</td>
                <td class="pl-3 pr-4 py-0.5 ${state.inboxWrapLines ? "whitespace-pre-wrap break-words" : "whitespace-pre"}">${esc(ln) || "&nbsp;"}</td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>`;
  };

  pane.innerHTML = `
    <div class="max-w-7xl mx-auto space-y-4 fade-in">
      <!-- HEADER & COMPACT DROP TOOLBAR -->
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div class="flex items-center gap-2.5">
            <h1 class="text-lg font-semibold text-slate-900">Inbox</h1>
            <span class="px-2 py-0.5 rounded-full bg-slate-200/80 text-slate-700 text-[11px] font-semibold mono">${state.inbox.length} queued</span>
          </div>
          <p class="text-xs text-slate-500 mt-0.5">Drop PDFs, reel photos, emails, WhatsApp dumps, or transcripts. Review extracted fields, split multi-event chats, and file in 1 click.</p>
        </div>
        ${canEdit ? `
        <div class="flex items-center gap-2">
          <button id="btn-toggle-inbox-composer" class="px-3 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium shadow-xs">
            ${showComposer && state.inbox.length > 0 ? "Hide Composer" : "+ Paste Text / Note"}
          </button>
          <label class="px-3.5 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-xs font-medium cursor-pointer shadow-xs">
            + Upload Files
            <input id="inbox-file-input" type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.webp,.csv,.tsv,.json,.txt,.md,.eml" class="hidden" />
          </label>
        </div>` : ""}
      </div>

      ${canEdit ? `
      <div id="inbox-dropzone" class="rounded-xl border border-dashed border-slate-300 bg-white transition ${showComposer ? "p-4 space-y-3 shadow-xs" : "px-4 py-2.5 flex items-center justify-between text-xs text-slate-500"}">
        ${showComposer ? `
          <div class="flex items-center justify-between text-xs">
            <span class="font-medium text-slate-700">Editor Intake — Drag & drop files anywhere here, or compose/paste below</span>
            <span class="text-[11px] text-slate-400 mono">.pdf · .png/.jpg · .eml · .txt · .csv · .json</span>
          </div>
          <form id="inbox-paste-form" class="space-y-2.5">
            <div class="grid grid-cols-1 sm:grid-cols-3 gap-2">
              <input id="inb-title" type="text" placeholder="Filename / label (e.g., whatsapp_floor_dump.txt)" class="sm:col-span-2 px-3 py-1.5 rounded-lg border border-slate-200 text-xs mono focus:outline-none focus:ring-2 focus:ring-blue-600/20" />
              <select id="inb-source" class="px-2.5 py-1.5 rounded-lg border border-slate-200 text-xs bg-white">
                <option value="Email">Email</option>
                <option value="WhatsApp Export">WhatsApp Export</option>
                <option value="Slack Note">Slack Note</option>
                <option value="CCB Call Transcript">CCB Call Transcript</option>
                <option value="Supplier Notice">Supplier Notice</option>
              </select>
            </div>
            <textarea id="inb-text" rows="4" placeholder="Paste raw supplier email, WhatsApp chat export, or CCB call transcript..." class="w-full px-3 py-2 rounded-lg border border-slate-200 text-xs mono bg-slate-50/50 focus:bg-white focus:outline-none focus:ring-2 focus:ring-blue-600/20"></textarea>
            <div class="flex justify-end">
              <button type="submit" class="px-4 py-1.5 rounded-lg bg-blue-700 hover:bg-blue-800 text-white text-xs font-medium shadow-xs">Ingest & Analyze</button>
            </div>
          </form>
        ` : `
          <span>Drop files anywhere on this bar to ingest into Inbox</span>
          <span class="mono text-[11px] text-slate-400">SHA-256 deduped · Auto-OCR</span>
        `}
      </div>` : ""}

      <!-- SPLIT-PANE WORKBENCH -->
      ${state.inbox.length === 0 ? `
        <div class="bg-white rounded-xl border border-slate-200 p-10 text-center space-y-2 shadow-xs">
          <div class="text-sm font-semibold text-slate-800">Inbox Queue Clear</div>
          <p class="text-xs text-slate-500 max-w-md mx-auto">Drop a supplier PCN notice, scanned reel image, WhatsApp export, or EMS JSON feed above to extract fields and stage ledger events.</p>
        </div>
      ` : `
        <div class="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
          <!-- LEFT PANE: QUEUE LIST -->
          <div class="lg:col-span-4 bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
            <div class="px-3.5 py-2.5 border-b border-slate-100 bg-slate-50/70 flex items-center justify-between text-[11px] font-semibold uppercase tracking-wider text-slate-500">
              <span>Queue (${state.inbox.length})</span>
              <span>Channel</span>
            </div>
            <div class="divide-y divide-slate-100 max-h-[640px] overflow-y-auto tree-scroll">
              ${state.inbox.map((item) => {
                const isSel = selected && selected.object_id === item.object_id;
                const propCount = (item.proposed_events || []).length;
                const fieldCount = (item.extracted_fields || []).length;
                return `
                <button data-select-inbox="${esc(item.object_id)}" class="w-full text-left px-3.5 py-3 transition border-l-2 ${isSel ? "bg-blue-50/70 border-l-blue-700" : "bg-white border-l-transparent hover:bg-slate-50"}">
                  <div class="flex items-start justify-between gap-2">
                    <span class="text-xs font-semibold text-slate-900 truncate">${esc(item.filename)}</span>
                    <span class="px-1.5 py-0.5 rounded border text-[10px] font-semibold shrink-0 ${clsBadge(item.classification)}">${esc(item.classification)}</span>
                  </div>
                  <div class="mt-1 flex items-center justify-between text-[11px] text-slate-500">
                    <span class="truncate">${esc(item.source_channel)}</span>
                    <span class="mono text-[10px] text-slate-400 shrink-0">${item.size_bytes} B</span>
                  </div>
                  ${(fieldCount > 0 || propCount > 0) ? `
                  <div class="mt-1.5 flex items-center gap-1.5 text-[10px]">
                    ${fieldCount > 0 ? `<span class="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600">${fieldCount} field${fieldCount === 1 ? "" : "s"}</span>` : ""}
                    ${propCount > 0 ? `<span class="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 font-medium">${propCount} proposed event${propCount === 1 ? "" : "s"}</span>` : ""}
                  </div>` : ""}
                </button>`;
              }).join("")}
            </div>
          </div>

          <!-- RIGHT PANE: DOCUMENT & TRIAGE EDITOR -->
          ${selected ? `
          <div class="lg:col-span-8 space-y-4">
            <!-- EDITOR HEADER & ACTION BAR -->
            <div class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-3">
              <div class="flex flex-wrap items-start justify-between gap-3">
                <div class="min-w-0 space-y-1">
                  <div class="flex flex-wrap items-center gap-2">
                    <h2 class="text-sm font-semibold text-slate-900 truncate mono">${esc(selected.filename)}</h2>
                    <span class="px-2 py-0.5 rounded-full border text-[10px] font-semibold ${clsBadge(selected.classification)}">${esc(selected.classification)}</span>
                  </div>
                  <div class="text-[11px] text-slate-500 flex flex-wrap items-center gap-2">
                    <span>Channel: <strong class="text-slate-700">${esc(selected.source_channel)}</strong></span>
                    <span>·</span>
                    <span class="mono">SHA256:${esc((selected.sha256 || "").slice(0, 12))}</span>
                    <span>·</span>
                    <span class="mono">${selected.size_bytes} bytes</span>
                  </div>
                </div>
                ${canEdit ? `<button data-inb-discard="${esc(selected.object_id)}" class="px-2.5 py-1 rounded-lg border border-slate-200 hover:border-rose-300 hover:bg-rose-50 text-[11px] font-medium text-slate-500 hover:text-rose-700">Discard</button>` : ""}
              </div>

              ${canEdit ? `
              <div class="pt-2.5 border-t border-slate-100 flex flex-wrap items-center gap-2">
                ${activeCases.length ? `
                  <select data-inb-target="${esc(selected.object_id)}" class="px-2.5 py-1.5 rounded-lg border border-slate-200 text-xs bg-white min-w-[200px]">
                    ${activeCases.map((c) => `<option value="${esc(c.case_id)}" ${selected.suggested_case_id === c.case_id ? "selected" : ""}>${esc(c.case_id)} · ${esc(c.base_mpn)}</option>`).join("")}
                  </select>
                  <button data-inb-file="${esc(selected.object_id)}" class="px-3.5 py-1.5 rounded-lg bg-blue-700 hover:bg-blue-800 text-white text-xs font-medium shadow-xs">File into PCN</button>
                ` : ""}
                <button data-inb-newpcn="${esc(selected.object_id)}" class="px-3 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-slate-800 text-xs font-medium">Create New PCN</button>
              </div>` : ""}
            </div>

            <!-- EXTRACTED FIELDS -->
            ${selected.extracted_fields && selected.extracted_fields.length ? `
            <div class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2.5">
              <div class="flex items-center justify-between">
                <h3 class="text-xs font-semibold uppercase tracking-wider text-slate-500">Extracted Fields & Confidence</h3>
                <span class="text-[11px] text-slate-400">Threshold ≥ 85%</span>
              </div>
              <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
                ${selected.extracted_fields.map((f) => `
                  <div class="p-2.5 rounded-lg border text-xs ${f.needs_review ? "bg-amber-50/70 border-amber-300" : "bg-slate-50/70 border-slate-200"}">
                    <div class="flex items-center justify-between gap-2">
                      <span class="text-[11px] font-medium text-slate-500">${esc(f.label)}</span>
                      <span class="mono text-[10px] font-semibold ${f.needs_review ? "text-amber-800" : "text-emerald-700"}">${Math.round(f.confidence * 100)}%${f.needs_review ? " · Review" : ""}</span>
                    </div>
                    <div class="font-semibold text-slate-900 mt-0.5 mono truncate" title="${esc(f.value)}">${esc(f.value)}</div>
                    ${f.verbatim_quote ? `<div class="text-[10px] text-slate-500 mt-1 truncate italic">"${esc(f.verbatim_quote)}"</div>` : ""}
                  </div>`).join("")}
              </div>
            </div>` : ""}

            <!-- MULTI-EVENT PROPOSALS -->
            ${selected.proposed_events && selected.proposed_events.length ? `
            <div class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2.5">
              <div class="flex items-center justify-between">
                <h3 class="text-xs font-semibold uppercase tracking-wider text-slate-500">Proposed Ledger Events (${selected.proposed_events.length})</h3>
                <span class="text-[11px] text-slate-400">Confirm individually to append & ripple</span>
              </div>
              <div class="space-y-2">
                ${selected.proposed_events.map((p) => `
                  <div class="rounded-lg border border-slate-200 bg-slate-50/50 p-3 flex flex-wrap items-center justify-between gap-3 text-xs">
                    <div class="min-w-0 flex-1 space-y-1">
                      <div class="flex flex-wrap items-center gap-1.5">
                        <span class="px-1.5 py-0.5 rounded bg-slate-900 text-white mono text-[10px]">${esc(p.event_type)}</span>
                        ${p.plant_code ? `<span class="px-1.5 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200 mono text-[10px]">${esc(p.plant_code)}</span>` : ""}
                        ${p.target_case_id ? `<span class="px-1.5 py-0.5 rounded bg-slate-200 text-slate-700 mono text-[10px]">→ ${esc(p.target_case_id)}</span>` : ""}
                        <span class="mono text-[10px] text-slate-400">${esc(p.location || "")}</span>
                      </div>
                      <div class="font-medium text-slate-900">${esc(p.summary)}</div>
                      <div class="text-[11px] text-slate-500 italic truncate">"${esc(p.verbatim_quote)}"</div>
                    </div>
                    ${canEdit ? `<button data-confirm-prop="${esc(selected.object_id)}::${esc(p.temp_id)}::${esc(p.target_case_id || (activeCases[0] && activeCases[0].case_id) || "")}" class="px-3 py-1.5 rounded-lg bg-emerald-700 hover:bg-emerald-800 text-white text-[11px] font-medium shrink-0 shadow-xs">Confirm Event</button>` : ""}
                  </div>`).join("")}
              </div>
            </div>` : ""}

            <!-- CODE / DOCUMENT VIEWER -->
            <div class="rounded-xl border border-slate-800 shadow-xs overflow-hidden">
              <div class="px-3.5 py-2 bg-slate-900 border-b border-slate-800 flex items-center justify-between text-[11px] text-slate-300">
                <div class="flex items-center gap-2 mono">
                  <span class="w-2 h-2 rounded-full bg-emerald-400"></span>
                  <span>${esc(selected.filename)}</span>
                  <span class="text-slate-500">·</span>
                  <span class="text-slate-400">${(selected.content_text || "").split(/\r?\n/).length} lines</span>
                </div>
                <div class="flex items-center gap-2">
                  <button id="btn-inbox-wrap" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 text-[10px] mono">${state.inboxWrapLines ? "Wrap: ON" : "Wrap: OFF"}</button>
                  <button id="btn-inbox-copy" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 text-[10px] mono">Copy</button>
                </div>
              </div>
              ${renderLineNumberedDoc(selected.content_text)}
            </div>
          </div>` : ""}
        </div>
      `}
    </div>`;

  const toggleComp = pane.querySelector("#btn-toggle-inbox-composer");
  if (toggleComp) toggleComp.addEventListener("click", () => { state.inboxComposerOpen = !showComposer; renderMain(); });

  pane.querySelectorAll("[data-select-inbox]").forEach((b) =>
    b.addEventListener("click", () => { state.selectedInboxId = b.getAttribute("data-select-inbox"); renderMain(); })
  );

  const wrapBtn = pane.querySelector("#btn-inbox-wrap");
  if (wrapBtn) wrapBtn.addEventListener("click", () => { state.inboxWrapLines = !state.inboxWrapLines; renderMain(); });

  const copyBtn = pane.querySelector("#btn-inbox-copy");
  if (copyBtn && selected) copyBtn.addEventListener("click", () => {
    if (navigator.clipboard) navigator.clipboard.writeText(selected.content_text || "").catch(() => {});
    showToast("Copied document text to clipboard.", "ok");
  });

  const uploadFiles = async (files) => {
    for (const f of Array.from(files)) {
      const fd = new FormData();
      fd.append("file", f);
      fd.append("source_channel", "File Upload");
      await api("/api/inbox/upload", { method: "POST", body: fd });
    }
    showToast("Ingested file(s) into Inbox.", "ok");
    await refreshWorkspace();
  };

  const fIn = pane.querySelector("#inbox-file-input");
  if (fIn) fIn.addEventListener("change", (e) => uploadFiles(e.target.files));
  const dz = pane.querySelector("#inbox-dropzone");
  if (dz) {
    dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("border-blue-500", "bg-blue-50/40"); });
    dz.addEventListener("dragleave", () => dz.classList.remove("border-blue-500", "bg-blue-50/40"));
    dz.addEventListener("drop", (e) => { e.preventDefault(); dz.classList.remove("border-blue-500", "bg-blue-50/40"); uploadFiles(e.dataTransfer.files); });
  }
  const pf = pane.querySelector("#inbox-paste-form");
  if (pf) pf.addEventListener("submit", async (e) => {
    e.preventDefault();
    const content_text = pane.querySelector("#inb-text").value.trim();
    if (!content_text) return;
    await api("/api/inbox/paste", {
      method: "POST",
      body: JSON.stringify({
        title: pane.querySelector("#inb-title").value.trim() || null,
        source_channel: pane.querySelector("#inb-source").value,
        content_text,
      }),
    });
    showToast("Ingested text into Inbox.", "ok");
    await refreshWorkspace();
  });

  pane.querySelectorAll("[data-inb-file]").forEach((b) =>
    b.addEventListener("click", async () => {
      const oid = b.getAttribute("data-inb-file");
      const sel = pane.querySelector(`[data-inb-target="${oid}"]`);
      if (!sel) return;
      await api(`/api/inbox/${oid}/file`, { method: "POST", body: JSON.stringify({ case_id: sel.value }) });
      showToast(`Filed into ${sel.value}.`, "ok");
      await refreshWorkspace();
      navigate({ type: "case", caseId: sel.value, sub: "Original Files" });
    })
  );

  pane.querySelectorAll("[data-confirm-prop]").forEach((b) =>
    b.addEventListener("click", async () => {
      const [oid, temp_id, target] = b.getAttribute("data-confirm-prop").split("::");
      const sel = pane.querySelector(`[data-inb-target="${oid}"]`);
      const cid = target || (sel && sel.value);
      if (!cid) { showToast("Create or select a PCN first.", "warn"); return; }
      await api(`/api/inbox/${oid}/confirm-event`, { method: "POST", body: JSON.stringify({ temp_id, case_id: cid }) });
      showToast(`Committed event to ${cid} ledger.`, "ok");
      await refreshWorkspace();
    })
  );

  pane.querySelectorAll("[data-inb-newpcn]").forEach((b) =>
    b.addEventListener("click", () => {
      const oid = b.getAttribute("data-inb-newpcn");
      const item = state.inbox.find((x) => x.object_id === oid);
      state.pendingInboxObjectId = oid;
      openNewPcnModal(item ? item.content_text : "");
    })
  );

  pane.querySelectorAll("[data-inb-discard]").forEach((b) =>
    b.addEventListener("click", async () => {
      await api(`/api/inbox/${b.getAttribute("data-inb-discard")}`, { method: "DELETE" });
      await refreshWorkspace();
    })
  );
}

function renderLineNumberedViewer(filename, text, wrapLines = true, wrapBtnId = "btn-doc-wrap", copyBtnId = "btn-doc-copy") {
  const raw = text || "";
  const lines = raw.trim() ? raw.split(/\r?\n/) : [];
  return `
    <div class="rounded-xl border border-slate-800 shadow-xs overflow-hidden">
      <div class="px-3.5 py-2 bg-slate-900 border-b border-slate-800 flex items-center justify-between text-[11px] text-slate-300">
        <div class="flex items-center gap-2 mono min-w-0">
          <span class="w-2 h-2 rounded-full bg-emerald-400 shrink-0"></span>
          <span class="truncate">${esc(filename || "document")}</span>
          <span class="text-slate-500">·</span>
          <span class="text-slate-400 shrink-0">${lines.length} lines</span>
        </div>
        <div class="flex items-center gap-2 shrink-0">
          <button id="${esc(wrapBtnId)}" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 text-[10px] mono">${wrapLines ? "Wrap: ON" : "Wrap: OFF"}</button>
          <button id="${esc(copyBtnId)}" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 text-[10px] mono">Copy</button>
        </div>
      </div>
      ${lines.length === 0
        ? `<div class="p-6 text-center text-xs text-slate-400 mono bg-slate-950">(Empty or binary file — no extractable text)</div>`
        : `<div class="overflow-x-auto max-h-[420px] overflow-y-auto bg-slate-950 text-slate-100 text-[12px] leading-5 mono">
            <table class="w-full border-collapse"><tbody>
              ${lines.map((ln, idx) => `<tr class="hover:bg-slate-900/80"><td class="select-none text-right pr-3 pl-3 py-0.5 text-slate-500 border-r border-slate-800 w-10 align-top">${idx + 1}</td><td class="pl-3 pr-4 py-0.5 ${wrapLines ? "whitespace-pre-wrap break-words" : "whitespace-pre"}">${esc(ln) || "&nbsp;"}</td></tr>`).join("")}
            </tbody></table>
          </div>`}
    </div>`;
}

// ---------- CASE VIEW (NO HORIZONTAL TABS) ----------
function renderCaseView(pane) {
  const c = getCase(state.route.caseId);
  if (!c) {
    pane.innerHTML = `<div class="max-w-7xl mx-auto p-8 bg-white rounded-xl border border-slate-200 text-center text-xs text-slate-500">Select an active PCN from the sidebar or create one in Active PCNs.</div>`;
    return;
  }
  const sub = state.route.sub || "Overview & Live Ledger";
  const openTasks = c.tasks.filter((t) => !t.done);
  const staleCount = c.approvals.filter((a) => a.status === "STALE").length;

  let body = "";
  if (sub === "Overview & Live Ledger") body = buildOverviewLedgerHtml(c);
  else if (sub === "Original Files") body = buildOriginalFilesHtml(c);
  else if (sub === "Plant Impact & Budget") body = buildPlantBudgetHtml(c);
  else if (sub === "Shop-Floor & Readings") body = buildShopFloorHtml(c);
  else if (sub === "Approvals & Tasks") body = buildApprovalsTasksHtml(c);
  else body = buildCutoverAuditHtml(c);

  pane.innerHTML = `
    <div class="max-w-7xl mx-auto space-y-4 fade-in">
      <div class="bg-white rounded-xl border border-slate-200 p-4 sm:p-5 shadow-xs space-y-3">
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div class="space-y-1 min-w-0">
            <div class="flex flex-wrap items-center gap-2 text-xs">
              <span class="mono font-semibold text-blue-700 bg-blue-50 border border-blue-200 px-2 py-0.5 rounded">${esc(c.case_id)}</span>
              <span class="px-2 py-0.5 rounded bg-slate-100 text-slate-700 font-medium mono text-[11px]">${esc(c.ipn)} · ${esc(c.raw_mpn)}</span>
              <span class="px-2 py-0.5 rounded bg-slate-900 text-white font-medium text-[11px]">${esc(c.route_class)}</span>
              <span class="px-2 py-0.5 rounded bg-slate-100 text-slate-600 mono text-[11px]">v${c.version_num}</span>
            </div>
            <h1 class="text-base sm:text-lg font-semibold text-slate-900 pt-0.5">${esc(c.title)}</h1>
            <p class="text-xs text-slate-500 flex flex-wrap items-center gap-2">
              <span>Supplier: <strong class="text-slate-800">${esc(c.supplier)}</strong></span>
              <span>·</span><span>Ack: <strong class="mono text-rose-700">${esc(c.ack_deadline || "TBD")}</strong></span>
              <span>·</span><span>LTB: <strong class="mono text-slate-800">${esc(c.ltb_cutoff || "TBD")}</strong></span>
              <span>·</span><span>Cutover: <strong class="mono text-slate-800">${esc(c.cutover_date || "TBD")}</strong></span>
            </p>
          </div>
          <div class="text-left sm:text-right shrink-0 bg-slate-50 border border-slate-200 rounded-lg px-3.5 py-2">
            <div class="text-[10px] font-semibold uppercase tracking-wider text-slate-400">Annual Rev. Exposed</div>
            <div class="text-lg font-bold text-slate-900 mono">$${Number(c.rev_exposed_usd || 0).toLocaleString()}</div>
          </div>
        </div>
        <div class="flex flex-wrap items-center justify-between gap-2 pt-2.5 border-t border-slate-100 text-xs">
          <div class="flex items-center gap-2 text-slate-600">
            <span class="w-2 h-2 rounded-full ${staleCount > 0 ? "bg-rose-600" : openTasks.length > 0 ? "bg-amber-500" : "bg-emerald-500"}"></span>
            <span class="mono text-[11px]">${openTasks.length} open task(s) · ${staleCount} stale approval(s) · ${c.ledger.length} immutable ledger events</span>
          </div>
          <div class="flex items-center gap-2">
            ${c.status !== "archived" && state.role !== "Read-Only Auditor" ? `
              <button id="btn-open-reality" class="px-3 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-xs font-medium shadow-xs">+ Log Update</button>
              <button id="btn-header-add-task" class="px-3 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium">+ Task</button>
            ` : ""}
          </div>
        </div>
      </div>
      ${body}
    </div>`;

  const rBtn = pane.querySelector("#btn-open-reality");
  if (rBtn) rBtn.addEventListener("click", () => openRealityModal(c.case_id));
  const tBtn = pane.querySelector("#btn-header-add-task");
  if (tBtn) tBtn.addEventListener("click", () => openTaskModal(c.case_id));

  if (sub === "Original Files") wireOriginalFilesEvents(pane, c);
  else if (sub === "Shop-Floor & Readings") wireShopFloorEvents(pane, c);
  else if (sub === "Approvals & Tasks") wireApprovalsTasksEvents(pane, c);
  else if (sub === "Cutover & Audit") wireCutoverAuditEvents(pane, c);
}

function buildOverviewLedgerHtml(c) {
  const b = c.readiness_buckets;
  const evBadge = (et) => {
    if (et.includes("FAIL") || et.includes("REJECT") || et.includes("STALE")) return "bg-rose-50 text-rose-700 border-rose-200";
    if (et.includes("PASS") || et.includes("APPROVAL") || et.includes("COMPLETE")) return "bg-emerald-50 text-emerald-700 border-emerald-200";
    if (et.includes("SLIP") || et.includes("AMEND") || et.includes("ESCALATION")) return "bg-amber-50 text-amber-800 border-amber-200";
    return "bg-slate-100 text-slate-700 border-slate-200";
  };
  return `
    <div class="space-y-4">
      <div class="grid grid-cols-1 md:grid-cols-3 gap-3.5">
        <div class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2.5">
          <div class="flex items-center justify-between border-b border-slate-100 pb-2">
            <span class="text-xs font-semibold uppercase tracking-wider text-emerald-800">Done & Locked</span>
            <span class="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 mono text-[11px] font-semibold">${b.done_locked.length}</span>
          </div>
          <ul class="text-xs text-slate-600 space-y-1.5 max-h-40 overflow-y-auto">${b.done_locked.length ? b.done_locked.map((x) => `<li class="flex gap-1.5"><span class="text-emerald-600 font-bold">✓</span><span>${esc(x.title)}</span></li>`).join("") : `<li class="text-slate-400">No locked items yet.</li>`}</ul>
        </div>
        <div class="bg-white rounded-xl border ${b.active_blocked.length ? "border-rose-300" : "border-slate-200"} p-4 shadow-xs space-y-2.5">
          <div class="flex items-center justify-between border-b border-slate-100 pb-2">
            <span class="text-xs font-semibold uppercase tracking-wider text-rose-800">Active / Blocked Now</span>
            <span class="px-1.5 py-0.5 rounded bg-rose-50 text-rose-700 mono text-[11px] font-semibold">${b.active_blocked.length}</span>
          </div>
          <ul class="text-xs text-slate-700 space-y-1.5 max-h-40 overflow-y-auto">${b.active_blocked.length ? b.active_blocked.map((x) => `<li class="text-rose-700 font-medium">• ${esc(x.title)}</li>`).join("") : `<li class="text-slate-400">No active blockers.</li>`}</ul>
        </div>
        <div class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2.5">
          <div class="flex items-center justify-between border-b border-slate-100 pb-2">
            <span class="text-xs font-semibold uppercase tracking-wider text-blue-900">Critical-Path Float</span>
            <span class="px-1.5 py-0.5 rounded mono text-[11px] font-semibold ${(c.worst_float_weeks ?? 0) < 0 ? "bg-rose-50 text-rose-700" : "bg-emerald-50 text-emerald-700"}">${c.worst_float_weeks !== null ? `${c.worst_float_weeks} wks` : "Missing Burn"}</span>
          </div>
          <div class="text-xs text-slate-600 space-y-1.5">
            <div class="flex justify-between"><span>Lab + Qual Duration:</span><strong class="mono text-slate-900">${c.qual_weeks} wks</strong></div>
            <div class="flex justify-between"><span>OEM Review Window:</span><strong class="mono text-slate-900">${c.oem_review_weeks} wks</strong></div>
            <div class="flex justify-between pt-1.5 border-t border-slate-100"><span>Total Critical Path:</span><strong class="mono text-slate-900">${c.critical_path_weeks} wks</strong></div>
          </div>
        </div>
      </div>

      <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
        <div class="px-4 py-3 bg-slate-50/70 border-b border-slate-200 flex items-center justify-between">
          <div>
            <h2 class="text-xs font-semibold uppercase tracking-wider text-slate-700">Forward-Only Event Ledger (Append-Only)</h2>
            <p class="text-[11px] text-slate-500">Immutable audit stream — state is projected deterministically from these rows.</p>
          </div>
          <span class="mono text-[11px] text-slate-500">${c.ledger.length} event(s)</span>
        </div>
        <div class="divide-y divide-slate-100">
          ${c.ledger.map((ev) => `
            <div class="px-4 py-3 hover:bg-slate-50/60 transition space-y-1.5 text-xs">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="mono font-bold text-slate-700 bg-slate-100 px-1.5 py-0.5 rounded text-[11px]">${esc(ev.short_id)}</span>
                  <span class="px-2 py-0.5 rounded border font-semibold text-[10px] mono ${evBadge(ev.event_type)}">${esc(ev.event_type)}</span>
                  ${ev.plant_code ? `<span class="px-1.5 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200 mono text-[10px]">${esc(ev.plant_code)}</span>` : ""}
                  ${ev.supersedes_event_id ? `<span class="px-2 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 text-[10px] mono">Supersedes ${esc(ev.supersedes_event_id)}</span>` : ""}
                  <span class="font-medium text-slate-800">${esc(ev.actor_id)}</span>
                  <span class="text-[11px] text-slate-400">(${esc(ev.actor_role)} · ${esc(ev.source_channel)})</span>
                </div>
                <span class="mono text-[11px] text-slate-400">${esc(ev.created_at)}</span>
              </div>
              <p class="text-slate-800 pl-1 border-l-2 border-blue-200">${esc(ev.ripple_summary)}</p>
            </div>
          `).join("")}
        </div>
      </div>
    </div>`;
}

function buildOriginalFilesHtml(c) {
  const canEdit = c.status !== "archived" && state.role !== "Read-Only Auditor";
  const selName = state.selectedFileByCase[c.case_id] || (c.files[0] && c.files[0].filename);
  const selFile = c.files.find((f) => f.filename === selName) || c.files[0];
  return `
    <div class="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
      <div class="lg:col-span-4 bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
        <div class="px-3.5 py-2.5 bg-slate-50/70 border-b border-slate-200 flex items-center justify-between">
          <span class="text-[11px] font-semibold uppercase tracking-wider text-slate-600">Evidence Vault (${c.files.length})</span>
          ${canEdit ? `<div class="flex gap-1.5">
            <label class="px-2 py-1 rounded border border-slate-200 bg-white hover:bg-slate-50 text-[11px] font-medium text-blue-700 cursor-pointer">+ Upload<input id="of-file-input" type="file" multiple class="hidden" /></label>
            <button id="btn-of-toggle-note" class="px-2 py-1 rounded border border-slate-200 bg-white hover:bg-slate-50 text-[11px] font-medium text-slate-700">+ Note</button>
          </div>` : ""}
        </div>
        ${canEdit && state.noteComposerOpen ? `
          <form id="of-note-form" class="p-3 bg-slate-50 border-b border-slate-200 space-y-2 text-xs">
            <input id="of-note-title" type="text" placeholder="Filename (e.g., lab_note.txt)" class="w-full px-2.5 py-1.5 rounded border border-slate-200 bg-white text-[11px] mono" />
            <textarea id="of-note-body" rows="3" required placeholder="Paste WhatsApp, Slack, or Lab note..." class="w-full px-2.5 py-1.5 rounded border border-slate-200 bg-white text-[11px] mono"></textarea>
            <button type="submit" class="px-3 py-1 rounded bg-blue-700 text-white text-[11px] font-medium">Save to Vault</button>
          </form>` : ""}
        <div class="divide-y divide-slate-100 max-h-[500px] overflow-y-auto tree-scroll">
          ${c.files.length ? c.files.map((f) => `<button data-select-file="${esc(f.filename)}" class="w-full px-3.5 py-2.5 text-left border-l-2 transition ${selFile && f.filename === selFile.filename ? "bg-blue-50/70 border-l-blue-700" : "bg-white border-l-transparent hover:bg-slate-50"}"><div class="text-xs font-semibold text-slate-900 truncate mono">${esc(f.filename)}</div><div class="text-[11px] text-slate-500 mt-0.5">${esc(f.meta)}</div></button>`).join("") : `<div class="p-6 text-center text-xs text-slate-400">No files uploaded yet.</div>`}
        </div>
      </div>

      <div class="lg:col-span-8 space-y-4">
        ${selFile ? renderLineNumberedViewer(selFile.filename, selFile.content_text, state.inboxWrapLines, "btn-of-wrap", "btn-of-copy") : `<div class="bg-white rounded-xl border border-slate-200 p-8 text-center text-xs text-slate-500">Select or upload a file to inspect its contents.</div>`}
        <div class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2.5">
          <h2 class="text-xs font-semibold uppercase tracking-wider text-slate-500">Extracted Facts & Provenance</h2>
          <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
            ${c.extracted_facts.length ? c.extracted_facts.map((ef) => `
              <div class="p-2.5 rounded-lg border border-slate-200 bg-slate-50/70 text-xs">
                <div class="flex justify-between text-[11px] text-slate-500">
                  <span>${esc(ef.label)}</span>
                  <span class="mono font-semibold text-emerald-700">${Math.round((ef.confidence || 1) * 100)}%</span>
                </div>
                <div class="font-semibold text-slate-900 mono mt-0.5">${esc(ef.value)}</div>
                ${ef.verbatim_quote ? `<div class="text-[10px] text-slate-500 italic mt-1 truncate">"${esc(ef.verbatim_quote)}"</div>` : ""}
              </div>`).join("") : `<div class="text-xs text-slate-500 col-span-2">No extracted facts yet.</div>`}
          </div>
        </div>
      </div>
    </div>`;
}

function wireOriginalFilesEvents(pane, c) {
  const fIn = pane.querySelector("#of-file-input");
  if (fIn) fIn.addEventListener("change", async (e) => {
    for (const f of Array.from(e.target.files)) {
      const fd = new FormData();
      fd.append("file", f);
      await api(`/api/cases/${c.case_id}/files`, { method: "POST", body: fd });
    }
    showToast("Uploaded to Original Files.", "ok");
    await refreshWorkspace();
  });
  const tn = pane.querySelector("#btn-of-toggle-note");
  if (tn) tn.addEventListener("click", () => { state.noteComposerOpen = !state.noteComposerOpen; renderMain(); });
  const nf = pane.querySelector("#of-note-form");
  if (nf) nf.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData();
    fd.append("title", pane.querySelector("#of-note-title").value.trim());
    fd.append("content_text", pane.querySelector("#of-note-body").value.trim());
    await api(`/api/cases/${c.case_id}/files`, { method: "POST", body: fd });
    state.noteComposerOpen = false;
    showToast("Saved note to Original Files.", "ok");
    await refreshWorkspace();
  });
  pane.querySelectorAll("[data-select-file]").forEach((b) =>
    b.addEventListener("click", () => { state.selectedFileByCase[c.case_id] = b.getAttribute("data-select-file"); renderMain(); })
  );
  const wb = pane.querySelector("#btn-of-wrap");
  if (wb) wb.addEventListener("click", () => { state.inboxWrapLines = !state.inboxWrapLines; renderMain(); });
  const cb = pane.querySelector("#btn-of-copy");
  if (cb) {
    const selName = state.selectedFileByCase[c.case_id] || (c.files[0] && c.files[0].filename);
    const selFile = c.files.find((f) => f.filename === selName) || c.files[0];
    cb.addEventListener("click", () => {
      if (selFile && navigator.clipboard) navigator.clipboard.writeText(selFile.content_text || "").catch(() => {});
      showToast("Copied file text to clipboard.", "ok");
    });
  }
}

function buildPlantBudgetHtml(c) {
  const doa = c.doa_evaluation || {};
  return `
    <div class="space-y-4">
      <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
        <div class="px-4 py-3 bg-slate-50/70 border-b border-slate-200 flex items-center justify-between">
          <div><h2 class="text-xs font-semibold uppercase tracking-wider text-slate-700">Per-Plant Stock Segregation & Float</h2><p class="text-[11px] text-slate-500">Usable (LABST), QA Hold (INSME), Blocked/Scrap (SPEME), and CM Consignment/Turnkey kept strictly separate.</p></div>
          <span class="px-2 py-0.5 rounded bg-slate-200/70 text-slate-700 mono text-[11px] font-semibold">Critical Path: ${c.critical_path_weeks}w</span>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full text-xs text-left">
            <thead class="bg-slate-50 text-slate-500 border-b text-[11px] uppercase tracking-wider">
              <tr><th class="px-4 py-2.5">Plant</th><th class="px-4 py-2.5">Usable</th><th class="px-4 py-2.5">QA Hold</th><th class="px-4 py-2.5">Scrap/Blk</th><th class="px-4 py-2.5">CM Stock</th><th class="px-4 py-2.5">Burn/wk</th><th class="px-4 py-2.5">Cover</th><th class="px-4 py-2.5">Float</th></tr>
            </thead>
            <tbody class="divide-y divide-slate-100">
              ${c.plants.length ? c.plants.map((p) => `<tr class="hover:bg-slate-50/60">
                <td class="px-4 py-3 font-semibold text-slate-900 mono">${esc(p.plant_code)}</td>
                <td class="px-4 py-3 mono font-semibold text-slate-900">${Number(p.usable_qty).toLocaleString()}</td>
                <td class="px-4 py-3 mono text-amber-700">${Number(p.qa_hold_qty).toLocaleString()}</td>
                <td class="px-4 py-3 mono text-rose-700">${Number(p.blocked_scrap_qty).toLocaleString()}</td>
                <td class="px-4 py-3 mono text-slate-500">${Number(p.cm_consignment_qty + p.cm_turnkey_qty).toLocaleString()}</td>
                <td class="px-4 py-3 mono">${p.weekly_burn !== null ? `${p.weekly_burn}/wk` : `<span class="px-2 py-0.5 rounded bg-rose-50 text-rose-700 border border-rose-200 font-semibold text-[10px]">${esc(p.burn_status)}</span>`}</td>
                <td class="px-4 py-3 mono">${p.cover_weeks !== null ? `${p.cover_weeks}w` : "—"}</td>
                <td class="px-4 py-3 mono font-semibold ${(p.float_weeks ?? 0) < 0 ? "text-rose-700" : "text-emerald-700"}">${p.float_weeks !== null ? `${p.float_weeks}w` : "Missing"}</td>
              </tr>`).join("") : `<tr><td colspan="8" class="px-4 py-6 text-center text-slate-500">No Plant Data linked yet. Upload tables in Plant Data and click Recalculate Active PCNs.</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2 text-xs">
          <div class="flex items-center justify-between border-b border-slate-100 pb-2">
            <span class="font-semibold uppercase tracking-wider text-slate-600 text-[11px]">NCNR LTB Commitment Gate</span>
            <span class="px-2 py-0.5 rounded text-[10px] font-semibold ${doa.ltb_doa_required ? "bg-amber-50 text-amber-800 border border-amber-200" : "bg-emerald-50 text-emerald-700"}">${doa.ltb_doa_required ? "DoA Required" : "Within Cap"}</span>
          </div>
          <div class="flex justify-between"><span>LTB Total:</span><strong class="mono">$${Number(doa.ltb_amount_usd || 0).toLocaleString()}</strong></div>
          <div class="flex justify-between"><span>Playbook Cap:</span><span class="mono">$${Number(doa.playbook_ltb_cap_usd || 0).toLocaleString()}</span></div>
          <div class="flex justify-between"><span>Routed Approver:</span><strong class="text-blue-700">${esc((doa.ltb_approver && doa.ltb_approver.name) || "—")}</strong></div>
        </div>
        <div class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2 text-xs">
          <div class="flex items-center justify-between border-b border-slate-100 pb-2">
            <span class="font-semibold uppercase tracking-wider text-slate-600 text-[11px]">ASC 330 E&O Write-Off Gate</span>
            <span class="px-2 py-0.5 rounded text-[10px] font-semibold ${doa.eo_doa_required ? "bg-rose-50 text-rose-700 border border-rose-200" : "bg-emerald-50 text-emerald-700"}">${doa.eo_doa_required ? "Separate Write-Off Gate" : "Within Cap"}</span>
          </div>
          <div class="flex justify-between"><span>E&O Reserve:</span><strong class="mono">$${Number(doa.eo_amount_usd || 0).toLocaleString()}</strong></div>
          <div class="flex justify-between"><span>Playbook Cap:</span><span class="mono">$${Number(doa.playbook_eo_cap_usd || 0).toLocaleString()}</span></div>
          <div class="flex justify-between"><span>Routed Approver:</span><strong class="text-blue-700">${esc((doa.eo_approver && doa.eo_approver.name) || "—")}</strong></div>
        </div>
      </div>

      <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
        <div class="px-4 py-3 bg-slate-50/70 border-b border-slate-200 flex items-center justify-between">
          <h2 class="text-xs font-semibold uppercase tracking-wider text-slate-700">Budget Ledger Lines</h2>
          <span class="mono font-bold text-xs text-slate-900">Total: $${Number(c.budget_total_usd || 0).toLocaleString()}</span>
        </div>
        <div class="divide-y divide-slate-100">
          ${c.budget.length ? c.budget.map((b) => `<div class="px-4 py-2.5 flex justify-between text-xs"><div><strong class="text-slate-900">${esc(b.item)}</strong> <span class="text-slate-500 mono text-[11px]">[${esc(b.bucket)}]</span></div><span class="mono font-semibold">$${Number(b.amount_usd).toLocaleString()}</span></div>`).join("") : `<div class="p-5 text-xs text-slate-500 text-center">No budget lines logged.</div>`}
        </div>
      </div>
    </div>`;
}

function buildShopFloorHtml(c) {
  const canEdit = c.status !== "archived" && state.role !== "Read-Only Auditor";
  return `
    <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
      <div class="px-4 py-3 bg-slate-50/70 border-b border-slate-200 flex items-center justify-between">
        <div><h2 class="text-xs font-semibold uppercase tracking-wider text-slate-700">Shop-Floor Verification Matrix</h2><p class="text-[11px] text-slate-500">Logging FAIL triggers an isolated remediation loop without resetting unrelated branches.</p></div>
        <span class="mono text-[11px] text-slate-500">${c.readings.length} check(s)</span>
      </div>
      <table class="w-full text-xs text-left">
        <thead class="bg-slate-50 text-slate-500 border-b text-[11px] uppercase tracking-wider"><tr><th class="px-4 py-2.5">Category</th><th class="px-4 py-2.5">Check</th><th class="px-4 py-2.5">Actual</th><th class="px-4 py-2.5">Status</th><th class="px-4 py-2.5 text-right">Log</th></tr></thead>
        <tbody class="divide-y divide-slate-100">
          ${c.readings.length ? c.readings.map((r) => `<tr class="hover:bg-slate-50/60">
            <td class="px-4 py-3 font-semibold text-slate-900">${esc(r.cat)}</td>
            <td class="px-4 py-3 text-slate-700">${esc(r.check)}</td>
            <td class="px-4 py-3 mono text-slate-800">${esc(r.actual)}</td>
            <td class="px-4 py-3"><span class="px-2 py-0.5 rounded border text-[10px] font-semibold mono ${r.status === "PASS" ? "bg-emerald-50 text-emerald-700 border-emerald-200" : r.status === "FAIL" ? "bg-rose-50 text-rose-700 border-rose-200" : "bg-slate-100 text-slate-600 border-slate-200"}">${esc(r.status)}</span></td>
            <td class="px-4 py-3 text-right space-x-1">${canEdit ? `<button data-rd-set="${esc(r.id)}::PASS" class="px-2.5 py-1 rounded bg-emerald-50 hover:bg-emerald-100 text-emerald-800 border border-emerald-200 text-[11px] font-medium">Pass</button><button data-rd-set="${esc(r.id)}::FAIL" class="px-2.5 py-1 rounded bg-rose-50 hover:bg-rose-100 text-rose-800 border border-rose-200 text-[11px] font-medium">Fail</button>` : "—"}</td>
          </tr>`).join("") : `<tr><td colspan="5" class="px-4 py-6 text-center text-slate-500">No shop-floor readings logged yet.</td></tr>`}
        </tbody>
      </table>
    </div>`;
}

function wireShopFloorEvents(pane, c) {
  pane.querySelectorAll("[data-rd-set]").forEach((b) =>
    b.addEventListener("click", async () => {
      const [rid, status] = b.getAttribute("data-rd-set").split("::");
      await api(`/api/cases/${c.case_id}/readings/${rid}`, { method: "POST", body: JSON.stringify({ status, actual: status === "PASS" ? "Within spec" : "Out of spec" }) });
      showToast(`Reading ${rid} logged as ${status}.`, status === "FAIL" ? "warn" : "ok");
      await refreshWorkspace();
    })
  );
}

function buildApprovalsTasksHtml(c) {
  const canEdit = c.status !== "archived" && state.role !== "Read-Only Auditor";
  return `
    <div class="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
      <div class="lg:col-span-7 bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
        <div class="px-4 py-3 bg-slate-50/70 border-b border-slate-200 flex items-center justify-between">
          <h2 class="text-xs font-semibold uppercase tracking-wider text-slate-700">Execution Tasks (${c.tasks.length})</h2>
          ${canEdit ? `<button id="btn-case-add-task" class="px-2.5 py-1 rounded-lg bg-blue-700 hover:bg-blue-800 text-white text-[11px] font-medium">+ Add Task</button>` : ""}
        </div>
        <div class="divide-y divide-slate-100">
          ${c.tasks.length ? c.tasks.map((t) => `
            <div class="px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-xs hover:bg-slate-50/60">
              <div class="flex items-start gap-2.5 min-w-0 flex-1">
                <input type="checkbox" data-task-check="${esc(c.case_id)}::${esc(t.id)}" ${t.done ? "checked" : ""} ${canEdit ? "" : "disabled"} class="mt-0.5" />
                <div class="min-w-0">
                  <div class="font-medium ${t.done ? "line-through text-slate-400" : "text-slate-900"}">${esc(t.title)}</div>
                  <div class="text-[11px] text-slate-500 mt-0.5 flex flex-wrap items-center gap-1.5">
                    <span>${esc(getEmployeeName(t.owner_id))}</span>
                    ${t.delegated_from ? `<span class="px-1.5 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 text-[10px]">OOO from ${esc(t.delegated_from)}</span>` : ""}
                    <span class="mono text-[10px] text-slate-400">· SLA ${t.sla_hours}h</span>
                    ${t.escalated ? `<span class="px-1.5 py-0.5 rounded bg-rose-50 text-rose-700 border border-rose-200 text-[10px] font-semibold">ESCALATED</span>` : ""}
                  </div>
                </div>
              </div>
              ${canEdit && !t.done ? `<button data-task-nudge="${esc(c.case_id)}::${esc(t.id)}" class="px-2.5 py-1 rounded border border-slate-200 bg-white hover:bg-slate-50 text-[11px] font-medium">${t.nudged ? "Nudged ✓" : "Nudge"}</button>` : ""}
            </div>`).join("") : `<div class="p-6 text-center text-xs text-slate-500">No tasks assigned yet.</div>`}
        </div>
      </div>

      <div class="lg:col-span-5 space-y-3">
        <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
          <div class="px-4 py-3 bg-slate-50/70 border-b border-slate-200"><h2 class="text-xs font-semibold uppercase tracking-wider text-slate-700">Internal DoA Approvals (${c.approvals.length})</h2></div>
          <div class="divide-y divide-slate-100">
            ${c.approvals.length ? c.approvals.map((a) => `
              <div class="group relative p-4 space-y-2 text-xs ${a.status === "STALE" ? "bg-rose-50/40" : ""}">
                <div class="flex justify-between items-start gap-2">
                  <div>
                    <div class="font-semibold text-slate-900">${esc(a.title)}</div>
                    <div class="text-[11px] text-slate-500 mt-0.5">${esc(a.why)}</div>
                    ${a.stale_reason ? `<div class="mt-1.5 text-[11px] text-rose-800 bg-rose-100/80 border border-rose-200 px-2.5 py-1 rounded"><strong>STALE (${esc(a.stale_trigger_event_id)}):</strong> ${esc(a.stale_reason)}</div>` : ""}
                  </div>
                  <div class="flex items-center gap-1.5 shrink-0">
                    ${a.status === "STALE" ? `<button type="button" data-ai-stale="${esc(a.id)}" class="opacity-0 group-hover:opacity-100 transition px-1.5 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200 text-[10px] font-semibold" title="AI Insight">✦</button>` : ""}
                    <span class="px-2 py-0.5 rounded border text-[10px] font-semibold mono ${a.status === "STALE" ? "bg-rose-100 text-rose-800 border-rose-300" : a.status === "APPROVED" ? "bg-emerald-50 text-emerald-700 border-emerald-200" : "bg-slate-100 text-slate-700"}">${esc(a.status)}</span>
                  </div>
                </div>
                ${canEdit && (a.status === "PENDING" || a.status === "STALE") ? `<div class="flex justify-end gap-2 pt-1"><button data-apr-dec="${esc(a.id)}::REJECTED" class="px-2.5 py-1 rounded border border-rose-200 bg-rose-50 text-rose-700 text-[11px]">Reject</button><button data-apr-dec="${esc(a.id)}::APPROVED" class="px-3 py-1 rounded bg-blue-700 text-white text-[11px] font-medium">${a.status === "STALE" ? "Re-Confirm & Approve" : "Approve"}</button></div>` : ""}
              </div>`).join("") : `<div class="p-5 text-xs text-slate-500 text-center">No approval gates yet.</div>`}
          </div>
        </div>

        <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
          <div class="px-4 py-3 bg-slate-50/70 border-b border-slate-200"><h2 class="text-xs font-semibold uppercase tracking-wider text-slate-700">External OEM / Regulatory Gates</h2></div>
          <div class="divide-y divide-slate-100">
            ${c.external_gates.length ? c.external_gates.map((eg) => `
              <div class="px-4 py-3 flex items-center justify-between gap-2 text-xs">
                <div><div class="font-semibold text-slate-900">${esc(eg.body)} — ${esc(eg.doc)}</div><div class="text-[11px] text-slate-500">${esc(eg.note)}</div></div>
                <span class="px-2 py-0.5 rounded border text-[10px] font-semibold mono">${esc(eg.status)}</span>
              </div>`).join("") : `<div class="p-5 text-xs text-slate-500 text-center">No external gates logged.</div>`}
          </div>
        </div>
      </div>
    </div>`;
}

function wireApprovalsTasksEvents(pane, c) {
  const addBtn = pane.querySelector("#btn-case-add-task");
  if (addBtn) addBtn.addEventListener("click", () => openTaskModal(c.case_id));
  pane.querySelectorAll("[data-task-check]").forEach((cb) =>
    cb.addEventListener("change", async () => {
      const [cid, tid] = cb.getAttribute("data-task-check").split("::");
      await api(`/api/cases/${cid}/tasks/${tid}/complete`, { method: "POST", body: JSON.stringify({ done: cb.checked }) });
      await refreshWorkspace();
    })
  );
  pane.querySelectorAll("[data-task-nudge]").forEach((b) =>
    b.addEventListener("click", async () => {
      const [cid, tid] = b.getAttribute("data-task-nudge").split("::");
      await api(`/api/cases/${cid}/tasks/${tid}/nudge`, { method: "POST" });
      showToast("SLA reminder logged.", "ok");
      await refreshWorkspace();
    })
  );
  pane.querySelectorAll("[data-apr-dec]").forEach((b) =>
    b.addEventListener("click", async () => {
      const [aid, decision] = b.getAttribute("data-apr-dec").split("::");
      await api(`/api/cases/${c.case_id}/approvals/${aid}/decide`, { method: "POST", body: JSON.stringify({ decision }) });
      showToast(`Approval ${aid} → ${decision}.`, "ok");
      await refreshWorkspace();
    })
  );
}

function buildCutoverAuditHtml(c) {
  const canEdit = c.status !== "archived" && state.role !== "Read-Only Auditor";
  return `
    <div class="space-y-4">
      <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
        <div class="px-4 py-3 bg-slate-50/70 border-b border-slate-200 flex flex-wrap items-center justify-between gap-2">
          <div><h2 class="text-xs font-semibold uppercase tracking-wider text-slate-700">Staggered Cutover & MES Breakpoints</h2><p class="text-[11px] text-slate-500">Deterministic breakpoint invariant: old_rev_end = new_rev_start - 1</p></div>
          <div class="flex gap-2">
            <button id="btn-export-audit" class="px-3 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-xs font-medium">Export Ledger</button>
            ${canEdit ? `<button id="btn-archive-pcn" class="px-3 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-xs font-medium">Archive PCN</button>` : ""}
          </div>
        </div>
        <table class="w-full text-xs text-left">
          <thead class="bg-slate-50 border-b text-slate-500 text-[11px] uppercase tracking-wider"><tr><th class="px-4 py-2.5">Plant</th><th class="px-4 py-2.5">Stage</th><th class="px-4 py-2.5">Old End → New Start</th><th class="px-4 py-2.5">Set Breakpoint</th><th class="px-4 py-2.5 text-right">Dock Gate</th></tr></thead>
          <tbody class="divide-y divide-slate-100">
            ${c.plants.map((p) => `<tr class="hover:bg-slate-50/60">
              <td class="px-4 py-3 font-semibold mono">${esc(p.plant_code)}</td>
              <td class="px-4 py-3">${esc(p.cutover_stage)}</td>
              <td class="px-4 py-3 mono text-slate-800">${esc(p.breakpoint_old_end)} → ${esc(p.breakpoint_new_start)}</td>
              <td class="px-4 py-3">${canEdit ? `<div class="flex items-center gap-1"><input data-bp-input="${esc(p.plant_code)}" type="text" placeholder="e.g. DC 2714" class="w-24 px-2 py-1 rounded border border-slate-200 mono text-[11px]" /><button data-bp-save="${esc(p.plant_code)}" class="px-2 py-1 rounded bg-slate-900 text-white text-[10px]">Lock</button></div>` : "—"}</td>
              <td class="px-4 py-3 text-right">${canEdit ? `<button data-toggle-gate="${esc(p.plant_code)}::${p.gate_active ? "0" : "1"}" class="px-3 py-1 rounded text-[11px] font-semibold ${p.gate_active ? "bg-emerald-600 text-white" : "bg-slate-200 text-slate-700"}">${p.gate_active ? "Gate Active ✓" : "Gate Off"}</button>` : (p.gate_active ? "Active" : "Off")}</td>
            </tr>`).join("")}
          </tbody>
        </table>
      </div>
    </div>`;
}

function wireCutoverAuditEvents(pane, c) {
  pane.querySelectorAll("[data-toggle-gate]").forEach((b) =>
    b.addEventListener("click", async () => {
      const [pcode, val] = b.getAttribute("data-toggle-gate").split("::");
      await api(`/api/cases/${c.case_id}/plants/${pcode}/cutover`, { method: "POST", body: JSON.stringify({ gate_active: val === "1" }) });
      await refreshWorkspace();
    })
  );
  pane.querySelectorAll("[data-bp-save]").forEach((b) =>
    b.addEventListener("click", async () => {
      const pcode = b.getAttribute("data-bp-save");
      const inp = pane.querySelector(`[data-bp-input="${pcode}"]`);
      if (!inp || !inp.value.trim()) return;
      await api(`/api/cases/${c.case_id}/plants/${pcode}/cutover`, { method: "POST", body: JSON.stringify({ breakpoint_new_start: inp.value.trim() }) });
      showToast(`Locked ${pcode} MES breakpoint.`, "ok");
      await refreshWorkspace();
    })
  );
  const exp = pane.querySelector("#btn-export-audit");
  if (exp) exp.addEventListener("click", () => {
    const txt = c.ledger.map((e) => `[${e.short_id} | ${e.created_at}] ${e.actor_id} (${e.event_type}): ${e.ripple_summary}`).join("\n");
    if (navigator.clipboard) navigator.clipboard.writeText(txt).catch(() => {});
    showToast("Ledger copied to clipboard.", "ok");
  });
  const arch = pane.querySelector("#btn-archive-pcn");
  if (arch) arch.addEventListener("click", async () => {
    await api(`/api/cases/${c.case_id}/archive`, { method: "POST" });
    showToast(`${c.case_id} archived.`, "ok");
    await refreshWorkspace();
  });
}

// ---------- PLANT DATA VIEW ----------
function renderPlantDataView(pane) {
  const canEdit = state.role !== "Read-Only Auditor";
  const f = state.plantDataTables.find((x) => x.table_name === state.route.dataFile) || state.plantDataTables[0];
  pane.innerHTML = `
    <div class="max-w-7xl mx-auto space-y-4 fade-in">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div class="flex items-center gap-2">
            <h1 class="text-lg font-semibold text-slate-900">Plant Data${f ? ` / ${esc(f.table_name)}` : ""}</h1>
            ${f ? `<span class="px-2 py-0.5 rounded bg-slate-200/80 text-slate-700 mono text-[11px] font-semibold">${esc(f.metadata.table_type || "GENERIC")}</span>` : ""}
          </div>
          <p class="text-xs text-slate-500 mt-0.5">${f ? `${f.rows.length} rows · Banner lines skipped: ${(f.metadata.banner_lines || []).length} · Deduped: ${f.metadata.deduped_rows || 0} · Synced: ${esc(f.last_synced_at)}` : "Upload raw ERP/PLM/EMS exports."}</p>
        </div>
        ${canEdit ? `<div class="flex gap-2">
          <button id="btn-pd-upload" class="px-3 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-xs font-medium text-blue-700 shadow-xs">+ Upload / Paste Table</button>
          <button id="btn-pd-recalc" class="px-3.5 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-xs font-medium shadow-xs">Recalculate Active PCNs</button>
        </div>` : ""}
      </div>
      ${canEdit ? `
        <div id="pd-dropzone" class="rounded-xl border-2 border-dashed border-slate-300 bg-slate-50/70 hover:border-blue-400 transition p-4 flex flex-wrap items-center justify-between gap-3">
          <div class="text-xs text-slate-600">
            <span class="font-semibold text-slate-800">Drop multiple Plant Data exports here</span>
            <span class="text-slate-500 ml-1">(.csv, .tsv, nested EMS .json — auto-detects headers &amp; quarantines #REF!/NULL)</span>
          </div>
          <label class="px-3 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-xs font-medium text-blue-700 cursor-pointer shadow-xs">+ Drop / Select Files<input id="pd-multi-file" type="file" multiple accept=".csv,.tsv,.json,.txt" class="hidden" /></label>
        </div>` : ""}
      ${f && f.anomalies && f.anomalies.length ? `
        <div class="rounded-xl bg-amber-50 border border-amber-200 p-3.5 text-xs text-amber-950">
          <strong class="uppercase tracking-wider text-[11px]">Quarantined Data Anomalies (${f.anomalies.length}) — Never Coerced to 0:</strong>
          <div class="mt-1.5 flex flex-wrap gap-1.5">${f.anomalies.map((a) => `<span class="px-2 py-0.5 rounded bg-white border border-amber-300 mono text-[11px]">${esc(a.type)} · ${esc(a.plant_code)}/${esc(a.ipn)}: ${esc(a.raw_value)}</span>`).join("")}</div>
        </div>` : ""}
      ${f ? `
        <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-x-auto">
          <table class="w-full text-xs text-left">
            <thead class="bg-slate-50 text-slate-500 border-b text-[11px] uppercase tracking-wider"><tr><th class="px-3 py-2.5 w-10 text-right">#</th>${f.columns.map((c) => `<th class="px-3.5 py-2.5 font-semibold whitespace-nowrap">${esc(c)}</th>`).join("")}</tr></thead>
            <tbody class="divide-y divide-slate-100">
              ${f.rows.map((rw, ri) => `<tr class="hover:bg-slate-50/70"><td class="px-3 py-2 text-right mono text-slate-400 select-none">${ri + 1}</td>${rw.map((cell, ci) => {
                const isEd = state.editingCell && state.editingCell.r === ri && state.editingCell.c === ci;
                if (isEd) return `<td class="px-2 py-1"><input id="pd-cell-input" type="text" value="${esc(cell)}" class="w-full px-2 py-1 border border-blue-500 rounded mono text-xs bg-white" /></td>`;
                const isBad = ["NULL", "N/A", "#REF!", "#N/A"].includes(String(cell).trim().toUpperCase());
                return `<td data-pd-cell="${ri}::${ci}" class="group relative px-3.5 py-2 mono ${isBad ? "text-rose-700 font-semibold bg-rose-50/40" : "text-slate-700"} ${canEdit ? "cursor-pointer hover:bg-blue-50" : ""}">${esc(cell)}${isBad ? `<button type="button" data-ai-bad="${ri}::${ci}" class="opacity-0 group-hover:opacity-100 transition ml-1.5 px-1 rounded bg-blue-100 text-blue-700 text-[10px] font-bold" title="AI Insight">✦</button>` : ""}</td>`;
              }).join("")}</tr>`).join("")}
            </tbody>
          </table>
        </div>` : `<div class="bg-white rounded-xl border border-slate-200 p-10 text-center text-xs text-slate-500">No Plant Data tables uploaded yet.</div>`}
    </div>`;

  const upBtn = pane.querySelector("#btn-pd-upload");
  if (upBtn) upBtn.addEventListener("click", () => document.getElementById("plant-table-modal").classList.remove("hidden"));
  const uploadPlantFiles = async (files) => {
    const arr = Array.from(files || []);
    if (!arr.length) return;
    let totalRows = 0;
    let totalAnom = 0;
    for (const file of arr) {
      const fd = new FormData();
      fd.append("file", file);
      const res = await api("/api/plant-data/upload", { method: "POST", body: fd });
      totalRows += res.rows || 0;
      totalAnom += (res.anomalies || []).length;
    }
    showToast(`Ingested ${arr.length} plant file(s): ${totalRows} row(s), ${totalAnom} anomaly(ies).`, "ok");
    await refreshWorkspace();
    navigate({ type: "plant_data", dataFile: arr[arr.length - 1].name });
  };
  const pdMulti = pane.querySelector("#pd-multi-file");
  if (pdMulti) pdMulti.addEventListener("change", (e) => uploadPlantFiles(e.target.files));
  const pdDz = pane.querySelector("#pd-dropzone");
  if (pdDz) {
    pdDz.addEventListener("dragover", (e) => { e.preventDefault(); pdDz.classList.add("border-blue-500", "bg-blue-50/40"); });
    pdDz.addEventListener("dragleave", () => pdDz.classList.remove("border-blue-500", "bg-blue-50/40"));
    pdDz.addEventListener("drop", (e) => { e.preventDefault(); pdDz.classList.remove("border-blue-500", "bg-blue-50/40"); uploadPlantFiles(e.dataTransfer.files); });
  }
  const recBtn = pane.querySelector("#btn-pd-recalc");
  if (recBtn) recBtn.addEventListener("click", () => withButtonLoading(recBtn, async () => {
    const res = await api("/api/plant-data/sync", { method: "POST" });
    showToast(`Delta sync emitted ${res.synced_events} PLANT_SYNC event(s).`, "ok");
    await refreshWorkspace();
  }));
  if (f && canEdit) {
    pane.querySelectorAll("[data-ai-bad]").forEach((btn) =>
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const [r, c] = btn.getAttribute("data-ai-bad").split("::").map(Number);
        showHoverAiPopover(btn, "quarantine_cell", {
          table_name: f.table_name,
          row_index: r,
          col_name: f.columns[c] || `Col ${c}`,
          raw_value: f.rows[r]?.[c],
        });
      })
    );
    pane.querySelectorAll("[data-pd-cell]").forEach((td) =>
      td.addEventListener("click", () => {
        const [r, c] = td.getAttribute("data-pd-cell").split("::").map(Number);
        state.editingCell = { r, c };
        renderMain();
        const inp = document.getElementById("pd-cell-input");
        if (inp) { inp.focus(); inp.select(); }
      })
    );
    const inp = pane.querySelector("#pd-cell-input");
    if (inp) {
      const commit = async () => {
        const { r, c } = state.editingCell || {};
        if (r !== undefined) {
          f.rows[r][c] = inp.value.trim();
          state.editingCell = null;
          await api(`/api/plant-data/${encodeURIComponent(f.table_name)}/rows`, {
            method: "PUT",
            body: JSON.stringify({ columns: f.columns, rows: f.rows }),
          });
          await refreshWorkspace();
        }
      };
      inp.addEventListener("blur", commit);
      inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); commit(); } });
    }
  }
}

// ---------- PLAYBOOKS, ORG DIRECTORY & SLA RULES ----------
function renderPlaybooksView(pane) {
  const canEdit = state.role !== "Read-Only Auditor";
  pane.innerHTML = `
    <div class="max-w-7xl mx-auto space-y-5 fade-in">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div><h1 class="text-lg font-semibold text-slate-900">Playbooks & Rules</h1><p class="text-xs text-slate-500">Per-plant governance, Org/DoA matrix, and declarative SLA rules.</p></div>
        ${canEdit ? `<button id="btn-sla-sweep" class="px-3.5 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-xs font-medium shadow-xs">Run SLA Sweep</button>` : ""}
      </div>

      <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
        ${state.playbooks.length ? state.playbooks.map((pb) => `
          <div class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2 text-xs">
            <div class="flex items-center justify-between"><span class="mono font-bold text-blue-700 bg-blue-50 px-2 py-0.5 rounded">${esc(pb.plant_code)}</span><span class="mono text-[10px] text-slate-400">${esc(pb.locale_date_hint || "DMY")}</span></div>
            <div class="font-semibold text-sm text-slate-900">${esc(pb.name)}</div>
            <div class="text-slate-500">${esc(pb.standard || "Custom Standard")}</div>
            <div class="pt-2 border-t border-slate-100 space-y-1.5">
              <div class="flex justify-between"><span>Notice Window:</span><span class="mono font-semibold">${pb.notice_days} days</span></div>
              <div class="flex justify-between"><span>NCNR LTB Cap:</span><span class="mono font-semibold">$${Number(pb.ncnr_cap_usd).toLocaleString()}</span></div>
              <div class="flex justify-between"><span>E&O Write-Off Cap:</span><span class="mono font-semibold">$${Number(pb.eo_writeoff_cap_usd).toLocaleString()}</span></div>
            </div>
          </div>`).join("") : `<div class="col-span-3 bg-white rounded-xl border border-slate-200 p-6 text-center text-xs text-slate-500">No plant playbooks configured yet. Add one below.</div>`}
      </div>

      ${canEdit ? `
      <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
        <form id="form-add-pb" class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2.5 text-xs">
          <h3 class="font-semibold text-xs uppercase tracking-wider text-slate-600">Add / Update Plant Playbook</h3>
          <div class="grid grid-cols-2 gap-2">
            <input id="pb-code" required placeholder="Plant Code (e.g., IN01)" class="px-2.5 py-1.5 rounded border border-slate-200 mono" />
            <input id="pb-name" required placeholder="Plant Name" class="px-2.5 py-1.5 rounded border border-slate-200" />
            <input id="pb-std" placeholder="Standard (e.g., IATF 16949)" class="px-2.5 py-1.5 rounded border border-slate-200" />
            <input id="pb-notice" type="number" value="180" placeholder="Notice days" class="px-2.5 py-1.5 rounded border border-slate-200 mono" />
            <input id="pb-ltb" type="number" value="50000" placeholder="NCNR LTB Cap $" class="px-2.5 py-1.5 rounded border border-slate-200 mono" />
            <input id="pb-eo" type="number" value="10000" placeholder="E&O Cap $" class="px-2.5 py-1.5 rounded border border-slate-200 mono" />
          </div>
          <button type="submit" class="px-3.5 py-1.5 rounded-lg bg-blue-700 hover:bg-blue-800 text-white font-medium">Save Playbook</button>
        </form>

        <form id="form-import-emp" class="bg-white rounded-xl border border-slate-200 p-4 shadow-xs space-y-2.5 text-xs">
          <h3 class="font-semibold text-xs uppercase tracking-wider text-slate-600">Import Org & DoA Matrix (CSV/JSON)</h3>
          <textarea id="emp-raw" rows="4" placeholder="Paste employee_doa_matrix.csv..." class="w-full px-2.5 py-1.5 rounded border border-slate-200 mono text-[11px] bg-slate-50/50"></textarea>
          <button type="submit" class="px-3.5 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white font-medium">Import Employees (${state.employees.length} loaded)</button>
        </form>
      </div>` : ""}
    </div>`;

  const sw = pane.querySelector("#btn-sla-sweep");
  if (sw) sw.addEventListener("click", async () => {
    const res = await api("/api/sla/sweep", { method: "POST" });
    showToast(`SLA Sweep emitted ${res.events_emitted} event(s).`, "ok");
    await refreshWorkspace();
  });
  const fpb = pane.querySelector("#form-add-pb");
  if (fpb) fpb.addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/playbooks", {
      method: "POST",
      body: JSON.stringify({
        plant_code: pane.querySelector("#pb-code").value,
        name: pane.querySelector("#pb-name").value,
        standard: pane.querySelector("#pb-std").value,
        notice_days: Number(pane.querySelector("#pb-notice").value || 90),
        ncnr_cap_usd: Number(pane.querySelector("#pb-ltb").value || 50000),
        eo_writeoff_cap_usd: Number(pane.querySelector("#pb-eo").value || 10000),
      }),
    });
    showToast("Playbook saved.", "ok");
    await refreshWorkspace();
  });
  const femp = pane.querySelector("#form-import-emp");
  if (femp) femp.addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = await api("/api/employees/import", {
      method: "POST",
      body: JSON.stringify({ filename: "employee_doa_matrix.csv", raw_text: pane.querySelector("#emp-raw").value }),
    });
    showToast(`Imported ${res.imported} employee(s).`, "ok");
    await refreshWorkspace();
  });
}

// ---------- OTHER ROOT VIEWS ----------
function renderMyWorkView(pane) {
  const tasks = allTasks(true);
  pane.innerHTML = `
    <div class="max-w-7xl mx-auto space-y-4 fade-in">
      <div class="flex items-center justify-between">
        <div><h1 class="text-lg font-semibold text-slate-900">My Work</h1><p class="text-xs text-slate-500">Active tasks and sign-offs waiting in your queue.</p></div>
        <span class="px-2.5 py-0.5 rounded-full bg-slate-200/80 text-slate-700 text-[11px] font-semibold mono">${tasks.length} open</span>
      </div>
      <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
        ${tasks.length ? `
          <table class="w-full text-xs text-left">
            <thead class="bg-slate-50 text-slate-500 border-b text-[11px] uppercase tracking-wider"><tr><th class="px-4 py-2.5">PCN</th><th class="px-4 py-2.5">Task</th><th class="px-4 py-2.5">Owner</th><th class="px-4 py-2.5">Priority</th><th class="px-4 py-2.5 text-right">SLA</th></tr></thead>
            <tbody class="divide-y divide-slate-100">
              ${tasks.map((t) => `<tr class="hover:bg-slate-50/60">
                <td class="px-4 py-3"><button data-jump="${esc(t.case_id)}" class="mono font-semibold text-blue-700 hover:underline">${esc(t.case_id)}</button></td>
                <td class="px-4 py-3 font-medium text-slate-900">${esc(t.title)}</td>
                <td class="px-4 py-3 text-slate-600">${esc(getEmployeeName(t.owner_id))}</td>
                <td class="px-4 py-3"><span class="px-2 py-0.5 rounded border text-[10px] font-semibold ${t.priority === "Blocking" ? "bg-rose-50 text-rose-700 border-rose-200" : "bg-slate-100 text-slate-600"}">${esc(t.priority)}</span></td>
                <td class="px-4 py-3 text-right mono text-slate-500">${t.sla_hours}h</td>
              </tr>`).join("")}
            </tbody>
          </table>` : `<div class="p-10 text-center text-xs text-slate-500">All clear — no open tasks.</div>`}
      </div>
    </div>`;
  pane.querySelectorAll("[data-jump]").forEach((b) => b.addEventListener("click", () => navigate({ type: "case", caseId: b.getAttribute("data-jump"), sub: "Approvals & Tasks" })));
}

function renderTeamOverview(pane) {
  const members = [{ employee_id: "Unassigned", name: "Unassigned", role: "Needs Owner", status: "ACTIVE", primary_plants: [] }, ...state.employees];
  pane.innerHTML = `
    <div class="max-w-7xl mx-auto space-y-4 fade-in">
      <div><h1 class="text-lg font-semibold text-slate-900">Team & Pending</h1><p class="text-xs text-slate-500">Cross-functional accountability, OOO status, and plant-scoped DoA caps.</p></div>
      <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-x-auto">
        <table class="w-full text-xs text-left">
          <thead class="bg-slate-50 border-b text-slate-500 text-[11px] uppercase tracking-wider"><tr><th class="px-4 py-2.5">Member</th><th class="px-4 py-2.5">Role</th><th class="px-4 py-2.5">Plants</th><th class="px-4 py-2.5">Status</th><th class="px-4 py-2.5 text-right">Open Tasks</th></tr></thead>
          <tbody class="divide-y divide-slate-100">
            ${members.map((m) => `<tr class="hover:bg-slate-50/60">
              <td class="px-4 py-3 font-semibold text-slate-900">${esc(m.name)}</td>
              <td class="px-4 py-3 text-slate-600">${esc(m.role)}</td>
              <td class="px-4 py-3 mono text-[11px] text-slate-500">${esc((m.primary_plants || []).join(", ") || "—")}</td>
              <td class="px-4 py-3"><span class="px-2 py-0.5 rounded border text-[10px] font-semibold mono ${String(m.status).startsWith("OOO") ? "bg-amber-50 text-amber-800 border-amber-200" : "bg-emerald-50 text-emerald-700 border-emerald-200"}">${esc(m.status)}</span></td>
              <td class="px-4 py-3 text-right mono font-semibold">${allTasks(true).filter((t) => t.owner_id === m.employee_id).length}</td>
            </tr>`).join("")}
          </tbody>
        </table>
      </div>
    </div>`;
}

function renderTeamMemberView(pane) {
  const tasks = allTasks(true).filter((t) => t.owner_id === state.route.memberId);
  pane.innerHTML = `
    <div class="max-w-7xl mx-auto space-y-4 fade-in">
      <div class="flex items-center justify-between"><h1 class="text-lg font-semibold text-slate-900">${esc(getEmployeeName(state.route.memberId))}</h1><span class="mono text-xs text-slate-500">${tasks.length} open</span></div>
      <div class="bg-white rounded-xl border border-slate-200 shadow-xs divide-y divide-slate-100">${tasks.length ? tasks.map((t) => `<div class="px-4 py-3 flex justify-between text-xs"><span class="font-medium text-slate-900"><span class="mono text-blue-700 mr-2">${esc(t.case_id)}</span>${esc(t.title)}</span><span class="mono text-slate-400">SLA ${t.sla_hours}h</span></div>`).join("") : `<div class="p-8 text-center text-xs text-slate-500">No open tasks.</div>`}</div>
    </div>`;
}

function renderFolderListView(pane, isArchive = false) {
  const list = state.cases.filter((c) => (isArchive ? c.status === "archived" : c.status === "active"));
  const canEdit = !isArchive && state.role !== "Read-Only Auditor";
  pane.innerHTML = `
    <div class="max-w-7xl mx-auto space-y-4 fade-in">
      <div class="flex justify-between items-center">
        <div><h1 class="text-lg font-semibold text-slate-900">${isArchive ? "Completed Archive" : "Active PCNs"}</h1><p class="text-xs text-slate-500">${list.length} case(s) tracked in append-only ledger.</p></div>
        ${canEdit ? `<button id="btn-list-new-pcn" class="px-3.5 py-1.5 rounded-lg bg-blue-700 hover:bg-blue-800 text-white text-xs font-medium shadow-xs">+ New PCN</button>` : ""}
      </div>
      <div class="bg-white rounded-xl border border-slate-200 shadow-xs overflow-hidden">
        ${list.length ? `
          <table class="w-full text-xs text-left">
            <thead class="bg-slate-50 border-b text-slate-500 text-[11px] uppercase tracking-wider"><tr><th class="px-4 py-2.5">PCN Folder</th><th class="px-4 py-2.5">MPN / IPN</th><th class="px-4 py-2.5">Supplier</th><th class="px-4 py-2.5">Route</th><th class="px-4 py-2.5 text-right">Events</th></tr></thead>
            <tbody class="divide-y divide-slate-100">
              ${list.map((c) => `<tr data-row-open="${esc(c.case_id)}" class="hover:bg-slate-50 cursor-pointer">
                <td class="px-4 py-3 font-semibold text-blue-700 mono">${esc(c.folder_name)}</td>
                <td class="px-4 py-3 mono text-slate-700">${esc(c.raw_mpn)} · ${esc(c.ipn)}</td>
                <td class="px-4 py-3 text-slate-700">${esc(c.supplier)}</td>
                <td class="px-4 py-3"><span class="px-2 py-0.5 rounded bg-slate-100 text-slate-700 text-[11px]">${esc(c.route_class)}</span></td>
                <td class="px-4 py-3 text-right mono text-slate-500">${c.ledger.length}</td>
              </tr>`).join("")}
            </tbody>
          </table>` : `<div class="p-10 text-center text-xs text-slate-500">No PCNs here yet.</div>`}
      </div>
    </div>`;
  const np = pane.querySelector("#btn-list-new-pcn");
  if (np) np.addEventListener("click", () => { state.pendingInboxObjectId = null; openNewPcnModal(""); });
  pane.querySelectorAll("[data-row-open]").forEach((r) => r.addEventListener("click", () => navigate({ type: "case", caseId: r.getAttribute("data-row-open"), sub: "Overview & Live Ledger" })));
}

function renderMain() {
  const pane = document.getElementById("main-pane");
  const t = state.route.type;
  if (t === "inbox") renderInboxView(pane);
  else if (t === "my_work") renderMyWorkView(pane);
  else if (t === "team_overview") renderTeamOverview(pane);
  else if (t === "team_member") renderTeamMemberView(pane);
  else if (t === "active_list") renderFolderListView(pane, false);
  else if (t === "archive_list") renderFolderListView(pane, true);
  else if (t === "plant_data") renderPlantDataView(pane);
  else if (t === "playbooks") renderPlaybooksView(pane);
  else renderCaseView(pane);
}

function renderAll() {
  renderBreadcrumbs();
  renderSidebar();
  renderMain();
}

// ---------- MODALS & GHOST DRAFTS ----------
let realityCaseId = null;
function attachGhostTab(inputEl, kind, getPayload) {
  if (!inputEl) return;
  inputEl.dataset.ghostText = "";
  if (!inputEl.dataset.ghostWired) {
    inputEl.dataset.ghostWired = "1";
    inputEl.addEventListener("keydown", (e) => {
      if (e.key === "Tab" && !inputEl.value.trim() && inputEl.dataset.ghostText) {
        e.preventDefault();
        inputEl.value = inputEl.dataset.ghostText;
      }
    });
  }
  api("/api/ai/inline-assist", { method: "POST", body: JSON.stringify({ kind, payload: getPayload() }) })
    .then((res) => {
      if (res && res.ghost_text) {
        inputEl.dataset.ghostText = res.ghost_text;
        inputEl.placeholder = `${res.ghost_text}  (Tab to accept)`;
      }
    })
    .catch(() => {});
}

function openRealityModal(cid) {
  realityCaseId = cid;
  const sumEl = document.getElementById("ru-summary");
  sumEl.value = "";
  document.getElementById("ru-plant").value = "";
  document.getElementById("ru-impact-type").value = "REALITY_UPDATE";
  renderImpactFields();
  document.getElementById("reality-modal").classList.remove("hidden");
  attachGhostTab(sumEl, "ghost_update", () => ({ case_id: cid }));
}
function renderImpactFields() {
  const t = document.getElementById("ru-impact-type").value;
  const box = document.getElementById("ru-impact-fields");
  if (t === "SCHEDULE_SLIP" || t === "AMENDMENT") {
    box.classList.remove("hidden");
    box.innerHTML = `<label class="block text-[11px] mb-1">Schedule delta (weeks)</label><input id="ru-weeks" type="number" step="0.5" value="3" class="w-full px-2.5 py-1.5 rounded border mono text-xs" />`;
  } else if (t === "BUDGET_LINE") {
    box.classList.remove("hidden");
    box.innerHTML = `<div class="grid grid-cols-3 gap-2"><input id="ru-b-item" placeholder="Line item" class="col-span-2 px-2 py-1 rounded border text-xs" /><input id="ru-b-amt" type="number" placeholder="USD" class="px-2 py-1 rounded border mono text-xs" /></div><select id="ru-b-bucket" class="w-full px-2 py-1 rounded border text-xs bg-white"><option value="LTB Material">LTB Material (NCNR)</option><option value="Lab NRE">Lab NRE</option><option value="E&O Reserve">E&O Reserve (ASC 330)</option></select>`;
  } else {
    box.classList.add("hidden");
    box.innerHTML = "";
  }
}

function openNewPcnModal(prefill = "") {
  document.getElementById("np-raw-text").value = prefill;
  document.getElementById("np-id").value = "";
  document.getElementById("np-supplier").value = "";
  document.getElementById("np-mpn").value = "";
  document.getElementById("np-ipn").value = "";
  document.getElementById("np-title").value = "";
  document.getElementById("new-pcn-modal").classList.remove("hidden");
}

function openTaskModal(caseId = null) {
  if (state.role === "Read-Only Auditor") { showToast("Read-Only Auditor cannot assign tasks.", "warn"); return; }
  const active = state.cases.filter((c) => c.status === "active");
  if (!active.length) { showToast("Create an active PCN first.", "warn"); return; }
  document.getElementById("tf-pcn").innerHTML = active.map((c) => `<option value="${esc(c.case_id)}">${esc(c.case_id)} · ${esc(c.base_mpn)}</option>`).join("");
  if (caseId) document.getElementById("tf-pcn").value = caseId;
  const members = [{ employee_id: "Unassigned", name: "Unassigned" }, ...state.employees];
  document.getElementById("tf-owner").innerHTML = members.map((m) => `<option value="${esc(m.employee_id)}">${esc(m.name)}</option>`).join("");
  const tfTitle = document.getElementById("tf-title");
  if (tfTitle) {
    tfTitle.value = "";
    attachGhostTab(tfTitle, "ghost_task", () => ({ case_id: document.getElementById("tf-pcn").value }));
  }
  document.getElementById("task-modal").classList.remove("hidden");
}

// ---------- GLOBAL WIRING ----------
let authMode = "signin";
let signupMode = "invite_only";

function renderAuthUI() {
  const pill = document.getElementById("auth-user-pill");
  const openBtn = document.getElementById("btn-signin-open");
  const inviteBtn = document.getElementById("btn-open-invite");
  if (state.user) {
    document.getElementById("auth-user-name").textContent = state.user.name || state.user.email;
    document.getElementById("auth-user-role").textContent = state.user.role;
    pill.classList.remove("hidden");
    pill.classList.add("flex");
    openBtn.classList.add("hidden");
    inviteBtn.classList.toggle("hidden", state.user.role !== "CCB Admin");
    state.role = state.user.role;
    state.actorId = state.user.user_id || state.user.email;
  } else {
    pill.classList.add("hidden");
    pill.classList.remove("flex");
    openBtn.classList.remove("hidden");
    inviteBtn.classList.add("hidden");
    state.role = "Read-Only Auditor";
    state.actorId = "anonymous";
  }
}

async function refreshAuthStatus() {
  try {
    const st = await api("/api/auth/status");
    signupMode = st.signup_mode || "invite_only";
  } catch (_) {
    signupMode = "invite_only";
  }
  if (authMode === "signup") setAuthMode("signup");
}

function setAuthMode(mode) {
  authMode = mode;
  const isSignup = mode === "signup";
  const tabSignin = document.getElementById("btn-auth-tab-signin");
  const tabSignup = document.getElementById("btn-auth-tab-signup");
  tabSignin.className = isSignup
    ? "py-1.5 rounded-md text-slate-600 hover:text-slate-900"
    : "py-1.5 rounded-md bg-white text-slate-900 shadow-xs";
  tabSignup.className = isSignup
    ? "py-1.5 rounded-md bg-white text-slate-900 shadow-xs"
    : "py-1.5 rounded-md text-slate-600 hover:text-slate-900";
  document.getElementById("auth-name-wrap").classList.toggle("hidden", !isSignup);
  document.getElementById("auth-invite-wrap").classList.toggle("hidden", !isSignup);
  document.getElementById("auth-signup-hint").classList.toggle("hidden", !isSignup);
  document.getElementById("auth-name").required = isSignup;
  document.getElementById("auth-invite-code").required = isSignup;
  document.getElementById("auth-submit-btn").textContent = isSignup ? "Create Account" : "Sign In";
  document.getElementById("auth-error").classList.add("hidden");
}

function openAuthModal(mode = "signin") {
  setAuthMode(mode);
  const modal = document.getElementById("auth-modal");
  modal.classList.remove("hidden");
  modal.classList.add("flex");
  refreshAuthStatus();
}

function closeAuthModal() {
  const modal = document.getElementById("auth-modal");
  modal.classList.add("hidden");
  modal.classList.remove("flex");
}

async function loadInvites() {
  const listEl = document.getElementById("invite-list");
  try {
    const invData = await api("/api/auth/invites");
    const invites = invData.invites || [];
    listEl.innerHTML = invites.length
      ? invites.map((inv) => `
          <div class="flex items-center justify-between px-2.5 py-1.5 rounded-lg border border-slate-200 bg-slate-50">
            <div>
              <span class="mono font-semibold text-slate-800">${esc(inv.invite_code)}</span>
              <span class="ml-1.5 px-1.5 py-0.5 rounded bg-blue-50 text-blue-700 text-[10px]">${esc(inv.role)}</span>
            </div>
            <span class="text-[11px] ${inv.used_by ? "text-slate-400" : "text-emerald-700 font-medium"}">${inv.used_by ? `Used by ${esc(inv.used_by)}` : "Available"}</span>
          </div>
        `).join("")
      : `<div class="text-slate-400 text-center py-2">No invites generated yet.</div>`;
  } catch (_) {}
}

document.getElementById("btn-open-invite").addEventListener("click", () => {
  const m = document.getElementById("invite-modal");
  m.classList.remove("hidden");
  m.classList.add("flex");
  loadInvites();
});
document.getElementById("btn-close-invite").addEventListener("click", () => {
  const m = document.getElementById("invite-modal");
  m.classList.add("hidden");
  m.classList.remove("flex");
});
document.getElementById("btn-generate-invite").addEventListener("click", (e) => withButtonLoading(e.currentTarget, async () => {
  const role = document.getElementById("invite-role-select").value;
  const res = await api("/api/auth/invites", { method: "POST", body: JSON.stringify({ role }) });
  document.getElementById("invite-generated-code").textContent = res.invite_code;
  document.getElementById("invite-generated-box").classList.remove("hidden");
  await loadInvites();
}));
document.getElementById("btn-copy-invite").addEventListener("click", () => {
  const code = document.getElementById("invite-generated-code").textContent;
  if (code) navigator.clipboard?.writeText(code);
  showToast("Invite code copied.", "info");
});

document.getElementById("btn-signin-open").addEventListener("click", () => openAuthModal("signin"));
document.getElementById("btn-auth-tab-signin").addEventListener("click", () => setAuthMode("signin"));
document.getElementById("btn-auth-tab-signup").addEventListener("click", () => {
  setAuthMode("signup");
  refreshAuthStatus();
});
document.getElementById("btn-signout").addEventListener("click", () => {
  state.token = "";
  state.user = null;
  localStorage.removeItem(AUTH_TOKEN_KEY);
  renderAuthUI();
  openAuthModal("signin");
  showToast("Signed out.", "info");
});
document.getElementById("auth-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const errBox = document.getElementById("auth-error");
  errBox.classList.add("hidden");
  const email = document.getElementById("auth-email").value.trim();
  const password = document.getElementById("auth-password").value;
  const payload = authMode === "signup"
    ? {
        name: document.getElementById("auth-name").value.trim(),
        email,
        password,
        invite_code: document.getElementById("auth-invite-code").value.trim() || null,
      }
    : { email, password };
  await withButtonLoading(document.getElementById("auth-submit-btn"), async () => {
    try {
      const endpoint = authMode === "signup" ? "/api/auth/signup" : "/api/auth/signin";
      const data = await api(endpoint, { method: "POST", body: JSON.stringify(payload) });
      state.token = data.token;
      state.user = data.user;
      localStorage.setItem(AUTH_TOKEN_KEY, data.token);
      renderAuthUI();
      closeAuthModal();
      showToast(`Signed in as ${data.user.name} (${data.user.role}).`, "info");
      await loadWorkspaceWithFeedback();
    } catch (err) {
      errBox.textContent = err.message || "Authentication failed";
      errBox.classList.remove("hidden");
    }
  });
});

document.getElementById("btn-mobile-menu").addEventListener("click", () => {
  document.getElementById("folder-sidebar").classList.toggle("-translate-x-full");
  document.getElementById("mobile-backdrop").classList.toggle("hidden");
});
document.getElementById("mobile-backdrop").addEventListener("click", () => {
  document.getElementById("folder-sidebar").classList.add("-translate-x-full");
  document.getElementById("mobile-backdrop").classList.add("hidden");
});

document.getElementById("btn-close-reality").addEventListener("click", () => document.getElementById("reality-modal").classList.add("hidden"));
document.getElementById("btn-cancel-reality").addEventListener("click", () => document.getElementById("reality-modal").classList.add("hidden"));
document.getElementById("ru-impact-type").addEventListener("change", renderImpactFields);
document.getElementById("btn-commit-reality").addEventListener("click", async () => {
  const summary = document.getElementById("ru-summary").value.trim();
  if (!summary || !realityCaseId) return;
  const event_type = document.getElementById("ru-impact-type").value;
  const payload = {};
  if (event_type === "SCHEDULE_SLIP" || event_type === "AMENDMENT") {
    payload.delta_weeks = Number(document.getElementById("ru-weeks").value || 0);
  } else if (event_type === "BUDGET_LINE") {
    payload.budget_id = "B-" + Math.floor(100 + Math.random() * 899);
    payload.item = document.getElementById("ru-b-item").value.trim() || "Cost Line";
    payload.amount_usd = Number(document.getElementById("ru-b-amt").value || 0);
    payload.bucket = document.getElementById("ru-b-bucket").value;
  }
  await api(`/api/cases/${realityCaseId}/events`, {
    method: "POST",
    body: JSON.stringify({
      event_type,
      summary,
      source_channel: document.getElementById("ru-source").value,
      plant_code: document.getElementById("ru-plant").value.trim().toUpperCase() || null,
      payload,
    }),
  });
  document.getElementById("reality-modal").classList.add("hidden");
  showToast("Appended event to forward ledger.", "ok");
  await refreshWorkspace();
});

document.getElementById("btn-close-new-pcn").addEventListener("click", () => document.getElementById("new-pcn-modal").classList.add("hidden"));
document.getElementById("btn-cancel-new-pcn").addEventListener("click", () => document.getElementById("new-pcn-modal").classList.add("hidden"));
document.getElementById("btn-np-parse").addEventListener("click", async () => {
  const text = document.getElementById("np-raw-text").value;
  const res = await api("/api/cases/parse-text", { method: "POST", body: JSON.stringify({ text }) });
  const map = Object.fromEntries((res.extracted_fields || []).map((f) => [f.key, f.value]));
  if (map.pcn_id) document.getElementById("np-id").value = map.pcn_id;
  if (map.supplier) document.getElementById("np-supplier").value = map.supplier;
  if (map.mpn) document.getElementById("np-mpn").value = map.mpn;
  if (map.ltb_cutoff) document.getElementById("np-ltb").value = map.ltb_cutoff;
  if (map.cutover_date) document.getElementById("np-cutover").value = map.cutover_date;
  document.getElementById("np-parse-status").textContent = `Extracted ${(res.extracted_fields || []).length} field(s)`;
});
document.getElementById("new-pcn-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const created = await api("/api/cases", {
    method: "POST",
    body: JSON.stringify({
      case_id: document.getElementById("np-id").value,
      supplier: document.getElementById("np-supplier").value,
      raw_mpn: document.getElementById("np-mpn").value,
      ipn: document.getElementById("np-ipn").value || null,
      title: document.getElementById("np-title").value,
      route_class: document.getElementById("np-route").value,
      plant_code: document.getElementById("np-plant").value || null,
      ack_deadline: document.getElementById("np-ack").value || null,
      ltb_cutoff: document.getElementById("np-ltb").value || null,
      cutover_date: document.getElementById("np-cutover").value || null,
      qual_weeks: Number(document.getElementById("np-qual").value || 8),
      oem_review_weeks: Number(document.getElementById("np-oem").value || 4),
      raw_text: document.getElementById("np-raw-text").value || null,
      inbox_object_id: state.pendingInboxObjectId,
    }),
  });
  state.pendingInboxObjectId = null;
  document.getElementById("new-pcn-modal").classList.add("hidden");
  showToast(`Created ${created.case_id}.`, "ok");
  await refreshWorkspace();
  navigate({ type: "case", caseId: created.case_id, sub: "Overview & Live Ledger" });
});

document.getElementById("btn-close-plant-modal").addEventListener("click", () => document.getElementById("plant-table-modal").classList.add("hidden"));
document.getElementById("btn-cancel-plant-modal").addEventListener("click", () => document.getElementById("plant-table-modal").classList.add("hidden"));
document.getElementById("pt-file").addEventListener("change", async (e) => {
  const files = Array.from(e.target.files || []);
  if (!files.length) return;
  if (files.length === 1) {
    const f = files[0];
    document.getElementById("pt-name").value = f.name;
    const r = new FileReader();
    r.onload = () => { document.getElementById("pt-raw").value = String(r.result || ""); };
    r.readAsText(f);
    return;
  }
  let totalRows = 0;
  let totalAnom = 0;
  for (const f of files) {
    const fd = new FormData();
    fd.append("file", f);
    const res = await api("/api/plant-data/upload", { method: "POST", body: fd });
    totalRows += res.rows || 0;
    totalAnom += (res.anomalies || []).length;
  }
  document.getElementById("plant-table-modal").classList.add("hidden");
  showToast(`Ingested ${files.length} plant file(s): ${totalRows} row(s), ${totalAnom} anomaly(ies).`, "ok");
  await refreshWorkspace();
  navigate({ type: "plant_data", dataFile: files[files.length - 1].name });
});
document.getElementById("btn-save-plant-table").addEventListener("click", (e) => withButtonLoading(e.currentTarget, async () => {
  const table_name = document.getElementById("pt-name").value.trim() || "Plant_Data.csv";
  const raw_text = document.getElementById("pt-raw").value;
  const res = await api("/api/plant-data/paste", { method: "POST", body: JSON.stringify({ table_name, raw_text }) });
  document.getElementById("plant-table-modal").classList.add("hidden");
  showToast(`Normalized ${res.rows} row(s), ${res.anomalies.length} anomaly(ies).`, "ok");
  await refreshWorkspace();
  navigate({ type: "plant_data", dataFile: table_name });
}));

document.getElementById("btn-open-task-modal").addEventListener("click", () => openTaskModal());
document.getElementById("btn-close-task-modal").addEventListener("click", () => document.getElementById("task-modal").classList.add("hidden"));
document.getElementById("btn-cancel-task-modal").addEventListener("click", () => document.getElementById("task-modal").classList.add("hidden"));
document.getElementById("task-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const cid = document.getElementById("tf-pcn").value;
  await api(`/api/cases/${cid}/tasks`, {
    method: "POST",
    body: JSON.stringify({
      title: document.getElementById("tf-title").value.trim(),
      owner_id: document.getElementById("tf-owner").value,
      due: document.getElementById("tf-due").value || "TBD",
      priority: document.getElementById("tf-priority").value,
    }),
  });
  document.getElementById("task-modal").classList.add("hidden");
  showToast("Assigned task in ledger.", "ok");
  await refreshWorkspace();
});

function renderCopilotMessages() {
  const box = document.getElementById("copilot-messages");
  if (!state.copilotHistory.length) {
    state.copilotHistory.push({
      from: "ai",
      text: "Hi! You don't need to learn any menus — paste a messy email, WhatsApp chat, or CSV here, or tell me what to do (e.g., \"What needs attention?\", \"Log +3w delay on ST-0841\").",
      citations: [],
      actions: [],
    });
  }
function formatAiMarkdown(raw) {
  const safe = esc(raw || "").trim();
  if (!safe) return "";
  const formatInline = (line) =>
    line
      .replace(/`([^`]+)`/g, '<code class="px-1.5 py-0.5 rounded bg-slate-200/80 text-slate-900 mono text-[11px]">$1</code>')
      .replace(/\*\*([^*]+)\*\*/g, '<strong class="font-semibold text-slate-900">$1</strong>')
      .replace(/\*([^*]+)\*/g, '<em>$1</em>')
      .replace(/\b(EVT-\d+)\b/g, '<span class="px-1 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200 mono text-[10px] font-semibold">$1</span>');

  const blocks = safe.split(/\n{2,}/);
  return blocks
    .map((block) => {
      const lines = block.split("\n");
      const isList = lines.every((l) => /^\s*(?:[-*•]|\d+\.)\s+/.test(l));
      if (isList) {
        return `<ul class="space-y-1 pl-1">${lines
          .map((l) => {
            const clean = l.replace(/^\s*(?:[-*•]|\d+\.)\s+/, "");
            return `<li class="flex items-start gap-1.5"><span class="text-blue-600 mt-0.5">•</span><span>${formatInline(clean)}</span></li>`;
          })
          .join("")}</ul>`;
      }
      return `<p class="leading-relaxed">${lines
        .map((l) => {
          if (/^###?\s+/.test(l)) {
            return `<strong class="block text-xs font-semibold text-slate-900 mt-1">${formatInline(l.replace(/^###?\s+/, ""))}</strong>`;
          }
          return formatInline(l);
        })
        .join("<br/>")}</p>`;
    })
    .join('<div class="h-2"></div>');
}

  box.innerHTML = state.copilotHistory
    .map((m, mi) => {
      const actionsHtml = (m.actions || [])
        .map(
          (a, ai) =>
            `<button data-ai-act="${mi}::${ai}" class="px-2.5 py-1 rounded-lg text-[11px] font-medium transition ${
              a.style === "primary"
                ? "bg-blue-700 hover:bg-blue-800 text-white shadow-xs"
                : "bg-white hover:bg-slate-50 border border-slate-300 text-slate-800"
            }">${esc(a.label)}</button>`
        )
        .join("");
      const citsHtml =
        m.citations && m.citations.length
          ? `<div class="mt-2 pt-1.5 border-t border-slate-200/70 flex flex-wrap items-center gap-1">${m.citations
              .map((c) => `<span class="px-1.5 py-0.5 rounded bg-white border border-slate-200 text-blue-700 mono text-[10px]">${esc(c)}</span>`)
              .join("")}</div>`
          : "";
      const bodyHtml =
        m.from === "user"
          ? `<div class="whitespace-pre-wrap leading-relaxed">${esc(m.text)}</div>`
          : `<div class="space-y-1">${formatAiMarkdown(m.text)}</div>`;
      return `<div class="flex ${m.from === "user" ? "justify-end" : "justify-start"}"><div class="max-w-[90%] rounded-xl px-3.5 py-2.5 text-[12px] ${m.from === "user" ? "bg-blue-700 text-white shadow-xs" : "bg-slate-100 text-slate-800 border border-slate-200"}">${bodyHtml}${citsHtml}${actionsHtml ? `<div class="mt-2.5 flex flex-wrap gap-1.5">${actionsHtml}</div>` : ""}</div></div>`;
    })
    .join("");
  box.scrollTop = box.scrollHeight;

  box.querySelectorAll("[data-ai-act]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      const [mi, ai] = btn.getAttribute("data-ai-act").split("::").map(Number);
      const act = (state.copilotHistory[mi] && state.copilotHistory[mi].actions || [])[ai];
      if (!act) return;
      if (act.navigate) {
        navigate(act.navigate);
        return;
      }
      if (act.modal === "new_pcn") {
        openNewPcnModal("");
        return;
      }
      if (act.modal === "plant_data") {
        document.getElementById("plant-table-modal").classList.remove("hidden");
        return;
      }
      if (act.confirm_inbox_event) {
        const p = act.confirm_inbox_event;
        await api(`/api/inbox/${p.object_id}/confirm-event`, {
          method: "POST",
          body: JSON.stringify({ temp_id: p.temp_id, case_id: p.case_id }),
        });
        showToast(`Committed event to ${p.case_id || "ledger"}.`, "ok");
        state.copilotHistory.push({ from: "ai", text: `Committed event to ${p.case_id}.`, citations: [], actions: [] });
        await refreshWorkspace();
        renderCopilotMessages();
        return;
      }
      if (act.tool) {
        const res = await api("/api/mcp", {
          method: "POST",
          body: JSON.stringify({
            jsonrpc: "2.0",
            id: Date.now(),
            method: "tools/call",
            params: { name: act.tool, arguments: act.arguments || {} },
          }),
        });
        const out = (res.result && res.result.structuredContent) || {};
        showToast(`Executed ${act.tool}.`, "ok");
        state.copilotHistory.push({
          from: "ai",
          text: `Executed \`${act.tool}\` successfully.${out.case_id ? ` Case: ${out.case_id}` : ""}`,
          citations: out.event && out.event.short_id ? [out.event.short_id] : [],
          actions: out.case_id ? [{ label: `Open ${out.case_id}`, navigate: { type: "case", caseId: out.case_id, sub: "Overview & Live Ledger" }, style: "secondary" }] : [],
        });
        await refreshWorkspace();
        renderCopilotMessages();
      }
    })
  );
}

async function loadAiSessions(autoSelectLatest = false) {
  const data = await api("/api/ai/sessions");
  state.aiSessions = data.sessions || [];
  const sel = document.getElementById("ai-session-select");
  if (sel) {
    sel.innerHTML = state.aiSessions.length
      ? state.aiSessions.map((s) => `<option value="${esc(s.session_id)}" ${s.session_id === state.currentSessionId ? "selected" : ""}>${esc(s.title)} (${s.message_count})</option>`).join("")
      : `<option value="">New Conversation</option>`;
  }
  if (autoSelectLatest && !state.currentSessionId && state.aiSessions.length) {
    await selectAiSession(state.aiSessions[0].session_id);
  }
}

async function selectAiSession(sessionId) {
  if (!sessionId) {
    state.currentSessionId = null;
    state.copilotHistory = [];
    renderCopilotMessages();
    return;
  }
  const data = await api(`/api/ai/sessions/${sessionId}`);
  state.currentSessionId = data.session_id;
  state.copilotHistory = data.messages || [];
  const sel = document.getElementById("ai-session-select");
  if (sel) sel.value = sessionId;
  renderCopilotMessages();
}

let jobsPollTimer = null;
async function refreshJobs() {
  const data = await api("/api/jobs");
  state.backgroundJobs = data.jobs || [];
  const activeCount = state.backgroundJobs.filter((j) => j.status === "QUEUED" || j.status === "RUNNING").length;
  const badge = document.getElementById("jobs-badge");
  if (badge) {
    badge.textContent = String(activeCount);
    badge.classList.toggle("hidden", activeCount === 0);
  }
  renderJobsList();
  if (activeCount > 0 && !jobsPollTimer) {
    jobsPollTimer = setInterval(refreshJobs, 1500);
  } else if (activeCount === 0 && jobsPollTimer) {
    clearInterval(jobsPollTimer);
    jobsPollTimer = null;
  }
}

function renderJobsList() {
  const box = document.getElementById("jobs-list");
  if (!box) return;
  if (!state.backgroundJobs.length) {
    box.innerHTML = `<div class="p-8 text-center text-xs text-slate-500">No background jobs yet. Launch an audit, bulk sync, or SLA sweep above.</div>`;
    return;
  }
  const pill = (st) => {
    if (st === "COMPLETED") return "bg-emerald-50 text-emerald-700 border-emerald-200";
    if (st === "FAILED") return "bg-rose-50 text-rose-700 border-rose-200";
    if (st === "RUNNING") return "bg-blue-50 text-blue-700 border-blue-200";
    return "bg-slate-100 text-slate-600 border-slate-200";
  };
  box.innerHTML = state.backgroundJobs
    .map(
      (j) => `
    <div class="rounded-xl border border-slate-200 p-3.5 space-y-2 bg-white shadow-xs">
      <div class="flex items-center justify-between gap-2">
        <div class="min-w-0">
          <div class="font-semibold text-slate-900 truncate">${esc(j.title)}</div>
          <div class="text-[10px] mono text-slate-400">${esc(j.job_id)} · ${esc(j.job_type)} · ${esc(j.created_at)}</div>
        </div>
        <span class="px-2 py-0.5 rounded border text-[10px] font-semibold mono ${pill(j.status)}">${esc(j.status)}</span>
      </div>
      <div class="w-full h-1.5 bg-slate-100 rounded-full overflow-hidden">
        <div class="h-full ${j.status === "FAILED" ? "bg-rose-500" : j.status === "COMPLETED" ? "bg-emerald-500" : "bg-blue-600"} transition-all" style="width:${j.progress_pct || 0}%"></div>
      </div>
      ${j.result ? `<div class="text-[11px] bg-slate-50 border border-slate-200 rounded-lg p-2 text-slate-700">${esc(j.result.summary || JSON.stringify(j.result))}</div>` : ""}
      ${j.error_text ? `<div class="text-[11px] bg-rose-50 border border-rose-200 rounded-lg p-2 text-rose-700">${esc(j.error_text)}</div>` : ""}
    </div>`
    )
    .join("");
}

async function runAiCommand(text) {
  const q = (text || "").trim();
  if (!q) return;
  state.copilotHistory.push({ from: "user", text: q });
  renderCopilotMessages();
  const res = await api("/api/ai/command", {
    method: "POST",
    body: JSON.stringify({
      message: q,
      case_id: state.route.type === "case" ? state.route.caseId : null,
      current_view: state.route.type,
      data_file: state.route.dataFile || null,
      session_id: state.currentSessionId,
    }),
  });
  if (res.session_id) state.currentSessionId = res.session_id;
  state.copilotHistory.push({ from: "ai", text: res.answer, citations: res.citations || [], actions: res.actions || [] });
  if (res.mutated) await refreshWorkspace();
  await loadAiSessions(false);
  renderCopilotMessages();
}

document.getElementById("btn-open-copilot").addEventListener("click", async () => {
  document.getElementById("copilot-drawer").classList.remove("hidden");
  await loadAiSessions(true);
  renderCopilotMessages();
  document.getElementById("copilot-input").focus();
});
document.getElementById("btn-close-copilot").addEventListener("click", () => document.getElementById("copilot-drawer").classList.add("hidden"));
document.getElementById("ai-session-select").addEventListener("change", (e) => selectAiSession(e.target.value));
document.getElementById("btn-ai-new-chat").addEventListener("click", async () => {
  const ses = await api("/api/ai/sessions", { method: "POST", body: JSON.stringify({ title: "New Conversation" }) });
  state.currentSessionId = ses.session_id;
  state.copilotHistory = [];
  await loadAiSessions(false);
  renderCopilotMessages();
});
document.getElementById("btn-ai-del-chat").addEventListener("click", async () => {
  if (!state.currentSessionId) return;
  await api(`/api/ai/sessions/${state.currentSessionId}`, { method: "DELETE" });
  state.currentSessionId = null;
  state.copilotHistory = [];
  await loadAiSessions(true);
  renderCopilotMessages();
});

document.getElementById("btn-open-jobs").addEventListener("click", async () => {
  document.getElementById("jobs-drawer").classList.remove("hidden");
  await refreshJobs();
});
document.getElementById("btn-close-jobs").addEventListener("click", () => document.getElementById("jobs-drawer").classList.add("hidden"));
document.querySelectorAll("[data-launch-job]").forEach((b) =>
  b.addEventListener("click", async () => {
    const jt = b.getAttribute("data-launch-job");
    await api("/api/jobs", { method: "POST", body: JSON.stringify({ job_type: jt }) });
    showToast(`Started background job: ${jt}.`, "ok");
    await refreshJobs();
  })
);
document.querySelectorAll(".ai-chip").forEach((ch) =>
  ch.addEventListener("click", () => runAiCommand(ch.getAttribute("data-prompt")))
);
document.getElementById("copilot-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const inp = document.getElementById("copilot-input");
  const q = inp.value.trim();
  if (!q) return;
  inp.value = "";
  await runAiCommand(q);
});
document.getElementById("copilot-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    document.getElementById("copilot-form").dispatchEvent(new Event("submit"));
  }
});
document.getElementById("copilot-file-input").addEventListener("change", async (e) => {
  for (const f of Array.from(e.target.files)) {
    const text = await f.text();
    await runAiCommand(`Filename: ${f.name}\n${text}`);
  }
  e.target.value = "";
});

// Global drag-and-drop anywhere on window (zero onboarding)
let dragCounter = 0;
window.addEventListener("dragenter", (e) => {
  if (e.dataTransfer && Array.from(e.dataTransfer.types).includes("Files")) {
    dragCounter++;
    document.getElementById("global-drop-overlay").classList.remove("hidden");
  }
});
window.addEventListener("dragleave", () => {
  dragCounter = Math.max(0, dragCounter - 1);
  if (dragCounter === 0) document.getElementById("global-drop-overlay").classList.add("hidden");
});
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("drop", async (e) => {
  e.preventDefault();
  dragCounter = 0;
  document.getElementById("global-drop-overlay").classList.add("hidden");
  if (!e.dataTransfer || !e.dataTransfer.files.length) return;
  document.getElementById("copilot-drawer").classList.remove("hidden");
  for (const f of Array.from(e.dataTransfer.files)) {
    const fd = new FormData();
    fd.append("file", f);
    fd.append("source_channel", "Global Drop");
    if (f.name.toLowerCase().endsWith(".csv") || f.name.toLowerCase().endsWith(".tsv")) {
      await api("/api/plant-data/upload", { method: "POST", body: fd });
      state.copilotHistory.push({ from: "ai", text: `Ingested \`${f.name}\` into Plant Data.`, citations: [f.name], actions: [{ label: "Sync Plant Data", tool: "sync_plant_data", arguments: {}, style: "primary" }, { label: "Open Plant Data", navigate: { type: "plant_data", dataFile: f.name }, style: "secondary" }] });
    } else {
      const inb = await api("/api/inbox/upload", { method: "POST", body: fd });
      state.copilotHistory.push({ from: "ai", text: `Ingested \`${f.name}\` (${inb.classification}) into Inbox.`, citations: [f.name], actions: [{ label: "Open Inbox", navigate: { type: "inbox" }, style: "primary" }] });
    }
  }
  await refreshWorkspace();
  renderCopilotMessages();
});

function shimmerSkeleton(lines = 3) {
  const widths = ["w-11/12", "w-9/12", "w-7/12", "w-10/12"];
  return `<div class="space-y-2 animate-pulse">${Array.from({ length: lines }, (_, i) => `<div class="h-2.5 bg-slate-200 rounded ${widths[i % widths.length]}"></div>`).join("")}</div>`;
}

async function showHoverAiPopover(anchorEl, kind, payload) {
  const pop = document.getElementById("ai-hover-popover");
  const exp = document.getElementById("ai-hover-explanation");
  const draftWrap = document.getElementById("ai-hover-draft-wrap");
  const draftEl = document.getElementById("ai-hover-draft");
  const rect = anchorEl.getBoundingClientRect();
  pop.style.top = `${Math.min(window.innerHeight - 220, rect.bottom + 8)}px`;
  pop.style.left = `${Math.min(window.innerWidth - 340, Math.max(12, rect.left - 120))}px`;
  exp.innerHTML = shimmerSkeleton(2);
  draftWrap.classList.add("hidden");
  pop.classList.remove("hidden");
  try {
    const res = await api("/api/ai/inline-assist", { method: "POST", body: JSON.stringify({ kind, payload }) });
    exp.textContent = res.explanation || "No insight available.";
    if (res.draft_message) {
      draftEl.textContent = res.draft_message;
      draftWrap.classList.remove("hidden");
    }
  } catch (err) {
    exp.textContent = err.message || "Failed to load AI insight.";
  }
}

document.getElementById("btn-close-hover-ai").addEventListener("click", () => document.getElementById("ai-hover-popover").classList.add("hidden"));
document.getElementById("btn-copy-hover-draft").addEventListener("click", () => {
  const txt = document.getElementById("ai-hover-draft").textContent;
  if (txt) navigator.clipboard?.writeText(txt);
  showToast("Draft copied.", "ok");
});

document.addEventListener("click", (e) => {
  const staleBtn = e.target.closest?.("[data-ai-stale]");
  if (staleBtn) {
    e.stopPropagation();
    const aid = staleBtn.getAttribute("data-ai-stale");
    const c = state.cases.find((x) => x.case_id === state.route.caseId);
    const apr = c?.approvals?.find((a) => a.id === aid);
    if (c && apr) {
      showHoverAiPopover(staleBtn, "stale_approval", {
        case_id: c.case_id,
        approval_id: apr.id,
        title: apr.title,
        invalidated_by: apr.stale_trigger_event_id,
      });
    }
  }
});

function openCmdPalette() {
  const pal = document.getElementById("ai-cmd-palette");
  const ctxLabel = state.route.type === "case"
    ? `${state.route.caseId} · ${state.route.sub || "Overview"}`
    : state.route.type === "plant_data"
      ? `Plant Data · ${state.route.dataFile || "Tables"}`
      : state.route.type;
  document.getElementById("cmd-context-pill").textContent = ctxLabel;
  document.getElementById("cmd-palette-result").classList.add("hidden");
  document.getElementById("cmd-palette-input").value = "";
  pal.classList.remove("hidden");
  pal.classList.add("flex");
  document.getElementById("cmd-palette-input").focus();
}

function closeCmdPalette() {
  const pal = document.getElementById("ai-cmd-palette");
  pal.classList.add("hidden");
  pal.classList.remove("flex");
}

document.getElementById("ai-cmd-palette").addEventListener("click", (e) => {
  if (e.target.id === "ai-cmd-palette") closeCmdPalette();
});

document.getElementById("cmd-palette-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const inp = document.getElementById("cmd-palette-input");
  const runBtn = document.getElementById("cmd-palette-run");
  const resBox = document.getElementById("cmd-palette-result");
  const msg = inp.value.trim();
  if (!msg) return;
  runBtn.disabled = true;
  runBtn.innerHTML = `<span class="inline-flex items-center gap-1.5"><svg class="w-3 h-3 animate-spin" viewBox="0 0 24 24" fill="none"><circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle><path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v4a4 4 0 00-4 4H4z"></path></svg>Running</span>`;
  resBox.classList.remove("hidden");
  resBox.innerHTML = shimmerSkeleton(3);
  try {
    const res = await api("/api/ai/command", {
      method: "POST",
      body: JSON.stringify({
        message: msg,
        session_id: state.aiSessionId,
        case_id: state.route.caseId || null,
        current_view: state.route.type || null,
        data_file: state.route.dataFile || null,
      }),
    });
    if (res.session_id) state.aiSessionId = res.session_id;
    const cits = (res.citations || []).map((c) => `<span class="px-1.5 py-0.5 rounded bg-slate-100 border border-slate-200 mono text-[10px]">${esc(c)}</span>`).join(" ");
    const acts = (res.actions || []).map((a, idx) => `<button type="button" data-cmd-act="${idx}" class="px-2.5 py-1 rounded-lg text-[11px] font-medium ${a.style === "primary" ? "bg-blue-600 text-white" : "bg-slate-100 text-slate-700 border border-slate-200"}">${esc(a.label)}</button>`).join(" ");
    resBox.innerHTML = `
      <div class="leading-relaxed whitespace-pre-wrap text-slate-800">${esc(res.answer || "")}</div>
      ${cits ? `<div class="flex flex-wrap gap-1 pt-1">${cits}</div>` : ""}
      ${acts ? `<div class="flex flex-wrap gap-1.5 pt-2 border-t border-slate-100">${acts}</div>` : ""}
    `;
    resBox.querySelectorAll("[data-cmd-act]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const a = res.actions[Number(btn.getAttribute("data-cmd-act"))];
        if (!a) return;
        if (a.navigate) { closeCmdPalette(); navigate(a.navigate); return; }
        if (a.modal === "new_pcn") { closeCmdPalette(); openNewPcnModal(); return; }
        if (a.tool) {
          await api("/api/mcp", { method: "POST", body: JSON.stringify({ jsonrpc: "2.0", id: Date.now(), method: "tools/call", params: { name: a.tool, arguments: a.arguments || {} } }) });
          showToast(`Executed ${a.label}`, "ok");
          await refreshWorkspace();
        }
      });
    });
    if (res.mutated) await refreshWorkspace();
  } catch (err) {
    resBox.innerHTML = `<div class="text-rose-700">${esc(err.message)}</div>`;
  } finally {
    runBtn.disabled = false;
    runBtn.textContent = "Run";
  }
});

window.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    if (e.shiftKey) {
      document.getElementById("copilot-drawer").classList.remove("hidden");
      renderCopilotMessages();
      document.getElementById("copilot-input").focus();
    } else {
      openCmdPalette();
    }
  } else if (e.key === "Escape") {
    closeCmdPalette();
    document.getElementById("ai-hover-popover").classList.add("hidden");
    document.getElementById("copilot-drawer").classList.add("hidden");
  }
});

function renderAppShellSkeleton() {
  const bar = document.getElementById("breadcrumb-bar");
  if (bar && !bar.children.length) {
    bar.innerHTML = `<div class="h-3.5 w-24 bg-slate-200 rounded animate-pulse"></div>`;
  }
  const tree = document.getElementById("folder-tree");
  if (tree && !tree.children.length) {
    tree.innerHTML = `<div class="space-y-2 py-1 animate-pulse">${["w-4/5", "w-3/4", "w-11/12", "w-5/6", "w-4/5", "w-10/12", "w-3/4"]
      .map((w) => `<div class="h-7 px-2.5 rounded-lg bg-slate-100 flex items-center"><div class="h-2.5 ${w} bg-slate-200 rounded"></div></div>`)
      .join("")}</div>`;
  }
  const pane = document.getElementById("main-pane");
  if (pane) {
    pane.innerHTML = `
      <div class="max-w-7xl mx-auto space-y-4 animate-pulse">
        <div class="flex items-center justify-between gap-3">
          <div class="space-y-2">
            <div class="h-5 w-44 bg-slate-200 rounded"></div>
            <div class="h-3 w-80 bg-slate-200/80 rounded"></div>
          </div>
          <div class="flex gap-2">
            <div class="h-8 w-28 bg-slate-200 rounded-lg"></div>
            <div class="h-8 w-28 bg-slate-200 rounded-lg"></div>
          </div>
        </div>
        <div class="grid grid-cols-1 lg:grid-cols-12 gap-4">
          <div class="lg:col-span-5 bg-white rounded-xl border border-slate-200 p-4 space-y-3">
            <div class="h-3.5 w-32 bg-slate-200 rounded"></div>
            <div class="h-14 bg-slate-100 rounded-lg"></div>
            <div class="h-14 bg-slate-100 rounded-lg"></div>
            <div class="h-14 bg-slate-100 rounded-lg"></div>
          </div>
          <div class="lg:col-span-7 bg-white rounded-xl border border-slate-200 p-4 space-y-3">
            <div class="h-3.5 w-48 bg-slate-200 rounded"></div>
            <div class="h-32 bg-slate-100 rounded-lg"></div>
            <div class="h-20 bg-slate-100 rounded-lg"></div>
          </div>
        </div>
      </div>
    `;
  }
}

async function loadWorkspaceWithFeedback() {
  const pane = document.getElementById("main-pane");
  renderAppShellSkeleton();
  try {
    await refreshWorkspace();
  } catch (err) {
    if (pane) {
      pane.innerHTML = `
        <div class="max-w-xl mx-auto mt-10 p-6 bg-white rounded-xl border border-rose-200 shadow-xs space-y-3 text-xs">
          <div class="font-semibold text-rose-800 text-sm">Failed to load workspace</div>
          <div class="text-slate-600 mono">${esc(err?.message || "Unknown error")}</div>
          <button id="btn-retry-workspace" type="button" class="px-4 py-2 rounded-lg bg-slate-900 hover:bg-slate-800 text-white font-semibold">Retry</button>
        </div>
      `;
      document.getElementById("btn-retry-workspace")?.addEventListener("click", loadWorkspaceWithFeedback);
    }
  }
}

async function initAuthAndWorkspace() {
  renderAuthUI();
  if (!state.token) {
    openAuthModal("signin");
    return;
  }
  renderAppShellSkeleton();
  try {
    const me = await api("/api/auth/me");
    state.user = me.user;
    renderAuthUI();
    closeAuthModal();
  } catch (_) {
    openAuthModal("signin");
    return;
  }
  await loadWorkspaceWithFeedback();
}

initAuthAndWorkspace();
