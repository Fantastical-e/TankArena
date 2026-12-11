import {
  colorForKey, el, fmtBytes, fmtDate, fmtDuration, fmtOpt, modeLabel, syncFilterNavLinks, teamDot,
} from "/shared.js";

const initial = JSON.parse(document.querySelector("#initial").textContent);
let data = initial.analytics;
const recentSeries = initial.recent_series || [];
const dbStats = initial.db_stats || {};

const filterRuleset = document.querySelector("#filter-ruleset");
const filterMode = document.querySelector("#filter-mode");
const lbBody = document.querySelector("#leaderboard-body");
const eloCanvas = document.querySelector("#elo-canvas");
const eloLegend = document.querySelector("#elo-legend");
const chartTooltip = document.querySelector("#chart-tooltip");
const bandToggle = document.querySelector("#chart-band-toggle");
const bandToggleWrap = document.querySelector("#band-toggle-wrap");
const methodNote = document.querySelector("#chart-method-note");

let sortKey = "elo";
let sortDir = -1; // -1 desc, 1 asc
let chartMode = "rating"; // 'rating' | 'strength' | 'win_share'
let focusKey = null;
let hoverIdx = null;
let chartGeom = null;

const TIER_CLS = {
  "S+": "tier-splus",
  "S": "tier-s",
  "A": "tier-a",
  "B": "tier-b",
  "C": "tier-c",
  "D": "tier-d",
};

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
    const suffix = m.mode === "team" && m.team_matchup
      ? " · " + m.team_matchup
      : (m.player ? " · " + m.player : "");
    const title = el("strong", `${modeLabel(m.mode, m.practice)}${suffix}`);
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
    return (b.elo - a.elo) || (b.win_rate - a.win_rate) || (b.kills - a.kills);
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

  lb.forEach((r, idx) => {
    const tr = document.createElement("tr");
    const nameTd = document.createElement("td");
    const targetQs = new URLSearchParams(qs);
    targetQs.set("target", r.key);
    const link = el("a", r.name, "table-link");
    link.href = "/diagnostics?" + targetQs.toString();
    nameTd.append(teamDot(r.color || colorForKey(r.key, idx, data.colors)), link);

    const eloTd = document.createElement("td");
    eloTd.append(el("strong", String(Math.round(r.elo))));
    if (r.tier) {
      eloTd.append(" ", el("span", r.tier, "tier-badge " + (TIER_CLS[r.tier] || "tier-b")));
    }
    const sigText = r.rating_sigma ? `±${Math.round(r.rating_sigma)}` : "";
    eloTd.title = `OpenSkill μ=${fmtOpt(r.mu)} σ=${fmtOpt(r.sigma)} · 等效分 ${Math.round(r.elo)} (${sigText}) · 基准 1500`;

    const strTd = document.createElement("td");
    if (r.strength !== null && r.strength !== undefined) {
      const strong = el("strong", `${r.strength.toFixed(2)}×`);
      strTd.append(strong);
      if (r.pred_win_pct !== null && r.pred_win_pct !== undefined) {
        strTd.append(" ", el("span", `${r.pred_win_pct}%`, "muted"));
      }
      strTd.title = `Plackett-Luce 相对强度 ${r.strength.toFixed(2)}×（对榜末 ${fmtOpt(r.strength_vs_min, " 倍")} · 预计同场吃鸡 ${fmtOpt(r.pred_win_pct, "%")}）`;
    } else {
      strTd.textContent = "—";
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
      strTd,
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

function getActiveSeriesMap(hist) {
  if (chartMode === "strength") return hist.strength || {};
  if (chartMode === "win_share") return hist.win_share || {};
  return hist.rating || hist.series || {};
}

function fmtChartVal(val, mode) {
  if (val === null || val === undefined) return "—";
  if (mode === "strength") return `${Number(val).toFixed(2)}×`;
  if (mode === "win_share") return `${Number(val).toFixed(1)}%`;
  return String(Math.round(val));
}

function hexToRgba(hex, alpha) {
  const m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex || "");
  if (!m) return `rgba(36,78,67,${alpha})`;
  return `rgba(${parseInt(m[1], 16)},${parseInt(m[2], 16)},${parseInt(m[3], 16)},${alpha})`;
}

function renderMethodNote() {
  if (chartMode === "strength") {
    methodNote.textContent =
      "实力倍率 (×)：Plackett-Luce 原生乘法强度参数（全员几何均值为 1.00×），直观呈现真实倍数级实力鸿沟；点击图例可聚焦单模型，悬停曲线查看任意局数明细。";
  } else if (chartMode === "win_share") {
    methodNote.textContent =
      "预计吃鸡率 (%)：由 OpenSkill Plackett-Luce 概率公式 P(i) = γᵢ / Σγⱼ 逐局推演当前参战池的理论夺冠占比（总和 100%）。";
  } else {
    methodNote.textContent =
      "战力评分：采用业界多人大逃杀标准 OpenSkill (Weng-Lin 2011) Plackett-Luce 贝叶斯模型，按 1v1 胜率等价映射至 Elo 标尺（Δ400 分 ≈ 10 倍胜算，Δ800 分 ≈ 100 倍胜算）；中途加入的模型从真实首秀局起绘。";
  }
}

function relaxLabels(items, minY, maxY, minGap = 18) {
  if (items.length <= 1) return;
  items.sort((a, b) => a.y - b.y);
  for (let pass = 0; pass < 8; pass++) {
    for (let i = 1; i < items.length; i++) {
      const gap = items[i].y - items[i - 1].y;
      if (gap < minGap) {
        const push = (minGap - gap) / 2;
        items[i - 1].y -= push;
        items[i].y += push;
      }
    }
    if (items[0].y < minY) items[0].y = minY;
    for (let i = 1; i < items.length; i++) {
      if (items[i].y < items[i - 1].y + minGap) items[i].y = items[i - 1].y + minGap;
    }
    if (items.at(-1).y > maxY) {
      items.at(-1).y = maxY;
      for (let i = items.length - 2; i >= 0; i--) {
        if (items[i].y > items[i + 1].y - minGap) items[i].y = items[i + 1].y - minGap;
      }
    }
  }
}

function renderEloChart() {
  const hist = data.elo_history || {labels: [], series: {}};
  const labels = hist.labels || [];
  const activeMap = getActiveSeriesMap(hist);
  const sigmaMap = hist.sigma || {};
  const strengthMap = hist.strength || {};
  const lbOrdered = [...(data.leaderboard || [])].sort((a, b) => b.elo - a.elo);
  const keys = lbOrdered.map(r => r.key).filter(k => (activeMap[k] || []).some(v => v !== null && v !== undefined));
  const hasData = labels.length >= 2 && keys.length > 0;

  document.querySelector("#elo-wrap").hidden = !hasData;
  document.querySelector("#elo-empty").hidden = hasData;
  bandToggleWrap.hidden = chartMode !== "rating";
  renderMethodNote();
  if (!hasData) {
    chartGeom = null;
    chartTooltip.hidden = true;
    return;
  }
  if (focusKey && !keys.includes(focusKey)) focusKey = null;

  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const rect = eloCanvas.getBoundingClientRect();
  const w = Math.max(360, Math.round(rect.width || 960));
  const h = 320;
  eloCanvas.width = w * dpr;
  eloCanvas.height = h * dpr;
  const ctx = eloCanvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const showBand = chartMode === "rating" && bandToggle.checked;

  // Compute clean Y bounds
  let minV = Infinity, maxV = -Infinity;
  for (const k of keys) {
    const arr = activeMap[k] || [];
    const sArr = sigmaMap[k] || [];
    for (let i = 0; i < arr.length; i++) {
      const v = arr[i];
      if (v === null || v === undefined) continue;
      const pad = (showBand && sArr[i] != null && (!focusKey || focusKey === k)) ? sArr[i] * 0.65 : 0;
      if (v - pad < minV) minV = v - pad;
      if (v + pad > maxV) maxV = v + pad;
    }
  }
  if (chartMode === "rating") {
    minV = Math.min(minV, 1450);
    maxV = Math.max(maxV, 1550);
    const pad = Math.max(40, (maxV - minV) * 0.1);
    minV = Math.floor((minV - pad) / 50) * 50;
    maxV = Math.ceil((maxV + pad) / 50) * 50;
  } else if (chartMode === "strength") {
    minV = 0;
    maxV = Math.max(2.0, Math.ceil((maxV * 1.12) * 2) / 2);
  } else {
    minV = 0;
    maxV = Math.min(100, Math.max(40, Math.ceil((maxV + 6) / 10) * 10));
  }

  const rightMargin = w >= 620 ? 156 : 18;
  const padL = 56, padR = rightMargin, padT = 18, padB = 30;
  const plotW = Math.max(120, w - padL - padR);
  const plotH = h - padT - padB;
  const xOf = i => padL + (i / Math.max(1, labels.length - 1)) * plotW;
  const yOf = v => padT + (1 - (v - minV) / Math.max(1e-6, maxV - minV)) * plotH;

  chartGeom = {w, h, padL, padR, padT, padB, plotW, plotH, labels, keys, hist, activeMap, xOf, yOf};

  // Horizontal grid lines
  ctx.strokeStyle = "#e8e7de";
  ctx.lineWidth = 1;
  ctx.fillStyle = "#66706c";
  ctx.font = "11px system-ui";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  const gridSteps = 4;
  for (let i = 0; i <= gridSteps; i++) {
    const val = minV + ((maxV - minV) * i) / gridSteps;
    const y = yOf(val);
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(padL + plotW, y);
    ctx.stroke();
    const labelStr = chartMode === "strength"
      ? `${val.toFixed(1)}×`
      : chartMode === "win_share"
        ? `${Math.round(val)}%`
        : String(Math.round(val));
    ctx.fillText(labelStr, padL - 8, y);
  }

  // Reference baseline (1500 / 1.0x / fair 20%)
  const refVal = chartMode === "rating" ? 1500 : (chartMode === "strength" ? 1.0 : (100 / Math.max(2, keys.length)));
  if (refVal >= minV && refVal <= maxV) {
    const ry = yOf(refVal);
    ctx.save();
    ctx.setLineDash([5, 5]);
    ctx.strokeStyle = "#96a09a";
    ctx.beginPath();
    ctx.moveTo(padL, ry);
    ctx.lineTo(padL + plotW, ry);
    ctx.stroke();
    ctx.restore();
  }

  // Series break vertical dividers
  for (const brk of hist.series_breaks || []) {
    if (brk > 0 && brk < labels.length) {
      const bx = xOf(brk);
      ctx.save();
      ctx.setLineDash([3, 4]);
      ctx.strokeStyle = "#d4d3c9";
      ctx.beginPath();
      ctx.moveTo(bx, padT);
      ctx.lineTo(bx, padT + plotH);
      ctx.stroke();
      ctx.restore();
    }
  }

  // X-axis labels (up to 5 ticks)
  ctx.fillStyle = "#66706c";
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  const xCount = Math.min(5, labels.length);
  for (let t = 0; t < xCount; t++) {
    const idx = Math.round((t * (labels.length - 1)) / Math.max(1, xCount - 1));
    ctx.fillText(labels[idx], xOf(idx), h - padB + 9);
  }

  // 1. Confidence bands (±1σ) drawn underneath lines
  if (showBand) {
    keys.forEach((k, idx) => {
      const color = colorForKey(k, idx, data.colors);
      const dimmed = focusKey && focusKey !== k;
      const arr = activeMap[k] || [];
      const sArr = sigmaMap[k] || [];
      const seg = [];
      for (let i = 0; i < arr.length; i++) {
        if (arr[i] !== null && arr[i] !== undefined && sArr[i] !== null && sArr[i] !== undefined) {
          seg.push({i, v: arr[i], s: sArr[i]});
        }
      }
      if (seg.length < 2) return;
      ctx.fillStyle = hexToRgba(color, dimmed ? 0.03 : (focusKey === k ? 0.18 : 0.09));
      ctx.beginPath();
      seg.forEach((pt, j) => {
        const x = xOf(pt.i), y = yOf(Math.min(maxV, pt.v + pt.s));
        if (j === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      for (let j = seg.length - 1; j >= 0; j--) {
        const pt = seg[j];
        ctx.lineTo(xOf(pt.i), yOf(Math.max(minV, pt.v - pt.s)));
      }
      ctx.closePath();
      ctx.fill();
    });
  }

  // 2. Curves + debut ring + end dot
  const endLabels = [];
  keys.forEach((k, idx) => {
    const color = colorForKey(k, idx, data.colors);
    const dimmed = focusKey && focusKey !== k;
    const arr = activeMap[k] || [];
    const pts = [];
    for (let i = 0; i < arr.length; i++) {
      if (arr[i] !== null && arr[i] !== undefined) pts.push({i, v: arr[i]});
    }
    if (!pts.length) return;

    ctx.save();
    ctx.strokeStyle = dimmed ? hexToRgba(color, 0.24) : color;
    ctx.lineWidth = focusKey === k ? 3.0 : (dimmed ? 1.5 : 2.3);
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.beginPath();
    pts.forEach((pt, j) => {
      const x = xOf(pt.i), y = yOf(pt.v);
      if (j === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // Mark mid-series debut with an open ring
    const first = pts[0];
    if (first.i > 0) {
      ctx.fillStyle = "#fbfaf6";
      ctx.strokeStyle = dimmed ? hexToRgba(color, 0.35) : color;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(xOf(first.i), yOf(first.v), 3.8, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }

    const last = pts.at(-1);
    const lx = xOf(last.i), ly = yOf(last.v);
    ctx.fillStyle = dimmed ? hexToRgba(color, 0.3) : color;
    ctx.beginPath();
    ctx.arc(lx, ly, focusKey === k ? 4.5 : 3.5, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();

    const lastStr = (strengthMap[k] || [])[last.i];
    const shortText = chartMode === "rating" && lastStr != null
      ? `${k} ${Math.round(last.v)} (${Number(lastStr).toFixed(1)}×)`
      : `${k} ${fmtChartVal(last.v, chartMode)}`;
    endLabels.push({key: k, color, dimmed, rawY: ly, y: ly, text: shortText});
  });

  // 3. Direct end-of-line labels on right margin (collision-free)
  if (w >= 620 && endLabels.length) {
    relaxLabels(endLabels, padT + 8, padT + plotH - 8, 18);
    ctx.font = "600 11.5px system-ui";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    for (const item of endLabels) {
      // Subtle connector tick when relaxed away from line end
      if (Math.abs(item.y - item.rawY) > 3) {
        ctx.strokeStyle = hexToRgba(item.color, item.dimmed ? 0.15 : 0.45);
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(padL + plotW + 3, item.rawY);
        ctx.lineTo(padL + plotW + 10, item.y);
        ctx.stroke();
      }
      ctx.fillStyle = item.dimmed ? hexToRgba(item.color, 0.35) : item.color;
      ctx.fillText(item.text, padL + plotW + 12, item.y);
    }
  }

  // 4. Interactive hover crosshair & highlight dots
  if (hoverIdx !== null && hoverIdx >= 0 && hoverIdx < labels.length) {
    const hx = xOf(hoverIdx);
    ctx.save();
    ctx.setLineDash([4, 3]);
    ctx.strokeStyle = "#6c7671";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(hx, padT);
    ctx.lineTo(hx, padT + plotH);
    ctx.stroke();
    ctx.restore();

    keys.forEach((k, idx) => {
      const v = (activeMap[k] || [])[hoverIdx];
      if (v === null || v === undefined) return;
      const color = colorForKey(k, idx, data.colors);
      ctx.fillStyle = "#fff";
      ctx.strokeStyle = color;
      ctx.lineWidth = 2.4;
      ctx.beginPath();
      ctx.arc(hx, yOf(v), 4.6, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    });
  }

  // 5. Interactive clickable legend
  eloLegend.replaceChildren();
  keys.forEach((k, idx) => {
    const color = colorForKey(k, idx, data.colors);
    const arr = activeMap[k] || [];
    const lastVal = [...arr].reverse().find(v => v !== null && v !== undefined);
    const btn = el("button", "", "legend-btn" + (focusKey === k ? " active" : (focusKey ? " dimmed" : "")));
    btn.type = "button";
    btn.title = focusKey === k ? "点击恢复显示全部模型" : `点击单独聚焦 ${k}`;
    btn.append(teamDot(color), el("span", `${k} · ${fmtChartVal(lastVal, chartMode)}`));
    btn.onclick = () => {
      focusKey = focusKey === k ? null : k;
      renderEloChart();
    };
    eloLegend.append(btn);
  });
}

function updateTooltip(clientX, clientY) {
  if (!chartGeom) {
    chartTooltip.hidden = true;
    return;
  }
  const rect = eloCanvas.getBoundingClientRect();
  const relX = clientX - rect.left;
  const {padL, plotW, labels, keys, hist, activeMap} = chartGeom;
  if (relX < padL - 10 || relX > padL + plotW + 10) {
    if (hoverIdx !== null) {
      hoverIdx = null;
      renderEloChart();
    }
    chartTooltip.hidden = true;
    return;
  }
  const frac = Math.max(0, Math.min(1, (relX - padL) / Math.max(1, plotW)));
  const idx = Math.round(frac * (labels.length - 1));
  if (idx !== hoverIdx) {
    hoverIdx = idx;
    renderEloChart();
  }

  const rows = [];
  keys.forEach((k, i) => {
    const val = (activeMap[k] || [])[idx];
    if (val === null || val === undefined) return;
    rows.push({
      key: k,
      color: colorForKey(k, i, data.colors),
      val,
      rating: (hist.rating || hist.series || {})[k]?.[idx],
      sigma: (hist.sigma || {})[k]?.[idx],
      strength: (hist.strength || {})[k]?.[idx],
      win: (hist.win_share || {})[k]?.[idx],
    });
  });
  rows.sort((a, b) => b.val - a.val);

  chartTooltip.replaceChildren();
  chartTooltip.append(el("div", `局数进度 ${labels[idx]}`, "tt-head"));
  for (const r of rows) {
    const line = el("div", "", "tt-row");
    const left = el("span", "", "tt-name");
    left.append(teamDot(r.color), r.key);
    const sigTxt = r.sigma != null ? `±${Math.round(r.sigma)}` : "";
    const rightTxt = chartMode === "strength"
      ? `${r.strength.toFixed(2)}× · ${Math.round(r.rating)}分`
      : chartMode === "win_share"
        ? `${r.win.toFixed(1)}% · ${r.strength.toFixed(2)}×`
        : `${Math.round(r.rating)} (${sigTxt}) · ${r.strength != null ? r.strength.toFixed(2) + "×" : ""}`;
    line.append(left, el("span", rightTxt, "tt-val"));
    chartTooltip.append(line);
  }
  chartTooltip.hidden = false;

  const wrapRect = eloCanvas.parentElement.getBoundingClientRect();
  const ttW = chartTooltip.offsetWidth || 210;
  let leftPx = (clientX - wrapRect.left) + 14;
  if (leftPx + ttW > wrapRect.width - 8) leftPx = (clientX - wrapRect.left) - ttW - 14;
  leftPx = Math.max(8, leftPx);
  const topPx = Math.max(8, Math.min(wrapRect.height - (chartTooltip.offsetHeight || 120) - 8, (clientY - wrapRect.top) - 24));
  chartTooltip.style.left = `${leftPx}px`;
  chartTooltip.style.top = `${topPx}px`;
}

eloCanvas.addEventListener("mousemove", e => updateTooltip(e.clientX, e.clientY));
eloCanvas.addEventListener("mouseleave", () => {
  if (hoverIdx !== null) {
    hoverIdx = null;
    renderEloChart();
  }
  chartTooltip.hidden = true;
});

for (const btn of document.querySelectorAll("#chart-mode-group .seg-btn")) {
  btn.onclick = () => {
    chartMode = btn.dataset.mode || "rating";
    for (const b of document.querySelectorAll("#chart-mode-group .seg-btn")) {
      b.classList.toggle("active", b === btn);
    }
    renderEloChart();
  };
}
bandToggle.onchange = renderEloChart;

function renderTeamAnalytics() {
  const block = document.querySelector("#team-analytics-block");
  const lbBlock = document.querySelector("#leaderboard-block");
  const eloBlock = document.querySelector("#elo-block");
  const ta = data.team_analytics;
  if (!block) return;
  if (!ta) {
    block.hidden = true;
    if (lbBlock) lbBlock.hidden = false;
    if (eloBlock) eloBlock.hidden = false;
    return;
  }
  block.hidden = false;
  if (lbBlock) lbBlock.hidden = true;
  if (eloBlock) eloBlock.hidden = true;

  const ov = ta.overview || {};
  document.querySelector("#team-an-overview").textContent =
    `红胜 ${ov.red_wins || 0} / 蓝胜 ${ov.blue_wins || 0} / 平局 ${ov.draws || 0} · 敌杀 ${ov.enemy_kills || 0} · 友伤 ${ov.friendly_kills || 0} (${ov.friendly_fire_pct || 0}%) · 逆风翻盘 ${ov.comebacks || 0} 次`;

  const tbody = document.querySelector("#team-models-body");
  tbody.replaceChildren();
  const models = ta.models || [];
  if (!models.length) {
    const tr = document.createElement("tr");
    const td = el("td", "当前筛选条件下暂无阵营对战数据。");
    td.colSpan = 11;
    td.className = "hint";
    tr.append(td);
    tbody.append(tr);
  } else {
    for (const r of models) {
      const tr = document.createElement("tr");
      const nameTd = document.createElement("td");
      nameTd.append(teamDot(r.color || colorForKey(r.model)), el("strong", r.model));
      const cbText = r.comeback_entries > 0
        ? `${r.comeback_wins}/${r.comeback_entries} (${r.comeback_rate}%)`
        : "—";
      const ffTd = el("td", `${r.friendly_fire_pct}%`);
      if (r.friendly_fire_pct >= 15) ffTd.className = "pill-danger";
      tr.append(
        nameTd,
        el("td", String(r.team_rounds)),
        el("td", String(r.team_wins)),
        el("td", `${r.team_win_rate}%`),
        el("td", String(r.enemy_kills)),
        el("td", String(r.deaths)),
        el("td", String(r.friendly_kills)),
        ffTd,
        el("td", r.net_kd.toFixed(2)),
        el("td", r.avg_survivors_on_win !== null ? `${r.avg_survivors_on_win} 辆` : "—"),
        el("td", cbText),
      );
      tbody.append(tr);
    }
  }

  const mList = document.querySelector("#team-matchups-list");
  mList.replaceChildren();
  const matchups = ta.matchups || [];
  if (!matchups.length) {
    mList.append(el("p", "暂无编制记录", "hint"));
  } else {
    for (const m of matchups) {
      const row = el("div", "", "bar-row");
      const head = el("div", "", "bar-head");
      head.append(
        el("strong", m.formation),
        el("span", `${m.rounds} 局 · 红胜 ${m.red_wins} / 蓝胜 ${m.blue_wins} / 平 ${m.draws} · 友伤 ${m.friendly_kills}`, "muted"),
      );
      row.append(head);
      mList.append(row);
    }
  }

  const ffList = document.querySelector("#team-ff-cases");
  ffList.replaceChildren();
  const cases = ta.recent_ff_cases || [];
  const wLabels = (data.labels && data.labels.weapon) || {};
  if (!cases.length) {
    ffList.append(el("p", "暂无队友误伤记录（配合默契！）", "hint"));
  } else {
    for (const c of cases.slice(0, 10)) {
      const row = el("div", "", "bar-row");
      const head = el("div", "", "bar-head");
      const wText = wLabels[c.weapon] || c.weapon;
      const bounceTxt = c.bounces > 0 ? ` (${c.bounces}跳)` : "";
      head.append(el("span", `${c.killer} → 误伤 ${c.victim} · ${wText}${bounceTxt}`));
      const right = el("span", "", "bar-val");
      right.append(el("span", `R${c.rn} @ ${fmtDuration(c.tick, c.tps)}`, "muted"));
      if (c.has_replay) {
        const startT = Math.max(0, c.tick - 4 * (c.tps || 60));
        const a = el("a", "▶ 回放", "table-link");
        a.href = `/replay?id=${encodeURIComponent(c.sid)}&round=${c.rn}&t=${startT}`;
        right.append(a);
      }
      head.append(right);
      row.append(head);
      ffList.append(row);
    }
  }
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
  if (data.team_analytics) {
    const topM = (data.team_analytics.models || [])[0];
    document.querySelector("#kpi-top-elo").textContent = topM ? `${topM.team_win_rate}%` : "—";
    document.querySelector("#kpi-top-name").textContent = topM
      ? `${topM.model} · 阵营胜率榜首 (友伤率 ${data.team_analytics.overview.friendly_fire_pct}%)`
      : "暂无阵营统计";
  } else if (ov.top_elo_rating) {
    const strTag = ov.top_strength ? ` · ${Number(ov.top_strength).toFixed(2)}×` : "";
    document.querySelector("#kpi-top-elo").textContent = `${Math.round(ov.top_elo_rating)}${strTag}`;
    document.querySelector("#kpi-top-name").textContent =
      `${ov.top_elo_name}${ov.top_tier ? " (" + ov.top_tier + ")" : ""} · OpenSkill 榜首`;
  } else {
    document.querySelector("#kpi-top-elo").textContent = "—";
    document.querySelector("#kpi-top-name").textContent = "暂无排名";
  }

  syncFilterNavLinks({
    ruleset: filterRuleset.value,
    mode: filterMode.value,
  });
  renderTeamAnalytics();
  if (!data.team_analytics) {
    renderLeaderboard();
    renderEloChart();
  }
}

async function reload() {
  focusKey = null;
  hoverIdx = null;
  const qs = new URLSearchParams();
  if (filterRuleset.value) qs.set("ruleset", filterRuleset.value);
  if (filterMode.value) qs.set("mode", filterMode.value);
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
renderRecent();
renderAll();
window.addEventListener("resize", renderEloChart);

filterRuleset.onchange = reload;
filterMode.onchange = reload;
