/* admin.js - GIS-style Authority Command Center.
 * All server/user strings are rendered with textContent (never innerHTML). */
(() => {
  "use strict";

  // ---------- Config ----------
  const CATEGORIES = ["Sanitation", "Roads", "Utilities", "Safety", "Other"];
  const POLL_MS = 15000;
  const SVG_NS = "http://www.w3.org/2000/svg";

  const URG_CLASS = { Low: "urg-low", Medium: "urg-medium", High: "urg-high", Critical: "urg-critical" };
  const VAL_CLASS = { "Valid": "val-valid", "Needs Manual Review": "val-review", "Invalid": "val-invalid" };
  const STATUS_CLASS = { "Pending": "st-pending", "In Progress": "st-progress", "Solved": "st-solved" };

  const state = {
    tickets: [],
    stats: null,
    view: "all",      // "all" | "Pending" | "In Progress" | "Solved"
    urgency: "All",
    search: "",
    openId: null,
    lastFocus: null,
  };

  // ---------- DOM ----------
  const $ = (id) => document.getElementById(id);
  const toastEl = $("toast");
  const modal = $("modal");
  const modalBody = $("modalBody");
  const modalTitle = $("modalTitle");
  const modalClose = $("modalClose");
  const ticketBody = $("ticketBody");
  const emptyState = $("emptyState");
  const resultCount = $("resultCount");
  const searchInput = $("searchInput");
  const urgencyFilter = $("urgencyFilter");
  const statusFilter = $("statusFilter");

  // ---------- Helpers ----------
  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value == null || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else node.setAttribute(key, value === true ? "" : value);
    }
    for (const child of children) {
      if (child == null || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function svgEl(tag, attrs = {}, text) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    if (text != null) node.textContent = text;
    return node;
  }

  const fmtId = (id) => `#CMP-${String(id).padStart(4, "0")}`;
  const fmtPct = (n) => `${Math.round(n * 10) / 10}%`;
  const clampPct = (n) => Math.max(0, Math.min(100, Number(n) || 0));

  function fmtDate(iso) {
    if (!iso) return "-";
    const d = new Date(iso);
    return isNaN(d) ? String(iso) : d.toLocaleString([], {
      day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
    });
  }

  function badge(text, map) {
    return el("span", { class: `badge ${map[text] || "badge-neutral"}`, text });
  }

  let toastTimer = null;
  function toast(message, isError = false) {
    toastEl.textContent = message;
    toastEl.classList.toggle("error", isError);
    toastEl.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove("show"), 3600);
  }

  async function api(url, options = {}) {
    let res;
    try {
      res = await fetch(url, options);
    } catch (_) {
      throw new Error("Cannot reach the server. Please check your connection.");
    }
    let data = null;
    try { data = await res.json(); } catch (_) { /* non-JSON body */ }
    if (!res.ok) throw new Error((data && data.error) || `Request failed (${res.status})`);
    return data;
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) { /* fall through */ }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return ok;
    } catch (_) {
      return false;
    }
  }

  function setBusy(btn, busy, label) {
    btn.disabled = busy;
    btn.classList.toggle("loading", busy);
    if (label) btn.querySelector(".btn-label").textContent = label;
  }

  function actionButton(cls, label) {
    return el("button", { type: "button", class: `btn ${cls}` },
      el("span", { class: "spinner", "aria-hidden": "true" }),
      el("span", { class: "btn-label", text: label }),
    );
  }

  // ---------- Data ----------
  function setLive(ok) {
    $("liveDot").classList.toggle("off", !ok);
    $("liveText").textContent = ok
      ? `Live \u00b7 updated ${new Date().toLocaleTimeString()}`
      : "Offline \u00b7 retrying";
  }

  async function loadAll({ silent = false } = {}) {
    try {
      const data = await api("/api/tickets");
      state.tickets = Array.isArray(data.tickets) ? data.tickets : [];
      state.stats = data.stats || {};
      renderAll();
      setLive(true);
    } catch (err) {
      setLive(false);
      if (!silent) toast(err.message, true);
    }
  }

  // ---------- Rendering: KPIs ----------
  function setRing(id, pct) {
    $(id).setAttribute("stroke-dashoffset", String(100 - clampPct(pct)));
  }

  function renderKpis() {
    const s = state.stats || {};
    const total = s.total || 0;
    const solved = s.solved || 0;
    const valid = (s.by_validity || {}).Valid || 0;

    $("kpiPending").textContent = String(s.pending || 0);
    $("kpiProgress").textContent = String(s.in_progress || 0);
    $("kpiSolved").textContent = String(solved);

    const sla = Number(s.resolution_rate) || 0;
    setRing("ringSla", sla);
    $("slaValue").textContent = fmtPct(sla);
    $("slaSub").textContent = `${solved} of ${total} resolved`;

    const validRate = total ? (valid * 100) / total : 0;
    setRing("ringValid", validRate);
    $("validValue").textContent = fmtPct(validRate);
    $("validSub").textContent = `${valid} of ${total} verified valid`;

    $("navAll").textContent = String(total);
    $("navPending").textContent = String(s.pending || 0);
    $("navProgress").textContent = String(s.in_progress || 0);
    $("navSolved").textContent = String(solved);
  }

  // ---------- Rendering: trend chart ----------
  function renderTrend() {
    const box = $("trendChart");
    box.textContent = "";

    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const days = [];
    for (let i = 6; i >= 0; i--) {
      const d = new Date(today);
      d.setDate(today.getDate() - i);
      days.push(d);
    }
    const key = (d) => `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
    const reported = new Map();
    const solved = new Map();
    for (const t of state.tickets) {
      const c = new Date(t.created_at);
      if (!isNaN(c)) reported.set(key(c), (reported.get(key(c)) || 0) + 1);
      if (t.resolved_at) {
        const r = new Date(t.resolved_at);
        if (!isNaN(r)) solved.set(key(r), (solved.get(key(r)) || 0) + 1);
      }
    }
    const repVals = days.map((d) => reported.get(key(d)) || 0);
    const solVals = days.map((d) => solved.get(key(d)) || 0);

    const W = 560, H = 220, L = 34, R = 8, T = 14, B = 30;
    const plotW = W - L - R, plotH = H - T - B;
    const peak = Math.max(1, ...repVals, ...solVals);
    const max = peak <= 4 ? 4 : Math.ceil(peak / 4) * 4;

    const svg = svgEl("svg", {
      viewBox: `0 0 ${W} ${H}`, role: "img",
      "aria-label": "Grievances reported and solved over the last 7 days",
    });

    for (let i = 0; i <= 4; i++) {
      const y = T + plotH - (i / 4) * plotH;
      svg.append(svgEl("line", { x1: L, x2: W - R, y1: y, y2: y, class: "chart-grid" }));
      svg.append(svgEl("text", { x: L - 6, y: y + 4, "text-anchor": "end", class: "chart-text" }, String((max / 4) * i)));
    }

    const groupW = plotW / days.length;
    const barW = Math.min(24, groupW * 0.3);
    days.forEach((d, i) => {
      const cx = L + i * groupW + groupW / 2;
      const bars = [
        { v: repVals[i], x: cx - barW - 2, color: "#0842a0", label: "Reported" },
        { v: solVals[i], x: cx + 2, color: "#1f9d63", label: "Solved" },
      ];
      for (const b of bars) {
        const h = b.v > 0 ? Math.max(2, (b.v / max) * plotH) : 0;
        const y = T + plotH - h;
        if (b.v > 0) {
          const rect = svgEl("rect", { x: b.x, y, width: barW, height: h, rx: 3, fill: b.color });
          rect.append(svgEl("title", {}, `${b.label}: ${b.v}`));
          svg.append(rect);
          svg.append(svgEl("text", { x: b.x + barW / 2, y: y - 3, "text-anchor": "middle", class: "chart-val" }, String(b.v)));
        }
      }
      svg.append(svgEl("text", { x: cx, y: H - 10, "text-anchor": "middle", class: "chart-text" },
        d.toLocaleDateString([], { weekday: "short", day: "numeric" })));
    });
    box.append(svg);
  }

  // ---------- Rendering: category bars ----------
  function renderCategories() {
    const box = $("categoryBars");
    box.textContent = "";
    const byCat = (state.stats && state.stats.by_category) || {};
    const solvedBy = {};
    for (const t of state.tickets) {
      if (t.status === "Solved") solvedBy[t.category] = (solvedBy[t.category] || 0) + 1;
    }
    for (const cat of CATEGORIES) {
      const total = byCat[cat] || 0;
      const solved = solvedBy[cat] || 0;
      const pct = total ? (solved * 100) / total : 0;
      const fill = el("div", { class: `cat-fill${pct === 100 ? " full" : ""}` });
      fill.style.width = `${pct}%`;
      box.append(el("div", {},
        el("div", { class: "cat-row-top" },
          el("strong", { text: cat }),
          el("span", { class: "muted", text: total ? `${solved} of ${total} solved` : "No reports" }),
        ),
        el("div", { class: "cat-track", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(pct)), "aria-label": `${cat} resolution progress` }, fill),
      ));
    }
  }

  // ---------- Rendering: table ----------
  function filteredTickets() {
    const q = state.search.trim().toLowerCase();
    return state.tickets.filter((t) => {
      if (state.view !== "all" && t.status !== state.view) return false;
      if (state.urgency !== "All" && t.urgency !== state.urgency) return false;
      if (q) {
        const hay = [
          fmtId(t.id), String(t.id), t.citizen_name, t.location, t.complaint_text,
          t.summary, t.category, t.authority_name, t.status, t.urgency, t.validity_status,
        ].join(" ").toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function renderTable() {
    const rows = filteredTickets();
    ticketBody.textContent = "";
    resultCount.textContent = `Showing ${rows.length} of ${state.tickets.length}`;
    emptyState.hidden = rows.length > 0;

    for (const t of rows) {
      const critical = t.urgency === "Critical" && t.status !== "Solved";
      const idCell = el("td", { class: "td-id", text: fmtId(t.id) });
      if (t.media_type === "image" || t.media_type === "video") {
        idCell.append(el("span", { class: "mini-tag", text: t.media_type === "video" ? "VID" : "IMG" }));
      }
      const inspect = el("button", { type: "button", class: "btn btn-secondary btn-sm", text: "Inspect" });
      inspect.addEventListener("click", () => openModal(t.id));

      ticketBody.append(el("tr", { class: critical ? "row-critical" : "" },
        idCell,
        el("td", { class: "td-date", text: fmtDate(t.created_at) }),
        el("td", {},
          el("div", { class: "cell-main", text: t.citizen_name }),
          el("div", { class: "cell-sub", text: t.location }),
        ),
        el("td", { text: t.category }),
        el("td", {}, badge(t.urgency, URG_CLASS)),
        el("td", {}, badge(t.validity_status, VAL_CLASS)),
        el("td", {}, el("div", { class: "cell-main", text: t.authority_name })),
        el("td", {}, badge(t.status, STATUS_CLASS)),
        el("td", {}, inspect),
      ));
    }
  }

  function renderNav() {
    document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === state.view);
    });
    statusFilter.value = state.view === "all" ? "all" : state.view;
  }

  function renderAll() {
    renderKpis();
    renderTrend();
    renderCategories();
    renderTable();
    renderNav();
    if (state.openId != null && !modal.hidden) {
      const t = state.tickets.find((x) => x.id === state.openId);
      if (!t) closeModal();
    }
  }

  // ---------- Modal ----------
  function mSection(title, ...nodes) {
    return el("section", { class: "m-section" }, el("h3", { text: title }), ...nodes);
  }

  function infoList(pairs) {
    const dl = el("dl", { class: "info-list" });
    for (const [k, v] of pairs) dl.append(el("dt", { text: k }), el("dd", { text: v || "-" }));
    return dl;
  }

  function mediaNode(t) {
    if (!t.media_url) {
      return el("div", { class: "no-media", text: "No photo or video evidence was attached." });
    }
    if (t.media_type === "video") {
      const v = el("video", { class: "evidence-media", controls: true, preload: "metadata", playsinline: true });
      v.src = t.media_url;
      return v;
    }
    const img = el("img", { class: "evidence-media", alt: "Citizen evidence photo" });
    img.src = t.media_url;
    return el("a", { href: t.media_url, target: "_blank", rel: "noopener", title: "Open full size" }, img);
  }

  function renderModal(t) {
    modalTitle.textContent = `Grievance ${fmtId(t.id)}`;
    modalBody.textContent = "";

    const copyBtn = el("button", { type: "button", class: "btn btn-secondary btn-sm", text: "Copy" });
    copyBtn.addEventListener("click", async () => {
      const ok = await copyText(t.formal_notice || "");
      copyBtn.textContent = ok ? "Copied!" : "Copy failed";
      setTimeout(() => { copyBtn.textContent = "Copy"; }, 1600);
    });

    const left = el("div", { class: "modal-col" },
      mSection("Photo / Video Evidence", mediaNode(t)),
      mSection("Citizen Details", infoList([
        ["Name", t.citizen_name], ["Contact", t.citizen_contact],
        ["Location / Ward", t.location], ["Submitted", fmtDate(t.created_at)],
      ])),
      mSection("Complaint Description", el("p", { class: "prose", text: t.complaint_text })),
    );

    const steps = el("ol", { class: "steps-list" }, ...(t.action_steps || []).map((s) => el("li", { text: s })));
    const emailLink = el("a", { href: `mailto:${t.authority_email}`, text: t.authority_email });

    const right = el("div", { class: "modal-col" },
      el("div", { class: "badge-row" },
        badge(t.status, STATUS_CLASS),
        badge(t.validity_status, VAL_CLASS),
        badge(t.urgency, URG_CLASS),
        el("span", { class: "badge badge-neutral", text: t.category }),
        el("span", { class: `badge ${t.mode === "gemini" ? "mode-gemini" : "mode-fallback"}`, text: t.mode === "gemini" ? "Gemini AI" : "Offline rules" }),
      ),
      mSection("AI Evidence Note", el("p", { class: "prose", text: t.evidence_note })),
      mSection("Summary", el("p", { class: "prose", text: t.summary })),
      mSection("Responsible Authority", el("p", { class: "prose" }, `${t.authority_name} \u00b7 `, emailLink)),
      el("section", { class: "m-section" },
        el("div", { class: "m-section-head" }, el("h3", { text: "Formal Escalation Notice" }), copyBtn),
        el("pre", { class: "notice", text: t.formal_notice }),
      ),
      mSection("Action Steps", steps),
      mSection("Confidence Reason", el("div", { class: "reason", text: t.confidence_reason })),
    );

    modalBody.append(el("div", { class: "modal-grid" }, left, right));
    modalBody.append(buildActions(t));
  }

  function buildActions(t) {
    const bar = el("div", { class: "actions-bar" });

    if (t.status === "Solved") {
      bar.append(el("div", { class: "res-note" },
        el("strong", { text: "Resolved" }),
        el("p", { text: t.resolution_note || "Resolved by the concerned authority." }),
        el("span", { class: "muted small", text: `Closed on ${fmtDate(t.resolved_at)}` }),
      ));
      return bar;
    }

    // Dispatch
    const dispatched = t.status === "In Progress";
    const dispatchBtn = actionButton("btn-primary", dispatched ? "Dispatched to Authority" : "Dispatch to Authority");
    dispatchBtn.disabled = dispatched;
    dispatchBtn.addEventListener("click", () => doDispatch(t, dispatchBtn));
    bar.append(el("div", { class: "action-block" },
      el("strong", { text: "1. Dispatch" }),
      el("p", { class: "muted small", text: dispatched
        ? `Notice already sent to ${t.authority_email}. Work is in progress.`
        : `Marks the ticket In Progress and sends the notice to ${t.authority_email}.` }),
      dispatchBtn,
    ));

    // Resolve
    const noteEl = el("textarea", { id: "resolutionNote", maxlength: "1000", placeholder: "Describe the action taken to resolve this grievance..." });
    const solveBtn = actionButton("btn-success", "Mark Solved");
    solveBtn.addEventListener("click", () => doResolve(t, noteEl, solveBtn));
    bar.append(el("div", { class: "action-block" },
      el("label", { for: "resolutionNote", text: "2. Resolution Note" }),
      noteEl,
      solveBtn,
    ));
    return bar;
  }

  async function afterUpdate(ticket) {
    await loadAll({ silent: true });
    const fresh = state.tickets.find((x) => x.id === ticket.id) || ticket;
    if (state.openId === ticket.id && !modal.hidden) renderModal(fresh);
  }

  async function doDispatch(t, btn) {
    setBusy(btn, true, "Dispatching...");
    try {
      const data = await api(`/api/tickets/${t.id}/dispatch`, { method: "POST" });
      toast(`Dispatched to ${data.ticket.authority_name} (${data.ticket.authority_email}).`);
      await afterUpdate(data.ticket);
    } catch (err) {
      toast(err.message, true);
      setBusy(btn, false, "Dispatch to Authority");
    }
  }

  async function doResolve(t, noteEl, btn) {
    const note = noteEl.value.trim();
    if (!note) { toast("Please enter a resolution note first.", true); noteEl.focus(); return; }
    setBusy(btn, true, "Saving...");
    try {
      const data = await api(`/api/tickets/${t.id}/resolve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ resolution_note: note }),
      });
      toast(`${fmtId(data.ticket.id)} marked as solved.`);
      await afterUpdate(data.ticket);
    } catch (err) {
      toast(err.message, true);
      setBusy(btn, false, "Mark Solved");
    }
  }

  function openModal(id) {
    const t = state.tickets.find((x) => x.id === id);
    if (!t) return;
    state.openId = id;
    state.lastFocus = document.activeElement;
    renderModal(t);
    modal.hidden = false;
    document.body.classList.add("modal-open");
    modalClose.focus();
  }

  function closeModal() {
    modal.hidden = true;
    state.openId = null;
    modalBody.textContent = "";
    document.body.classList.remove("modal-open");
    if (state.lastFocus && typeof state.lastFocus.focus === "function") state.lastFocus.focus();
  }

  // ---------- Events ----------
  modalClose.addEventListener("click", closeModal);
  modal.addEventListener("mousedown", (e) => { if (e.target === modal) closeModal(); });

  document.addEventListener("keydown", (e) => {
    if (modal.hidden) return;
    if (e.key === "Escape") { closeModal(); return; }
    if (e.key === "Tab") {
      const focusable = modal.querySelectorAll(
        'button:not([disabled]), a[href], textarea, input, select, video[controls]');
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  });

  document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.view = btn.dataset.view;
      renderNav();
      renderTable();
    });
  });

  statusFilter.addEventListener("change", () => {
    state.view = statusFilter.value;
    renderNav();
    renderTable();
  });
  urgencyFilter.addEventListener("change", () => {
    state.urgency = urgencyFilter.value;
    renderTable();
  });
  searchInput.addEventListener("input", () => {
    state.search = searchInput.value;
    renderTable();
  });

  $("clearFiltersBtn").addEventListener("click", () => {
    state.search = "";
    state.urgency = "All";
    state.view = "all";
    searchInput.value = "";
    urgencyFilter.value = "All";
    renderNav();
    renderTable();
  });

  $("refreshBtn").addEventListener("click", async () => {
    await loadAll();
    toast("Dashboard refreshed.");
  });

  $("resetBtn").addEventListener("click", async () => {
    if (!window.confirm("Delete ALL tickets and uploaded evidence? This cannot be undone.")) return;
    try {
      await api("/api/tickets/clear", { method: "POST" });
      if (!modal.hidden) closeModal();
      await loadAll({ silent: true });
      toast("All data cleared.");
    } catch (err) {
      toast(err.message, true);
    }
  });

  // ---------- Init ----------
  loadAll();
  setInterval(() => {
    if (document.hidden || !modal.hidden) return; // don't disturb an open detail panel
    loadAll({ silent: true });
  }, POLL_MS);
})();