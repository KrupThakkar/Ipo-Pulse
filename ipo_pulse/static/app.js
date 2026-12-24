/* IPO Pulse — Vanilla ES Module Dashboard (Live Board + Multi-Tier Estimator) */

const SVG_NS = "http://www.w3.org/2000/svg";

const state = {
  alpha: 2.0,
  tier: "total_curved_vix",
  loss: "huber",
  mode: "walk_forward",
  halfLifeDays: 180,
  planCategory: "retail",
  planApps: 1,
  boardItems: [],
  trackerItems: [],
  modelSummary: null,
  accuracyData: null,
  pendingDeleteId: null,
};

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

const fmtINR = (val, digits = 0) => {
  if (val == null || Number.isNaN(Number(val))) return "—";
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(Number(val));
};

const fmtSignedPct = (val) => {
  if (val == null || Number.isNaN(Number(val))) return "—";
  const n = Number(val);
  const arrow = n > 0.05 ? "▲ " : n < -0.05 ? "▼ " : "";
  const sign = n > 0 ? "+" : "";
  return `${arrow}${sign}${n.toFixed(1)}%`;
};

const fmtNum = (val, digits = 2) => {
  if (val == null || Number.isNaN(Number(val))) return "—";
  return Number(val).toLocaleString("en-IN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
};

const fmtSub = (val) => (val == null || Number.isNaN(Number(val)) ? "—" : `${fmtNum(val, 2)}x`);

const fmtShortTime = (iso) => {
  if (!iso) return "never";
  try {
    const dt = new Date(iso);
    return dt.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });
  } catch (_err) {
    return iso;
  }
};

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k === "dataset") {
      for (const [dk, dv] of Object.entries(v)) node.dataset[dk] = String(dv);
    } else if (k.startsWith("on") && typeof v === "function") {
      node.addEventListener(k.slice(2), v);
    } else {
      node.setAttribute(k, v === true ? "" : String(v));
    }
  }
  for (const child of Array.isArray(children) ? children : [children]) {
    if (child == null || child === false) continue;
    node.append(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

function svgEl(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v != null) node.setAttribute(k, String(v));
  }
  if (text != null) node.textContent = String(text);
  return node;
}

let toastTimer;
function showToast(msg, isError = false) {
  const toast = document.getElementById("global-toast");
  toast.textContent = msg;
  toast.classList.toggle("error", isError);
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toast.hidden = true;
  }, 5000);
}

async function apiFetch(url, options = {}) {
  const res = await fetch(url, options);
  const contentType = res.headers.get("content-type") || "";
  const data = contentType.includes("application/json") ? await res.json() : await res.text();
  if (!res.ok) {
    const detail = data && typeof data === "object" ? data.detail : data;
    const msg =
      typeof detail === "string"
        ? detail
        : detail?.message
          ? `${detail.message} ${(detail.errors || []).slice(0, 2).join("; ")}`
          : `Request failed (${res.status})`;
    throw new Error(msg);
  }
  return data;
}

/* ---------- Theme Toggle ---------- */
function initThemeToggle() {
  const meta = document.querySelector('meta[name="color-scheme"]');
  const btn = document.getElementById("theme-toggle");
  const systemDark = () => window.matchMedia("(prefers-color-scheme: dark)").matches;
  const currentRenderedDark = () => {
    if (meta.content === "dark") return true;
    if (meta.content === "light") return false;
    return systemDark();
  };

  btn.addEventListener("click", () => {
    const target = currentRenderedDark() ? "light" : "dark";
    const matchesSystem = (target === "dark") === systemDark();
    try {
      if (matchesSystem) {
        localStorage.removeItem("color-scheme");
        meta.content = "light dark";
      } else {
        localStorage.setItem("color-scheme", target);
        meta.content = target;
      }
    } catch (_err) {
      meta.content = matchesSystem ? "light dark" : target;
    }
    renderModelCharts();
  });

  window.addEventListener("storage", (e) => {
    if (e.key === "color-scheme") {
      meta.content = e.newValue === "light" || e.newValue === "dark" ? e.newValue : "light dark";
    }
  });
}

/* ---------- Tabs ---------- */
function initTabs() {
  const tabs = [...document.querySelectorAll('.tablist [role="tab"]')];
  const panels = tabs.map((tab) => document.querySelector(`[aria-labelledby="${tab.id}"]`));

  function selectTab(selected, moveFocus = false) {
    tabs.forEach((tab, idx) => {
      const active = tab === selected;
      tab.setAttribute("aria-selected", String(active));
      tab.toggleAttribute("focusgroupstart", active);
      tab.tabIndex = active ? 0 : -1;
      const panel = panels[idx];
      if (active) {
        panel.hidden = false;
        panel.tabIndex = 0;
      } else {
        panel.hidden = "until-found";
        panel.removeAttribute("tabindex");
      }
    });
    selected.scrollIntoView({ block: "nearest", inline: "nearest" });
    if (moveFocus) selected.focus();
  }

  tabs.forEach((tab, i) => {
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", (e) => {
      let next = null;
      if (e.key === "ArrowRight") next = tabs[(i + 1) % tabs.length];
      else if (e.key === "ArrowLeft") next = tabs[(i - 1 + tabs.length) % tabs.length];
      else if (e.key === "Home") next = tabs[0];
      else if (e.key === "End") next = tabs[tabs.length - 1];
      if (next) {
        e.preventDefault();
        selectTab(next, true);
      }
    });
  });

  panels.forEach((panel, idx) => {
    panel.addEventListener("beforematch", () => selectTab(tabs[idx]));
  });

  selectTab(tabs[0]);
}

/* ---------- Dialog Light-Dismiss & Invoker Fallbacks ---------- */
function initDialogFallbacks() {
  if (!("closedBy" in HTMLDialogElement.prototype)) {
    const outside = (e, dialog) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
      let pressedOutside = false;
      dialog.addEventListener("pointerdown", (e) => {
        pressedOutside = outside(e, dialog);
      });
      dialog.addEventListener("pointerup", (e) => {
        if (pressedOutside && outside(e, dialog)) dialog.close();
      });
    }
  }

  if (!("commandForElement" in HTMLButtonElement.prototype)) {
    for (const btn of document.querySelectorAll('button[command="show-modal"]')) {
      btn.addEventListener("click", () => {
        document.getElementById(btn.getAttribute("commandfor"))?.showModal();
      });
    }
    for (const btn of document.querySelectorAll('button[command="close"]')) {
      btn.addEventListener("click", () => {
        document.getElementById(btn.getAttribute("commandfor"))?.close();
      });
    }
  }
}

/* ---------- Accessible Form Validation Sync ---------- */
function initAriaValidation() {
  const linkError = (node, shown) => {
    const errorId = node.dataset.error;
    if (!errorId) return;
    const ids = (node.getAttribute("aria-describedby") || "")
      .split(/\s+/)
      .filter((id) => id && id !== errorId);
    if (shown) ids.push(errorId);
    if (ids.length) node.setAttribute("aria-describedby", ids.join(" "));
    else node.removeAttribute("aria-describedby");
  };

  const syncAria = (node) => {
    if (!node.matches?.("input, select, textarea")) return;
    let invalid = false;
    try {
      invalid = node.matches(":user-invalid");
    } catch (_err) {
      invalid = !node.validity.valid;
    }
    node.setAttribute("aria-invalid", invalid ? "true" : "false");
    linkError(node, invalid);
  };

  document.querySelectorAll("input, select, textarea").forEach(syncAria);
  document.addEventListener("blur", (e) => syncAria(e.target), true);
  document.addEventListener("input", (e) => {
    if (e.target.hasAttribute?.("aria-invalid")) syncAria(e.target);
  });
  document.addEventListener("change", (e) => syncAria(e.target), true);
  document.addEventListener("invalid", (e) => syncAria(e.target), true);
}

/* ---------- Sortable Tables ---------- */
function wireSortableTable(tableId, statusId) {
  const table = document.getElementById(tableId);
  const status = document.getElementById(statusId);
  if (!table || !status) return;

  function sortBy(button) {
    const th = button.closest("th");
    const tbody = table.tBodies[0];
    if (!th || !tbody) return;
    const direction = th.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
    for (const header of table.tHead.rows[0].cells) header.removeAttribute("aria-sort");
    th.setAttribute("aria-sort", direction);

    const index = th.cellIndex;
    const type = th.dataset.type || "text";
    const factor = direction === "ascending" ? 1 : -1;
    const rows = [...tbody.rows];
    const readVal = (row) => row.cells[index]?.dataset.value ?? row.cells[index]?.textContent.trim() ?? "";

    rows.sort((a, b) => {
      const va = readVal(a);
      const vb = readVal(b);
      if (type === "number") {
        const na = va === "" ? -Infinity : Number(va);
        const nb = vb === "" ? -Infinity : Number(vb);
        return factor * (na - nb);
      }
      return factor * collator.compare(va, vb);
    });

    const reorder = () => {
      for (const row of rows) {
        if (typeof tbody.moveBefore === "function") tbody.moveBefore(row, null);
        else tbody.appendChild(row);
      }
    };

    if (typeof table.startViewTransition === "function") {
      table.startViewTransition(reorder);
    } else {
      reorder();
    }
    status.textContent = `Sorted by ${button.textContent.trim()}, ${direction}, ${rows.length} rows`;
  }

  table.addEventListener("command", (event) => {
    if (event.command === "--sort") sortBy(event.source);
  });

  if (!("commandForElement" in HTMLButtonElement.prototype)) {
    for (const button of table.tHead.querySelectorAll('button[command="--sort"]')) {
      button.addEventListener("click", () => sortBy(button));
    }
  }
}

/* ---------- Health & Sync Badge ---------- */
async function loadHealth() {
  try {
    const h = await apiFetch("/api/health");
    const c = h.counts || {};
    const activeTotal = (c.open || 0) + (c.closed || 0) + (c.upcoming || 0);
    document.getElementById("kpi-active").textContent = String(activeTotal);
    document.getElementById("kpi-active-breakdown").textContent =
      `Open: ${c.open || 0} · Closed: ${c.closed || 0} · Upcoming: ${c.upcoming || 0}`;

    const mkt = h.market || {};
    const mktBadge = document.getElementById("market-badge");
    if (mkt.NIFTY50 && mkt.INDIAVIX) {
      const nc = mkt.NIFTY50.change_pct;
      mktBadge.textContent = `Nifty ${Math.round(mkt.NIFTY50.close).toLocaleString("en-IN")} (${nc >= 0 ? "+" : ""}${nc.toFixed(1)}%) · VIX ${mkt.INDIAVIX.close.toFixed(1)}`;
    } else {
      mktBadge.textContent = "Market: —";
    }

    const badge = document.getElementById("sync-badge");
    const sync = h.sync || {};
    if (sync.sync_in_progress) {
      badge.textContent = "↻ Syncing live IPOs…";
      badge.classList.remove("ready");
    } else if (sync.last_sync_status === "ok") {
      badge.textContent = `✓ Live · ${fmtShortTime(sync.last_sync_at)}`;
      badge.classList.add("ready");
    } else if (sync.last_sync_status === "error") {
      badge.textContent = "Sync error (offline?)";
      badge.classList.remove("ready");
    } else {
      badge.textContent = "Awaiting first sync";
      badge.classList.remove("ready");
    }
  } catch (err) {
    console.warn("Health check failed:", err);
  }
}

/* ---------- Live IPO Board (Estimator Wired to Every IPO) ---------- */
async function loadBoard() {
  const status = document.getElementById("board-status").value;
  const board = document.getElementById("board-segment").value;
  const search = document.getElementById("board-search").value.trim();
  const params = new URLSearchParams({
    status,
    board,
    alpha: String(state.alpha),
    half_life_days: String(state.halfLifeDays),
    loss: state.loss,
  });
  if (search) params.set("search", search);

  try {
    const data = await apiFetch(`/api/ipos?${params.toString()}`);
    state.boardItems = data.items;
    document.getElementById("board-count-label").textContent =
      `${data.count} IPO${data.count === 1 ? "" : "s"} · Estimator auto-wired`;
    renderBoard(data.items);
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderBoard(items) {
  const grid = document.getElementById("board-grid");
  grid.replaceChildren();

  if (!items.length) {
    grid.append(el("div", { class: "card empty-state muted" }, [
      "No IPOs match this filter. Try switching status or clicking ",
      el("strong", { text: "Sync Live IPOs" }),
      ".",
    ]));
    return;
  }

  for (const r of items) {
    const est = r.estimate;
    const isListed = r.status === "listed" && r.listing_gain_pct != null;
    const hasNumericEst = est && est.base_pct != null;

    const estBoxChildren = [];
    if (hasNumericEst) {
      const badgeCls = est.base_pct > 0.5 ? "pos" : est.base_pct < -0.5 ? "neg" : "neutral";
      estBoxChildren.push(el("div", { class: "ipo-est-top" }, [
        el("strong", { class: "ipo-est-price tabular", text: `Est. ${fmtINR(est.base_price_inr, 0)}` }),
        el("span", { class: `gain-badge tabular ${badgeCls}`, text: fmtSignedPct(est.base_pct) }),
      ]));
      estBoxChildren.push(el("p", {
        class: "ipo-est-range tabular",
        text: `Range: ${fmtINR(est.low_price_inr, 0)} (${fmtSignedPct(est.low_pct)}) to ${fmtINR(est.high_price_inr, 0)} (${fmtSignedPct(est.high_pct)})`,
      }));

      if (isListed) {
        const actCls = r.listing_gain_pct >= 0 ? "num-pos" : "num-neg";
        estBoxChildren.push(el("p", { class: "ipo-est-range tabular" }, [
          "Actual debut: ",
          el("strong", { class: actCls, text: fmtSignedPct(r.listing_gain_pct) }),
          r.listing_open_price != null ? ` (${fmtINR(r.listing_open_price, 1)})` : "",
        ]));
      }

      const metaChildren = [
        el("span", { class: "tier-tag", text: est.model_label }),
        el("span", { text: est.conviction_label }),
      ];
      if (est.qib_surge_ratio != null && est.qib_surge_ratio >= 2) {
        metaChildren.push(el("span", { class: "num-pos", text: `QIB surge ${est.qib_surge_ratio.toFixed(1)}x` }));
      }
      if (r.nifty_wait_ret != null || r.vix_wait_chg != null) {
        const parts = [];
        if (r.nifty_wait_ret != null) parts.push(`Nifty ${r.nifty_wait_ret >= 0 ? "+" : ""}${r.nifty_wait_ret.toFixed(1)}%`);
        if (r.vix_wait_chg != null) parts.push(`VIX Δ${r.vix_wait_chg >= 0 ? "+" : ""}${r.vix_wait_chg.toFixed(1)}`);
        metaChildren.push(el("span", { text: `Wait: ${parts.join(", ")}` }));
      }
      if (est.projected_total_sub != null) {
        metaChildren.push(el("span", { class: "num-pos", text: `Proj. Day-3 ~${est.projected_total_sub.toFixed(1)}x` }));
      }
      if (est.is_partial_open) {
        metaChildren.push(el("span", { text: est.model_tier === "pre_open_research" ? "Pre-open RHP research" : "Live bids open (may jump on Day 3)" }));
      }
      if (est.board_warning) {
        metaChildren.push(el("span", { text: "⚠ Mainboard model (SME higher vol.)" }));
      }
      estBoxChildren.push(el("div", { class: "ipo-est-meta" }, metaChildren));
    } else {
      estBoxChildren.push(el("div", { class: "ipo-est-top" }, [
        el("strong", { class: "ipo-est-price", text: est?.model_label || "Awaiting data" }),
        isListed
          ? el("span", {
            class: `gain-badge tabular ${r.listing_gain_pct >= 0 ? "pos" : "neg"}`,
            text: `Actual ${fmtSignedPct(r.listing_gain_pct)}`,
          })
          : est?.model_tier === "bidding_open"
            ? el("span", { class: "status-chip open", text: "Final QIB pending" })
            : el("span", { class: "status-chip upcoming", text: "No bids yet" }),
      ]));
      estBoxChildren.push(el("p", {
        class: "ipo-est-range",
        text: est?.model_tier === "bidding_open"
          ? `Day 1/2 bids are partial — institutional (QIB) bids usually arrive on Day 3 afternoon. Closes ${r.close_date || "TBA"}. Use "Tune in Estimator" for what-if runs.`
          : r.status === "upcoming"
            ? `Estimator activates automatically after bidding closes (${r.close_date || "TBA"}).`
            : "Need price band or subscription data to generate listing estimate.",
      }));
    }

    const priceBandText =
      r.price_band_low && r.price_band_high && r.price_band_low !== r.price_band_high
        ? `₹${fmtNum(r.price_band_low, 0)}–₹${fmtNum(r.price_band_high, 0)}`
        : fmtINR(r.issue_price, 0);

    const dateText = r.status === "listed"
      ? `Listed ${r.listing_date || "—"}`
      : r.status === "closed"
        ? `Lists ${r.listing_date || "TBA"}`
        : `${r.open_date || "TBA"} → ${r.close_date || "TBA"}`;

    const tuneBtn = el("button", {
      type: "button",
      class: "btn btn-secondary btn-sm",
      text: "Tune in Estimator",
      onclick: () => loadIntoEstimator(r),
    });

    const oddsBtn = el("button", {
      type: "button",
      class: "btn btn-text btn-sm",
      text: "Odds",
      onclick: () => loadIntoAllotment(r),
    });

    const rhpBtn = r.prospectus_url
      ? el("button", {
        type: "button",
        class: "btn btn-text btn-sm",
        text: r.issue_size_cr ? "Re-parse RHP" : "Parse RHP",
        onclick: async (ev) => {
          const btn = ev.currentTarget;
          btn.disabled = true;
          btn.textContent = "Parsing…";
          try {
            const res = await apiFetch(`/api/ipos/${r.id}/parse-rhp`, { method: "POST" });
            const p = res.parsed || {};
            const summary = p.issue_size_cr
              ? `Extracted ₹${p.issue_size_cr} Cr (Fresh: ${p.fresh_issue_cr ?? "?"}, OFS: ${p.ofs_cr ?? "?"})`
              : (p.warnings || []).join(" ") || "No unambiguous size found.";
            showToast(`${r.name}: ${summary}`, !p.issue_size_cr);
            await refreshAll();
          } catch (err) {
            showToast(err.message, true);
            btn.disabled = false;
            btn.textContent = "Parse RHP";
          }
        },
      })
      : null;

    const linkNodes = [];
    if (r.source_url) {
      linkNodes.push(el("a", {
        href: r.source_url,
        target: "_blank",
        rel: "noopener noreferrer",
        text: "Source",
      }));
    }
    if (r.prospectus_url) {
      linkNodes.push(el("a", {
        href: r.prospectus_url,
        target: "_blank",
        rel: "noopener noreferrer",
        text: "RHP/DRHP",
      }));
    }

    grid.append(el("article", { class: "ipo-card" }, [
      el("div", { class: "ipo-card-head" }, [
        el("div", {}, [
          el("h3", { class: "ipo-card-title", text: r.name }),
          el("p", { class: "ipo-card-sub", text: `${r.symbol || "TBA"} · ${dateText}` }),
        ]),
        el("div", { class: "pill-row" }, [
          el("span", { class: `board-pill ${r.board === "sme" ? "sme" : ""}`, text: r.board || "mainboard" }),
          el("span", { class: `status-chip ${r.status}`, text: r.status.replace("_", " ") }),
        ]),
      ]),

      el("div", { class: "ipo-est-box" }, estBoxChildren),

      el("div", { class: "ipo-sub-grid tabular" }, [
        el("div", { class: "ipo-sub-cell" }, [el("span", { text: "QIB" }), el("strong", { text: fmtSub(r.qib_sub) })]),
        el("div", { class: "ipo-sub-cell" }, [el("span", { text: "NII" }), el("strong", { text: fmtSub(r.nii_sub) })]),
        el("div", { class: "ipo-sub-cell" }, [el("span", { text: "RII" }), el("strong", { text: fmtSub(r.rii_sub) })]),
        el("div", { class: "ipo-sub-cell" }, [el("span", { text: "Total" }), el("strong", { text: fmtSub(r.total_sub) })]),
      ]),

      el("div", { class: "ipo-card-facts tabular" }, [
        el("span", { text: `Band: ${priceBandText}` }),
        el("span", { text: r.lot_size ? `Lot: ${r.lot_size} (${fmtINR((r.issue_price || 0) * r.lot_size, 0)})` : "Lot: —" }),
        r.issue_size_cr ? el("span", { text: `Size: ₹${fmtNum(r.issue_size_cr, 0)} Cr` }) : null,
      ]),

      r.research_summary
        ? el("p", {
          class: "ipo-est-range tabular",
          text: `RHP Research: ${r.research_summary}${r.valuation_edge != null ? ` · Val Edge ${r.valuation_edge >= 0 ? "+" : ""}${r.valuation_edge} pp` : ""}`,
        })
        : null,

      el("div", { class: "ipo-card-actions" }, [
        el("div", { class: "row-actions" }, [tuneBtn, r.lot_size && r.issue_price ? oddsBtn : null, rhpBtn]),
        el("div", { class: "ipo-card-links" }, linkNodes),
      ]),
    ]));
  }
}

/* ---------- Model Summary & Charts ---------- */
async function loadModelSummary() {
  try {
    const data = await apiFetch(
      `/api/model/summary?alpha=${encodeURIComponent(state.alpha)}&tier=${encodeURIComponent(state.tier)}&half_life_days=${encodeURIComponent(state.halfLifeDays)}&loss=${encodeURIComponent(state.loss)}&mode=${encodeURIComponent(state.mode)}`
    );
    state.modelSummary = data;

    document.getElementById("kpi-samples").textContent =
      data.validation_mode === "walk_forward" ? `${data.n_evaluated}/${data.n_samples}` : String(data.n_samples);
    document.getElementById("kpi-hit-rate").textContent =
      `${data.model_label} · ${data.validation_mode === "walk_forward" ? "Walk-Fwd" : "LOOCV"}`;
    document.getElementById("kpi-mae").textContent = `${data.loocv_mae_pct.toFixed(1)} pp`;
    document.getElementById("kpi-dir-acc").textContent =
      `${data.mae_skill_pct >= 0 ? "+" : ""}${data.mae_skill_pct.toFixed(1)}%`;
    document.getElementById("kpi-r2").textContent =
      `Spearman ρ: ${data.spearman_rho.toFixed(3)} · In-band: ${data.in_band_rate_pct}%`;

    renderModelCharts();
    renderBucketTable(data.bucket_stats);
    renderBacktestTable(data.backtest_rows);
  } catch (err) {
    state.modelSummary = null;
    showToast(err.message, true);
  }
}

/* ---------- Alerts, Planner & Forward Log ---------- */
async function loadAlerts() {
  try {
    const data = await apiFetch("/api/alerts");
    const strip = document.getElementById("alerts-strip");
    strip.replaceChildren();
    if (!data.alerts?.length) {
      strip.hidden = true;
      return;
    }
    strip.hidden = false;
    for (const a of data.alerts) {
      strip.append(el("div", { class: `alert-row ${a.severity}` }, [
        el("strong", { text: `• ${a.title}:` }),
        el("span", { text: a.message }),
      ]));
    }
  } catch (_err) {
    /* non-fatal */
  }
}

async function loadPlanner() {
  try {
    const data = await apiFetch(
      `/api/allocation?category=${encodeURIComponent(state.planCategory)}&applications=${encodeURIComponent(state.planApps)}&alpha=${encodeURIComponent(state.alpha)}&half_life_days=${encodeURIComponent(state.halfLifeDays)}&loss=${encodeURIComponent(state.loss)}`
    );
    const tbody = document.getElementById("plan-tbody");
    tbody.replaceChildren();
    if (!data.items?.length) {
      tbody.append(el("tr", {}, [el("td", { colspan: "8", class: "muted", text: "No active IPOs with price & lot size right now." })]));
      return;
    }
    for (const r of data.items) {
      const evCls = r.expected_value_inr == null ? "num" : r.expected_value_inr >= 0 ? "num num-pos" : "num num-neg";
      tbody.append(el("tr", {}, [
        el("th", { scope: "row" }, [
          r.name,
          el("span", { class: "cell-sub", text: `${r.board} · ${r.lots_per_app} lot/PAN · ${r.model_label}` }),
        ]),
        el("td", {}, [el("span", { class: `status-chip ${r.status}`, text: r.status })]),
        el("td", { class: "num", text: fmtINR(r.total_blocked_capital_inr, 0) }),
        el("td", { class: "num", text: `${r.allotment_prob_pct.toFixed(1)}%` }),
        el("td", { class: "num", text: r.est_base_pct != null ? fmtSignedPct(r.est_base_pct) : "—" }),
        el("td", { class: "num", text: r.pnl_per_allotment_inr != null ? fmtINR(r.pnl_per_allotment_inr, 0) : "—" }),
        el("td", { class: evCls, text: r.expected_value_inr != null ? fmtINR(r.expected_value_inr, 0) : "—" }),
        el("td", { class: evCls, text: r.ev_return_on_capital_pct != null ? `${r.ev_return_on_capital_pct >= 0 ? "+" : ""}${r.ev_return_on_capital_pct.toFixed(2)}%` : "—" }),
      ]));
    }
  } catch (err) {
    showToast(err.message, true);
  }
}

async function loadForwardSnapshots() {
  try {
    const data = await apiFetch("/api/snapshots/forecasts");
    const s = data.summary;
    document.getElementById("fwd-summary-text").textContent =
      `Locked: ${s.total_locked} · Pending listing: ${s.pending_listing} · Settled: ${s.settled}` +
      (s.mae_pct != null ? ` · Forward MAE: ${s.mae_pct} pp · In-band: ${s.in_band_rate_pct}%` : "");

    const tbody = document.getElementById("fwd-tbody");
    tbody.replaceChildren();
    if (!data.items?.length) {
      tbody.append(el("tr", {}, [el("td", { colspan: "9", class: "muted", text: "No locked forecasts yet. Click 'Lock Closed Forecasts Now' to record today's closed IPOs." })]));
      return;
    }
    for (const r of data.items) {
      const settled = r.actual_gain_pct != null;
      const diffCls = r.error_pct == null ? "num" : r.error_pct >= 0 ? "num num-pos" : "num num-neg";
      tbody.append(el("tr", {}, [
        el("th", { scope: "row" }, [
          r.name,
          el("span", { class: "cell-sub", text: `Lists ${r.listing_date || "TBA"} · ${r.board}` }),
        ]),
        el("td", { text: (r.locked_at || "").slice(0, 10) }),
        el("td", { text: r.model_tier }),
        el("td", { class: "num", text: fmtINR(r.issue_price, 0) }),
        el("td", { class: `num ${r.predicted_gain_pct >= 0 ? "num-pos" : "num-neg"}`, text: fmtSignedPct(r.predicted_gain_pct) }),
        el("td", { class: "num muted", text: `${r.predicted_low_pct.toFixed(0)}% to ${r.predicted_high_pct.toFixed(0)}%` }),
        el("td", { class: "num", text: settled ? fmtSignedPct(r.actual_gain_pct) : "—" }),
        el("td", { class: diffCls, text: r.error_pct != null ? `${r.error_pct >= 0 ? "+" : ""}${r.error_pct.toFixed(1)}` : "—" }),
        el("td", {}, [el("span", {
          class: `band-pill ${r.band_status}`,
          text: settled ? (r.band_status === "inside" ? "✓ Inside" : r.band_status === "above" ? "↑ Beat" : "↓ Below") : "Pending",
        })]),
      ]));
    }
  } catch (err) {
    showToast(err.message, true);
  }
}

/* ---------- Estimate vs Actual Accuracy Tab ---------- */
async function loadAccuracy() {
  try {
    const data = await apiFetch(
      `/api/accuracy?alpha=${encodeURIComponent(state.alpha)}&tier=${encodeURIComponent(state.tier)}&half_life_days=${encodeURIComponent(state.halfLifeDays)}&loss=${encodeURIComponent(state.loss)}&mode=${encodeURIComponent(state.mode)}`
    );
    state.accuracyData = data;
    const o = data.overall;
    const r = data.recent_15 || {};
    const cy = data.current_year || {};

    document.getElementById("acc-mae").textContent = `${o.mae_pct.toFixed(1)} pp`;
    document.getElementById("acc-price-err").textContent =
      `Naive median: ${o.naive_median_mae_pct.toFixed(1)} pp · Med AE: ${o.median_ae_pct.toFixed(1)}`;
    const skillEl = document.getElementById("acc-skill");
    skillEl.textContent = `${o.mae_skill_pct >= 0 ? "+" : ""}${o.mae_skill_pct.toFixed(1)}%`;
    skillEl.className = `tabular ${o.mae_skill_pct > 0 ? "num-pos" : "num-neg"}`;
    document.getElementById("acc-rho").textContent = o.spearman_rho.toFixed(3);
    document.getElementById("acc-bias").textContent = `${o.mean_bias_pct >= 0 ? "+" : ""}${o.mean_bias_pct.toFixed(1)} pp`;
    document.getElementById("acc-bias-note").textContent =
      Math.abs(o.mean_bias_pct) < 2
        ? "Well calibrated"
        : o.mean_bias_pct > 0
          ? "Conservative (actuals higher)"
          : "Optimistic (preds higher)";
    document.getElementById("acc-dir").textContent = `${o.direction_accuracy_pct.toFixed(1)}%`;
    document.getElementById("acc-always-pos").textContent =
      `Always-pos baseline: ${o.always_positive_rate_pct.toFixed(1)}%`;
    document.getElementById("acc-inband").textContent = `${o.in_band_rate_pct.toFixed(1)}%`;
    document.getElementById("acc-w10-20").textContent =
      `±10: ${o.within_10pp_pct.toFixed(0)}% · ±15: ${o.within_15pp_pct.toFixed(0)}% · ±20: ${o.within_20pp_pct.toFixed(0)}%`;

    const fmtSlice = (s) =>
      `MAE ${s.mae_pct} vs ${s.naive_median_mae_pct} naive (Skill ${s.mae_skill_pct >= 0 ? "+" : ""}${s.mae_skill_pct}%) · ρ=${s.spearman_rho} · Bias ${s.mean_bias_pct >= 0 ? "+" : ""}${s.mean_bias_pct} · Dir ${s.direction_accuracy_pct}% vs ${s.always_positive_rate_pct}% pos`;

    const strip = document.getElementById("acc-regime-strip");
    strip.replaceChildren(
      el("div", { class: "regime-box" }, [
        el("strong", { text: `${cy.label || "Current Year"} (n=${cy.count || 0})` }),
        el("span", { class: "tabular", text: cy.count ? fmtSlice(cy) : "—" }),
      ]),
      el("div", { class: "regime-box" }, [
        el("strong", { text: `Last ${r.count || 0} Listed IPOs` }),
        el("span", { class: "tabular", text: r.count ? fmtSlice(r) : "—" }),
      ]),
      el("div", { class: "regime-box" }, [
        el("strong", { text: `${data.validation_mode === "walk_forward" ? "Walk-Forward" : "LOOCV"} (${o.n_evaluated ?? o.n_samples} eval · ${data.loss.toUpperCase()} · ${data.half_life_days ? `HL ${data.half_life_days}d` : "Equal"})` }),
        el("span", {
          class: "tabular",
          text: `MAE ${o.mae_pct} vs ${o.naive_median_mae_pct} naive (Skill ${o.mae_skill_pct >= 0 ? "+" : ""}${o.mae_skill_pct}%) · ρ=${o.spearman_rho} · Bias ${o.mean_bias_pct >= 0 ? "+" : ""}${o.mean_bias_pct} · In-band ${o.in_band_rate_pct}%`,
        }),
      ]),
    );

    renderAccBucketTable(data.bucket_stats || []);
    renderPairedChart(data.rows.slice(0, 12));
    renderAccuracyTable(data.rows);
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderAccBucketTable(buckets) {
  const tbody = document.getElementById("acc-bucket-tbody");
  tbody.replaceChildren();
  for (const b of buckets) {
    const biasCls = b.bias_pct == null ? "num" : Math.abs(b.bias_pct) < 3 ? "num" : b.bias_pct > 0 ? "num num-pos" : "num num-neg";
    tbody.append(el("tr", {}, [
      el("th", { scope: "row", text: b.bucket }),
      el("td", { class: "num", text: String(b.count) }),
      el("td", { class: "num", text: fmtSignedPct(b.mean_pred_pct) }),
      el("td", { class: "num", text: fmtSignedPct(b.avg_gain_pct) }),
      el("td", { class: "num", text: fmtSignedPct(b.median_gain_pct) }),
      el("td", { class: biasCls, text: b.bias_pct != null ? `${b.bias_pct >= 0 ? "+" : ""}${b.bias_pct.toFixed(1)}` : "—" }),
      el("td", { class: "num", text: b.mae_pct != null ? b.mae_pct.toFixed(1) : "—" }),
    ]));
  }
}

function renderPairedChart(rows) {
  const host = document.getElementById("paired-chart");
  host.replaceChildren();
  if (!rows.length) return;

  const width = 760;
  const height = 310;
  const pad = { l: 48, r: 18, t: 18, b: 82 };
  const allVals = rows.flatMap((r) => [r.predicted_gain_pct, r.actual_gain_pct, 0]);
  const lo = Math.min(-15, Math.floor((Math.min(...allVals) - 5) / 10) * 10);
  const hi = Math.max(40, Math.ceil((Math.max(...allVals) + 5) / 10) * 10);
  const sy = (v) => height - pad.b - ((v - lo) / (hi - lo)) * (height - pad.t - pad.b);
  const zeroY = sy(0);

  const svg = svgEl("svg", {
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-label": "Paired bar chart comparing model estimated listing gain against actual listing opening gain",
  });

  const step = hi - lo > 120 ? 30 : hi - lo > 60 ? 20 : 10;
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) {
    svg.append(svgEl("line", {
      x1: pad.l, y1: sy(v), x2: width - pad.r, y2: sy(v),
      stroke: v === 0 ? "var(--border-strong)" : "var(--border)",
      "stroke-width": v === 0 ? 1.5 : 0.8,
    }));
    svg.append(svgEl("text", {
      x: pad.l - 6, y: sy(v) + 4, "text-anchor": "end", fill: "var(--muted)", "font-size": 10.5,
    }, `${v}%`));
  }

  const groupW = (width - pad.l - pad.r) / rows.length;
  const barW = Math.min(20, groupW * 0.34);

  rows.forEach((r, i) => {
    const cx = pad.l + i * groupW + groupW / 2;
    const estY = Math.min(sy(r.predicted_gain_pct), zeroY);
    const estH = Math.max(2, Math.abs(sy(r.predicted_gain_pct) - zeroY));
    const actY = Math.min(sy(r.actual_gain_pct), zeroY);
    const actH = Math.max(2, Math.abs(sy(r.actual_gain_pct) - zeroY));

    const g = svgEl("g");
    g.append(svgEl("title", {}, `${r.name} (${r.listing_date || "—"}): Est ${r.predicted_gain_pct}% | Actual ${r.actual_gain_pct}% | Diff ${r.error_pct} pp`));
    g.append(svgEl("rect", {
      x: cx - barW - 1.5, y: estY, width: barW, height: estH, rx: 3, fill: "var(--accent)", opacity: "0.88",
    }));
    g.append(svgEl("rect", {
      x: cx + 1.5, y: actY, width: barW, height: actH, rx: 3,
      fill: r.actual_gain_pct >= 0 ? "var(--pos)" : "var(--neg)",
    }));
    svg.append(g);

    const shortName = (r.symbol || r.name).slice(0, 12);
    svg.append(svgEl("text", {
      x: cx, y: height - pad.b + 14, "text-anchor": "end", fill: "var(--text)",
      "font-size": 10.5, transform: `rotate(-34 ${cx} ${height - pad.b + 14})`,
    }, shortName));
  });

  host.append(svg);
}

function renderAccuracyTable(rows) {
  const tbody = document.getElementById("acc-tbody");
  tbody.replaceChildren();
  for (const r of rows) {
    const bandText =
      r.band_status === "inside" ? "✓ Inside" : r.band_status === "above" ? "↑ Beat" : "↓ Below";
    const diffCls = r.error_pct > 0 ? "num num-pos" : r.error_pct < 0 ? "num num-neg" : "num";
    const nameNode = r.source_url
      ? el("a", { href: r.source_url, target: "_blank", rel: "noopener noreferrer", text: r.name, style: "color:inherit;text-decoration:underline;text-underline-offset:2px" })
      : r.name;
    tbody.append(el("tr", {}, [
      el("th", { scope: "row", dataset: { value: r.name } }, [nameNode]),
      el("td", { dataset: { value: r.listing_date || "" }, text: r.listing_date || "—" }),
      el("td", { class: "num", dataset: { value: r.issue_price ?? "" }, text: fmtINR(r.issue_price, 0) }),
      el("td", { class: "num", dataset: { value: r.predicted_open_price ?? "" }, text: fmtINR(r.predicted_open_price, 1) }),
      el("td", {
        class: `num ${r.predicted_gain_pct >= 0 ? "num-pos" : "num-neg"}`,
        dataset: { value: r.predicted_gain_pct },
        text: fmtSignedPct(r.predicted_gain_pct),
      }),
      el("td", {
        class: "num muted",
        text: `${r.predicted_low_pct.toFixed(0)}% to ${r.predicted_high_pct.toFixed(0)}%`,
      }),
      el("td", { class: "num", dataset: { value: r.actual_open_price ?? "" }, text: fmtINR(r.actual_open_price, 1) }),
      el("td", {
        class: `num ${r.actual_gain_pct >= 0 ? "num-pos" : "num-neg"}`,
        dataset: { value: r.actual_gain_pct },
        text: fmtSignedPct(r.actual_gain_pct),
      }),
      el("td", {
        class: diffCls,
        dataset: { value: r.error_pct },
        text: `${r.error_pct >= 0 ? "+" : ""}${r.error_pct.toFixed(1)}`,
      }),
      el("td", {
        class: diffCls,
        dataset: { value: r.price_diff_inr ?? "" },
        text: r.price_diff_inr != null ? `${r.price_diff_inr >= 0 ? "+" : ""}${fmtINR(r.price_diff_inr, 1)}` : "—",
      }),
      el("td", {}, [el("span", { class: `band-pill ${r.band_status}`, text: bandText })]),
      el("td", { class: r.direction_hit ? "num-pos" : "num-neg", text: r.direction_hit ? "✓ Hit" : "✕ Miss" }),
    ]));
  }
}

function renderContributionChart(contributions, interceptPct) {
  const host = document.getElementById("contrib-chart");
  host.replaceChildren();
  document.getElementById("res-intercept").textContent = fmtSignedPct(interceptPct);

  const width = 560;
  const rowH = 34;
  const padL = 175;
  const padR = 72;
  const padT = 18;
  const height = padT + contributions.length * rowH + 26;
  const maxAbs = Math.max(10, ...contributions.map((c) => Math.abs(c.value_pct)));
  const plotW = width - padL - padR;
  const zeroX = padL + plotW / 2;

  const svg = svgEl("svg", {
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-label": "Horizontal bar chart of factor contributions",
  });

  svg.append(svgEl("line", {
    x1: zeroX, y1: padT - 6, x2: zeroX, y2: height - 18,
    stroke: "var(--border-strong)", "stroke-width": 1.5, "stroke-dasharray": "4 3",
  }));

  contributions.forEach((c, idx) => {
    const y = padT + idx * rowH;
    const barW = (Math.abs(c.value_pct) / maxAbs) * (plotW / 2 - 4);
    const x = c.value_pct >= 0 ? zeroX : zeroX - barW;
    const fill = c.value_pct >= 0 ? "var(--pos)" : "var(--neg)";

    svg.append(svgEl("text", {
      x: padL - 10, y: y + 17, "text-anchor": "end",
      fill: "var(--text)", "font-size": 12, "font-weight": c.kind === "overlay" ? "700" : "500",
    }, c.label));

    svg.append(svgEl("rect", {
      x, y: y + 5, width: Math.max(barW, 2), height: 18, rx: 4, fill,
      opacity: c.kind === "overlay" ? "0.75" : "0.9",
    }));

    const labelX = c.value_pct >= 0 ? zeroX + barW + 6 : zeroX - barW - 6;
    svg.append(svgEl("text", {
      x: labelX, y: y + 18, "text-anchor": c.value_pct >= 0 ? "start" : "end",
      fill: "var(--text)", "font-size": 11.5, "font-weight": "700",
    }, `${c.value_pct >= 0 ? "+" : ""}${c.value_pct.toFixed(1)}`));
  });

  svg.append(svgEl("text", {
    x: zeroX, y: height - 3, "text-anchor": "middle",
    fill: "var(--muted)", "font-size": 10.5,
  }, "0 (sample geometric mean)"));

  host.append(svg);
}

function renderModelCharts() {
  if (state.modelSummary) {
    renderScatterChart(state.modelSummary.backtest_rows);
    renderWeightsChart(state.modelSummary.feature_weights);
  }
  if (state.accuracyData) {
    renderPairedChart(state.accuracyData.rows.slice(0, 12));
  }
}

function renderScatterChart(rows) {
  const host = document.getElementById("scatter-chart");
  host.replaceChildren();
  if (!rows.length) return;

  const width = 540;
  const height = 360;
  const pad = { l: 54, r: 24, t: 22, b: 44 };
  const allVals = rows.flatMap((r) => [r.actual_gain_pct, r.predicted_gain_pct]);
  const lo = Math.min(-30, Math.floor((Math.min(...allVals) - 10) / 10) * 10);
  const hi = Math.max(100, Math.ceil((Math.max(...allVals) + 10) / 10) * 10);
  const sx = (v) => pad.l + ((v - lo) / (hi - lo)) * (width - pad.l - pad.r);
  const sy = (v) => height - pad.b - ((v - lo) / (hi - lo)) * (height - pad.t - pad.b);

  const svg = svgEl("svg", {
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-label": "Scatter plot comparing actual listing gain against LOOCV predicted listing gain",
  });

  const step = hi - lo > 180 ? 50 : 25;
  for (let v = lo; v <= hi; v += step) {
    svg.append(svgEl("line", {
      x1: pad.l, y1: sy(v), x2: width - pad.r, y2: sy(v),
      stroke: "var(--border)", "stroke-width": v === 0 ? 1.4 : 0.8,
    }));
    svg.append(svgEl("text", {
      x: pad.l - 8, y: sy(v) + 4, "text-anchor": "end", fill: "var(--muted)", "font-size": 10.5,
    }, `${v}%`));
    svg.append(svgEl("line", {
      x1: sx(v), y1: pad.t, x2: sx(v), y2: height - pad.b,
      stroke: "var(--border)", "stroke-width": v === 0 ? 1.4 : 0.8,
    }));
    svg.append(svgEl("text", {
      x: sx(v), y: height - pad.b + 16, "text-anchor": "middle", fill: "var(--muted)", "font-size": 10.5,
    }, `${v}%`));
  }

  svg.append(svgEl("line", {
    x1: sx(lo), y1: sy(lo), x2: sx(hi), y2: sy(hi),
    stroke: "var(--accent)", "stroke-width": 1.6, "stroke-dasharray": "6 4",
  }));

  for (const r of rows) {
    const g = svgEl("g");
    g.append(svgEl("title", {}, `${r.name}: Predicted ${r.predicted_gain_pct}%, Actual ${r.actual_gain_pct}% (Error ${r.error_pct} pp)`));
    g.append(svgEl("circle", {
      cx: sx(r.predicted_gain_pct),
      cy: sy(r.actual_gain_pct),
      r: 5,
      fill: r.direction_hit ? "var(--pos)" : "var(--neg)",
      stroke: "var(--surface)",
      "stroke-width": 1.3,
      opacity: "0.88",
    }));
    svg.append(g);
  }

  svg.append(svgEl("text", {
    x: (pad.l + width - pad.r) / 2, y: height - 8, "text-anchor": "middle",
    fill: "var(--text)", "font-size": 11.5, "font-weight": "600",
  }, "Predicted Listing Gain (%) — Out-of-Sample"));

  svg.append(svgEl("text", {
    x: 14, y: (pad.t + height - pad.b) / 2, "text-anchor": "middle",
    fill: "var(--text)", "font-size": 11.5, "font-weight": "600",
    transform: `rotate(-90 14 ${(pad.t + height - pad.b) / 2})`,
  }, "Actual Listing Gain (%)"));

  host.append(svg);
}

function renderWeightsChart(weights) {
  const host = document.getElementById("weights-chart");
  host.replaceChildren();
  const width = 460;
  const rowH = 30;
  const padL = 158;
  const padR = 58;
  const height = weights.length * rowH + 22;
  const maxAbs = Math.max(5, ...weights.map((w) => Math.abs(w.standardized_weight)));
  const plotW = width - padL - padR;
  const zeroX = padL + plotW / 2;

  const svg = svgEl("svg", {
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-label": "Standardized Ridge regression feature weights",
  });

  svg.append(svgEl("line", {
    x1: zeroX, y1: 4, x2: zeroX, y2: height - 12,
    stroke: "var(--border-strong)", "stroke-width": 1.2,
  }));

  weights.forEach((w, idx) => {
    const y = 6 + idx * rowH;
    const val = w.standardized_weight;
    const bw = (Math.abs(val) / maxAbs) * (plotW / 2 - 4);
    const x = val >= 0 ? zeroX : zeroX - bw;

    svg.append(svgEl("text", {
      x: padL - 8, y: y + 16, "text-anchor": "end", fill: "var(--text)", "font-size": 11.5,
    }, w.label));
    svg.append(svgEl("rect", {
      x, y: y + 4, width: Math.max(bw, 2), height: 16, rx: 3,
      fill: val >= 0 ? "var(--pos)" : "var(--neg)",
    }));
    svg.append(svgEl("text", {
      x: val >= 0 ? zeroX + bw + 5 : zeroX - bw - 5,
      y: y + 16,
      "text-anchor": val >= 0 ? "start" : "end",
      fill: "var(--text)", "font-size": 11, "font-weight": "700",
    }, `${val >= 0 ? "+" : ""}${val.toFixed(1)}`));
  });

  host.append(svg);
}

/* ---------- Custom Estimator ---------- */
function readEstimatorPayload() {
  const sizeRaw = document.getElementById("est-size").value.trim();
  const freshRaw = document.getElementById("est-fresh").value.trim();
  const lotRaw = document.getElementById("est-lot").value.trim();
  const surgeRaw = document.getElementById("est-surge").value.trim();
  const vixRaw = document.getElementById("est-vix-wait").value.trim();
  return {
    issue_price: Number(document.getElementById("est-price").value),
    issue_size_cr: sizeRaw === "" ? null : Number(sizeRaw),
    fresh_issue_cr: freshRaw === "" ? null : Number(freshRaw),
    lot_size: lotRaw === "" ? null : Number(lotRaw),
    board: document.getElementById("est-board").value,
    qib_sub: Number(document.getElementById("est-qib").value),
    nii_sub: Number(document.getElementById("est-nii").value),
    rii_sub: Number(document.getElementById("est-rii").value),
    qib_surge_ratio: surgeRaw === "" ? null : Number(surgeRaw),
    vix_wait_chg: vixRaw === "" ? null : Number(vixRaw),
    anchor_quality: Number(document.getElementById("est-anchor").value),
    valuation_edge: Number(document.getElementById("est-valuation").value),
    market_regime: Number(document.getElementById("est-regime").value),
    use_sample_alpha: state.alpha,
    half_life_days: state.halfLifeDays,
    loss: state.loss,
  };
}

async function runEstimate() {
  const form = document.getElementById("estimator-form");
  if (!form.reportValidity()) return;

  try {
    const res = await apiFetch("/api/estimate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(readEstimatorPayload()),
    });

    const { low, base, high } = res.estimated_gain_pct;
    const prices = res.estimated_listing_price_inr;

    document.getElementById("res-model-label").textContent =
      `Estimated Listing Range · ${res.model_label} (${res.model_quality.n_samples} IPOs)`;
    document.getElementById("res-base-price").textContent = fmtINR(prices.base, 2);
    const badge = document.getElementById("res-base-gain");
    badge.textContent = fmtSignedPct(base);
    badge.className = `gain-badge tabular ${base > 0.5 ? "pos" : base < -0.5 ? "neg" : "neutral"}`;

    document.getElementById("res-range-text").textContent =
      `Low: ${fmtINR(prices.low, 0)} (${fmtSignedPct(low)}) · High: ${fmtINR(prices.high, 0)} (${fmtSignedPct(high)})`;

    const conv = document.getElementById("res-conviction");
    conv.textContent = res.conviction_label;
    conv.className = `conviction-pill ${base >= 12 ? "pos" : base < 0 ? "neg" : ""}`;

    const minM = Math.min(-40, low - 10);
    const maxM = Math.max(140, high + 10);
    const pctPos = (v) => `${Math.max(0, Math.min(100, ((v - minM) / (maxM - minM)) * 100))}%`;
    const leftP = ((low - minM) / (maxM - minM)) * 100;
    const rightP = ((high - minM) / (maxM - minM)) * 100;
    const fill = document.getElementById("res-range-fill");
    fill.style.insetInlineStart = `${Math.max(0, leftP)}%`;
    fill.style.inlineSize = `${Math.max(2, Math.min(100, rightP) - Math.max(0, leftP))}%`;
    document.getElementById("res-range-marker").style.insetInlineStart = pctPos(base);
    document.getElementById("res-bar-low").textContent = `${low.toFixed(1)}%`;
    document.getElementById("res-bar-base").textContent = `Base ${base.toFixed(1)}%`;
    document.getElementById("res-bar-high").textContent = `${high.toFixed(1)}%`;

    document.getElementById("res-model-gain").textContent = fmtSignedPct(res.baseline_model_gain_pct);
    document.getElementById("res-overlay-gain").textContent =
      `${res.overlay_adjustment_pct >= 0 ? "+" : ""}${res.overlay_adjustment_pct.toFixed(1)} pp`;
    document.getElementById("res-lot-pnl").textContent = res.lot_pnl
      ? `${res.lot_pnl.base_pnl_inr >= 0 ? "+" : ""}${fmtINR(res.lot_pnl.base_pnl_inr, 0)} (cost ${fmtINR(res.lot_pnl.lot_cost_inr, 0)})`
      : "Set lot size";

    const warnHost = document.getElementById("res-warnings");
    warnHost.replaceChildren();
    if (res.board_warning) {
      warnHost.append(el("div", { class: "warn-pill", text: `⚠ ${res.board_warning}` }));
    }
    if (res.out_of_range_warning) {
      warnHost.append(el("div", {
        class: "warn-pill",
        text: "⚠ Extrapolation warning: one or more inputs lie far outside the historical training range.",
      }));
    }
    if (res.qib_surge_note) {
      warnHost.append(el("div", { class: "info-note", text: `QIB timing note: ${res.qib_surge_note}` }));
    }

    renderContributionChart(res.contributions, res.model_intercept_pct);
    renderComparables(res.comparables);
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderComparables(comps) {
  const tbody = document.getElementById("comps-tbody");
  tbody.replaceChildren();
  for (const c of comps) {
    const gainClass = c.actual_gain_pct > 0 ? "num num-pos" : c.actual_gain_pct < 0 ? "num num-neg" : "num";
    tbody.append(el("tr", {}, [
      el("th", { scope: "row" }, [
        c.name,
        el("span", { class: "cell-sub", text: `${c.sector || "—"} · ${c.listing_date || "—"}` }),
      ]),
      el("td", { class: "num", text: c.issue_size_cr != null ? fmtNum(c.issue_size_cr, 0) : "—" }),
      el("td", { class: "num", text: c.qib_sub != null ? `${fmtNum(c.qib_sub, 1)}x` : "—" }),
      el("td", { class: "num", text: c.nii_sub != null ? `${fmtNum(c.nii_sub, 1)}x` : "—" }),
      el("td", { class: "num", text: c.rii_sub != null ? `${fmtNum(c.rii_sub, 1)}x` : "—" }),
      el("td", { class: gainClass, text: fmtSignedPct(c.actual_gain_pct) }),
    ]));
  }
}

/* ---------- Tracker Table ---------- */
async function loadTracker() {
  const status = document.getElementById("tracker-status").value;
  const board = document.getElementById("tracker-board").value;
  const search = document.getElementById("tracker-search").value.trim();
  const params = new URLSearchParams({
    status,
    board,
    alpha: String(state.alpha),
    half_life_days: String(state.halfLifeDays),
    loss: state.loss,
  });
  if (search) params.set("search", search);

  try {
    const data = await apiFetch(`/api/ipos?${params.toString()}`);
    state.trackerItems = data.items;
    renderTrackerTable(data.items);
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderTrackerTable(items) {
  const tbody = document.getElementById("tracker-tbody");
  tbody.replaceChildren();

  if (!items.length) {
    tbody.append(el("tr", {}, [
      el("td", { colspan: "11", class: "muted", text: "No IPOs match your current filter." }),
    ]));
    return;
  }

  for (const r of items) {
    const estPrice = r.estimate?.base_price_inr ?? null;
    const estPct = r.estimate?.base_pct ?? null;
    const actPct = r.listing_gain_pct ?? null;
    const refDate = r.listing_date || r.close_date || r.open_date || "—";

    const useBtn = el("button", {
      type: "button",
      class: "btn btn-text btn-sm",
      text: "Estimate",
      "aria-label": `Load ${r.name} into estimator`,
      onclick: () => loadIntoEstimator(r),
    });
    const editBtn = el("button", {
      type: "button",
      class: "btn btn-text btn-sm",
      text: "Edit",
      "aria-label": `Edit ${r.name}`,
      onclick: () => openIpoDialog(r),
    });
    const delBtn = el("button", {
      type: "button",
      class: "btn btn-text danger btn-sm",
      text: "Delete",
      "aria-label": `Delete ${r.name}`,
      onclick: () => confirmDelete(r),
    });

    tbody.append(el("tr", {}, [
      el("th", { scope: "row", dataset: { value: r.name } }, [
        r.name,
        el("span", { class: "cell-sub", text: `${r.symbol || "—"} · ${r.board || "mainboard"}` }),
      ]),
      el("td", { dataset: { value: r.status, label: "Status" } }, [
        el("span", { class: `status-chip ${r.status}`, text: r.status.replace("_", " ") }),
      ]),
      el("td", { dataset: { value: refDate, label: "Date" }, text: refDate }),
      el("td", { class: "num", dataset: { value: r.issue_price ?? "", label: "Price" }, text: fmtINR(r.issue_price, 0) }),
      el("td", { class: "num", dataset: { value: r.qib_sub ?? "", label: "QIB" }, text: fmtSub(r.qib_sub) }),
      el("td", { class: "num", dataset: { value: r.nii_sub ?? "", label: "NII" }, text: fmtSub(r.nii_sub) }),
      el("td", { class: "num", dataset: { value: r.rii_sub ?? "", label: "RII" }, text: fmtSub(r.rii_sub) }),
      el("td", { class: "num", dataset: { value: estPrice ?? "", label: "Est. Price" }, text: estPrice != null ? fmtINR(estPrice, 0) : "—" }),
      el("td", {
        class: `num ${estPct != null ? (estPct >= 0 ? "num-pos" : "num-neg") : ""}`,
        dataset: { value: estPct ?? "", label: "Est. Gain %" },
        text: estPct != null ? fmtSignedPct(estPct) : "—",
      }),
      el("td", {
        class: `num ${actPct != null ? (actPct >= 0 ? "num-pos" : "num-neg") : ""}`,
        dataset: { value: actPct ?? "", label: "Actual %" },
        text: actPct != null ? fmtSignedPct(actPct) : "—",
      }),
      el("td", { dataset: { label: "Actions" } }, [el("div", { class: "row-actions" }, [useBtn, editBtn, delBtn])]),
    ]));
  }
}

function loadIntoEstimator(r) {
  document.getElementById("est-price").value = r.issue_price ?? 100;
  document.getElementById("est-lot").value = r.lot_size ?? "";
  document.getElementById("est-size").value = r.issue_size_cr ?? "";
  document.getElementById("est-fresh").value = r.fresh_issue_cr ?? "";
  document.getElementById("est-board").value = r.board === "sme" ? "sme" : "mainboard";
  document.getElementById("est-qib").value = r.qib_sub ?? 0;
  document.getElementById("est-nii").value = r.nii_sub ?? 0;
  document.getElementById("est-rii").value = r.rii_sub ?? 0;
  document.getElementById("est-surge").value =
    r.qib_sub && r.qib_day2 && r.qib_day2 > 0 ? (r.qib_sub / r.qib_day2).toFixed(1) : "";
  document.getElementById("est-vix-wait").value = r.vix_wait_chg ?? "";
  const aq = Number(r.anchor_quality ?? 0);
  document.getElementById("est-anchor").value = aq;
  document.getElementById("est-anchor-out").textContent = `${aq > 0 ? "+" : ""}${aq.toFixed(1)}%`;
  const ve = Number(r.valuation_edge ?? 0);
  document.getElementById("est-valuation").value = ve;
  document.getElementById("est-valuation-out").textContent = `${ve > 0 ? "+" : ""}${ve.toFixed(1)}%`;
  document.getElementById("tab-estimator").click();
  runEstimate();
}

function loadIntoAllotment(r) {
  document.getElementById("allot-price").value = r.issue_price ?? 100;
  document.getElementById("allot-lot").value = r.lot_size ?? 1;
  document.getElementById("allot-rii-sub").value = r.rii_sub ?? r.total_sub ?? 1;
  document.getElementById("allot-snii-sub").value = r.nii_sub ?? r.total_sub ?? 1;
  document.getElementById("allot-bnii-sub").value = r.nii_sub ?? r.total_sub ?? 1;
  document.getElementById("tab-allotment").click();
  runAllotment();
}

/* ---------- Backtest Tables ---------- */
function renderBucketTable(buckets) {
  const tbody = document.getElementById("bucket-tbody");
  tbody.replaceChildren();
  for (const b of buckets) {
    tbody.append(el("tr", {}, [
      el("th", { scope: "row", text: b.bucket }),
      el("td", { class: "num", text: String(b.count) }),
      el("td", { class: `num ${(b.avg_gain_pct ?? 0) >= 0 ? "num-pos" : "num-neg"}`, text: fmtSignedPct(b.avg_gain_pct) }),
      el("td", { class: `num ${(b.median_gain_pct ?? 0) >= 0 ? "num-pos" : "num-neg"}`, text: fmtSignedPct(b.median_gain_pct) }),
      el("td", { class: "num", text: b.hit_rate_pct != null ? `${b.hit_rate_pct.toFixed(0)}%` : "—" }),
    ]));
  }
}

function renderBacktestTable(rows) {
  const tbody = document.getElementById("bt-tbody");
  tbody.replaceChildren();
  for (const r of rows) {
    tbody.append(el("tr", {}, [
      el("th", { scope: "row", dataset: { value: r.name }, text: r.name }),
      el("td", { dataset: { value: r.listing_date || "" }, text: r.listing_date || "—" }),
      el("td", { class: "num", dataset: { value: r.qib_sub ?? "" }, text: fmtSub(r.qib_sub) }),
      el("td", { class: "num", dataset: { value: r.issue_price ?? "" }, text: fmtINR(r.issue_price, 0) }),
      el("td", { class: `num ${r.predicted_gain_pct >= 0 ? "num-pos" : "num-neg"}`, dataset: { value: r.predicted_gain_pct }, text: fmtSignedPct(r.predicted_gain_pct) }),
      el("td", { class: `num ${r.actual_gain_pct >= 0 ? "num-pos" : "num-neg"}`, dataset: { value: r.actual_gain_pct }, text: fmtSignedPct(r.actual_gain_pct) }),
      el("td", { class: "num", dataset: { value: r.error_pct }, text: `${r.error_pct >= 0 ? "+" : ""}${r.error_pct.toFixed(1)}` }),
      el("td", { text: r.direction_hit ? "✓ Hit" : "✕ Miss", class: r.direction_hit ? "num-pos" : "num-neg" }),
    ]));
  }
}

/* ---------- Allotment Odds ---------- */
async function runAllotment() {
  const form = document.getElementById("allotment-form");
  if (!form.reportValidity()) return;
  const payload = {
    issue_price: Number(document.getElementById("allot-price").value),
    lot_size: Number(document.getElementById("allot-lot").value),
    rii_sub: Number(document.getElementById("allot-rii-sub").value),
    snii_sub: Number(document.getElementById("allot-snii-sub").value),
    bnii_sub: Number(document.getElementById("allot-bnii-sub").value),
    retail_applications: Number(document.getElementById("allot-rii-apps").value),
    snii_applications: Number(document.getElementById("allot-snii-apps").value),
    bnii_applications: Number(document.getElementById("allot-bnii-apps").value),
  };

  try {
    const res = await apiFetch("/api/allotment", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    document.getElementById("allot-lot-cost").textContent = `1 lot cost: ${fmtINR(res.lot_cost_inr, 0)}`;
    document.getElementById("allot-note").textContent = res.methodology_note;

    const host = document.getElementById("allot-cards");
    host.replaceChildren();
    for (const [title, cat] of [
      ["Retail (RII)", res.retail],
      ["Small NII (₹2L–₹10L)", res.snii],
      ["Big NII (>₹10L)", res.bnii],
    ]) {
      const barSpan = el("span");
      barSpan.style.inlineSize = `${Math.min(100, Math.max(2, cat.at_least_one_prob_pct))}%`;
      host.append(el("article", { class: "odds-card" }, [
        el("h4", { text: title }),
        el("div", { class: "odds-big tabular", text: `${cat.at_least_one_prob_pct.toFixed(1)}%` }),
        el("div", { class: "odds-bar", "aria-hidden": "true" }, [barSpan]),
        el("p", { class: "odds-meta tabular", text: `Single PAN: ${cat.single_app_prob_pct.toFixed(1)}% (~1 in ${cat.one_in_n})` }),
        el("p", { class: "odds-meta tabular", text: `Capital blocked (${cat.applications} app): ${fmtINR(cat.total_blocked_capital_inr, 0)}` }),
        el("p", { class: "odds-meta", text: cat.note }),
      ]));
    }
  } catch (err) {
    showToast(err.message, true);
  }
}

/* ---------- CRUD Modals ---------- */
function openIpoDialog(record = null) {
  const form = document.getElementById("ipo-form");
  form.reset();
  document.getElementById("ipo-form-error").hidden = true;
  document.getElementById("ipo-dialog-title").textContent = record ? `Edit ${record.name}` : "Add IPO";

  if (record) {
    document.getElementById("ipo-id").value = record.id;
    document.getElementById("f-name").value = record.name;
    document.getElementById("f-symbol").value = record.symbol || "";
    document.getElementById("f-board").value = record.board || "mainboard";
    document.getElementById("f-sector").value = record.sector || "General";
    document.getElementById("f-status").value = record.status;
    document.getElementById("f-open-date").value = record.open_date || "";
    document.getElementById("f-close-date").value = record.close_date || "";
    document.getElementById("f-listing-date").value = record.listing_date || "";
    document.getElementById("f-price").value = record.issue_price ?? "";
    document.getElementById("f-lot").value = record.lot_size ?? "";
    document.getElementById("f-size").value = record.issue_size_cr ?? "";
    document.getElementById("f-fresh").value = record.fresh_issue_cr ?? 0;
    document.getElementById("f-ofs").value = record.ofs_cr ?? 0;
    document.getElementById("f-qib").value = record.qib_sub ?? 0;
    document.getElementById("f-nii").value = record.nii_sub ?? 0;
    document.getElementById("f-rii").value = record.rii_sub ?? 0;
    document.getElementById("f-total").value = record.total_sub ?? 0;
    document.getElementById("f-listing-open").value = record.listing_open_price ?? "";
    document.getElementById("f-anchor-q").value = record.anchor_quality ?? "";
    document.getElementById("f-anchor-notes").value = record.anchor_notes || "";
    document.getElementById("f-notes").value = record.notes || "";
  } else {
    document.getElementById("ipo-id").value = "";
  }

  const dialog = document.getElementById("ipo-dialog");
  if (!dialog.open) dialog.showModal();
}

function confirmDelete(record) {
  state.pendingDeleteId = record.id;
  document.getElementById("delete-dialog-text").textContent =
    `Delete "${record.name}" from your local SQLite database?`;
  document.getElementById("delete-dialog").showModal();
}

async function refreshAll() {
  await Promise.all([
    loadHealth(),
    loadAlerts(),
    loadModelSummary(),
    loadAccuracy(),
    loadBoard(),
    loadTracker(),
    loadPlanner(),
    loadForwardSnapshots(),
  ]);
  await runEstimate();
}

/* ---------- Events ---------- */
function bindEvents() {
  for (const [inputId, outId] of [
    ["est-anchor", "est-anchor-out"],
    ["est-valuation", "est-valuation-out"],
    ["est-regime", "est-regime-out"],
  ]) {
    const inp = document.getElementById(inputId);
    const out = document.getElementById(outId);
    const sync = () => {
      const v = Number(inp.value);
      out.textContent = `${v > 0 ? "+" : ""}${v.toFixed(1)}%`;
    };
    inp.addEventListener("input", () => {
      sync();
      runEstimate();
    });
    sync();
  }

  document.getElementById("estimator-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runEstimate();
  });

  document.getElementById("btn-est-reset").addEventListener("click", () => {
    document.getElementById("estimator-form").reset();
    for (const outId of ["est-anchor-out", "est-valuation-out", "est-regime-out"]) {
      document.getElementById(outId).textContent = "0.0%";
    }
    runEstimate();
  });

  document.getElementById("btn-add-ipo").addEventListener("click", () => openIpoDialog(null));

  document.getElementById("btn-sync-live").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = "↻ Syncing…";
    try {
      const res = await apiFetch("/api/sync/live", { method: "POST" });
      showToast(`Synced ${res.fetched} IPOs from ${res.source} (${res.inserted} new, ${res.updated} updated).`);
      await refreshAll();
    } catch (err) {
      showToast(err.message, true);
      await loadHealth();
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  });

  document.getElementById("board-filter-form").addEventListener("submit", (e) => {
    e.preventDefault();
    loadBoard();
  });
  document.getElementById("btn-parse-rhps").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Parsing RHPs…";
    try {
      const res = await apiFetch("/api/rhps/parse-active", { method: "POST" });
      showToast(`RHP batch complete: ${res.parsed_ok} updated, ${res.failed} failed, ${res.skipped} skipped.`);
      await refreshAll();
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  });
  document.getElementById("board-status").addEventListener("change", loadBoard);
  document.getElementById("board-segment").addEventListener("change", loadBoard);
  let searchTimer;
  document.getElementById("board-search").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadBoard, 180);
  });

  document.getElementById("ipo-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target;
    const errBox = document.getElementById("ipo-form-error");
    errBox.hidden = true;
    if (!form.reportValidity()) return;

    const idVal = document.getElementById("ipo-id").value;
    const optNum = (id) => {
      const s = document.getElementById(id).value.trim();
      return s === "" ? null : Number(s);
    };
    const payload = {
      name: document.getElementById("f-name").value.trim(),
      symbol: document.getElementById("f-symbol").value.trim() || null,
      board: document.getElementById("f-board").value,
      sector: document.getElementById("f-sector").value.trim() || "General",
      status: document.getElementById("f-status").value,
      open_date: document.getElementById("f-open-date").value || null,
      close_date: document.getElementById("f-close-date").value || null,
      listing_date: document.getElementById("f-listing-date").value || null,
      issue_price: Number(document.getElementById("f-price").value),
      lot_size: optNum("f-lot"),
      issue_size_cr: Number(document.getElementById("f-size").value),
      fresh_issue_cr: Number(document.getElementById("f-fresh").value || 0),
      ofs_cr: Number(document.getElementById("f-ofs").value || 0),
      qib_sub: Number(document.getElementById("f-qib").value || 0),
      nii_sub: Number(document.getElementById("f-nii").value || 0),
      rii_sub: Number(document.getElementById("f-rii").value || 0),
      total_sub: Number(document.getElementById("f-total").value || 0),
      listing_open_price: optNum("f-listing-open"),
      anchor_quality: optNum("f-anchor-q"),
      anchor_notes: document.getElementById("f-anchor-notes").value.trim(),
      notes: document.getElementById("f-notes").value.trim(),
    };

    try {
      if (idVal) {
        await apiFetch(`/api/ipos/${idVal}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        showToast(`Updated "${payload.name}".`);
      } else {
        await apiFetch("/api/ipos", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        showToast(`Added "${payload.name}".`);
      }
      document.getElementById("ipo-dialog").close();
      await refreshAll();
    } catch (err) {
      errBox.textContent = err.message;
      errBox.hidden = false;
    }
  });

  const delDialog = document.getElementById("delete-dialog");
  delDialog.addEventListener("close", async () => {
    const choice = delDialog.returnValue;
    delDialog.returnValue = "";
    const id = state.pendingDeleteId;
    state.pendingDeleteId = null;
    if (choice !== "delete" || !id) return;
    try {
      await apiFetch(`/api/ipos/${id}`, { method: "DELETE" });
      showToast("IPO record deleted.");
      await refreshAll();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("import-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const feedback = document.getElementById("import-feedback");
    feedback.hidden = true;
    const fileInput = document.getElementById("csv-file");
    if (!fileInput.files?.length) {
      feedback.textContent = "Please choose a CSV file first.";
      feedback.hidden = false;
      return;
    }
    const fd = new FormData();
    fd.append("file", fileInput.files[0]);
    try {
      const res = await apiFetch("/api/import/csv", { method: "POST", body: fd });
      document.getElementById("import-dialog").close();
      showToast(`Imported CSV: ${res.inserted} added, ${res.updated} updated (${res.error_count} skipped).`);
      await refreshAll();
    } catch (err) {
      feedback.textContent = err.message;
      feedback.hidden = false;
    }
  });

  document.getElementById("tracker-search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    loadTracker();
  });
  document.getElementById("tracker-status").addEventListener("change", loadTracker);
  document.getElementById("tracker-board").addEventListener("change", loadTracker);

  const syncControlValues = () => {
    document.getElementById("bt-alpha").value = String(state.alpha);
    document.getElementById("acc-alpha").value = String(state.alpha);
    document.getElementById("bt-tier").value = state.tier;
    document.getElementById("acc-tier").value = state.tier;
    document.getElementById("acc-halflife").value = String(state.halfLifeDays);
    document.getElementById("acc-loss").value = state.loss;
    document.getElementById("acc-mode").value = state.mode;
  };

  document.getElementById("acc-mode").addEventListener("change", async (e) => {
    state.mode = e.target.value;
    syncControlValues();
    await Promise.all([loadModelSummary(), loadAccuracy()]);
  });

  document.getElementById("plan-category").addEventListener("change", (e) => {
    state.planCategory = e.target.value;
    loadPlanner();
  });

  document.getElementById("plan-apps").addEventListener("change", (e) => {
    state.planApps = Math.max(1, Math.min(50, Number(e.target.value) || 1));
    loadPlanner();
  });

  document.getElementById("btn-lock-forecasts").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/snapshots/lock", { method: "POST" });
      showToast(`Locked ${res.locked_new} new closed IPO forecast(s) (${res.total_locked} total locked).`);
      await loadForwardSnapshots();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("acc-loss").addEventListener("change", async (e) => {
    state.loss = e.target.value;
    syncControlValues();
    await refreshAll();
  });

  document.getElementById("bt-alpha").addEventListener("change", async (e) => {
    state.alpha = Number(e.target.value);
    syncControlValues();
    await refreshAll();
  });

  document.getElementById("bt-tier").addEventListener("change", async (e) => {
    state.tier = e.target.value;
    syncControlValues();
    await Promise.all([loadModelSummary(), loadAccuracy()]);
  });

  document.getElementById("acc-alpha").addEventListener("change", async (e) => {
    state.alpha = Number(e.target.value);
    syncControlValues();
    await refreshAll();
  });

  document.getElementById("acc-tier").addEventListener("change", async (e) => {
    state.tier = e.target.value;
    syncControlValues();
    await Promise.all([loadModelSummary(), loadAccuracy()]);
  });

  document.getElementById("acc-halflife").addEventListener("change", async (e) => {
    state.halfLifeDays = Number(e.target.value);
    syncControlValues();
    await refreshAll();
  });

  document.getElementById("btn-restore-seed").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/seed/restore", { method: "POST" });
      showToast(`Restored ${res.restored} missing seed row(s).`);
      await refreshAll();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("allotment-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runAllotment();
  });
}

async function init() {
  initThemeToggle();
  initTabs();
  initDialogFallbacks();
  initAriaValidation();
  wireSortableTable("tracker-table", "tracker-sort-status");
  wireSortableTable("bt-table", "bt-sort-status");
  wireSortableTable("acc-table", "acc-sort-status");
  bindEvents();

  await refreshAll();
  await runAllotment();
}

init();
