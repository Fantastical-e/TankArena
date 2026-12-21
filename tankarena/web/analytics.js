import {
  initialState, inLab, dataUrl,
  REASONS, analyticsQuery, colorForKey, distinguishVersions, el, fmtBytes, fmtDate, fmtDuration,
  modeLabel, saveCohortState, setupAnalyticsFilters, teamDot,
} from "/shared.js";
import {format, fraction, metric, personalViews, teamViews} from "/rank_metrics.js";
import {setupRatingChart} from "/rating_chart.js";

const $ = selector => document.querySelector(selector);
const initial = initialState();
const data = initial.analytics;
distinguishVersions(data);
const {filters, overview, standings, team_analytics: team} = data;
const views = team ? teamViews : personalViews;
const games = (team || standings).recent;
const rows = team ? team.models.map(r => ({
  ...r, name: r.model, key: r.model, rounds: r.team_rounds, wins: r.team_wins,
  win_rate: 100 * r.team_wins / r.team_rounds,
  friendly_fire_pct: r.enemy_kills + r.friendly_kills ? r.friendly_fire_pct : null,
})) : data.leaderboard.map(r => ({
  ...r, ...data.powerup_roi[r.key],
  win_rate: 100 * r.wins / r.rounds,
  kills_avg: r.kills / r.rounds,
  streak: standings.best_streak[r.key] ?? 0,
  boxes_avg: r.stat_rounds ? r.boxes_picked / r.stat_rounds : null,
  multi_kill_rounds: r.first_eligible ? r.multi_kill_rounds : null,
  timeouts: r.decisions || r.timeouts ? r.timeouts : null,
}));
rows.sort((a, b) => b.win_rate - a.win_rate || b.wins - a.wins || a.key.localeCompare(b.key));
const byKey = new Map(rows.map(r => [r.key, r]));
const versionFilter = $("#version-filter");
const displayedRows = () => versionFilter.value ? rows.filter(r => r.name === versionFilter.value) : rows;
let view = "战绩";
let sortKey = "win_rate";
let direction = -1;

function link(text, href, cls = "table-link") {
  const a = el("a", text, cls);
  a.href = dataUrl(href);
  return a;
}

function button(label, action, cls = "") {
  const btn = el("button", label, cls);
  btn.type = "button";
  btn.onclick = action;
  return btn;
}

function diagnosticUrl(target, compare) {
  const qs = analyticsQuery(filters);
  qs.set("target", target);
  if (compare) qs.set("compare", compare);
  return "/diagnostics?" + qs;
}

function showDetail(title, ...children) {
  const dialog = $("#inspector");
  $("#dialog-title").textContent = title;
  $("#dialog-content").replaceChildren(...children);
  dialog.showModal();
  dialog.scrollTop = 0;
}
$("#inspector").onclick = event => {
  const dialog = event.currentTarget;
  if (event.target !== dialog) return;
  const rect = dialog.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) {
    dialog.close();
  }
};

function fact(label, value) {
  const line = el("div", "", "fact");
  line.append(el("span", label), el("strong", value));
  return line;
}

function gameLink(game) {
  const id = encodeURIComponent(game.sid);
  return game.has_replay
    ? link("▶ 播放回放", `/replay?id=${id}&round=${game.number}`)
    : link("查看复盘 →", "/results?id=" + id);
}

function winner(game) {
  if (team) return game[game.winner] || null;
  return game.entries.find(e => e.score)?.key || null;
}

function showRound(game) {
  const body = el("div");
  body.append(el("p", `${fmtDate(game.completed_at)} · v${game.ruleset} · ${game.duration} 秒 · ${REASONS[game.reason] || game.reason}`, "muted"));
  if (team) {
    for (const side of ["red", "blue"]) {
      const label = side === "red" ? "红方" : "蓝方";
      body.append(fact(`${label}  ${game[side]} × ${game[side + "_count"]}`,
        !game.winner ? "平局" : game.winner === side ? "获胜" : "落败"));
    }
  } else {
    const entries = [...game.entries].sort((a, b) => (a.rank ?? 99) - (b.rank ?? 99));
    for (const e of entries) {
      body.append(fact(`${e.rank ? "#" + e.rank : "—"}   ${e.key}`, `${e.kills} 击杀  ·  ${e.score} 分`));
    }
  }
  const actions = el("div", "", "dialog-actions");
  if (game.has_replay) actions.append(gameLink(game));
  actions.append(link("整场复盘 →", "/results?id=" + encodeURIComponent(game.sid), "button primary"));
  showDetail(`单局战报 · 本场第 ${game.number} 局`, body, actions);
}

function renderBanner() {
  $("#banner").hidden = false;
  const top = rows[0];
  const leaders = rows.filter(r => r.win_rate === top.win_rate);
  const tied = leaders.length > 1;
  $("#leader-title").textContent = (team ? "阵营" : top.sha8 ? "全榜" : "个人") + (tied ? "胜率并列第一" : "胜率第一");
  $("#leader-name").textContent = !top.wins ? "暂无胜者" : leaders.length > 2
    ? `${leaders.length} 位选手` : leaders.map(r => r.name).join(" · ");
  if (top.sha8 && !tied) $("#leader-name").append(el("small", "@" + top.sha8));
  $("#leader-rate").textContent = format(top, "win_rate");
  $("#leader-score").textContent = tied ? "最高胜率" : `${top.rounds} 局  /  ${top.wins} 胜`;
  $("#run-label").textContent = `近 ${games.length} 局胜者`;
  const counts = new Map();
  for (const [i, game] of games.entries()) {
    const key = winner(game);
    const title = `第 ${overview.round_count - games.length + i + 1} 局 · ${key || "无人得分"} · ${game.duration} 秒`;
    const tile = button("", () => showRound(game), "game-tile");
    tile.title = title;
    tile.setAttribute("aria-label", title);
    tile.style.setProperty("--model", byKey.get(key)?.color || "#8b9793");
    const version = inLab && key && key.match(/[-@]([a-f0-9]{8})$/i);
    tile.textContent = key ? (version ? version[1] : key).slice(0, 2).toUpperCase() : "–";
    $("#recent-strip").append(tile);
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  for (const [key, count] of [...counts].sort((a, b) => b[1] - a[1])) {
    const badge = el("span");
    badge.append(teamDot(byKey.get(key)?.color || "#8b9793"), `${key || "平局"} ${count}`);
    $("#run-legend").append(badge);
  }
}

function renderGuide() {
  const body = el("div", "", "guide");
  for (const key of views[view]) {
    const {label, explanation} = metric(key);
    body.append(el("h3", label), el("p", explanation));
  }
  body.append(el("p", "相同数值并列。缺少记录或没有符合条件的对局时显示「—」，排序时排在末尾。", "muted"));
  showDetail(`${view} · 指标说明`, body);
}

function modelDetails(row) {
  const body = el("div");
  if (!team) {
    const [low, high] = interval(row);
    const profile = analyticsQuery(filters);
    profile.set("target", row.key);
    const profileBtn = link("选手档案 →", "/profile?" + profile, "button primary");
    profileBtn.onclick = () => saveCohortState(filters, {target: row.key});
    body.append(profileBtn);
    if (row.tags.length) body.append(el("p", row.tags.join(" · "), "hint"));
    body.append(el("p", `${row.rounds} 局 · ${row.wins} 胜 · 胜率 ${format(row, "win_rate")} · 95% 区间 ${low.toFixed(1)}%–${high.toFixed(1)}%`, "summary-line"));
    body.append(el("p", `最近出场 ${fmtDate(row.last_played)} · ${row.stat_rounds} 局有详细记录`, "muted"));
    if (!row.sha8 && row.versions.length) body.append(el("p", "策略指纹 " + row.versions.join(" / "), "muted"));
  }
  for (const [name, keys] of Object.entries(views)) {
    const section = el("details", "", "metric-section");
    section.open = name === view;
    section.append(el("summary", name));
    for (const key of keys) {
      const parts = fraction(row, key);
      const suffix = parts && row[key] != null ? `  (${parts.join(" / ")})` : "";
      section.append(fact(metric(key).label, format(row, key) + suffix));
    }
    if (!team && name === "进攻") section.append(fact("死亡", row.deaths), fact("发射总数", row.shots_fired ?? "—"));
    body.append(section);
  }
  const causes = Object.entries(data.causes[row.key] || {}).sort((a, b) => b[1] - a[1]);
  if (causes.length) {
    const cause = el("details", "", "metric-section");
    cause.append(el("summary", "阵亡原因"));
    for (const [key, count] of causes) cause.append(fact(data.labels.cause[key] || key, `${count} 次`));
    body.append(cause);
  }
  const diagBtn = link("查看战术诊断与回放 →", diagnosticUrl(row.key), "button primary");
  diagBtn.onclick = () => saveCohortState(filters, {target: row.key});
  body.append(diagBtn);
  showDetail(row.key + " · 战绩详情", body);
}

function renderBoard() {
  $("#leaderboard-block").hidden = false;
  $("#lb-heading").textContent = team ? "阵营排行" : "个人排行";
  const tabs = $("#rank-views");
  tabs.replaceChildren();
  for (const name of Object.keys(views)) {
    const btn = button(name, () => {
      view = name;
      sortKey = views[view][0];
      direction = metric(sortKey).low ? 1 : -1;
      renderBoard();
      tabs.querySelector('[aria-pressed="true"]').focus({preventScroll: true});
    });
    btn.setAttribute("aria-pressed", String(view === name));
    tabs.append(btn);
  }
  const columns = views[view];
  const head = el("tr");
  head.append(el("th", "排名"), el("th", "模型"));
  for (const key of columns) {
    const th = el("th");
    const selected = key === sortKey;
    const spec = metric(key);
    const btn = button(spec.label, () => {
      direction = sortKey === key ? -direction : spec.low ? 1 : -1;
      sortKey = key;
      renderBoard();
      $("#leaderboard-head [aria-sort] button").focus({preventScroll: true});
    });
    btn.title = spec.explanation;
    if (selected) th.setAttribute("aria-sort", direction > 0 ? "ascending" : "descending");
    th.append(btn);
    head.append(th);
  }
  head.append(el("th", "详情"));
  $("#leaderboard-head").replaceChildren(head);

  const sorted = [...displayedRows()].sort((a, b) => {
    if (a[sortKey] == null || b[sortKey] == null) return (a[sortKey] == null) - (b[sortKey] == null);
    return (a[sortKey] - b[sortKey]) * direction;
  });
  const tbody = $("#leaderboard-body");
  $("#rank-scroll").scrollTop = 0;
  tbody.replaceChildren();
  let rank = 1;
  const max = Math.max(1, ...rows.map(r => r[columns[0]] || 0));
  sorted.forEach((r, i) => {
    if (i && sorted[i - 1][sortKey] !== r[sortKey]) rank = i + 1;
    const tr = el("tr");
    const pos = el("td");
    const ranked = r[sortKey] != null;
    pos.append(el("span", ranked ? rank : "—", "position" + (rank === 1 && ranked ? " first" : "")));
    const name = el("td");
    const open = () => modelDetails(r);
    const model = button("", open, "model-button");
    model.append(teamDot(r.color), r.name);
    if (r.sha8) {
      model.append(el("small", r.sha8));
      model.title = "最近出场 " + fmtDate(r.last_played);
    }
    name.append(model);
    tr.append(pos, name);
    for (const key of columns) {
      const cell = el("td");
      const label = el("span", format(r, key));
      if (key === columns[0] && r[key] != null) {
        const meter = el("span", "", "meter");
        const fill = el("i");
        fill.style.width = (100 * r[key] / (metric(key).unit === "%" ? 100 : max)) + "%";
        fill.style.background = r.color;
        meter.append(fill);
        const wrap = el("div", "", "score-cell");
        wrap.append(meter, label);
        cell.append(wrap);
      } else {
        cell.append(label);
      }
      const parts = fraction(r, key);
      if (parts && r[key] != null && key !== "kd") cell.append(el("small", parts.join("/")));
      if (key === "wins") cell.append(el("small", "/ " + r.rounds + " 局", "compact-rounds"));
      if (key === "elo") label.prepend(el("span", r.tier, "tier-badge tier-" + r.tier.toLowerCase().replace("+", "plus")));
      tr.append(cell);
    }
    const more = el("td");
    const btn = button("›", open, "row-action");
    btn.setAttribute("aria-label", `查看 ${r.key} 详情`);
    more.append(btn);
    tr.append(more);
    tr.onclick = event => { if (!event.target.closest("button")) open(); };
    tbody.append(tr);
  });
  const notes = {
    "战绩": team ? "按阵营计胜，每支队伍每局计一次。点击选手查看配合表现。" : "每胜一局得 1 分。点击表头排序，点击选手查看明细。",
    "弹药": "普通弹单独统计。命中含护盾拦截，每杀耗弹仅计普通弹击杀。满仓和命中需要新版记录。",
    "收官": "同一步全灭不算进入缓冲。阵亡后击杀不含同一步互换。",
    "恢复": "仅统计有待机记录的新局。恢复用时为游戏时间，最高 P99 取单局最大值。",
    "进攻": "场均击杀按全部出场计算，首杀与多杀只统计有明细的比赛。",
    "生存": "小字为达成次数 / 有效局数。残局仅统计前二明确且未超时的多人局。",
    "道具": "拾箱与未拾箱胜率仅比较启用道具的记录。首箱率按首箱出现时仍在场的局数计算。",
    "性能": "耗时越低，决策越快。设备负载会影响耗时。",
    "评分": "OpenSkill 按名次更新。预计夺冠率与实际胜率分开统计。",
    "配合": "误杀占比为误杀队友次数占敌我击杀总数的比例，越低越好。",
  };
  $("#rank-note").textContent = versionFilter.value ? "仅展示所选模型的版本，统计样本不变。" : notes[view];
  $("#show-guide").onclick = renderGuide;
}

function setupComparison() {
  const a = $("#compare-a"), b = $("#compare-b");
  const range = $("#compare-view");
  if (rows.length < 2) {
    a.closest("section").hidden = true;
    return;
  }
  for (const row of rows) {
    for (const select of [a, b]) select.add(new Option(row.key, row.key));
  }
  b.value = rows.slice(1).find(r => standings.pairs[a.value]?.[r.key])?.key || rows[1].key;
  function draw() {
    const left = byKey.get(a.value), right = byKey.get(b.value);
    a.style.setProperty("--model", left.color);
    b.style.setProperty("--model", right.color);
    const wrap = $("#comparison");
    wrap.replaceChildren();
    const pair = standings.pairs[a.value]?.[b.value];
    const reverse = standings.pairs[b.value]?.[a.value];
    $("#diag-compare-link").href = diagnosticUrl(a.value, b.value);
    $("#comparison-note").textContent = "";
    function bar(name, leftCount, rightCount, note, key) {
      const line = el("div", "", "pair-metric");
      const labels = el("div", "", "pair-labels");
      labels.append(el("strong", key ? format(left, key) : leftCount ?? "—"), el("span", name),
        el("strong", key ? format(right, key) : rightCount ?? "—"));
      const track = el("div", "", "pair-track");
      const total = leftCount == null || rightCount == null ? 0 : leftCount + rightCount;
      for (const [count, row] of [[leftCount, left], [rightCount, right]]) {
        const fill = el("i");
        fill.style.background = row.color;
        fill.style.width = (total ? 100 * count / total : 0) + "%";
        track.append(fill);
      }
      if (note) labels.querySelector("span").append(el("small", note));
      line.append(labels, track);
      wrap.append(line);
    }
    if (range.value === "total") {
      for (const key of ["win_rate", "top2_rate", "kills_avg", "latency_avg_ms"]) {
        bar(metric(key).label, left[key], right[key], "", key);
      }
      $("#comparison-note").textContent = `左 ${left.rounds} 局 · 右 ${right.rounds} 局。规则和对手可能不同。`;
      return;
    }
    if (!pair) {
      wrap.append(el("p", "这两位选手没有同场记录。可切换到各自战绩查看表现。", "muted"));
      return;
    }
    bar("同场夺冠", pair.wins, reverse.wins, `共 ${pair.rounds} 局`);
    bar("名次领先", pair.ranked ? pair.ahead : null, pair.ranked ? reverse.ahead : null,
      pair.ranked ? `${pair.ranked} 局 · 并列 ${pair.ties}` : "无名次");
    bar("同进前二后获胜", pair.finals ? pair.final_wins : null, pair.finals ? reverse.final_wins : null,
      `${pair.finals} 局`);
    const ab = data.matrix[a.value]?.[b.value]?.total || 0;
    const ba = data.matrix[b.value]?.[a.value]?.total || 0;
    const recorded = pair.tracked || ab || ba;
    bar("直接淘汰对方", recorded ? ab : null, recorded ? ba : null, ab + ba ? "左侧占 " + (100 * ab / (ab + ba)).toFixed(1) + "%" : "");
    $("#comparison-note").textContent = `条长只比较两人的次数。${pair.tracked} 局有详细记录。`;
  }
  let previous = [a.value, b.value];
  function update() {
    if (a.value === b.value) [a.value, b.value] = [previous[1], previous[0]];
    previous = [a.value, b.value];
    draw();
  }
  a.onchange = b.onchange = range.onchange = update;
  $("#swap").onclick = () => {
    [a.value, b.value] = [b.value, a.value];
    update();
  };
  versionFilter.onchange = () => {
    const visible = [...displayedRows()].sort((x, y) => y.last_played.localeCompare(x.last_played));
    a.value = visible[0].key;
    b.value = visible[1]?.key || rows.find(r => r.key !== a.value).key;
    range.value = standings.pairs[a.value]?.[b.value] ? "common" : "total";
    update();
  };
  update();
}

// Wilson score interval for the observed share of rounds won.
function interval(row) {
  const n = row.rounds, p = row.wins / n, z = 1.96;
  const center = p + z * z / (2 * n);
  const radius = z * Math.sqrt(p * (1 - p) / n + z * z / (4 * n * n));
  return [center - radius, center + radius].map(v => Math.max(0, Math.min(100, v * 100 / (1 + z * z / n))));
}

function renderDistribution() {
  const view = $("#split-view").value;
  $("#distribution-title").textContent = {place: "名次分布", box: "拾箱与胜率", interval: "胜率稳定性"}[view];
  const legend = $("#distribution-legend");
  const chart = $("#distribution");
  legend.replaceChildren();
  chart.replaceChildren();
  const palette = ["#176451", "#55a68a", "#a9cfb8", "#eed6a3", "#df986a", "#ae6453"];
  const ranks = Object.values(standings.placements).flatMap(p => Object.keys(p).map(Number));
  const maxRank = Math.max(0, ...ranks);
  function key(color, text) {
    const item = el("span");
    item.append(teamDot(color), text);
    legend.append(item);
  }
  if (view === "place") {
    for (let i = 0; i < maxRank; i++) key(palette[i], `第 ${i + 1} 名`);
  } else if (view === "box") {
    key("#176451", "拾箱胜率");
    key("#c77b3e", "未拾箱胜率");
  } else {
    legend.append("0%", "50%", "100%");
  }
  legend.classList.toggle("axis", view === "interval");
  for (const row of displayedRows()) {
    const line = el("div", "", "distribution-row");
    const name = button(row.name, () => modelDetails(row), "dist-name");
    if (row.sha8) name.append(el("small", row.sha8));
    const track = el("div", "", "dist-track " + view);
    const caption = el("span", "", "dist-caption");
    if (view === "place") {
      const counts = standings.placements[row.key] || {};
      const total = Object.values(counts).reduce((a, b) => a + b, 0);
      const desc = [];
      for (let rank = 1; rank <= maxRank; rank++) {
        const n = counts[rank];
        if (!n) continue;
        const part = el("span", n / total >= 0.095 ? n : "");
        part.style.width = 100 * n / total + "%";
        part.style.backgroundColor = palette[rank - 1];
        if (rank <= 2 || rank === 6) part.style.color = "#fff";
        track.append(part);
        desc.push(`第 ${rank} 名 · ${n} 局`);
      }
      if (total) {
        track.title = desc.join(" / ");
        track.setAttribute("aria-label", track.title);
        caption.textContent = `${total} 局`;
      } else caption.textContent = "—";
    } else if (view === "box") {
      for (const field of ["with_box", "no_box"]) {
        const pct = row[field + "_win_rate"];
        const band = el("div");
        const fill = el("span");
        fill.style.width = (pct || 0) + "%";
        band.append(fill);
        track.append(band);
        const total = row[field + "_rounds"];
        caption.append(el("span", total ? `${pct}% · ${total} 局` : "—"));
      }
    } else {
      const [low, high] = interval(row);
      const band = el("span");
      band.style.left = low + "%";
      band.style.width = high - low + "%";
      const dot = el("i");
      dot.style.left = row.win_rate + "%";
      track.append(band, dot);
      caption.textContent = `${low.toFixed(1)}–${high.toFixed(1)}%`;
    }
    line.append(name, track, caption);
    chart.append(line);
  }
  $("#distribution-note").textContent = {
    place: "色块宽度为名次占比，数字为局数。并列第一也可能无人得分。",
    box: "同一选手分两组统计。存活更久也更容易拾箱，不能据此推断因果。",
    interval: "圆点为实测胜率，横线为 95% Wilson 区间。假设各局独立且条件相近，样本少时区间通常更宽。",
  }[view];
}

function showChallenge(r) {
  const total = r.win + r.loss + r.draw;
  const body = el("div");
  body.append(el("p", `${total} 局 · ${r.win} 胜 ${r.draw} 平 ${r.loss} 负 · 对方误杀队友 ${r.opponent_friendly_kills} 次`, "summary-line"));
  body.append(el("p", "以下列出最近 10 局，结果从单车一方看。", "muted"));
  for (const game of [...r.recent].reverse()) {
    const line = el("div", "", "fact");
    const result = {win: "胜", draw: "平", loss: "负"}[game.result];
    line.append(el("span", `${result} · ${fmtDate(game.completed_at)} · 第 ${game.number} 局`), gameLink(game));
    body.append(line);
  }
  showDetail(`${r.model} × 1  对  ${r.opponent} × ${r.count}`, body);
}

function lineupRow(r) {
  const red = `${r.red} × ${r.red_count}`;
  const blue = `${r.blue} × ${r.blue_count}`;
  const record = `红胜 ${r.red_wins} · 平 ${r.draws} · 蓝胜 ${r.blue_wins}`;
  const row = button("", () => {
    const body = el("div");
    body.append(el("p", record, "summary-line"), el("p", "最近 10 局", "muted"));
    for (const game of [...r.recent].reverse()) {
      const line = el("div", "", "fact");
      const result = {red: "红胜", blue: "蓝胜"}[game.winner] || "平局";
      line.append(el("span", `${result} · ${fmtDate(game.completed_at)} · 第 ${game.number} 局`), gameLink(game));
      body.append(line);
    }
    showDetail(`${red}  对  ${blue}`, body);
  }, "lineup-row");
  const middle = el("div");
  const track = el("div", "", "pair-track");
  for (const [value, color] of [[r.red_wins, "#dd524c"], [r.draws, "#abb4ae"], [r.blue_wins, "#387de0"]]) {
    const part = el("i");
    part.style.width = 100 * value / r.rounds + "%";
    part.style.background = color;
    track.append(part);
  }
  middle.append(el("span", record), track);
  row.append(el("strong", red), middle, el("strong", blue));
  return row;
}

function renderTeam() {
  $("#team-analytics-block").hidden = false;
  const group = new Map();
  for (const r of team.challenges) {
    const key = JSON.stringify([r.model, r.opponent]);
    if (!group.has(key)) group.set(key, new Map());
    group.get(key).set(r.count, r);
  }
  for (const matchup of group.values()) {
    const {model, opponent} = matchup.values().next().value;
    const tr = el("tr");
    for (const name of [model, opponent]) {
      const td = el("td");
      td.append(teamDot(colorForKey(name)), name);
      tr.append(td);
    }
    for (let n = 1; n <= 5; n++) {
      const cell = el("td");
      const r = matchup.get(n);
      if (r) {
        cell.dataset.formation = "1 对 " + n;
        const total = r.win + r.loss + r.draw;
        const cls = r.win > r.loss ? "positive" : r.win < r.loss ? "negative" : "";
        const btn = button(`${Number((100 * r.win / total).toFixed(1))}%`, () => showChallenge(r), cls);
        btn.append(el("small", `${r.win} 胜 / ${total} 局`));
        btn.setAttribute("aria-label", `${model} 单车对 ${n} 辆 ${opponent}，${r.win} 胜 / ${total} 局`);
        cell.append(btn);
      } else cell.append("—");
      tr.append(cell);
    }
    $("#challenges").append(tr);
  }
  for (let n = 1; n <= 5; n++) {
    if (!team.challenges.some(r => r.count === n)) {
      for (const tr of $("#challenge-table").rows) tr.cells[n + 1].hidden = true;
    }
  }
  const selector = $("#team-view");
  if (!group.size) selector.value = "lineups";
  $("#team-lineups").replaceChildren(...team.lineups.map(lineupRow));
  function selectTeamView() {
    const solo = selector.value === "solo";
    $("#challenge-table").hidden = !solo || !group.size;
    $("#team-lineups").hidden = solo;
    $("#challenge-note").textContent = !solo
      ? "红方在左，蓝方在右。条长表示各自胜场和平局的占比，点击阵容查看比赛。"
      : group.size
        ? "点击战绩查看比赛。单车挑战合并红蓝方，平局计入分母。「—」表示没有样本，同模型单挑不纳入。"
        : "暂无单车挑战记录。可在阵营对战中选择 1 辆对阵 1 至 5 辆。";
  }
  selector.onchange = selectTeamView;
  selectTeamView();
  for (const r of team.matchups) {
    $("#team-matchups-list").append(fact(r.formation, `红胜 ${r.red_wins} · 蓝胜 ${r.blue_wins} · 平 ${r.draws} · 误杀 ${r.friendly_kills}`));
  }
  if (!team.recent_ff_cases.length) $("#team-ff-cases").append("暂无队友误伤记录");
  for (const c of team.recent_ff_cases.slice(0, 10)) {
    const row = el("div", "", "fact");
    const time = Math.max(0, c.tick - 4 * c.tps);
    row.append(el("span", `${c.killer} → ${c.victim} · ${data.labels.weapon[c.weapon] || c.weapon} · 第 ${c.rn} 局 ${fmtDuration(c.tick, c.tps)}`));
    if (c.has_replay) row.append(link("▶ 回放", `/replay?id=${encodeURIComponent(c.sid)}&round=${c.rn}&t=${time}`));
    $("#team-ff-cases").append(row);
  }
}

function renderSample() {
  const ov = overview;
  const rules = ov.rulesets.map(r => "v" + r).join(" / ");
  const info = $("#sample-body");
  const selected = $("#filter-scope").selectedOptions[0]?.textContent;
  const scopeText = {
    lineup: ov.unverified_lineup
      ? "最近一场未完整记录策略指纹，只纳入这一场。"
      : "以最近有完赛记录的一场为准，只纳入相同模式、规则版本、名单和策略指纹的比赛。未参赛的新代码不会改变此榜。",
    all: filters.group_by === "version"
      ? "按模型名和策略指纹区分不同版本。不同版本可能从未同场，预计夺冠率按所有已出场版本一起估计。"
      : "按模型合并历史版本。参赛名单、规则和代码可能不同，比较时请留意参赛局数。",
  };
  const summary = ["数据中心", `${ov.series_count} 场 · ${ov.round_count} 局`, ov.rulesets.length > 1 ? `${ov.rulesets.length} 个规则版本` : rules];
  if (ov.stat_rounds < ov.round_count) summary.push(`${ov.stat_rounds} 局有明细`);
  $("#analytics-overview").textContent = summary.filter(Boolean).join(" · ");
  info.append(el("p", scopeText[filters.scope] || `从筛选结果取最近 ${filters.scope} 局，可能跨阵容和规则。`));
  info.append(el("p", "所有统计和评分都在选定范围内重新计算。每场按开赛时间排列，场内按局号排列，排除练习和未完成的局。"));
  info.append(fact(selected || "所选样本", rules || "—"),
    fact("详细记录", `${ov.stat_rounds} / ${ov.round_count} 局`),
    fact("阵亡记录 / 可用回放", `${ov.elimination_count} 条 / ${ov.replay_count} 局`),
    fact("最后一局", fmtDate(ov.last_played)));
  for (const r of data.leaderboard) {
    info.append(fact(r.key, `${r.versions.join(" · ") || "无指纹"}  /  ${r.stat_rounds} 条明细`));
  }
  if (data.recent_series.length) info.append(el("h3", "样本内最近比赛"));
  for (const series of data.recent_series) {
    const line = el("div", "", "fact");
    const url = (series.settled ? "/results?id=" : "/battle?id=") + encodeURIComponent(series.id);
    line.append(el("span", `${fmtDate(series.started_at)} · ${modeLabel(series.mode)} · v${series.ruleset}`),
      link(`纳入 ${series.included} 局 →`, url));
    info.append(line);
  }
  $("#db-status").textContent = `数据库 ${fmtBytes(initial.db_stats.file_bytes)} · ${ov.replay_count} 局可回放`;
}

function setupSourceInfo() {
  if (!initial.local_sources) return;
  const panel = $("#source-info");
  const body = $("#source-body");
  panel.hidden = false;
  panel.ontoggle = async () => {
    if (!panel.open || body.childElementCount) return;
    body.textContent = "正在读取本地文件…";
    try {
      const res = await fetch("/api/strategy-stats" + (team ? "?mode=team" : ""));
      if (!res.ok) throw new Error();
      const stats = await res.json();
      body.replaceChildren();
      const table = el("table");
      const head = el("tr");
      for (const label of ["模型", "当前指纹", "行数", "函数", "类", "if 判断"]) head.append(el("th", label));
      table.append(head);
      for (const item of stats) {
        const tr = el("tr");
        for (const key of ["name", "sha8", "lines", "functions", "classes", "branches"]) {
          tr.append(el("td", item[key] ?? "—"));
        }
        table.append(tr);
      }
      if (stats.length) body.append(table);
      body.append(el("p", stats.length
        ? "只统计当前本地策略文件，含注释、空行、方法和嵌套函数。指纹可与上方样本核对。代码规模不计入战绩。"
        : "没有可用的本地策略文件。", "muted"));
    } catch {
      body.textContent = "暂时无法读取策略统计，请收起后重试。";
    }
  };
}

setupAnalyticsFilters(filters);
renderSample();
setupSourceInfo();
if (!rows.length) {
  $("#empty").hidden = false;
} else {
  renderBanner();
  renderBoard();
  if (team) {
    renderTeam();
  } else {
    $("#personal").hidden = false;
    setupComparison();
    renderDistribution();
    $("#split-view").onchange = renderDistribution;
    const redraw = setupRatingChart(data, displayedRows);
    if (filters.group_by === "version") {
      versionFilter.hidden = false;
      versionFilter.add(new Option("全部模型", ""));
      for (const name of new Set(rows.map(r => r.name))) versionFilter.add(new Option(name, name));
      versionFilter.addEventListener("change", () => {
        renderBoard();
        renderDistribution();
        redraw();
      });
    }
  }
}
