import {
  colorForKey, el, fmtBytes, fmtDate, fmtOpt, modeLabel, syncFilterNavLinks, teamDot,
} from "/shared.js";

const initial = JSON.parse(document.querySelector("#initial").textContent);
let data = initial.analytics;
const recentSeries = initial.recent_series || [];
const dbStats = initial.db_stats || {};

const filterRuleset = document.querySelector("#filter-ruleset");
const filterMode = document.querySelector("#filter-mode");
const filterGroup = document.querySelector("#filter-group");
const lbBody = document.querySelector("#leaderboard-body");
const eloCanvas = document.querySelector("#elo-canvas");
const eloLegend = document.querySelector("#elo-legend");

let sortKey = "elo";
let sortDir = -1; // -1 desc, 1 asc

function populateRulesets(rulesets, selected) {
  filterRuleset.replaceChildren(el("option", "全部规则"));
  filterRuleset.options[0].value = "";
  for (const rs of rulesets) {
    const opt = el("option", "v" + rs);
    opt.value = rs;
    filterRuleset.append(opt);
  }
  filterRuleset.value = selected || "";
}

function renderRecent() {
  const grid = document.querySelector("#recent-grid");
  grid.replaceChildren();
  document.querySelector("#recent-empty").hidden = recentSeries.length > 0;
  grid.hidden = recentSeries.length === 0;
  for (const m of recentSeries) {
    const a = el("a", "", "recent-card");
    a.href = (m.settled_at ? "/results?id=" : "/battle?id=") + encodeURIComponent(m.id);
    const title = el("strong", `${modeLabel(m.mode, m.practice)}${m.player ? " · " + m.player : ""}`);
    const meta = el("span", `${fmtDate(m.started_at)} · v${m.ruleset || "—"}`);
    const badges = el("div", "", "ver-list");
    badges.append(el("span", `${m.completed_rounds} 局`, "pill pill-accent"));
    if (m.replay_rounds > 0) badges.append(el("span", `${m.replay_rounds} 回放`, "pill pill-win"));
    badges.append(el("span", m.settled_at ? "已结算" : "进行中", m.settled_at ? "pill pill-muted" : "pill pill-warn"));
    a.append(title, meta, badges);
    grid.append(a);
  }
}

function sortValue(row, key) {
  const v = row[key];
  if (v === null || v === undefined) return sortDir === -1 ? -Infinity : Infinity;
  return v;
}

function renderLeaderboard() {
  const lb = [...(data.leaderboard || [])];
  lb.sort((a, b) => {
    const va = sortValue(a, sortKey);
    const vb = sortValue(b, sortKey);
    if (typeof va === "string" || typeof vb === "string") {
      return String(va).localeCompare(String(vb), "zh-CN") * sortDir;
    }
    if (va !== vb) return (va - vb) * sortDir;
    return (b.win_rate - a.win_rate) || (b.kills - a.kills);
  });

  for (const th of document.querySelectorAll("#leaderboard-table th.sortable")) {
    th.classList.remove("sort-asc", "sort-desc");
    if (th.dataset.key === sortKey) th.classList.add(sortDir === 1 ? "sort-asc" : "sort-desc");
  }

  lbBody.replaceChildren();
  document.querySelector("#leaderboard-table").hidden = lb.length === 0;
  document.querySelector("#leaderboard-empty").hidden = lb.length !== 0;

  const qs = new URLSearchParams();
  if (filterRuleset.value) qs.set("ruleset", filterRuleset.value);
  if (filterMode.value) qs.set("mode", filterMode.value);
  if (filterGroup.value !== "model") qs.set("group_by", filterGroup.value);

  lb.forEach((r, idx) => {
    const tr = document.createElement("tr");
    const nameTd = document.createElement("td");
    const targetQs = new URLSearchParams(qs);
    targetQs.set("target", r.key);
    const link = el("a", r.name, "table-link");
    link.href = "/diagnostics?" + targetQs.toString();
    nameTd.append(teamDot(r.color || colorForKey(r.key, idx, data.colors)), link);
    if (r.sha8) nameTd.append(" ", el("span", r.sha8, "ver-tag"));
    else if (r.version_count > 1) nameTd.append(" ", el("span", `${r.version_count} 版`, "ver-tag"));

    const eloTd = document.createElement("td");
    eloTd.append(el("strong", String(Math.round(r.elo))));
    if (r.elo_delta) {
      const sign = r.elo_delta > 0 ? "+" : "";
      eloTd.append(" ", el("span", `${sign}${Math.round(r.elo_delta)}`, r.elo_delta > 0 ? "pill pill-up" : "pill pill-down"));
    }

    const fbFo = (r.first_blood_rate !== null || r.first_out_rate !== null)
      ? `${fmtOpt(r.first_blood_rate, "%")} / ${fmtOpt(r.first_out_rate, "%")}`
      : "—";

    const survText = r.avg_survival_s !== null
      ? `${r.avg_survival_s}s` + (r.avg_survival_pct !== null ? ` (${r.avg_survival_pct}%)` : "")
      : "—";

    const clutchText = r.clutch_1v1_rate !== null
      ? `${r.clutch_1v1_rate}% (${r.clutch_1v1_n})`
      : "—";

    const latTd = document.createElement("td");
    if (r.latency_avg_ms !== null) {
      const cls = r.latency_avg_ms >= 25 ? "pill pill-danger" : r.latency_avg_ms >= 15 ? "pill pill-warn" : "pill pill-win";
      latTd.append(el("span", `${r.latency_avg_ms} ms`, cls));
      latTd.title = `P95: ${fmtOpt(r.latency_p95_ms, " ms")} · 峰值: ${fmtOpt(r.latency_max_ms, " ms")} · 超时: ${r.timeouts}`;
    } else {
      latTd.textContent = "—";
    }

    tr.append(
      nameTd,
      eloTd,
      el("td", String(r.rounds)),
      el("td", r.win_rate.toFixed(1) + "%"),
      el("td", r.avg_placement !== null ? `#${r.avg_placement}` : "—"),
      el("td", fmtOpt(r.top2_rate, "%")),
      el("td", clutchText),
      el("td", `${r.kd.toFixed(2)} (${r.kills}/${r.deaths})`),
      el("td", fbFo),
      el("td", fmtOpt(r.self_kills)),
      el("td", survText),
      el("td", fmtOpt(r.shots_per_kill)),
      latTd,
    );
    lbBody.append(tr);
  });
}

function renderEloChart() {
  const hist = data.elo_history || {labels: [], series: {}};
  const labels = hist.labels || [];
  const keys = (data.leaderboard || []).map(r => r.key).filter(k => (hist.series[k] || []).length > 0);
  const hasData = labels.length >= 2 && keys.length > 0;
  document.querySelector("#elo-wrap").hidden = !hasData;
  document.querySelector("#elo-empty").hidden = hasData;
  if (!hasData) return;

  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const rect = eloCanvas.getBoundingClientRect();
  const w = Math.max(320, Math.round(rect.width || 900));
  const h = 260;
  eloCanvas.width = w * dpr;
  eloCanvas.height = h * dpr;
  const ctx = eloCanvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  let minV = 1480, maxV = 1520;
  for (const k of keys) {
    for (const v of hist.series[k]) {
      if (v < minV) minV = v;
      if (v > maxV) maxV = v;
    }
  }
  const padVal = Math.max(15, (maxV - minV) * 0.12);
  minV = Math.floor((minV - padVal) / 10) * 10;
  maxV = Math.ceil((maxV + padVal) / 10) * 10;

  const padL = 52, padR = 18, padT = 16, padB = 28;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const xOf = i => padL + (i / Math.max(1, labels.length - 1)) * plotW;
  const yOf = v => padT + (1 - (v - minV) / Math.max(1, maxV - minV)) * plotH;

  // Grid & Y-axis labels
  ctx.strokeStyle = "#e6e5dc";
  ctx.fillStyle = "#66706c";
  ctx.font = "11px system-ui";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  for (let i = 0; i <= 4; i++) {
    const val = minV + ((maxV - minV) * i) / 4;
    const y = yOf(val);
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(w - padR, y);
    ctx.stroke();
    ctx.fillText(String(Math.round(val)), padL - 8, y);
  }

  // Baseline 1500
  if (minV <= 1500 && maxV >= 1500) {
    const y1500 = yOf(1500);
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = "#9aa39e";
    ctx.beginPath();
    ctx.moveTo(padL, y1500);
    ctx.lineTo(w - padR, y1500);
    ctx.stroke();
    ctx.restore();
  }

  // X-axis endpoints
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  const xTicks = [0, Math.floor((labels.length - 1) / 2), labels.length - 1];
  for (const idx of new Set(xTicks)) {
    ctx.fillText(labels[idx], xOf(idx), h - padB + 8);
  }

  // Series lines
  eloLegend.replaceChildren();
  keys.forEach((k, idx) => {
    const color = colorForKey(k, idx, data.colors);
    const pts = hist.series[k];
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.2;
    ctx.lineJoin = "round";
    ctx.beginPath();
    pts.forEach((v, i) => {
      const x = xOf(i), y = yOf(v);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
    const last = pts.at(-1);
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(xOf(pts.length - 1), yOf(last), 3.4, 0, Math.PI * 2);
    ctx.fill();

    const item = el("span", "", "legend-item");
    item.append(teamDot(color), el("span", `${k} (${Math.round(last)})`));
    eloLegend.append(item);
  });
}

function renderAll() {
  const ov = data.overview;
  document.querySelector("#analytics-overview").textContent =
    `${ov.series_count} 场比赛 · ${ov.round_count} 局已完成 · ${ov.elimination_count} 条结构化阵亡归因`;
  document.querySelector("#kpi-rounds").textContent = String(ov.round_count);
  document.querySelector("#kpi-series").textContent = `${ov.series_count} 场比赛`;
  document.querySelector("#kpi-elims").textContent = String(ov.elimination_count);
  document.querySelector("#kpi-replays").textContent = String(ov.replay_count || 0);
  if (dbStats.file_bytes !== undefined) {
    document.querySelector("#kpi-db-size").textContent = `总库体积 ${fmtBytes(dbStats.file_bytes)}`;
  }
  document.querySelector("#kpi-top-elo").textContent = ov.top_elo_rating ? String(Math.round(ov.top_elo_rating)) : "—";
  document.querySelector("#kpi-top-name").textContent = ov.top_elo_name || "暂无排名";

  syncFilterNavLinks({
    ruleset: filterRuleset.value,
    mode: filterMode.value,
    group_by: filterGroup.value,
  });
  renderLeaderboard();
  renderEloChart();
}

async function reload() {
  const qs = new URLSearchParams();
  if (filterRuleset.value) qs.set("ruleset", filterRuleset.value);
  if (filterMode.value) qs.set("mode", filterMode.value);
  qs.set("group_by", filterGroup.value);
  history.replaceState(null, "", "/analytics" + (qs.toString() ? "?" + qs.toString() : ""));
  try {
    const res = await fetch("/api/analytics?" + qs.toString());
    if (!res.ok) return;
    data = await res.json();
    renderAll();
  } catch {
    // Keep current view on transient network failure.
  }
}

for (const th of document.querySelectorAll("#leaderboard-table th.sortable")) {
  th.onclick = () => {
    const k = th.dataset.key;
    if (sortKey === k) sortDir *= -1;
    else {
      sortKey = k;
      sortDir = (k === "avg_placement" || k === "latency_avg_ms" || k === "self_kills" || k === "shots_per_kill") ? 1 : -1;
    }
    renderLeaderboard();
  };
}

populateRulesets(data.filters.rulesets || [], data.filters.ruleset);
filterMode.value = data.filters.mode || "";
filterGroup.value = data.filters.group_by || "model";
renderRecent();
renderAll();
window.addEventListener("resize", renderEloChart);

filterRuleset.onchange = reload;
filterMode.onchange = reload;
filterGroup.onchange = reload;
