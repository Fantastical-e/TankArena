import {
  ITEM_NAMES, colorForKey, el, fmtDuration, fmtOpt, syncFilterNavLinks, teamDot,
} from "/shared.js";

const initial = JSON.parse(document.querySelector("#initial").textContent);
let data = initial.analytics;

const filterRuleset = document.querySelector("#filter-ruleset");
const filterMode = document.querySelector("#filter-mode");
const filterGroup = document.querySelector("#filter-group");
const diagTarget = document.querySelector("#diag-target");
const diagCompare = document.querySelector("#diag-compare");
const hmToggle = document.querySelector("#hm-points-toggle");
const drillBar = document.querySelector("#drill-bar");
const drillStatus = document.querySelector("#drill-status");
const drillClearBtn = document.querySelector("#drill-clear");

let drill = null; // {dim: 'cause'|'terrain'|'posture'|'factor'|'phase', key, label}

const RADAR_AXES = [
  ["mobility", "机动速率"],
  ["kiting", "倒车拉扯"],
  ["ammo_discipline", "弹药纪律"],
  ["map_safety", "地形风控"],
  ["item_control", "道具掌控"],
  ["aggression", "进攻压制"],
];
const PHASE_ORDER = ["early", "mid", "late"];
const DIM_TITLES = {
  cause: "细分死因",
  terrain: "死亡地形",
  posture: "微观姿态",
  factor: "战术诱因",
  phase: "阵亡时段",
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

function populateTargets(preferred) {
  const lb = data.leaderboard || [];
  const prevMain = preferred ?? diagTarget.value;
  const prevCmp = diagCompare.value;

  diagTarget.replaceChildren();
  const allOpt = el("option", "全部坦克");
  allOpt.value = "__ALL__";
  diagTarget.append(allOpt);
  for (const r of lb) {
    const opt = el("option", r.sha8 ? `${r.name}@${r.sha8}` : r.name);
    opt.value = r.key;
    diagTarget.append(opt);
  }
  diagTarget.value = [...diagTarget.options].some(o => o.value === prevMain) ? prevMain : "__ALL__";

  diagCompare.replaceChildren();
  const noneOpt = el("option", "不对比");
  noneOpt.value = "";
  diagCompare.append(noneOpt);
  for (const r of lb) {
    const opt = el("option", r.sha8 ? `${r.name}@${r.sha8}` : r.name);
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
        const pill = el("span", `${sign}${diff.toFixed(1)}%`, cls);
        pill.title = `相对全场均值 (${allPct.toFixed(1)}%) 的偏差`;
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
  drillBar.hidden = false;
  drillStatus.textContent =
    `当前下钻：${DIM_TITLES[drill.dim] || drill.dim} = 「${drill.label}」 · 命中 ${matched.length} 条记录（热力图已同步高亮）`;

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
      const link = el("a", "前 4s 回放 ▶", "button small primary");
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
      if (val > 0) {
        ctx.fillStyle = val / Math.max(1, maxCell) > 0.55 ? "#fff" : "#3a3f47";
        ctx.font = "bold 11px system-ui";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(String(val), x + cw / 2, y + ch / 2);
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
  note.textContent = total
    ? `共 ${total} 次阵亡坐标（格子数字为该区阵亡次数，最深红色为最高危区域）`
    : "当前筛选条件下暂无空间阵亡坐标。";
}

function minInt(a, b) {
  return a < b ? a : b;
}

function renderRadar(target, compareKey) {
  const wrap = document.querySelector("#radar-wrap");
  const legend = document.querySelector("#radar-legend");
  const styleBox = document.querySelector("#style-metrics");
  wrap.replaceChildren();
  legend.replaceChildren();
  styleBox.replaceChildren();

  const radarMap = data.radar || {};
  const lb = data.leaderboard || [];
  let primaryKey = target;
  if (primaryKey === "__ALL__") {
    primaryKey = lb.find(r => radarMap[r.key])?.key || "";
  }
  const seriesKeys = [primaryKey, compareKey].filter((k, i, arr) => k && radarMap[k] && arr.indexOf(k) === i);
  if (!seriesKeys.length) {
    wrap.append(el("p", "暂无足够的行为统计数据生成雷达图。", "hint"));
    return;
  }

  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 320 260");
  svg.classList.add("radar-svg");
  const cx = 160, cy = 132, R = 88;
  const angleOf = idx => -Math.PI / 2 + (idx * Math.PI * 2) / RADAR_AXES.length;

  for (const level of [0.25, 0.5, 0.75, 1.0]) {
    const poly = document.createElementNS(NS, "polygon");
    const pts = RADAR_AXES.map((_, i) => {
      const a = angleOf(i);
      return `${(cx + Math.cos(a) * R * level).toFixed(1)},${(cy + Math.sin(a) * R * level).toFixed(1)}`;
    }).join(" ");
    poly.setAttribute("points", pts);
    poly.setAttribute("fill", "none");
    poly.setAttribute("stroke", "#d8d8ce");
    poly.setAttribute("stroke-width", "1");
    svg.append(poly);
  }

  RADAR_AXES.forEach(([, label], i) => {
    const a = angleOf(i);
    const line = document.createElementNS(NS, "line");
    line.setAttribute("x1", cx);
    line.setAttribute("y1", cy);
    line.setAttribute("x2", (cx + Math.cos(a) * R).toFixed(1));
    line.setAttribute("y2", (cy + Math.sin(a) * R).toFixed(1));
    line.setAttribute("stroke", "#e3e2d9");
    svg.append(line);

    const txt = document.createElementNS(NS, "text");
    const lx = cx + Math.cos(a) * (R + 22);
    const ly = cy + Math.sin(a) * (R + 18);
    txt.setAttribute("x", lx.toFixed(1));
    txt.setAttribute("y", ly.toFixed(1));
    txt.setAttribute("text-anchor", "middle");
    txt.setAttribute("dominant-baseline", "middle");
    txt.setAttribute("font-size", "11");
    txt.setAttribute("fill", "#4c5451");
    txt.textContent = label;
    svg.append(txt);
  });

  seriesKeys.forEach((key, sIdx) => {
    const color = colorForKey(key, sIdx, data.colors);
    const vals = radarMap[key];
    const poly = document.createElementNS(NS, "polygon");
    const pts = RADAR_AXES.map(([axis], i) => {
      const a = angleOf(i);
      const frac = Math.max(0, Math.min(1, (vals[axis] || 0) / 100));
      return `${(cx + Math.cos(a) * R * frac).toFixed(1)},${(cy + Math.sin(a) * R * frac).toFixed(1)}`;
    }).join(" ");
    poly.setAttribute("points", pts);
    poly.setAttribute("fill", color);
    poly.setAttribute("fill-opacity", sIdx === 0 ? "0.24" : "0.14");
    poly.setAttribute("stroke", color);
    poly.setAttribute("stroke-width", "2.2");
    svg.append(poly);

    const item = el("span", "", "legend-item");
    item.append(teamDot(color), el("span", key));
    legend.append(item);
  });

  wrap.append(svg);

  const mainRow = lb.find(r => r.key === seriesKeys[0]);
  const cmpRow = seriesKeys[1] ? lb.find(r => r.key === seriesKeys[1]) : null;
  if (mainRow && cmpRow) {
    const table = el("table", "", "compare-table");
    const thead = document.createElement("thead");
    const hr = document.createElement("tr");
    hr.append(el("th", "行为指标"), el("th", mainRow.key), el("th", cmpRow.key), el("th", "差值"));
    thead.append(hr);
    const tbody = document.createElement("tbody");
    const specs = [
      ["平均移速", r => r.avg_speed, " u/s", 1, true],
      ["倒车拉扯", r => r.reverse_pct, "%", 1, true],
      ["平均弹药", r => r.avg_ammo, "/8", 2, true],
      ["空弹率", r => r.zero_ammo_pct, "%", 1, false],
      ["死胡同占比", r => r.dead_end_pct, "%", 1, false],
      ["场均拾箱", r => r.stat_rounds ? r.boxes_picked / r.stat_rounds : null, "", 2, true],
    ];
    for (const [label, getter, unit, dec, higherBetter] of specs) {
      const a = getter(mainRow), b = getter(cmpRow);
      const tr = document.createElement("tr");
      let diffNode = el("span", "—", "muted");
      if (a !== null && a !== undefined && b !== null && b !== undefined) {
        const d = a - b;
        const sign = d > 0 ? "+" : "";
        const good = higherBetter ? d > 0.05 : d < -0.05;
        const bad = higherBetter ? d < -0.05 : d > 0.05;
        diffNode = el("span", `${sign}${d.toFixed(dec)}${unit}`,
          good ? "delta-tag delta-down" : bad ? "delta-tag delta-up" : "muted");
      }
      const diffTd = document.createElement("td");
      diffTd.append(diffNode);
      tr.append(
        el("td", label),
        el("td", a !== null && a !== undefined ? `${a.toFixed(dec)}${unit}` : "—"),
        el("td", b !== null && b !== undefined ? `${b.toFixed(dec)}${unit}` : "—"),
        diffTd,
      );
      tbody.append(tr);
    }
    table.append(thead, tbody);
    styleBox.append(table);
  } else if (mainRow) {
    styleBox.append(el(
      "p",
      `${mainRow.key}：均速 ${fmtOpt(mainRow.avg_speed, " u/s")} · 倒车率 ${fmtOpt(mainRow.reverse_pct, "%")} · `
      + `均弹药 ${fmtOpt(mainRow.avg_ammo, "/8")} · 空弹率 ${fmtOpt(mainRow.zero_ammo_pct, "%")} · `
      + `死胡同占比 ${fmtOpt(mainRow.dead_end_pct, "%")} · 均持道具 ${fmtOpt(mainRow.item_hold_avg_s, "s")}`,
      "hint",
    ));
  }
}

function renderPowerupROI(target) {
  const roi = (data.powerup_roi || {})[target];
  const tbody = document.querySelector("#roi-body");
  const compare = document.querySelector("#box-win-compare");
  tbody.replaceChildren();
  const hasAny = roi && Object.values(roi.items || {}).some(x => x.picked > 0 || x.used > 0 || x.kills > 0 || x.blocks > 0);
  document.querySelector("#roi-table").hidden = !hasAny;
  document.querySelector("#roi-empty").hidden = hasAny;

  if (roi && (roi.with_box_rounds > 0 || roi.no_box_rounds > 0)) {
    compare.textContent =
      `捡箱局胜率 ${fmtOpt(roi.with_box_win_rate, "%")} (${roi.with_box_rounds} 局) vs 未捡箱局 ${fmtOpt(roi.no_box_win_rate, "%")} (${roi.no_box_rounds} 局)`;
  } else {
    compare.textContent = "";
  }
  if (!hasAny) return;

  for (const kind of ["laser", "shield", "burst", "guided"]) {
    const slot = roi.items[kind] || {picked: 0, used: 0, kills: 0, blocks: 0};
    const effText = kind === "shield" ? `${slot.blocks} 次挡伤` : `${slot.kills} 击杀`;
    const tr = document.createElement("tr");
    tr.append(
      el("td", ITEM_NAMES[kind] || kind),
      el("td", String(slot.picked)),
      el("td", String(slot.used)),
      el("td", fmtOpt(slot.use_rate_pct, "%")),
      el("td", effText),
      el("td", fmtOpt(slot.effect_rate_pct, "%")),
    );
    tbody.append(tr);
  }
}

function renderMatrixAndWeapons() {
  const lb = data.leaderboard || [];
  const keys = lb.map(r => r.key);
  const matrixWrap = document.querySelector("#matrix-wrap");
  matrixWrap.replaceChildren();
  const hasMatrix = Object.keys(data.matrix || {}).length > 0 && keys.length > 0;
  document.querySelector("#matrix-empty").hidden = hasMatrix;

  if (hasMatrix) {
    const table = el("table", "", "matrix-table");
    const thead = document.createElement("thead");
    const hrow = document.createElement("tr");
    hrow.append(el("th", "击杀方 \\ 阵亡方"));
    for (const k of keys) hrow.append(el("th", k));
    thead.append(hrow);
    const tbody = document.createElement("tbody");
    for (const killer of keys) {
      const tr = document.createElement("tr");
      tr.append(el("th", killer));
      for (const victim of keys) {
        if (killer === victim) {
          tr.append(el("td", "—", "matrix-diag"));
          continue;
        }
        const cell = data.matrix[killer]?.[victim];
        const rev = data.matrix[victim]?.[killer]?.total || 0;
        if (!cell || !cell.total) {
          tr.append(el("td", "0", "muted"));
        } else {
          const td = el("td", String(cell.total), cell.total > rev ? "matrix-hit" : "");
          const parts = Object.entries(cell)
            .filter(([w]) => w !== "total")
            .map(([w, n]) => `${data.labels.weapon[w] || w}: ${n}`);
          td.title = `${killer} → ${victim}：${cell.total} 次（对方反杀 ${rev} 次 · ${parts.join("，")}）`;
          tr.append(td);
        }
      }
      tbody.append(tr);
    }
    table.append(thead, tbody);
    matrixWrap.append(table);
  }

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
    tr.append(
      el("td", k),
      el("td", String(total)),
      el("td", String(bullet)),
      el("td", String(bank)),
      el("td", String(laser)),
      el("td", String(frag)),
      el("td", String(guided)),
    );
    wBody.append(tr);
  }
}

function renderLatency() {
  const rows = (data.latency || []).filter(r => r.decisions > 0 || r.forfeits > 0 || r.timeouts > 0);
  const tbody = document.querySelector("#latency-body");
  tbody.replaceChildren();
  document.querySelector("#latency-table").hidden = rows.length === 0;
  document.querySelector("#latency-empty").hidden = rows.length !== 0;

  rows.forEach((r, idx) => {
    const tr = document.createElement("tr");
    const nameTd = document.createElement("td");
    nameTd.append(teamDot(r.color || colorForKey(r.key, idx, data.colors)), el("strong", r.name));
    if (r.sha8) nameTd.append(" ", el("span", r.sha8, "ver-tag"));

    const avgTd = document.createElement("td");
    if (r.avg_ms !== null) {
      const aCls = r.avg_ms >= 25 ? "pill pill-danger" : r.avg_ms >= 15 ? "pill pill-warn" : "pill pill-win";
      avgTd.append(el("span", `${r.avg_ms} ms`, aCls));
    } else {
      avgTd.textContent = "—";
    }

    const maxTd = document.createElement("td");
    if (r.max_ms !== null) {
      const cls = r.max_ms >= 35 ? "pill pill-danger" : r.max_ms >= 20 ? "pill pill-warn" : "pill pill-win";
      maxTd.append(el("span", `${r.max_ms} ms`, cls));
    } else {
      maxTd.textContent = "—";
    }

    tr.append(
      nameTd,
      el("td", String(r.decisions)),
      avgTd,
      el("td", fmtOpt(r.p95_ms, " ms")),
      maxTd,
      el("td", String(r.timeouts)),
      el("td", String(r.forfeits)),
    );
    tbody.append(tr);
  });
}

function renderTargetSections() {
  const target = diagTarget.value || "__ALL__";
  renderCausesAndTerrain(target);
  renderHeatmap(target);
  renderRadar(target, diagCompare.value);
  renderPowerupROI(target);
}

function renderAll(preferredTarget) {
  const ov = data.overview;
  document.querySelector("#diag-overview").textContent =
    `${ov.series_count} 场 · ${ov.round_count} 局 · ${ov.elimination_count} 条阵亡归因`;
  syncFilterNavLinks({
    ruleset: filterRuleset.value,
    mode: filterMode.value,
    group_by: filterGroup.value,
  });
  populateTargets(preferredTarget);
  renderTargetSections();
  renderMatrixAndWeapons();
  renderLatency();
}

async function reload() {
  drill = null;
  const qs = new URLSearchParams();
  if (filterRuleset.value) qs.set("ruleset", filterRuleset.value);
  if (filterMode.value) qs.set("mode", filterMode.value);
  qs.set("group_by", filterGroup.value);
  if (diagTarget.value && diagTarget.value !== "__ALL__") qs.set("target", diagTarget.value);
  history.replaceState(null, "", "/diagnostics" + (qs.toString() ? "?" + qs.toString() : ""));
  try {
    const res = await fetch("/api/analytics?" + qs.toString());
    if (!res.ok) return;
    data = await res.json();
    renderAll();
  } catch {
    // Keep current view if request fails.
  }
}

populateRulesets(data.filters.rulesets || [], data.filters.ruleset);
filterMode.value = data.filters.mode || "";
filterGroup.value = data.filters.group_by || "model";
renderAll(initial.target || "__ALL__");

filterRuleset.onchange = reload;
filterMode.onchange = reload;
filterGroup.onchange = reload;
diagTarget.onchange = () => { drill = null; renderTargetSections(); };
diagCompare.onchange = renderTargetSections;
hmToggle.onchange = () => renderHeatmap(diagTarget.value || "__ALL__");
drillClearBtn.onclick = () => { drill = null; renderTargetSections(); };
