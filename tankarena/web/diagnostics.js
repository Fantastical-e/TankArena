import {renderRadar, renderItems, renderClips, table, replayLink} from "/insight_views.js";
import {
  colorForKey, distinguishVersions, el, fmtDuration, fmtOpt, saveCohortState, setupAnalyticsFilters, teamDot,
} from "/shared.js";

const initial = JSON.parse(document.querySelector("#initial").textContent);
const data = initial.analytics;
distinguishVersions(data);

const diagTarget = document.querySelector("#diag-target");
const diagCompare = document.querySelector("#diag-compare");
const hmToggle = document.querySelector("#hm-points-toggle");
const drillBar = document.querySelector("#drill-bar");
const drillStatus = document.querySelector("#drill-status");
const drillClearBtn = document.querySelector("#drill-clear");

let drill = null; // {dim: 'cause'|'terrain'|'posture'|'factor'|'phase', key, label}

const PHASE_ORDER = ["early", "mid", "late"];
const DIM_TITLES = {
  cause: "细分死因",
  terrain: "死亡地形",
  posture: "微观姿态",
  factor: "战术诱因",
  phase: "阵亡时段",
};

function populateTargets(preferred) {
  const lb = data.leaderboard || [];
  const prevMain = preferred ?? diagTarget.value;
  const prevCmp = new URLSearchParams(location.search).get("compare") || "";

  diagTarget.replaceChildren();
  const allOpt = el("option", "全部坦克");
  allOpt.value = "__ALL__";
  diagTarget.append(allOpt);
  for (const r of lb) {
    const opt = el("option", r.key);
    opt.value = r.key;
    diagTarget.append(opt);
  }
  diagTarget.value = [...diagTarget.options].some(o => o.value === prevMain) ? prevMain : "__ALL__";

  diagCompare.replaceChildren();
  const noneOpt = el("option", "不对比");
  noneOpt.value = "";
  diagCompare.append(noneOpt);
  for (const r of lb) {
    const opt = el("option", r.key);
    opt.value = r.key;
    diagCompare.append(opt);
  }
  diagCompare.value = [...diagCompare.options].some(o => o.value === prevCmp) ? prevCmp : "";
}

function renderInteractiveBars(container, {
  dim, counts, allCounts, denom, allDenom, labelMap, fixedOrder = null, neutralDelta = false,
}) {
  container.replaceChildren();
  const src = counts || {};
  let entries;
  if (fixedOrder) {
    entries = fixedOrder.map(k => [k, src[k] || 0]).filter(([, c]) => c > 0);
  } else {
    entries = Object.entries(src).filter(([, c]) => c > 0).sort((a, b) => b[1] - a[1]);
  }
  const baseTotal = denom ?? entries.reduce((sum, [, c]) => sum + c, 0);
  if (!entries.length || !baseTotal) {
    container.append(el("p", "暂无记录", "hint"));
    return;
  }
  const allTotal = allDenom ?? Object.values(allCounts || {}).reduce((s, c) => s + c, 0);
  const showDelta = diagTarget.value && diagTarget.value !== "__ALL__" && allTotal > 0;

  for (const [key, count] of entries) {
    const pct = (100 * count) / baseTotal;
    const label = labelMap[key] || key;
    const isActive = Boolean(drill && drill.dim === dim && drill.key === key);
    const row = el("button", "", "bar-row clickable" + (isActive ? " active" : ""));
    row.type = "button";
    row.title = `点击筛选「${label}」并联动热力图与回放案例`;

    const head = el("div", "", "bar-head");
    head.append(el("span", label));

    const right = el("span", "", "bar-val");
    right.append(el("span", `${count} 次 (${pct.toFixed(1)}%)`, "muted"));
    if (showDelta) {
      const allPct = (100 * ((allCounts || {})[key] || 0)) / allTotal;
      const diff = pct - allPct;
      if (Math.abs(diff) >= 2.0) {
        const sign = diff > 0 ? "+" : "";
        const cls = neutralDelta
          ? "delta-tag delta-neutral"
          : (diff > 0 ? "delta-tag delta-up" : "delta-tag delta-down");
        const pill = el("span", `${sign}${diff.toFixed(1)} 个百分点`, cls);
        pill.title = `与全场占比 (${allPct.toFixed(1)}%) 的差值`;
        right.append(pill);
      }
    }
    head.append(right);

    const track = el("div", "", "bar-track");
    const fill = el("div", "", "bar-fill");
    fill.style.width = `${Math.min(100, pct).toFixed(1)}%`;
    track.append(fill);

    row.append(head, track);
    row.onclick = () => {
      if (drill && drill.dim === dim && drill.key === key) {
        drill = null;
      } else {
        drill = {dim, key, label};
      }
      renderTargetSections();
    };
    container.append(row);
  }
}

function matchSample(sample, target, activeDrill) {
  if (target !== "__ALL__" && sample.v_key !== target) return false;
  if (!activeDrill) return true;
  const {dim, key} = activeDrill;
  if (dim === "cause") return sample.cause === key;
  if (dim === "terrain") return sample.terrain === key;
  if (dim === "phase") return sample.phase === key;
  if (dim === "posture") return (sample.postures || []).includes(key);
  if (dim === "factor") return (sample.factors || []).includes(key);
  return true;
}

function renderDrillCases(target) {
  const block = document.querySelector("#drill-cases-block");
  const tbody = document.querySelector("#drill-cases-body");
  const meta = document.querySelector("#drill-cases-meta");

  if (!drill) {
    drillBar.hidden = true;
    block.hidden = true;
    return;
  }

  const matched = (data.elim_samples || []).filter(s => matchSample(s, target, drill));
  const winNote = data.elim_samples_truncated ? "（最近 2500 条样本窗口）" : "";
  drillBar.hidden = false;
  drillStatus.textContent =
    `当前下钻：${DIM_TITLES[drill.dim] || drill.dim} = 「${drill.label}」 · 命中 ${matched.length} 条记录${winNote}（热力图已同步高亮）`;

  block.hidden = false;
  meta.textContent = `展示最近 ${Math.min(10, matched.length)} / ${matched.length} 条命中记录`;
  tbody.replaceChildren();

  if (!matched.length) {
    const tr = document.createElement("tr");
    const td = el("td", "当前样本窗口内暂无匹配的阵亡记录。", "hint");
    td.colSpan = 7;
    tr.append(td);
    tbody.append(tr);
    return;
  }

  const tLabels = data.labels.terrain_detail || data.labels.terrain || {};
  const pLabels = data.labels.posture || {};
  const cLabels = data.labels.cause_detail || data.labels.cause || {};
  const wLabels = data.labels.weapon || {};

  for (const s of matched.slice(-10).reverse()) {
    const tr = document.createElement("tr");
    const tps = s.tps || 60;
    const weaponText = (wLabels[s.weapon] || s.weapon) + (s.bounces > 0 ? ` (${s.bounces}跳)` : "");
    const terrainTd = document.createElement("td");
    terrainTd.append(el("span", tLabels[s.terrain] || s.terrain));
    for (const p of s.postures || []) {
      terrainTd.append(" ", el("span", pLabels[p] || p, "pill pill-muted"));
    }

    const actionTd = document.createElement("td");
    if (s.has_replay) {
      const jumpTick = Math.max(0, s.tick - Math.round(tps * 4));
      const link = el("a", "▶ 前 4s 回放", "button small primary");
      link.href = `/replay?id=${encodeURIComponent(s.sid)}&round=${s.rn}&t=${jumpTick}`;
      actionTd.append(link);
    } else {
      const link = el("a", "查看本局 →", "button small");
      link.href = `/results?id=${encodeURIComponent(s.sid)}#round-${s.rn}`;
      actionTd.append(link);
    }

    tr.append(
      el("td", `R${s.rn} · ${fmtDuration(s.tick, tps, true)}`),
      el("td", s.victim),
      el("td", s.killer),
      el("td", weaponText),
      terrainTd,
      el("td", cLabels[s.cause] || s.cause),
      actionTd,
    );
    tbody.append(tr);
  }
}

function renderCausesAndTerrain(target) {
  const hasElims = (data.overview?.elimination_count || 0) > 0;
  document.querySelector("#diag-sections").hidden = !hasElims;
  document.querySelector("#diag-empty").hidden = hasElims;
  const totalTarget = (data.elim_totals || {})[target] || 0;
  const totalAll = (data.elim_totals || {}).__ALL__ || 0;
  document.querySelector("#cause-target-hint").textContent =
    (target === "__ALL__" ? "全部坦克" : target) + (totalTarget ? ` · 共 ${totalTarget} 次阵亡` : "");
  if (!hasElims) {
    drillBar.hidden = true;
    document.querySelector("#drill-cases-block").hidden = true;
    return;
  }

  const causesMap = data.causes_detail || data.causes || {};
  const terrainsMap = data.terrains_detail || data.terrains || {};
  const posturesMap = data.postures || {};
  const factorsMap = data.tactical_factors || {};
  const phasesMap = data.death_phases || {};

  renderInteractiveBars(document.querySelector("#cause-bars"), {
    dim: "cause",
    counts: causesMap[target],
    allCounts: causesMap.__ALL__,
    labelMap: data.labels.cause_detail || data.labels.cause || {},
  });
  renderInteractiveBars(document.querySelector("#terrain-bars"), {
    dim: "terrain",
    counts: terrainsMap[target],
    allCounts: terrainsMap.__ALL__,
    labelMap: data.labels.terrain_detail || data.labels.terrain || {},
  });
  renderInteractiveBars(document.querySelector("#posture-bars"), {
    dim: "posture",
    counts: posturesMap[target],
    allCounts: posturesMap.__ALL__,
    denom: totalTarget,
    allDenom: totalAll,
    labelMap: data.labels.posture || {},
  });
  renderInteractiveBars(document.querySelector("#factor-bars"), {
    dim: "factor",
    counts: factorsMap[target],
    allCounts: factorsMap.__ALL__,
    denom: totalTarget,
    allDenom: totalAll,
    labelMap: data.labels.factor || {},
  });
  renderInteractiveBars(document.querySelector("#phase-bars"), {
    dim: "phase",
    counts: phasesMap[target],
    allCounts: phasesMap.__ALL__,
    labelMap: data.labels.phase || {},
    fixedOrder: PHASE_ORDER,
    neutralDelta: true,
  });

  renderDrillCases(target);
}

function renderHeatmap(target) {
  const canvas = document.querySelector("#heatmap-canvas");
  const note = document.querySelector("#heatmap-note");
  const titleEl = document.querySelector("#heatmap-title");
  const hm = data.heatmap || {cols: 14, rows: 8, width: 1120, height: 640, grids: {}, points: {}};

  let grid, pts;
  if (drill) {
    grid = new Array(hm.cols * hm.rows).fill(0);
    pts = [];
    const cellW = hm.width / hm.cols;
    const cellH = hm.height / hm.rows;
    for (const s of data.elim_samples || []) {
      if (!matchSample(s, target, drill)) continue;
      const cx = Math.max(0, minInt(hm.cols - 1, Math.floor(s.x / cellW)));
      const cy = Math.max(0, minInt(hm.rows - 1, Math.floor(s.y / cellH)));
      grid[cy * hm.cols + cx] += 1;
      pts.push([s.x, s.y, s.cause, s.weapon]);
    }
    titleEl.textContent = `阵亡空间热点（下钻：${drill.label}）`;
  } else {
    grid = hm.grids[target] || new Array(hm.cols * hm.rows).fill(0);
    pts = hm.points[target] || [];
    titleEl.textContent = "阵亡空间热点分布";
  }

  const mode = document.querySelector("#heat-mode");
  mode.disabled = !!drill;
  const regions = document.querySelector("#regions");
  regions.replaceChildren();
  if (!drill && mode.value !== "count") {
    const cells = data.insights.cells[target] || {};
    const deaths = data.insights.losses[target] || {};
    const risk = mode.value === "risk";
    grid = grid.map((_, i) => {
      const seconds = cells[i] || 0;
      return risk ? seconds >= 10 ? 60 * (deaths[i] || 0) / seconds : null : seconds || null;
    });
    pts = [];
    titleEl.textContent = risk ? "每分钟阵亡次数" : "累计停留秒数";
    const zones = Object.entries(data.insights.regions[target] || {}).sort((a, b) => b[1].seconds - a[1].seconds);
    if (zones.length) regions.append(table(["地形", "停留秒数", "阵亡", "每分钟"],
      zones.map(([k, v]) => [data.labels.terrain_detail[k] || k, v.seconds.toFixed(1), v.deaths || 0,
        v.seconds >= 10 ? (60 * (v.deaths || 0) / v.seconds).toFixed(2) : null])));
  }
  const maxCell = Math.max(0, ...grid);
  const total = grid.reduce((a, b) => a + b, 0);

  const ctx = canvas.getContext("2d");
  const W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = "#f4f3ec";
  ctx.fillRect(0, 0, W, H);

  const cw = W / hm.cols;
  const ch = H / hm.rows;
  for (let r = 0; r < hm.rows; r++) {
    for (let c = 0; c < hm.cols; c++) {
      const val = grid[r * hm.cols + c];
      const x = c * cw, y = r * ch;
      if (val > 0 && maxCell > 0) {
        const t = val / maxCell;
        const alpha = 0.16 + 0.72 * t;
        ctx.fillStyle = t > 0.65 ? `rgba(217,56,58,${alpha})` : `rgba(242,140,40,${alpha})`;
        ctx.fillRect(x + 1, y + 1, cw - 2, ch - 2);
      }
      ctx.strokeStyle = "#deddd4";
      ctx.lineWidth = 1;
      ctx.strokeRect(x, y, cw, ch);
      if (val > 0 || val === 0 && !drill && mode.value === "risk") {
        ctx.fillStyle = val / Math.max(1, maxCell) > 0.55 ? "#fff" : "#3a3f47";
        ctx.font = "bold 11px system-ui";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(val.toFixed(!drill && mode.value !== "count" ? 1 : 0), x + cw / 2, y + ch / 2);
      }
    }
  }

  if (hmToggle.checked && pts.length) {
    const sx = W / hm.width, sy = H / hm.height;
    ctx.fillStyle = "rgba(32,38,49,0.62)";
    for (const [px, py] of pts) {
      ctx.beginPath();
      ctx.arc(px * sx, py * sy, drill ? 3.0 : 2.3, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  if (!drill && mode.value !== "count") {
    note.textContent = regions.childElementCount
      ? "仅含记录停留时间的对局。风险按每分钟阵亡次数计算，停留不足 10 秒留空。地图按坐标叠加，各局墙体不同。"
      : "暂无停留记录，旧局仅可查看阵亡次数。";
    return;
  }
  note.textContent = total
    ? `共 ${total} 次阵亡坐标（格子数字为该区阵亡次数，深色表示阵亡集中）`
    : "当前筛选条件下暂无空间阵亡坐标。";
}

function minInt(a, b) {
  return a < b ? a : b;
}

function showPair(a, b) {
  const box = document.querySelector("#pair-detail");
  const pair = data.standings?.pairs[a]?.[b];
  const reverse = data.standings?.pairs[b]?.[a];
  const parts = (x, y) => Object.entries(data.matrix[x]?.[y] || {})
    .filter(([w]) => w !== "total").map(([w, n]) => (data.labels.weapon[w] || w) + " " + n).join(" · ") || "0";
  box.replaceChildren(el("h3", a + " × " + b));
  if (pair) box.append(el("p", "同场 " + pair.rounds + " 局 · 夺冠 " + pair.wins + " 比 " + reverse.wins
    + " · 名次领先 " + pair.ahead + " 比 " + reverse.ahead + " · 同进前二 " + pair.finals + " 局", "hint"));
  box.append(el("p", a + " → " + b + "　" + parts(a, b)), el("p", b + " → " + a + "　" + parts(b, a)));
  const list = el("div", "", "clip-list");
  for (const s of data.elim_samples.filter(s => s.has_replay &&
    (s.k_key === a && s.v_key === b || s.k_key === b && s.v_key === a)).slice(-10).reverse()) {
    list.append(replayLink(s.sid, s.rn, s.tick, s.tps, s.k_key + " → " + s.v_key));
  }
  if (data.elim_samples_truncated) box.append(el("p", "回放从最近 2500 条阵亡记录中筛选。", "hint"));
  box.append(list);
}

function renderGraph(lb) {
  const box = document.querySelector("#duel-graph");
  const nodes = [...lb].sort((a, b) => b.rounds - a.rounds).slice(0, 6);
  const svg = (tag, attrs) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  };
  const chart = svg("svg", {viewBox: "0 0 680 320", class: "match-graph"});
  const points = nodes.map((r, i) => {
    const theta = i * 2 * Math.PI / nodes.length;
    return [340 + 218 * Math.cos(theta), 160 + 130 * Math.sin(theta)];
  });
  for (const [i, a] of nodes.entries()) {
    for (const [j, b] of nodes.entries()) {
      if (i === j) continue;
      const n = data.matrix[a.key]?.[b.key]?.total || 0;
      const total = n + (data.matrix[b.key]?.[a.key]?.total || 0);
      if (total < 5 || n / total < .6) continue;
      const [x, y] = points[i], [u, v] = points[j];
      const angle = Math.atan2(v - y, u - x);
      const length = Math.hypot(u - x, v - y) - 18;
      const g = svg("g", {transform: "translate(" + x + " " + y + ") rotate(" + angle * 180 / Math.PI + ")",
        role: "button", tabindex: 0, opacity: n / total});
      const title = svg("title", {});
      title.textContent = a.key + " → " + b.key + "　" + n + "/" + total;
      g.append(title, svg("line", {x1: 15, x2: length - 10, stroke: "#167252", "stroke-width": 2 + 3 * n / total}),
        svg("path", {d: "M" + length + " 0l-16 -8v16z", fill: "#167252"}));
      g.onclick = () => showPair(a.key, b.key);
      g.onkeydown = e => { if (e.key === "Enter") g.onclick(); };
      chart.append(g);
    }
  }
  if (!chart.childElementCount) {
    box.append(el("p", "本组没有达到展示门槛的对阵。", "hint"));
    return;
  }
  nodes.forEach((r, i) => {
    const [x, y] = points[i];
    const label = svg("text", {x, y: y < 160 ? y - 15 : y + 24, "text-anchor": "middle"});
    label.textContent = r.key;
    chart.append(svg("circle", {cx: x, cy: y, r: 10, fill: r.color || "#167252"}), label);
  });
  box.append(chart);
}

function renderMatrixAndWeapons() {
  const lb = data.leaderboard;
  const keys = lb.map(r => r.key);
  const select = document.querySelector("#duel-mode");
  if (!data.standings) select.querySelector('[value="final"]').remove();
  const count = (a, b) => {
    const cell = data.matrix[a]?.[b] || {};
    if (select.value === "items") return (cell.total || 0) - (cell.bullet || 0);
    return cell[select.value] || 0;
  };
  select.onchange = () => {
    // Avoid a mostly empty square matrix when many unrelated versions are selected.
    const focus = diagTarget.value === "__ALL__" ? keys[0] : diagTarget.value;
    const visible = keys.length > 12 ? [focus] : keys;
    const opponents = keys.length > 12 ? keys.filter(b =>
      data.standings?.pairs[focus]?.[b] || count(focus, b) || count(b, focus)) : keys;
    const node = table(["行方 / 对手", ...opponents], visible.map(a => [a, ...opponents.map(b => {
      if (a === b) return "—";
      const pair = data.standings?.pairs[a]?.[b];
      const final = select.value === "final";
      const n = final ? pair?.final_wins : count(a, b);
      const total = final ? pair?.finals : n + count(b, a);
      if (!total) return "—";
      const button = el("button", (100 * n / total).toFixed(0) + "% (" + total + ")", "pair-cell");
      button.title = a + " / " + b + " · " + n + "/" + total;
      if (total >= 5) button.classList.add(n / total >= .6 ? "ahead" : n / total <= .4 ? "behind" : "even");
      button.onclick = () => showPair(a, b);
      return button;
    })]));
    node.className = "matrix-table";
    document.querySelector("#matrix-wrap").replaceChildren(node);
  };
  if (keys.length > 12) select.parentNode.after(el("p", "超过 12 个版本时仅展示主诊断对象与同场对手，默认展示榜首。", "hint"));
  select.onchange();
  renderGraph(lb);
  document.querySelector("#matrix-empty").hidden = !!Object.keys(data.matrix).length;
  const wBody = document.querySelector("#weapon-body");
  wBody.replaceChildren();
  const weaponRows = keys.filter(k => data.weapons[k]);
  document.querySelector("#weapon-table").hidden = weaponRows.length === 0;
  document.querySelector("#weapon-empty").hidden = weaponRows.length !== 0;
  for (const k of weaponRows) {
    const w = data.weapons[k];
    const bullet = w.bullet || 0;
    const bank = w.bank_bullet || 0;
    const laser = w.laser || 0;
    const frag = (w.frag || 0) + (w.burst || 0);
    const guided = w.guided || 0;
    const total = bullet + laser + frag + guided;
    const tr = document.createElement("tr");
    const numCell = (val, cls = "num") => el("td", val, cls);
    tr.append(
      el("td", k),
      numCell(String(total)),
      numCell(String(bullet - bank)),
      numCell(String(bank)),
      numCell(String(laser)),
      numCell(String(w.burst || 0)),
      numCell(String(w.frag || 0)),
      numCell(String(guided)),
    );
    wBody.append(tr);
  }
}

function renderLatency() {
  const byKey = new Map(data.leaderboard.map(r => [r.key, r]));
  const rows = data.latency.filter(r => r.decisions || r.forfeits || r.timeouts || byKey.get(r.key).episodes);
  const tbody = document.querySelector("#latency-body");
  tbody.replaceChildren();
  document.querySelector("#latency-table").hidden = rows.length === 0;
  document.querySelector("#latency-empty").hidden = rows.length !== 0;

  const e = data.insights.engine;
  document.querySelector("#engine-stats").textContent = e.steps
    ? e.rounds + " 局 · 物理步平均 " + (e.physics_ms / e.steps).toFixed(3) + " ms · 实际 "
      + (e.duration ? (e.steps / e.duration).toFixed(1) : "—") + " 步/秒（含播放等待） · 步末在场弹体峰值 " + e.peak
      + "。最高 P99 取各局 P99 最大值。"
    : "新增的恢复与物理耗时指标需新对局，旧局保留原有计时。";
  rows.forEach((r, idx) => {
    const m = byKey.get(r.key);
    const tr = document.createElement("tr");
    const nameTd = document.createElement("td");
    nameTd.append(teamDot(r.color || colorForKey(r.key, idx, data.colors)), el("strong", r.key));

    const avgTd = el("td", "", "num");
    if (r.avg_ms !== null) {
      const aCls = r.avg_ms >= 25 ? "pill pill-danger" : r.avg_ms >= 15 ? "pill pill-warn" : "pill pill-win";
      avgTd.append(el("span", `${r.avg_ms} ms`, aCls));
    } else {
      avgTd.textContent = "—";
      avgTd.classList.add("missing");
    }

    const maxTd = el("td", "", "num");
    if (r.max_ms !== null) {
      const cls = r.max_ms >= 35 ? "pill pill-danger" : r.max_ms >= 20 ? "pill pill-warn" : "pill pill-win";
      maxTd.append(el("span", `${r.max_ms} ms`, cls));
    } else {
      maxTd.textContent = "—";
      maxTd.classList.add("missing");
    }

    const nCell = text => {
      const td = el("td", text, "num");
      if (text === "—") td.classList.add("missing");
      return td;
    };
    tr.append(
      nameTd,
      nCell(String(r.decisions)),
      avgTd,
      nCell(fmtOpt(r.p95_ms, " ms")),
      maxTd,
      nCell(String(r.timeouts)),
      nCell(String(r.forfeits)),
      nCell(fmtOpt(m.p99_peak, " ms")), nCell(fmtOpt(m.timeout_rate)),
      nCell(fmtOpt(m.restarts)), nCell(fmtOpt(m.idle_s)),
      nCell(m.episodes == null ? "—" : m.resumes + "/" + m.episodes), nCell(fmtOpt(m.idle_deaths)),
    );
    tbody.append(tr);
  });
}

function renderTargetSections() {
  const target = diagTarget.value || "__ALL__";
  renderCausesAndTerrain(target);
  renderHeatmap(target);
  renderRadar(data, target, diagCompare.value);
  renderItems(data, target);
  renderClips(data, target);
}

const ov = data.overview;
document.querySelector("#diag-overview").textContent =
  `${ov.series_count} 场 · ${ov.round_count} 局 · ${ov.stat_rounds} 局有详细记录 · ${ov.elimination_count} 条阵亡归因`;
setupAnalyticsFilters(data.filters);
populateTargets(initial.target || "__ALL__");
renderTargetSections();
renderMatrixAndWeapons();
renderLatency();

function changeTarget() {
  drill = null;
  const url = new URL(location.href);
  url.searchParams.set("target", diagTarget.value);
  if (diagCompare.value) url.searchParams.set("compare", diagCompare.value);
  else url.searchParams.delete("compare");
  history.replaceState(null, "", url);
  saveCohortState(data.filters, {
    target: diagTarget.value === "__ALL__" ? "" : diagTarget.value,
    compare: diagCompare.value || "",
  });
  renderTargetSections();
  if (data.leaderboard.length > 12) document.querySelector("#duel-mode").onchange();
}
diagTarget.onchange = changeTarget;
diagCompare.onchange = changeTarget;
document.querySelector("#heat-mode").onchange = hmToggle.onchange = () => renderHeatmap(diagTarget.value || "__ALL__");
drillClearBtn.onclick = () => { drill = null; renderTargetSections(); };
