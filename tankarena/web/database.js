const initial = JSON.parse(document.querySelector("#initial").textContent);
const series = initial.series || [];
let data = initial.analytics;

const archive = document.querySelector("#archive");
const format = new Intl.DateTimeFormat("zh-CN", {dateStyle:"medium", timeStyle:"short"});
const completed = series.reduce((total, match) => total + match.completed_rounds, 0);
document.querySelector("#archive-summary").textContent = series.length + " 场比赛 · " + completed + " 局已完成";
document.querySelector("#archive-empty").hidden = series.length !== 0;
document.querySelector("#archive-table").hidden = series.length === 0;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

// Render series archive table
for (const match of series) {
  const row = document.createElement("tr");
  const mode = match.practice ? "道具练习" : match.mode === "human" ? "人机对战" : "全 AI 对战";
  row.append(
    el("td", format.format(new Date(match.started_at))),
    el("td", match.player ? mode + " · " + match.player : mode),
    el("td", match.ruleset ? "v" + match.ruleset : "—"),
  );
  const verCell = document.createElement("td");
  const versions = match.versions || [];
  if (versions.length) {
    const wrap = el("div", "", "ver-list");
    for (const v of versions) {
      wrap.append(el("span", v.sha8 ? v.name + "@" + v.sha8 : v.name, "ver-tag"));
    }
    verCell.append(wrap);
  } else {
    verCell.textContent = "—";
  }
  row.append(
    verCell,
    el("td", String(match.completed_rounds)),
    el("td", match.settled_at ? "已结算" : "未结算"),
  );
  const linkCell = document.createElement("td");
  const link = el("a", match.settled_at ? "查看结果" : "打开比赛");
  link.href = (match.settled_at ? "/results?id=" : "/battle?id=") + encodeURIComponent(match.id);
  linkCell.append(link);
  row.append(linkCell);
  archive.append(row);
}

const filterRuleset = document.querySelector("#filter-ruleset");
const filterMode = document.querySelector("#filter-mode");
const filterGroup = document.querySelector("#filter-group");
const diagTarget = document.querySelector("#diag-target");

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

function fmtOpt(val, suffix = "") {
  return val === null || val === undefined ? "—" : String(val) + suffix;
}

function renderBars(container, counts, labelMap) {
  container.replaceChildren();
  const entries = Object.entries(counts || {}).sort((a, b) => b[1] - a[1]);
  const total = entries.reduce((sum, [, c]) => sum + c, 0);
  if (!total) {
    container.append(el("p", "暂无记录", "hint"));
    return;
  }
  for (const [key, count] of entries) {
    const pct = ((100 * count) / total).toFixed(1);
    const row = el("div", "", "bar-row");
    const head = el("div", "", "bar-head");
    head.append(el("span", labelMap[key] || key), el("span", `${count} 次 (${pct}%)`, "muted"));
    const track = el("div", "", "bar-track");
    const fill = el("div", "", "bar-fill");
    fill.style.width = `${pct}%`;
    track.append(fill);
    row.append(head, track);
    container.append(row);
  }
}

function renderDiagnostics() {
  const target = diagTarget.value || "__ALL__";
  const hasElims = data.overview.elimination_count > 0;
  document.querySelector("#diag-grid").hidden = !hasElims;
  document.querySelector("#diag-empty").hidden = hasElims;
  if (!hasElims) return;
  renderBars(document.querySelector("#cause-bars"), data.causes[target], data.labels.cause);
  renderBars(document.querySelector("#terrain-bars"), data.terrains[target], data.labels.terrain);
}

function renderAnalytics() {
  const ov = data.overview;
  document.querySelector("#analytics-overview").textContent =
    `${ov.series_count} 场 · ${ov.round_count} 局 · ${ov.elimination_count} 条阵亡归因`;

  // 1. Leaderboard
  const lb = data.leaderboard || [];
  const lbBody = document.querySelector("#leaderboard-body");
  lbBody.replaceChildren();
  document.querySelector("#leaderboard-table").hidden = lb.length === 0;
  document.querySelector("#leaderboard-empty").hidden = lb.length !== 0;
  for (const r of lb) {
    const tr = document.createElement("tr");
    const nameCell = document.createElement("td");
    nameCell.append(el("strong", r.name));
    if (r.sha8) {
      nameCell.append(" ", el("span", r.sha8, "ver-tag"));
    } else if (r.version_count > 1) {
      nameCell.append(" ", el("span", `${r.version_count} 版`, "ver-tag"));
    }
    tr.append(
      nameCell,
      el("td", String(r.rounds)),
      el("td", r.win_rate.toFixed(1) + "%"),
      el("td", String(r.wins)),
      el("td", String(r.kills)),
      el("td", String(r.deaths)),
      el("td", r.kd.toFixed(2)),
      el("td", fmtOpt(r.self_kills)),
      el("td", fmtOpt(r.avg_survival_s, "s")),
      el("td", fmtOpt(r.avg_ammo, "/8")),
      el("td", fmtOpt(r.zero_ammo_pct, "%")),
      el("td", fmtOpt(r.dead_end_pct, "%")),
      el("td", fmtOpt(r.boxes_picked)),
    );
    lbBody.append(tr);
  }

  // 2. Diagnostics selector + bars
  const prevTarget = diagTarget.value;
  diagTarget.replaceChildren();
  const allOpt = el("option", "全部坦克");
  allOpt.value = "__ALL__";
  diagTarget.append(allOpt);
  for (const r of lb) {
    const opt = el("option", r.sha8 ? `${r.name}@${r.sha8}` : r.name);
    opt.value = r.key;
    diagTarget.append(opt);
  }
  diagTarget.value = [...diagTarget.options].some(o => o.value === prevTarget) ? prevTarget : "__ALL__";
  renderDiagnostics();

  // 3. Matchup matrix
  const matrixWrap = document.querySelector("#matrix-wrap");
  matrixWrap.replaceChildren();
  const keys = lb.map(r => r.key);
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
        const cellData = data.matrix[killer]?.[victim];
        if (!cellData || !cellData.total) {
          tr.append(el("td", "0", "muted"));
        } else {
          const td = el("td", String(cellData.total), "matrix-hit");
          const parts = Object.entries(cellData)
            .filter(([w]) => w !== "total")
            .map(([w, n]) => `${data.labels.weapon[w] || w}: ${n}`);
          td.title = `${killer} → ${victim} (${parts.join("，")})`;
          tr.append(td);
        }
      }
      tbody.append(tr);
    }
    table.append(thead, tbody);
    matrixWrap.append(table);
  }

  // 4. Weapon kill breakdown
  const wBody = document.querySelector("#weapon-body");
  wBody.replaceChildren();
  const weaponRows = keys.filter(k => data.weapons[k]);
  document.querySelector("#weapon-table").hidden = weaponRows.length === 0;
  document.querySelector("#weapon-empty").hidden = weaponRows.length !== 0;
  for (const k of weaponRows) {
    const w = data.weapons[k];
    const bullet = w.bullet || 0;
    const laser = w.laser || 0;
    const frag = (w.frag || 0) + (w.burst || 0);
    const guided = w.guided || 0;
    const total = bullet + laser + frag + guided;
    const tr = document.createElement("tr");
    tr.append(
      el("td", k),
      el("td", String(total)),
      el("td", String(bullet)),
      el("td", String(laser)),
      el("td", String(frag)),
      el("td", String(guided)),
    );
    wBody.append(tr);
  }
}

async function reloadAnalytics() {
  const qs = new URLSearchParams();
  if (filterRuleset.value) qs.set("ruleset", filterRuleset.value);
  if (filterMode.value) qs.set("mode", filterMode.value);
  qs.set("group_by", filterGroup.value);
  try {
    const res = await fetch("/api/analytics?" + qs.toString());
    if (!res.ok) return;
    data = await res.json();
    renderAnalytics();
  } catch {
    // Keep current view if request fails.
  }
}

populateRulesets(data.filters.rulesets || [], data.filters.ruleset);
filterMode.value = data.filters.mode || "";
filterGroup.value = data.filters.group_by || "model";
renderAnalytics();

filterRuleset.onchange = reloadAnalytics;
filterMode.onchange = reloadAnalytics;
filterGroup.onchange = reloadAnalytics;
diagTarget.onchange = renderDiagnostics;
