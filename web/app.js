// ETF Look-through UI. Plain JS, no build step.
// Data: GET /api/lists (three ranked lists), GET /api/fund/<T> (one look-through), GET /api/status.
// Theme: html[data-theme] is set by a boot script in index.html (default dark, Northyard).
// The toggle below persists income-etf-lookthrough-theme in localStorage.
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const pct = (x, d = 1) => (x == null || isNaN(x) ? "–" : (x * 100).toFixed(d) + "%");
const money = (x) => {
  if (x == null) return "–";
  if (x >= 1e9) return "$" + (x / 1e9).toFixed(2) + "B";
  if (x >= 1e6) return "$" + (x / 1e6).toFixed(1) + "M";
  return "$" + Math.round(x).toLocaleString();
};
const BUCKETS = [
  ["security", "Individual securities"], ["other", "Other / undisclosed"], ["unresolved", "Unresolved sub-funds"],
  ["cash", "Cash & equivalents"], ["derivative", "Derivatives / options"],
];

let LISTS = null;
let filter = "";
let BY_TICKER = {};   // ticker -> summary row (from any of the three lists)

// ---------------------------------------------------------------------------------------------
// Favourites storage interface. Jenny's choice: ONE shared list on the server (same for everyone).
// To change where favourites live, provide another object with the same three methods.
// ---------------------------------------------------------------------------------------------
const ServerFavStore = {
  async load() { const r = await fetch("/api/favourites"); return (await r.json()).tickers || []; },
  async star(t) { const r = await fetch("/api/favourites/" + encodeURIComponent(t), { method: "POST" }); return (await r.json()).tickers; },
  async unstar(t) { const r = await fetch("/api/favourites/" + encodeURIComponent(t), { method: "DELETE" }); return (await r.json()).tickers; },
};
const FavStore = ServerFavStore;
let FAVS = [];

// ---------------------------------------------------------------------------------------------
// Theme (Northyard: html[data-theme], default dark, persisted)
// ---------------------------------------------------------------------------------------------
const THEME_KEY = "income-etf-lookthrough-theme";

function currentTheme() {
  return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
}

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", theme === "dark" ? "#12110f" : "#f3efe7");
  try { localStorage.setItem(THEME_KEY, theme); } catch { /* private mode */ }
  const btn = $("#theme");
  if (btn) {
    btn.textContent = theme === "dark" ? "Light" : "Dark";
    btn.setAttribute("aria-label", theme === "dark" ? "Switch to light theme" : "Switch to dark theme");
  }
}


function starBtn(t, big = false) {
  const on = FAVS.includes(t);
  return `<button class="star${on ? " on" : ""}${big ? " big" : ""}" data-star="${esc(t)}" title="${on ? "Remove from" : "Add to"} favourites (shared)" aria-pressed="${on}">${on ? "★" : "☆"}</button>`;
}

async function toggleStar(t) {
  try {
    FAVS = FAVS.includes(t) ? await FavStore.unstar(t) : await FavStore.star(t);
  } catch (e) {
    alert("Could not save favourites: " + e);
    return;
  }
  renderFavs();
  renderLists();
  document.querySelectorAll(`button.star[data-star="${CSS.escape(t)}"]`).forEach((b) => {
    const on = FAVS.includes(t);
    b.classList.toggle("on", on);
    b.textContent = on ? "★" : "☆";
  });
}

function renderFavs() {
  const el = $("#favs");
  if (!FAVS.length) {
    el.innerHTML = `<h2>★ Favourites</h2><p class="empty">No favourites yet — click ☆ next to any ETF. The list is shared: everyone who opens this app sees the same favourites.</p>`;
    return;
  }
  el.innerHTML = `<h2>★ Favourites <span class="muted" style="font-weight:400;font-size:12px">shared list · ${FAVS.length}</span></h2>
  <table><thead><tr><th>Fund</th><th class="num">AUM (USD)</th><th class="num">Eff. N (stocks)</th><th class="num">Gap</th><th class="num">Sharpe</th><th class="num">History</th></tr></thead><tbody>
  ${FAVS.map((t) => {
    const r = BY_TICKER[t];
    if (!r) return `<tr class="row" data-t="${esc(t)}"><td>${starBtn(t)}<span class="tk">${esc(t)}</span><span class="nm">not on the current Cboe list</span></td><td class="num">–</td><td class="num">–</td><td class="num">–</td><td class="num">–</td><td class="num">–</td></tr>`;
    const sh = r.sharpe || {};
    const gap = (r.other || 0) + (r.unresolved || 0);
    return `<tr class="row" data-t="${esc(t)}"><td>${starBtn(t)}<span class="tk">${esc(t)}</span>${holdingsBadge(r)}<span class="nm">${esc(r.name)}</span></td>
      <td class="num">${money(r.aum)}</td>
      <td class="num">${r.effectiveN ? r.effectiveN.toFixed(1) : `<span class="muted" title="${esc(r.hasHoldings ? "no stocks after look-through" : "no holdings data")}">–</span>`}</td>
      <td class="num">${r.hasHoldings ? pct(gap) : "–"}</td>
      <td class="num">${sh.sharpe != null ? sh.sharpe.toFixed(2) : `<span class="muted" title="${esc(sh.error || "")}">–</span>`}</td>
      <td class="num">${sh.years != null ? sh.years.toFixed(1) + " y" : "–"}${r.inception ? `<span class="nm">since ${esc(r.inception)}</span>` : ""}</td></tr>`;
  }).join("")}</tbody></table>`;
}

// ---------------------------------------------------------------------------------------------
// Lists
// ---------------------------------------------------------------------------------------------
function matches(r) {
  if (!filter) return true;
  const f = filter.toLowerCase();
  return r.ticker.toLowerCase().includes(f) || (r.name || "").toLowerCase().includes(f) || (r.issuer || "").toLowerCase().includes(f);
}

function holdingsBadge(r) {
  if (!r.hasHoldings) return '<span class="badge warn" title="No holdings data for this fund">no holdings</span>';
  if (!r.allComplete) return '<span class="badge" title="At least one layer is a top-N list, not complete holdings">partial</span>';
  return "";
}

// Share-class grouping: the API returns one row per fund, with the other unit classes
// in row.classes (main first). The picker and the three lists all use these helpers.
const expanded = new Set();

function familyMatches(r) {
  if (matches(r)) return true;
  return (r.classes || []).some(matches);
}

function isOpen(r) {
  if (expanded.has(r.ticker) || (r.familyKey && expanded.has(r.familyKey))) return true;
  // A search that hits a nested class but not the parent auto-expands the group.
  if (filter && !matches(r) && (r.classes || []).some(matches)) return true;
  return false;
}

function classCount(r) {
  return (r.classes && r.classes.length) || 0;
}

function listingCount(rows) {
  return rows.reduce((n, r) => n + (classCount(r) || 1), 0);
}

function twistBtn(r) {
  const n = classCount(r);
  if (!n) return "";
  const on = isOpen(r);
  return `<button type="button" class="twist" data-twist="${esc(r.ticker)}" aria-expanded="${on}" title="${n} listed share classes">${on ? "▼" : "▶"}</button>`;
}

function fundCell(r, { child = false, extra = "" } = {}) {
  const n = classCount(r);
  const twist = child ? `<span class="twist-sp"></span>` : twistBtn(r);
  const grp = !child && n ? `<span class="badge" title="${n} listed share classes of this fund">${n} classes</span>` : "";
  const klass = child ? `<span class="badge" title="Share class of ${esc((r.familyKey || "") )}">class</span>` : "";
  return `${twist}${starBtn(r.ticker)}<span class="tk">${esc(r.ticker)}</span>${grp}${klass}${extra}${holdingsBadge(r)}<span class="nm">${esc(r.name)}</span>`;
}

function groupBody(rows, parentRowHtml, childRowHtml) {
  // parentRowHtml(r) / childRowHtml(c, parent) return a full <tr>…</tr>.
  return rows.map((r) => {
    const open = classCount(r) && isOpen(r);
    const kids = open ? r.classes.map((c) => childRowHtml(c, r)).join("") : "";
    return parentRowHtml(r) + kids;
  }).join("");
}

function countHint(rows) {
  const funds = rows.length, listings = listingCount(rows);
  return funds === listings ? `${funds} funds` : `${funds} funds · ${listings} listings`;
}

function cadFig(x) {
  return x == null ? "–" : Math.round(x).toLocaleString() + " CAD";
}
function fxRate(x) {
  if (x == null || isNaN(x)) return "–";
  const s = x.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
  return s;
}
function fxTipText(fx) {
  if (!fx || !fx.converted) return "";
  const one = (m) => m.cad != null
    ? `${m.ticker}: ${cadFig(m.cad)} ÷ ${m.series || "FXUSDCAD"} ${fxRate(m.rate)} on ${m.rateDate}`
    : `${m.ticker}: ${money(m.aum)} USD (published)`;
  if (fx.members && fx.members.length) {
    return "Sum of classes, CAD converted at the Bank of Canada rate. " + fx.members.map(one).join(" · ");
  }
  return `Converted from ${cadFig(fx.cad)} at ${fx.series || "FXUSDCAD"} ${fxRate(fx.rate)} on ${fx.rateDate}`;
}
function aumMark(r) {
  const fx = r.aumFx;
  if (!fx || !fx.converted) return "";
  const tip = fxTipText(fx);
  return ` <span class="badge fx" data-tip="${esc(tip)}" title="${esc(tip)}">FX</span>`;
}
function aumValue(r) {
  return `<td class="num">${money(r.aum)}${aumMark(r)}</td>`;
}

function renderAum(sec, L) {
  if (L.state && L.state !== "ok" && L.state !== "empty") return renderPending(sec, L);
  const rows = (L.rows || []).filter(familyMatches);
  const un = (L.unranked || []).filter(familyMatches);
  sec.innerHTML = `<h2>${esc(L.title)}</h2><p class="hint">AUM in USD. Cboe screener figures are already in USD. A CAD-only AUM (typically an extra fund from the Cboe fund overview) is converted at the Bank of Canada FXUSDCAD rate on the AUM as-of date, or the nearest earlier observation; those rows are marked <span class="badge fx">FX</span> (hover for the original CAD figure, the rate and its date). Share classes of the same fund are grouped; a mixed-currency family is summed after conversion. If a rate cannot be fetched, the fund stays unranked with the reason — a value is never invented. ${countHint(rows)}.</p>
  <div class="scroll"><table><thead><tr><th class="num">#</th><th>Fund</th><th class="num">AUM (USD)</th></tr></thead><tbody>
  ${groupBody(rows,
    (r) => `<tr class="row" data-t="${esc(r.ticker)}"><td class="num muted">${L.rows.indexOf(r) + 1}</td>
      <td>${fundCell(r)}</td>${aumValue(r)}</tr>`,
    (c) => `<tr class="row class-row" data-t="${esc(c.ticker)}"><td></td>
      <td>${fundCell(c, { child: true })}</td>${aumValue(c)}</tr>`)}
  </tbody></table>
  ${un.length ? `<p class="sub-h">Not ranked (${countHint(un)})</p><table><tbody>${groupBody(un,
    (r) => `<tr class="row" data-t="${esc(r.ticker)}"><td>${fundCell(r)}</td>${aumValue(r)}<td class="muted">${esc(r.unrankedReason)}</td></tr>`,
    (c) => `<tr class="row class-row" data-t="${esc(c.ticker)}"><td>${fundCell(c, { child: true })}</td>${aumValue(c)}<td class="muted"></td></tr>`)}</tbody></table>` : ""}
  </div>`;
}

let hideGaps = false;
function renderDiv(sec, L) {
  if (L.state !== "ok") return renderPending(sec, L);
  const gf = L.gapFilter ?? 0.1;
  const rows = L.rows.filter(familyMatches).filter((r) => !hideGaps || (r.other || 0) + (r.unresolved || 0) < gf);
  const un = (L.unranked || []).filter(familyMatches);
  const divCells = (r) => {
    const gap = (r.other || 0) + (r.unresolved || 0);
    const ns = (r.nonStockShare || 0) + (r.unclassifiedShare || 0);
    const en = r.effectiveN != null ? `<b>${r.effectiveN.toFixed(1)}</b>` : "–";
    return `<td class="num">${en}</td><td class="num">${r.stockCount ?? "–"}</td>
    <td class="num ${gap > 0.1 ? "" : "muted"}" style="${gap > 0.1 ? "color:var(--unres)" : ""}">${r.hasHoldings ? pct(gap) : "–"}</td>
    <td class="num ${ns > 0.1 ? "" : "muted"}" title="non-stock ${pct(r.nonStockShare || 0)} · unclassified ${pct(r.unclassifiedShare || 0)}">${r.hasHoldings ? pct(ns) : "–"}</td>`;
  };
  sec.innerHTML = `<h2>${esc(L.title)}</h2>
  <p class="hint">Effective number of stocks = 1 / HHI of the final look-through <b>stock</b> weights, re-normalized over disclosed stocks (higher = more diversified).
  “Gap” = Other/undisclosed + unresolved sub-funds. “Non-stock” = bonds, preferreds and other non-equity securities, plus unclassified ones — all excluded from the HHI.
  A big gap or a “partial” badge means the number is not comparable. Share classes of the same fund are grouped.<br>
  <label><input type="checkbox" id="hidegaps" ${hideGaps ? "checked" : ""}> Hide funds with gap ≥ ${pct(gf, 0)}</label> · ${countHint(rows)} shown</p>
  <div class="scroll"><table><thead><tr><th class="num">#</th><th>Fund</th><th class="num">Eff. N</th><th class="num">Stocks</th><th class="num">Gap</th><th class="num">Non-stock</th></tr></thead><tbody>
  ${groupBody(rows,
    (r) => `<tr class="row" data-t="${esc(r.ticker)}"><td class="num muted">${L.rows.indexOf(r) + 1}</td>
    <td>${fundCell(r)}</td>${divCells(r)}</tr>`,
    (c) => `<tr class="row class-row" data-t="${esc(c.ticker)}"><td></td>
    <td>${fundCell(c, { child: true })}</td>${divCells(c)}</tr>`)}
  </tbody></table>
  ${un.length ? `<p class="sub-h">Not ranked (${countHint(un)})</p><table><tbody>${groupBody(un,
    (r) => `<tr class="row" data-t="${esc(r.ticker)}"><td>${fundCell(r)}</td><td class="muted">${esc(r.unrankedReason)}</td></tr>`,
    (c) => `<tr class="row class-row" data-t="${esc(c.ticker)}"><td>${fundCell(c, { child: true })}</td><td class="muted">${c.hasHoldings ? "see parent, or open the class" : "no holdings data"}</td></tr>`)}</tbody></table>` : ""}
  </div>`;
}

function renderPerf(sec, L) {
  if (L.state !== "ok") return renderPending(sec, L);
  const rows = L.rows.filter(familyMatches);
  const un = (L.unranked || []).filter(familyMatches);
  const p = L.params || {};
  const perfCells = (r) => {
    const s = r.sharpe || {};
    if (s.sharpe == null) return `<td class="num">–</td><td class="num">${esc(r.inception || r.firstPrice || "–")}</td><td class="num">–</td>`;
    return `<td class="num"><b>${s.sharpe.toFixed(2)}</b></td>
    <td class="num" title="Price window ${esc(s.start)} → ${esc(s.end)}${s.note ? " — " + esc(s.note) : ""}">${esc(r.inception || r.firstPrice || "–")}</td>
    <td class="num">${s.years.toFixed(1)}${s.note ? " *" : ""}</td>`;
  };
  const shortBadge = (r) => ((r.sharpe || {}).years != null && r.sharpe.years < 3) ? '<span class="badge warn" title="Less than 3 years of history">short</span>' : "";
  sec.innerHTML = `<h2>${esc(L.title)}</h2>
  <p class="hint">Since the Cboe inception date, ${esc(p.return_frequency)} total returns (${esc(p.price_source)}), minus the 3-month T-bill
  (${esc(p.risk_free_series)}, ${esc(p.risk_free_source)}). Yahoo prices before inception are discarded, so years are measured from that date.
  If no Cboe inception is published, the window starts at the first Yahoo price (never guessed). Short histories are not comparable — check the years column.
  Share classes of the same fund are grouped; a class can have a very different Sharpe (hedged vs unhedged, or a short-history .T class).</p>
  <div class="scroll"><table><thead><tr><th class="num">#</th><th>Fund</th><th class="num">Sharpe</th><th class="num">Inception</th><th class="num">Years</th></tr></thead><tbody>
  ${groupBody(rows,
    (r) => `<tr class="row" data-t="${esc(r.ticker)}"><td class="num muted">${L.rows.indexOf(r) + 1}</td>
    <td>${fundCell(r, { extra: shortBadge(r) })}</td>${perfCells(r)}</tr>`,
    (c) => `<tr class="row class-row" data-t="${esc(c.ticker)}"><td></td>
    <td>${fundCell(c, { child: true, extra: shortBadge(c) })}</td>${perfCells(c)}</tr>`)}
  </tbody></table>
  ${un.length ? `<p class="sub-h">Not ranked (${countHint(un)})</p><table><tbody>${groupBody(un,
    (r) => `<tr class="row" data-t="${esc(r.ticker)}"><td>${fundCell(r)}</td><td class="muted">${esc((r.sharpe || {}).error || "")}</td></tr>`,
    (c) => `<tr class="row class-row" data-t="${esc(c.ticker)}"><td>${fundCell(c, { child: true })}</td><td class="muted">${esc((c.sharpe || {}).error || "")}</td></tr>`)}</tbody></table>` : ""}
  </div>`;
}

function renderPending(sec, L) {
  const p = L.params ? `<pre class="muted" style="white-space:pre-wrap;font-size:12px">${esc(JSON.stringify(L.params, null, 2))}</pre>` : "";
  const head = L.state === "config_error"
    ? "Share-class grouping needs a decision in config/mappings.toml."
    : "Not ranked yet.";
  sec.innerHTML = `<h2>${esc(L.title)}</h2><div class="pending"><b>${head}</b><br>${esc(L.reason)}<br>
  <span class="muted">Set it in config/mappings.toml and restart.</span>${p}</div>`;
}

function renderLists() {
  if (!LISTS) return;
  renderAum($('.list[data-list="aum"]'), LISTS.aum);
  renderDiv($('.list[data-list="diversification"]'), LISTS.diversification);
  renderPerf($('.list[data-list="performance"]'), LISTS.performance);
  renderPicker();
}

function indexTickers(lists) {
  BY_TICKER = {};
  const fams = new Map();
  for (const L of [lists.aum, lists.diversification, lists.performance]) {
    for (const r of [...(L.rows || []), ...(L.unranked || [])]) {
      if (r.classes && r.classes.length) r.classes.forEach((c) => { BY_TICKER[c.ticker] = c; });
      else BY_TICKER[r.ticker] = r;
      const k = r.familyKey || r.ticker;
      if (!fams.has(k)) fams.set(k, r);
    }
  }
  return [...fams.values()];
}

let FAMILIES = [];

function renderPicker() {
  const el = $("#picker");
  if (!el) return;
  if (!filter) { el.hidden = true; el.innerHTML = ""; return; }
  const hits = FAMILIES.filter(familyMatches).slice(0, 30);
  if (!hits.length) {
    el.hidden = false;
    el.innerHTML = `<div class="empty">No fund or share class matches “${esc(filter)}”.</div>`;
    return;
  }
  const item = (r, child) => {
    const n = classCount(r);
    const meta = child ? "class" : (n ? `${n} classes` : "");
    return `<button type="button" class="pick${child ? " child" : ""}" role="option" data-t="${esc(r.ticker)}">
      <span class="pk-tk">${esc(r.ticker)}</span><span class="pk-nm">${esc(r.name || "")}</span>
      ${meta ? `<span class="pk-meta">${esc(meta)}</span>` : ""}</button>`;
  };
  el.hidden = false;
  el.innerHTML = hits.map((r) => {
    const kids = (isOpen(r) || filter) && classCount(r)
      ? r.classes.filter((c) => !filter || matches(c) || matches(r)).map((c) => item(c, true)).join("")
      : "";
    return item(r, false) + kids;
  }).join("");
}

// ---------------------------------------------------------------------------------------------
// Fund detail
// ---------------------------------------------------------------------------------------------
function bucketBar(b) {
  const pos = BUCKETS.map(([k]) => Math.max(b[k] || 0, 0));
  const tot = pos.reduce((a, c) => a + c, 0) || 1;
  return `<div class="bar">${BUCKETS.map(([k], i) => `<span class="b-${k}" style="width:${(pos[i] / tot) * 100}%" title="${k}"></span>`).join("")}</div>
  <div class="legend">${BUCKETS.map(([k, label]) => `<span><i class="b-${k}"></i>${label} ${pct(b[k] || 0)}</span>`).join("")}</div>`;
}

function treeHtml(n, depth = 0) {
  const w = depth === 0 ? "" : `<span class="w">${pct(n.weightOfParent, 2)} of parent · ${pct(n.weightOfNav, 2)} of NAV</span>`;
  const label = `<span class="tk">${esc(n.key.startsWith("NAME:") ? "" : n.key)}</span> ${esc(n.name)}`;
  if (n.children && n.children.length) {
    const kids = [...n.children].sort((a, b) => b.weightOfNav - a.weightOfNav);
    const shown = kids.slice(0, 60);
    return `<details ${depth < 1 ? "open" : ""}><summary>${label}${w}${n.complete === false ? '<span class="badge">top-N</span>' : ""}${n.asOf ? `<span class="badge">as of ${esc(n.asOf)}</span>` : ""}</summary>
      ${shown.map((c) => treeHtml(c, depth + 1)).join("")}${kids.length > 60 ? `<div class="leaf muted">… ${kids.length - 60} more</div>` : ""}</details>`;
  }
  const pill = n.bucket && n.bucket !== "security" ? `<span class="pill b-${n.bucket}">${esc(n.reason || n.bucket)}</span>` : "";
  return `<div class="leaf">${label}${w}${pill}</div>`;
}

let leafLimit = 50;
function renderDetail(d) {
  const s = d.summary || {};
  const lt = d.lookthrough;
  const el = $("#detail");
  const offList = s.onList === false ? `<p class="muted">Not on the current Cboe list — look-through only.</p>` : "";
  if (!lt) {
    el.innerHTML = `<div class="detail"><h2>${starBtn(s.ticker, true)}${esc(s.ticker)}</h2><p class="muted">${esc(s.name)} · ${esc(s.issuer)}</p>
      <div class="pending"><b>Unresolved.</b> No holdings data for this fund in the current snapshot, so there is no look-through.
      Nothing is estimated.</div>${sharpeCard(s)}</div>`;
    return;
  }
  const b = lt.buckets;
  const used = Object.entries(lt.fundsUsed);
  const unres = lt.leaves.filter((l) => l.bucket === "unresolved");
  const sec = lt.leaves.filter((l) => l.bucket !== "unresolved");
  el.innerHTML = `<div class="detail">
    <h2>${starBtn(lt.ticker, true)}${esc(lt.ticker)}</h2><p class="muted">${esc(lt.name)}${s.issuer ? " · " + esc(s.issuer) : ""}${s.aum ? " · AUM " + money(s.aum) + " USD" : ""}</p>${offList}
    <div class="cards">
      <div class="card"><div class="k">Effective # of stocks</div><div class="v">${lt.effectiveN ? lt.effectiveN.toFixed(1) : "–"}</div></div>
      <div class="card"><div class="k">Stocks</div><div class="v">${lt.stockCount.toLocaleString()} <span class="muted" style="font-size:12px">${pct(lt.stockShare)}</span></div></div>
      <div class="card"><div class="k">Non-stock securities</div><div class="v">${pct(lt.nonStockShare)}</div></div>
      <div class="card"><div class="k">Unclassified securities</div><div class="v">${pct(lt.unclassifiedShare)}</div></div>
      <div class="card"><div class="k">Other / undisclosed</div><div class="v">${pct(b.other || 0)}</div></div>
      <div class="card"><div class="k">Unresolved sub-funds</div><div class="v" style="${(b.unresolved || 0) > 0.005 ? "color:var(--unres)" : ""}">${pct(b.unresolved || 0)}</div></div>
      <div class="card"><div class="k">Look-through layers</div><div class="v">${used.length} fund${used.length === 1 ? "" : "s"}</div></div>
    </div>
    ${bucketBar(b)}
    ${!lt.allComplete ? '<p class="muted">At least one fund in this look-through publishes only its top holdings; the rest shows as Other / undisclosed and the effective N is not comparable to fully disclosed funds.</p>' : ""}
    ${sharpeCard(s)}
    ${lt.notes.length ? `<div class="section"><h3>Notes</h3><ul class="notes">${lt.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></div>` : ""}
    ${unres.length ? `<div class="section"><h3>Unresolved sub-funds (not estimated)</h3><table><thead><tr><th>Fund</th><th>Why</th><th class="num">% of NAV</th></tr></thead><tbody>
      ${unres.map((l) => `<tr><td><span class="tk">${esc(l.key.startsWith("NAME:") ? "" : l.key)}</span> ${esc(l.name)}<div class="via">via ${esc(l.via.map((v) => v.path).join("; "))}</div></td>
      <td class="muted">no holdings data for this fund</td><td class="num">${pct(l.weight, 2)}</td></tr>`).join("")}</tbody></table></div>` : ""}
    <div class="section"><h3>Merged holdings (all layers, by % of NAV)</h3>
      <table><thead><tr><th class="num">#</th><th>Holding</th><th>Sector</th><th class="num">% of NAV</th></tr></thead><tbody>
      ${sec.slice(0, leafLimit).map((l, i) => `<tr><td class="num muted">${i + 1}</td>
        <td>${l.bucket !== "security" ? `<span class="pill b-${l.bucket}">${l.bucket}</span> ` : ""}<span class="tk">${esc(l.key.startsWith("NAME:") || l.bucket !== "security" ? "" : l.key)}</span> ${esc(l.name)}
        ${l.paths > 1 || (l.via[0] && l.via[0].path.includes(">")) ? `<div class="via">via ${esc(l.via.slice(0, 4).map((v) => `${v.path} ${pct(v.weight, 2)}`).join(" · "))}${l.paths > 4 ? ` · +${l.paths - 4} more` : ""}</div>` : ""}</td>
        <td class="muted">${esc(l.sector)}${l.bucket === "security" && l.asset !== "stock" ? ` <span class="badge">${esc(l.asset)}</span>` : ""}</td><td class="num">${pct(l.weight, 2)}</td></tr>`).join("")}
      </tbody></table>
      ${sec.length > leafLimit ? `<div class="more"><button class="link" id="more">Show ${Math.min(sec.length - leafLimit, 200)} more of ${sec.length}</button></div>` : ""}
    </div>
    <div class="section"><h3>Sources</h3><table><thead><tr><th>Fund</th><th>Holdings as of</th><th>Scope</th><th>Source</th></tr></thead><tbody>
      ${used.map(([t, u]) => `<tr><td class="tk">${esc(t)}</td><td>${esc(u.asOf || "undated")}</td><td>${u.complete ? '<span class="badge ok">complete</span>' : '<span class="badge">partial</span>'} <span class="muted">${esc(u.scope)}</span></td>
        <td>${u.source && /^https?:/.test(u.source) ? `<a href="${esc(u.source)}" target="_blank" rel="noopener">${esc(u.issuer)}</a>` : esc(u.source || u.issuer)}</td></tr>`).join("")}
    </tbody></table></div>
    <div class="section tree"><h3>Look-through tree</h3>${treeHtml(lt.tree)}</div>
  </div>`;
  const more = $("#more");
  if (more) more.onclick = () => { leafLimit += 200; renderDetail(d); };
}

function sharpeCard(s) {
  const sh = s.sharpe || {};
  const inc = s.inception ? `Inception ${esc(s.inception)} <span class="muted">(${esc(s.inceptionSource)})</span>` : "Inception unknown";
  if (sh.sharpe == null) return `<p class="muted">Sharpe: ${esc(sh.error || "–")} · ${inc}</p>`;
  return `<p>Sharpe <b>${sh.sharpe.toFixed(2)}</b> · ${inc} · price window ${esc(sh.start)} → ${esc(sh.end)} (${sh.years.toFixed(1)} years, ${sh.periods} periods)${sh.note ? ` · <span class="muted">${esc(sh.note)}</span>` : ""}</p>`;
}

async function openFund(t, push = true) {
  leafLimit = 50;
  $("#detail").innerHTML = `<p class="muted">Loading ${esc(t)}…</p>`;
  $("#drawer").classList.add("open");
  $("#scrim").classList.add("open");
  if (push) history.pushState({ t }, "", "/fund/" + encodeURIComponent(t));
  const res = await fetch("/api/fund/" + encodeURIComponent(t));
  if (!res.ok) { $("#detail").innerHTML = `<div class="pending">Unknown fund: ${esc(t)}</div>`; return; }
  renderDetail(await res.json());
}

function closeFund(push = true) {
  $("#drawer").classList.remove("open");
  $("#scrim").classList.remove("open");
  if (push) history.pushState({}, "", "/");
}

// ---------------------------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------------------------
// First run: DATA_DIR is empty until the refresh job has built it. Show how to build it instead of empty lists.
function renderNotBuilt(status) {
  const d = status.data || {};
  const lr = d.last_run, sc = d.scheduler;
  document.querySelectorAll("#favs, #tabs").forEach((el) => (el.hidden = true));
  if ($("#q")) $("#q").disabled = true;
  $("#dataline").textContent = "Data not built yet";
  $("#lists").innerHTML = `<section class="setup">
    <h2>Data not built yet — run the refresh</h2>
    <p>The app reads everything from <code>${esc(d.dataDir || "DATA_DIR")}</code>, which is not in git and is empty on a new server.
       The refresh job pulls the Cboe Canada list, each issuer's holdings, prices and the Bank of Canada T-bill rate, then builds the snapshot.</p>
    ${d.refreshRunning ? `<p class="running">A refresh is running right now. This page reloads by itself when it finishes.</p>` : ""}
    <p><b>First build</b> (from the folder with <code>docker-compose.yml</code>, takes about 25–30 minutes):</p>
    <pre>docker compose run --rm refresh</pre>
    <p>After that the <code>refresh-scheduler</code> service refreshes weekly${sc && sc.schedule ? ` (${esc(sc.schedule)}; next ${esc((sc.next_run || "").replace("T", " ").slice(0, 16))})` : " (default Sunday 03:00 America/Toronto)"}.</p>
    <p>Still missing:</p><ul>${(d.missing || []).map((m) => `<li>${esc(m)}</li>`).join("")}</ul>
    ${lr ? `<p>Last refresh: ${esc(lr.status || "?")}, started ${esc((lr.started || "").replace("T", " "))}${lr.seconds ? `, ${Math.round(lr.seconds / 60)} min` : ""}. Log: <code>DATA_DIR/refresh/logs/</code></p>` : ""}
  </section>`;
  if (d.refreshRunning) setTimeout(() => location.reload(), 60000);
}

async function boot() {
  const status = await fetch("/api/status").then((r) => r.json());
  if (status.data && !status.data.ready) return renderNotBuilt(status);
  const lists = await fetch("/api/lists").then((r) => r.json());
  LISTS = lists;
  FAMILIES = indexTickers(lists);
  try { FAVS = await FavStore.load(); } catch { FAVS = []; }
  renderFavs();
  const cl = status.cboeList || {};
  $("#dataline").innerHTML = cl.file
    ? `Cboe list: ${esc(cl.file)} (${cl.rows} ETFs) · holdings found for ${status.withHoldings}, unresolved ${status.withoutHoldings} · snapshot built ${esc((status.snapshot.generated || "").slice(0, 10))}`
    : `<span style="color:var(--unres)">${esc(cl.error)}</span>`;
  renderLists();
  const m = location.pathname.match(/^\/fund\/(.+)$/);
  if (m) openFund(decodeURIComponent(m[1]), false);
}

function fxFloat() {
  let el = document.getElementById("fx-float");
  if (!el) {
    el = document.createElement("div");
    el.id = "fx-float";
    el.className = "fx-float";
    el.hidden = true;
    document.body.appendChild(el);
  }
  return el;
}
function showFxFloat(badge) {
  const el = fxFloat();
  el.textContent = badge.getAttribute("data-tip") || "";
  el.hidden = !el.textContent;
  if (el.hidden) return;
  const r = badge.getBoundingClientRect();
  el.style.left = Math.min(r.left, window.innerWidth - 360) + "px";
  el.style.top = (r.bottom + 6) + "px";
}
function hideFxFloat() { const el = document.getElementById("fx-float"); if (el) el.hidden = true; }
document.addEventListener("mouseover", (e) => {
  const b = e.target.closest(".badge.fx[data-tip]");
  if (b) showFxFloat(b);
});
document.addEventListener("mouseout", (e) => {
  const b = e.target.closest(".badge.fx[data-tip]");
  if (b && !b.contains(e.relatedTarget) && !(document.getElementById("fx-float") || {}).contains(e.relatedTarget)) hideFxFloat();
});
document.addEventListener("scroll", hideFxFloat, true);

document.addEventListener("change", (e) => {
  if (e.target.id === "hidegaps") { hideGaps = e.target.checked; renderLists(); }
});
document.addEventListener("click", (e) => {
  const st = e.target.closest("button.star");
  if (st) { e.stopPropagation(); toggleStar(st.dataset.star); return; }
  const tw = e.target.closest("button.twist");
  if (tw) {
    e.stopPropagation();
    const t = tw.dataset.twist;
    if (expanded.has(t)) expanded.delete(t); else expanded.add(t);
    renderLists();
    return;
  }
  const pick = e.target.closest("button.pick");
  if (pick) { openFund(pick.dataset.t); $("#picker").hidden = true; return; }
  const tr = e.target.closest("tr.row");
  if (tr) openFund(tr.dataset.t);
  const tab = e.target.closest(".tabs button");
  if (tab) {
    document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b === tab));
    document.querySelectorAll(".list").forEach((s) => s.classList.toggle("active", s.dataset.list === tab.dataset.list));
  }
  // Clicking outside the search box closes the picker (the input itself must not close it).
  if ($("#picker") && !e.target.closest(".search")) $("#picker").hidden = true;
});
$("#close").onclick = () => closeFund();
$("#scrim").onclick = () => closeFund();
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeFund(); });
window.addEventListener("popstate", () => {
  const m = location.pathname.match(/^\/fund\/(.+)$/);
  if (m) openFund(decodeURIComponent(m[1]), false); else closeFund(false);
});
let timer;
$("#q").addEventListener("input", (e) => { clearTimeout(timer); timer = setTimeout(() => { filter = e.target.value.trim(); renderLists(); }, 150); });
$("#q").addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.value.trim()) openFund(e.target.value.trim().toUpperCase()); });
applyTheme(currentTheme());
if ($("#theme")) $("#theme").addEventListener("click", () => applyTheme(currentTheme() === "dark" ? "light" : "dark"));
boot();
