import {
  initialState, dataUrl,
  seatResult, forfeitLabel, ITEM_NAMES, MODEL_COLORS, REASONS, STATES, deathOrderLabel, el, fmtBytes, fmtDuration,
  fmtFixed, fmtOpt, loadResultsState, modeLabel, saveResultsState, syncHeaderLinks, teamDot,
} from "/shared.js";

const initial = initialState();
const {summary, ruleset, colors = []} = initial;
const tps = summary.ticks_per_second || 60;
const labels = summary.labels || {weapon: {}, terrain: {}, cause: {}, item: ITEM_NAMES};
const itemLabels = labels.item || ITEM_NAMES;

function entrantName(entry) {
  return entry.name === "黑车" ? "Player" : entry.name;
}

const bySeat = Object.fromEntries(summary.ranking.map(e => [e.seat, e]));
const names = Object.fromEntries(summary.ranking.map(e => [e.seat, entrantName(e)]));
const isTeamMode = summary.mode === "team";
const seatColor = seat => (isTeamMode ? colors[seat] : (MODEL_COLORS[names[seat]] || colors[seat])) || "#244e43";

if (isTeamMode && summary.team_summary) {
  const tsBlock = document.querySelector("#team-summary-block");
  const tsGrid = document.querySelector("#team-summary-grid");
  if (tsBlock && tsGrid) {
    tsBlock.hidden = false;
    tsGrid.replaceChildren();
    for (const tm of ["red", "blue"]) {
      const info = summary.team_summary[tm];
      if (!info) continue;
      const card = el("div", "", `team-res-card team-res-${tm}`);
      card.style.setProperty("--team-color", info.color);
      const head = el("div", "", "team-res-head");
      head.append(el("strong", `${info.label} · ${info.count}×${info.model}`), el("span", `${info.score} 分`, "team-res-score"));
      const sub = el(
        "p",
        `胜率 ${info.win_rate}% · 敌杀 ${info.kills} · 死亡 ${info.deaths} · 队友误伤 ${info.friendly_kills} · 自杀 ${info.self_kills}`
        + (info.avg_survivors_on_win !== null ? ` · 胜局场均存活 ${info.avg_survivors_on_win} 辆` : ""),
        "hint",
      );
      card.append(head, sub);
      tsGrid.append(card);
    }
  }
}

const mode = modeLabel(summary.mode, summary.practice);
document.querySelector("#summary").textContent =
  `${mode} · 已完成 ${summary.rounds.length} 局 · 规则 v${ruleset}`
  + (summary.replay_count ? ` · ${summary.replay_count} 局可 60fps 回放` : "");
document.querySelector("#rank-meta").textContent = summary.settled_at ? "已结算" : "进行中（可随时刷新）";

const firstReplayRound = summary.rounds.find(r => r.has_replay);
const replayFirstBtn = document.querySelector("#replay-first-btn");
if (firstReplayRound) {
  replayFirstBtn.href = dataUrl(`/replay?id=${encodeURIComponent(summary.id)}&round=${firstReplayRound.number}`);
  replayFirstBtn.hidden = false;
}

// 1. Series Ranking Table
const rankingTbody = document.querySelector("#ranking");
for (const row of summary.ranking) {
  const deaths = row.deaths ?? 0;
  const kd = deaths > 0 ? (row.kills / deaths).toFixed(2) : row.kills.toFixed(2);
  const tr = document.createElement("tr");
  const nameTd = document.createElement("td");
  nameTd.append(teamDot(seatColor(row.seat)), el("strong", names[row.seat]));

  tr.append(
    el("td", `#${row.rank}`, "center"),
    nameTd,
    el("td", String(row.score), "num"),
    el("td", `${row.win_rate ?? 0}%`, "num"),
    el("td", fmtFixed(row.avg_placement, 2), row.avg_placement == null ? "num missing" : "num"),
    el("td", fmtOpt(row.avg_survival_s, "s"), row.avg_survival_s == null ? "num missing" : "num"),
    el("td", String(row.kills), "num"),
    el("td", String(deaths), "num"),
    el("td", String(row.forfeits ?? 0), "num"),
    el("td", kd, "num"),
    el("td", String(row.self_kills ?? 0), "num"),
    el("td", fmtOpt(row.first_outs), row.first_outs == null ? "num missing" : "num"),
    el("td", fmtOpt(row.boxes_picked), row.boxes_picked == null ? "num missing" : "num"),
    el("td", fmtFixed(row.latency_avg_ms, 2, " ms"), row.latency_avg_ms == null ? "num missing" : "num"),
  );
  rankingTbody.append(tr);
}

// 2. Round-by-Round Survival & Placement Matrix
const PAGE_SIZE = 10;
const savedView = loadResultsState(summary.id);
let currentPage = savedView?.currentPage || 1;
let orderMode = savedView?.orderMode || "desc";
let focusRoundNo = null;
document.querySelector("#round-order").value = orderMode;
syncHeaderLinks();

function renderRoundMatrix() {
  if (!summary.rounds.length) return;
  document.querySelector("#matrix-block").hidden = false;
  const wrap = document.querySelector("#round-matrix-wrap");
  wrap.replaceChildren();
  const table = el("table", "", "round-matrix");
  const thead = document.createElement("thead");
  const htr = document.createElement("tr");
  htr.append(el("th", "坦克 \\ 局号"));
  for (const r of summary.rounds) {
    const th = el("th", `R${r.number}`);
    th.style.cursor = "pointer";
    th.title = `点击查看第 ${r.number} 局详情`;
    th.onclick = () => jumpToRound(r.number);
    htr.append(th);
  }
  thead.append(htr);

  const tbody = document.createElement("tbody");
  const orderedSeats = [...summary.ranking].sort((a, b) => a.rank - b.rank || a.seat - b.seat);
  for (const entry of orderedSeats) {
    const tr = document.createElement("tr");
    const firstTd = document.createElement("td");
    firstTd.append(teamDot(seatColor(entry.seat)), el("strong", names[entry.seat]));
    tr.append(firstTd);
    for (const r of summary.rounds) {
      const td = document.createElement("td");
      const ent = r.entrants.find(e => e.seat === entry.seat);
      const st = (r.stats || []).find(s => s.seat === entry.seat);
      if (!ent) {
        td.textContent = "—";
      } else {
        const won = ent.score === 1;
        const place = st ? st.placement : (won ? 1 : (ent.state === "alive" ? 1 : summary.ranking.length));
        const cls = ent.state === "forfeit" ? "rm-cell rm-forfeit" : won ? "rm-cell rm-win" : place === 2 ? "rm-cell rm-top2" : "rm-cell rm-out";
        const box = el("div", "", cls);
        box.append(el("span", won ? "#1 胜" : `#${place}`));
        if (ent.state === "forfeit") {
          box.append(el("small", "判负"));
          box.title = seatResult(ent);
        } else if (st) {
          box.append(el("small", `${st.survival_s}s`));
        } else {
          box.append(el("small", STATES[ent.state] || ent.state));
        }
        box.onclick = () => jumpToRound(r.number);
        td.append(box);
      }
      tr.append(td);
    }
    tbody.append(tr);
  }
  table.append(thead, tbody);
  wrap.append(table);
}

function fmtStatus(ev) {
  const parts = [`弹药 ${ev.victim_ammo}/8`];
  if (ev.victim_item) parts.push("持" + (itemLabels[ev.victim_item] || ev.victim_item));
  if (ev.victim_controlling) parts.push("操" + (itemLabels[ev.victim_controlling] || ev.victim_controlling));
  if (ev.nearby_enemies >= 2) parts.push(`${ev.nearby_enemies}敌近身`);
  return parts.join(" · ");
}

function fmtSemanticEvent(ev) {
  const t = fmtDuration(ev.tick, tps);
  const who = ev.seat !== null && ev.seat !== undefined ? (names[ev.seat] || `席位${ev.seat}`) : "";
  const item = ev.item ? (itemLabels[ev.item] || ev.item) : "";
  switch (ev.kind) {
    case "box_spawned": return {text: `${t} 刷箱 · ${item}`, cls: "sem-chip sem-box"};
    case "pickup": return {text: `${t} ${who} 拾取 ${item}`, cls: "sem-chip sem-box"};
    case "used": return {text: `${t} ${who} 使用 ${item}`, cls: "sem-chip"};
    case "shield_blocked": return {text: `${t} ${who} 护盾挡伤`, cls: "sem-chip"};
    case "laser": return {text: `${t} ${who} 发射激光`, cls: "sem-chip"};
    case "burst_exploded": return {text: `${t} ${who} 爆裂引爆`, cls: "sem-chip"};
    case "eliminated": return {text: `${t} ${who} 阵亡`, cls: "sem-chip sem-kill"};
    case "forfeit": return {text: `${t} ${who} ${forfeitLabel(ev.reason)}`, cls: "sem-chip sem-forfeit"};
    default: return null;
  }
}

function buildRoundCard(round, openByDefault) {
  const detail = el("details", "", "round-detail");
  detail.id = `round-${round.number}`;
  if (openByDefault) detail.open = true;

  const winner = round.entrants.find(entry => entry.score === 1);
  const winLabel = isTeamMode && round.winner_team
    ? (round.winner_team === "red" ? "红队获胜" : "蓝队获胜")
    : (winner ? `${names[winner.seat]} 获胜` : (REASONS[round.reason] || round.reason));
  const sum = document.createElement("summary");
  const left = el("div", "", "round-summary-left");
  left.append(
    el("strong", `第 ${round.number} 局`),
    el("span", fmtDuration(round.duration_ticks, tps, true), "pill pill-muted"),
    el("span", winLabel, (winner || round.winner_team) ? "pill pill-win" : "pill pill-warn"),
    el("span", `种子 ${round.map_seed}`, "muted"),
  );
  const right = el("div", "", "round-summary-right");
  if (round.has_replay) {
    const btn = el("a", `▶ 播放回放 (${fmtBytes(round.replay_bytes)})`, "button small primary");
    btn.href = dataUrl(`/replay?id=${encodeURIComponent(summary.id)}&round=${round.number}`);
    btn.onclick = e => e.stopPropagation();
    right.append(btn);
  } else {
    right.append(el("span", "历史旧局无回放", "pill pill-muted"));
  }
  sum.append(left, right);
  detail.append(sum);

  const body = el("div", "", "round-body");

  const penalties = round.entrants.filter(e => e.state === "forfeit");
  if (penalties.length) {
    const notice = el("aside", "", "forfeit-note");
    notice.append(el("strong", "技术判负"));
    for (const e of penalties) notice.append(el("span", names[e.seat] + " · " + seatResult(e)));
    notice.append(el("small", "当前规则下，握手协议错误或连续 3 次非法动作会判负。旧局保留当时的判负记录。"));
    body.append(notice);
  }

  // A. Visual Survival Timeline & Exit Order
  const statsList = round.stats || [];
  if (statsList.length) {
    const tlWrap = el("div");
    tlWrap.append(el("h3", "存活时间轴与出局顺序", "sub-heading"));
    const tl = el("div", "", "timeline-list");
    const sortedForTl = [...statsList].sort((a, b) => a.placement - b.placement || b.survival_ticks - a.survival_ticks);
    for (const st of sortedForTl) {
      const ent = round.entrants.find(e => e.seat === st.seat);
      const row = el("div", "", "timeline-row");
      const nameSpan = el("span", "", "timeline-name");
      nameSpan.append(teamDot(seatColor(st.seat)), names[st.seat]);

      const track = el("div", "", "timeline-track");
      const bar = el("div", "", "timeline-bar");
      bar.style.width = `${Math.max(2, st.survival_pct)}%`;
      bar.style.background = seatColor(st.seat);
      track.append(bar);

      const meta = el("span", "", "timeline-meta");
      const dLabel = deathOrderLabel(st.death_order, ent?.state);
      const pillCls = st.death_order === 0
        ? "pill pill-win"
        : st.death_order === 1 ? "pill pill-danger" : "pill pill-muted";
      meta.append(
        el("span", `${st.survival_s}s `),
        el("span", st.death_order === 0 ? `存活 #${st.placement}` : dLabel, pillCls),
      );
      row.append(nameSpan, track, meta);
      tl.append(row);
    }
    tlWrap.append(tl);
    body.append(tlWrap);
  }

  // B. Per-Round Detailed Tank Table
  const entWrap = el("div", "", "table-scroll");
  const table = document.createElement("table");
  const thead = document.createElement("thead");
  const hrow = document.createElement("tr");
  const hasStats = statsList.length > 0;
  const cols = hasStats
    ? ["名次", "坦克", "出局顺序", "存活时间", "击杀", "开火", "移距 / 均速", "倒车%", "拾箱 / 用道具", "耗时 (均/P95)", "结果"]
    : ["坦克", "积分", "击杀", "死亡", "结果"];
  hrow.append(...cols.map(c => el("th", c)));
  thead.append(hrow);
  const tbody = document.createElement("tbody");

  if (hasStats) {
    const statBySeat = Object.fromEntries(statsList.map(s => [s.seat, s]));
    const orderedEnts = [...round.entrants].sort((a, b) =>
      (statBySeat[a.seat]?.placement ?? 99) - (statBySeat[b.seat]?.placement ?? 99)
    );
    for (const ent of orderedEnts) {
      const st = statBySeat[ent.seat];
      const tr = document.createElement("tr");
      const nameTd = document.createElement("td");
      nameTd.append(teamDot(seatColor(ent.seat)), el("strong", names[ent.seat]));
      const dOrderTd = document.createElement("td");
      const dText = st ? deathOrderLabel(st.death_order, ent.state) : "—";
      dOrderTd.append(el("span", dText, st?.death_order === 0 ? "pill pill-win" : st?.death_order === 1 ? "pill pill-danger" : "pill pill-muted"));

      const moveText = st && st.distance_moved > 0
        ? `${Math.round(st.distance_moved)}u` + (st.avg_speed ? ` · ${st.avg_speed}/s` : "")
        : "—";
      const latText = st && st.latency_avg_ms !== null
        ? `${st.latency_avg_ms} / ${fmtOpt(st.latency_p95_ms)} ms`
        : "—";

      tr.append(
        el("td", st ? `#${st.placement}` : "—"),
        nameTd,
        dOrderTd,
        el("td", st ? `${st.survival_s}s (${st.survival_pct}%)` : "—"),
        el("td", String(ent.kills)),
        el("td", st ? String(st.shots_fired) : "—"),
        el("td", moveText),
        el("td", st ? fmtOpt(st.reverse_pct, "%") : "—"),
        el("td", st ? `${st.boxes_picked} / ${st.items_used}` : "—"),
        el("td", latText),
        el("td", seatResult(ent) + (ent.score ? " (+1)" : "")),
      );
      tbody.append(tr);
    }
  } else {
    for (const ent of round.entrants) {
      const tr = document.createElement("tr");
      const nameTd = document.createElement("td");
      nameTd.append(teamDot(seatColor(ent.seat)), names[ent.seat]);
      tr.append(
        nameTd,
        el("td", String(ent.score)),
        el("td", String(ent.kills)),
        el("td", String(ent.deaths ?? (ent.state === "eliminated" ? 1 : 0))),
        el("td", seatResult(ent)),
      );
      tbody.append(tr);
    }
  }
  table.append(thead, tbody);
  entWrap.append(table);
  body.append(entWrap);

  // C. Semantic Event Highlights Strip
  const semList = (round.semantic_events || []).map(fmtSemanticEvent).filter(Boolean);
  if (semList.length) {
    const semWrap = el("div");
    semWrap.append(el("h3", "关键战报流水", "sub-heading"));
    const feed = el("div", "", "sem-feed");
    for (const item of semList) feed.append(el("span", item.text, item.cls));
    semWrap.append(feed);
    body.append(semWrap);
  }

  // D. Eliminations Table with Jump-to-(Death-4s) Replay Links
  const combat = (round.eliminations || []).filter(ev => ev.weapon !== "forfeit");
  if (combat.length) {
    const elimWrap = el("div");
    elimWrap.append(el("h3", "本局阵亡归因", "sub-heading"));
    const scroll = el("div", "", "table-scroll");
    const etable = document.createElement("table");
    const ehead = document.createElement("thead");
    const ehrow = document.createElement("tr");
    const eCols = ["时间", "阵亡方", "击杀方", "武器", "死亡地形", "死因概括", "临终状态"];
    if (round.has_replay) eCols.push("复盘定位");
    ehrow.append(...eCols.map(c => el("th", c)));
    ehead.append(ehrow);
    const ebody = document.createElement("tbody");

    for (const ev of combat) {
      const tr = document.createElement("tr");
      const killer = ev.is_self_kill
        ? "自杀"
        : (ev.is_friendly_fire && ev.killer_name
          ? `队友误伤 (${ev.killer_name})`
          : (ev.killer_name || "多人合击"));
      const wLabel = (labels.weapon[ev.weapon] || ev.weapon)
        + (ev.bounces > 0 ? ` (${ev.bounces}跳)` : "")
        + (ev.shooter_dist ? ` · ${Math.round(ev.shooter_dist)}u` : "");
      const tMap = labels.terrain_detail || labels.terrain || {};
      const pMap = labels.posture || {};
      const cMap = labels.cause_detail || labels.cause || {};
      const baseTerrain = tMap[ev.terrain_detail] || labels.terrain[ev.terrain_tag] || ev.terrain_tag;
      const postureSuffix = (ev.postures && ev.postures.length)
        ? " · " + ev.postures.slice(0, 2).map(p => pMap[p] || p).join("/")
        : "";
      const tLabel = baseTerrain
        + (ev.dead_end_depth > 0 ? `(深${ev.dead_end_depth})` : "")
        + postureSuffix;
      tr.append(
        el("td", fmtDuration(ev.tick, tps, true)),
        el("td", ev.victim_name),
        el("td", killer),
        el("td", wLabel),
        el("td", tLabel),
        el("td", cMap[ev.cause_detail] || labels.cause[ev.cause_tag] || ev.cause_tag),
        el("td", fmtStatus(ev)),
      );
      if (round.has_replay) {
        const td = document.createElement("td");
        const jumpTick = Math.max(0, ev.tick - Math.round(tps * 4));
        const link = el("a", "▶ 前 4s 回放", "button small");
        link.href = dataUrl(`/replay?id=${encodeURIComponent(summary.id)}&round=${round.number}&t=${jumpTick}`);
        td.append(link);
        tr.append(td);
      }
      ebody.append(tr);
    }
    etable.append(ehead, ebody);
    scroll.append(etable);
    elimWrap.append(scroll);
    body.append(elimWrap);
  }

  detail.append(body);
  return detail;
}

function getOrderedRounds() {
  return orderMode === "desc" ? [...summary.rounds].reverse() : [...summary.rounds];
}

function renderRoundsPage() {
  const container = document.querySelector("#rounds");
  container.replaceChildren();
  const ordered = getOrderedRounds();
  if (!ordered.length) {
    const empty = el("p", "这场比赛没有已完成的回合。", "hint");
    empty.style.padding = "14px 16px";
    container.append(empty);
    document.querySelector("#rounds-pager").hidden = true;
    return;
  }

  const totalPages = Math.max(1, Math.ceil(ordered.length / PAGE_SIZE));
  currentPage = Math.max(1, Math.min(currentPage, totalPages));
  saveResultsState(summary.id, {orderMode, currentPage});
  const slice = ordered.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE);
  slice.forEach((round, idx) => {
    const open = focusRoundNo !== null ? round.number === focusRoundNo : idx === 0;
    container.append(buildRoundCard(round, open));
  });

  const pager = document.querySelector("#rounds-pager");
  pager.hidden = totalPages <= 1;
  document.querySelector("#rounds-pager-info").textContent =
    `共 ${ordered.length} 局 · 第 ${currentPage} / ${totalPages} 页`;
  document.querySelector("#rounds-prev").disabled = currentPage <= 1;
  document.querySelector("#rounds-next").disabled = currentPage >= totalPages;

  if (focusRoundNo !== null) {
    const target = document.getElementById(`round-${focusRoundNo}`);
    if (target) target.scrollIntoView({behavior: "smooth", block: "start"});
    focusRoundNo = null;
  }
}

function jumpToRound(roundNo) {
  const ordered = getOrderedRounds();
  const idx = ordered.findIndex(r => r.number === roundNo);
  if (idx < 0) return;
  currentPage = Math.floor(idx / PAGE_SIZE) + 1;
  focusRoundNo = roundNo;
  renderRoundsPage();
}

document.querySelector("#round-order").onchange = e => {
  orderMode = e.target.value;
  currentPage = 1;
  renderRoundsPage();
};
document.querySelector("#rounds-prev").onclick = () => {
  if (currentPage > 1) {
    currentPage -= 1;
    renderRoundsPage();
  }
};
document.querySelector("#rounds-next").onclick = () => {
  currentPage += 1;
  renderRoundsPage();
};

renderRoundMatrix();
renderRoundsPage();
