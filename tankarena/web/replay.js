import {createArena} from "/arena.js";
import {audio, mountAudioControl} from "/audio.js";
import {forfeitLabel, standbyLabel, ITEM_NAMES, REASONS, el, fmtBytes, fmtDuration, syncHeaderLinks} from "/shared.js";

const initial = JSON.parse(document.querySelector("#initial").textContent);
const canvas = document.querySelector("canvas");
const titleEl = document.querySelector("#replay-title");
const metaEl = document.querySelector("#replay-meta");
const verifyBadge = document.querySelector("#verify-badge");
const errorBox = document.querySelector("#replay-error");
const emptyState = document.querySelector("#replay-empty-state");
const controlsGroup = document.querySelector("#replay-controls-group");
const roundSelectWrap = document.querySelector("#round-select-wrap");
const roundSelect = document.querySelector("#round-select");
const prevRoundBtn = document.querySelector("#prev-round");
const nextRoundBtn = document.querySelector("#next-round");
const scrubber = document.querySelector("#scrubber");
const markerBar = document.querySelector("#scrubber-markers");
const playBtn = document.querySelector("#play-btn");
const stepBackBtn = document.querySelector("#step-back");
const stepFwdBtn = document.querySelector("#step-fwd");
const restartBtn = document.querySelector("#restart-btn");
const timeReadout = document.querySelector("#time-readout");
const rosterStrip = document.querySelector("#roster-strip");
const feedEl = document.querySelector("#replay-feed");

const resultsHref = "/results?id=" + encodeURIComponent(initial.series_id);
document.querySelector("#back-results").href = resultsHref;
document.querySelector("#empty-back-results").href = resultsHref;
syncHeaderLinks();

const EFFECT_LIFE = {
  bounce: 10,
  projectile_end: 18,
  laser: 18,
  burst_exploded: 24,
  pickup: 38,
  used: 24,
  shield_blocked: 30,
  eliminated: 32,
};

let replayData = null;
let arena = null;
let cards = [];
let fxEvents = [];
let currentTick = 0;
let lastAudioTick = -1;
let playing = false;
let speed = 1;
let lastRaf = null;

const replayRounds = initial.replay_rounds || [];
for (const rn of replayRounds) {
  const opt = el("option", `第 ${rn} 局`);
  opt.value = String(rn);
  roundSelect.append(opt);
}
if (initial.round_number) roundSelect.value = String(initial.round_number);

function updateRoundNav() {
  const cur = Number(roundSelect.value);
  const idx = replayRounds.indexOf(cur);
  prevRoundBtn.disabled = idx <= 0;
  nextRoundBtn.disabled = idx < 0 || idx >= replayRounds.length - 1;
}
updateRoundNav();

function buildRosterCards(roster, colors, tankSpec, ammoCap) {
  rosterStrip.replaceChildren();
  cards = roster.map((entry, seat) => {
    const color = colors[seat] || "#244e43";
    const card = el("article", "", "team");
    card.style.setProperty("--team-color", color);
    const header = document.createElement("header");
    const state = el("span", "存活", "team-state");
    header.append(el("strong", entry.name), state);

    const icon = document.createElement("canvas");
    icon.className = "tank-icon";
    icon.width = 62;
    icon.height = 72;
    drawTank(icon.getContext("2d"), 31, 38, -Math.PI / 2, color, tankSpec);

    const stats = el("div", "", "metrics");
    const kills = el("strong", "0");
    const deaths = el("strong", "0");
    const kWrap = el("span", "击杀");
    const dWrap = el("span", "死亡");
    kWrap.prepend(kills);
    dWrap.prepend(deaths);
    stats.append(kWrap, dWrap);

    const ammo = el("div", "", "ammo");
    const bars = el("div", "", "ammo-bars");
    const cells = Array.from({length: ammoCap}, () => document.createElement("i"));
    bars.append(...cells);
    const ammoLabel = el("span", `弹药 ${ammoCap}/${ammoCap}`);
    ammo.append(bars, ammoLabel);

    const body = el("div", "", "team-body");
    body.append(icon, stats, ammo);
    const heldItem = el("p", "", "held-item");
    heldItem.hidden = true;
    card.append(header, body, heldItem);
    rosterStrip.append(card);
    return {card, state, kills, deaths, ammoLabel, cells, heldItem};
  });
}

function findFrameIndex(tick) {
  const frames = replayData.frames;
  let lo = 0, hi = frames.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (frames[mid].frame.tick <= tick) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

function activeMarksAt(tick) {
  if (!fxEvents.length) return [];
  // Find rightmost index with ev.tick <= tick
  let lo = 0, hi = fxEvents.length - 1, right = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (fxEvents[mid].tick <= tick) {
      right = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  const active = [];
  for (let i = right; i >= 0; i--) {
    const ev = fxEvents[i];
    const age = tick - ev.tick;
    if (age > 40) break;
    if (age >= 0 && age <= (EFFECT_LIFE[ev.kind] || 20)) {
      active.push(ev);
    }
  }
  active.reverse();
  return active;
}

function syncCards(entry) {
  const frame = entry.frame;
  const tps = replayData.ticks_per_second || 60;
  const itemsDict = replayData.items || ITEM_NAMES;
  const ammoCap = replayData.ammo_capacity || 8;
  cards.forEach((c, seat) => {
    const vehicle = frame.tanks.find(t => t.id === seat);
    const alive = Boolean(vehicle);
    const reason = frame.forfeits?.[seat];
    const standby = frame.standby?.[seat];
    c.state.textContent = alive ? (standby ? standbyLabel(standby) : "存活")
      : reason ? forfeitLabel(reason) : "淘汰";
    c.card.classList.toggle("standby", Boolean(standby));
    c.card.classList.toggle("forfeited", Boolean(reason));
    c.card.classList.toggle("eliminated", !alive);
    c.kills.textContent = String(entry.kills[seat] || 0);
    c.deaths.textContent = String(entry.deaths[seat] || 0);
    const rem = frame.ammo ? frame.ammo[seat] : null;
    c.ammoLabel.textContent = rem === null ? "弹药 —" : `弹药 ${rem}/${ammoCap}`;
    c.cells.forEach((cell, i) => cell.classList.toggle("loaded", rem !== null && i < rem));

    const held = frame.items ? frame.items[seat] : null;
    const parts = [];
    if (vehicle?.shield_ticks > 0) parts.push(`护盾 ${(vehicle.shield_ticks / tps).toFixed(1)}s`);
    if (held?.kind) parts.push(itemsDict[held.kind] || held.kind);
    if (frame.projectiles?.some(p => p.kind === "guided" && p.owner_id === seat)) parts.push("手控弹飞行中");
    if (frame.projectiles?.some(p => p.kind === "burst" && p.owner_id === seat)) parts.push("爆裂弹飞行中");
    const label = parts.join(" · ");
    c.heldItem.textContent = label;
    c.heldItem.classList.toggle("shield-active", Boolean(vehicle?.shield_ticks > 0));
    c.heldItem.hidden = !label;
  });
}

function renderTick(tick) {
  if (!replayData || !arena) return;
  const maxTick = replayData.ticks || 1;
  currentTick = Math.max(0, Math.min(maxTick, tick));
  const idx = findFrameIndex(currentTick);
  const cur = replayData.frames[idx];
  const next = replayData.frames[idx + 1] || null;
  const marks = activeMarksAt(currentTick);
  arena.renderSnapshot(cur.frame, next ? next.frame : null, next ? next.events : [], marks, currentTick);
  syncCards(cur);
  scrubber.value = String(Math.round(currentTick));
  const tps = replayData.ticks_per_second || 60;
  timeReadout.textContent = `${fmtDuration(currentTick, tps, true)} / ${fmtDuration(maxTick, tps, true)}`;
}

function setPlaying(nextState) {
  playing = nextState;
  lastRaf = null;
  lastAudioTick = currentTick;
  playBtn.textContent = playing ? "暂停 (Space)" : "播放 (Space)";
  audio.setScene(playing ? "battle" : "idle", 0.9);
}

function jumpToTick(targetTick, autoPlay = true) {
  renderTick(targetTick);
  if (autoPlay) setPlaying(true);
}

function buildMarkersAndFeed() {
  markerBar.replaceChildren();
  feedEl.replaceChildren();
  const maxTick = Math.max(1, replayData.ticks || 1);
  const tps = replayData.ticks_per_second || 60;
  const names = replayData.roster.map(r => r.name);
  const labels = replayData.labels || {weapon: {}, terrain: {}, cause: {}, item: ITEM_NAMES};
  const itemNames = labels.item || ITEM_NAMES;

  // Map eliminations by (tick, victim_seat) for rich feed descriptions
  const elimMeta = new Map();
  for (const e of replayData.eliminations || []) {
    elimMeta.set(`${e.tick}:${e.victim_seat}`, e);
  }

  const events = replayData.key_events || [];
  if (!events.length) {
    feedEl.append(el("p", "本局暂无关键事件记录。", "hint"));
    return;
  }

  for (const ev of events) {
    const pct = Math.max(0, Math.min(100, (ev.tick / maxTick) * 100));
    const who = ev.seat !== undefined && ev.seat !== null ? (names[ev.seat] || `席位${ev.seat}`) : "";
    let dotCls = null, feedCls = "feed-item", headline = "", sub = "";

    if (ev.kind === "eliminated") {
      dotCls = "scrubber-dot dot-kill";
      feedCls = "feed-item feed-kill";
      const rich = elimMeta.get(`${ev.tick}:${ev.seat}`);
      if (rich) {
        headline = rich.is_self_kill ? `${who} 自伤出局`
          : rich.is_friendly_fire ? `${rich.killer_name} 误伤队友 ${who}`
          : rich.killer_name ? `${rich.killer_name} 击杀 ${who}` : `${who} 遭多人合击`;
        sub = `${labels.weapon[rich.weapon] || rich.weapon} · ${labels.cause[rich.cause_tag] || rich.cause_tag} · ${labels.terrain[rich.terrain_tag] || rich.terrain_tag}`;
      } else {
        headline = `${who} 被淘汰`;
        sub = "点击跳至阵亡前 4 秒";
      }
    } else if (ev.kind === "forfeit") {
      dotCls = "scrubber-dot dot-forfeit";
      feedCls = "feed-item feed-forfeit";
      headline = `${who} ${forfeitLabel(ev.reason)}`;
      sub = "技术判负，不计击杀和阵亡";
    } else if (ev.kind === "box_spawned") {
      dotCls = "scrubber-dot dot-item";
      feedCls = "feed-item feed-box";
      headline = `刷新道具箱 · ${itemNames[ev.item] || ev.item}`;
      sub = "点击查看刷箱瞬间";
    } else if (ev.kind === "pickup") {
      dotCls = "scrubber-dot dot-item";
      feedCls = "feed-item feed-box";
      headline = `${who} 拾取 ${itemNames[ev.item] || ev.item}`;
      sub = "点击跳至拾箱前 2 秒";
    } else if (ev.kind === "laser") {
      dotCls = "scrubber-dot dot-fx";
      feedCls = "feed-item feed-fx";
      headline = `${who} 发射反弹激光`;
      sub = "点击回看激光轨迹";
    } else if (ev.kind === "burst_exploded") {
      dotCls = "scrubber-dot dot-fx";
      feedCls = "feed-item feed-fx";
      headline = `${who} 爆裂弹引爆`;
      sub = ev.cause === "manual" ? "手动二次引爆" : "自动引爆";
    } else if (ev.kind === "shield_blocked") {
      dotCls = "scrubber-dot dot-fx";
      feedCls = "feed-item feed-fx";
      headline = `${who} 无敌护盾挡伤`;
      sub = "成功抵消一次致命命中";
    } else {
      continue;
    }

    const leadTicks = (ev.kind === "eliminated" || ev.kind === "forfeit") ? Math.round(tps * 4) : Math.round(tps * 2);
    const targetTick = Math.max(0, ev.tick - leadTicks);

    if (dotCls) {
      const dot = el("span", "", dotCls);
      dot.style.left = `${pct}%`;
      dot.title = `${fmtDuration(ev.tick, tps, true)} ${headline}`;
      dot.onclick = () => jumpToTick(targetTick, true);
      markerBar.append(dot);
    }

    const btn = el("button", "", feedCls);
    btn.type = "button";
    const head = el("div", "", "feed-head");
    head.append(el("span", headline), el("span", fmtDuration(ev.tick, tps, true), "muted"));
    btn.append(head, el("span", sub, "feed-sub"));
    btn.onclick = () => jumpToTick(targetTick, true);
    feedEl.append(btn);
  }
}

async function loadRound(roundNumber, startTick = 0) {
  setPlaying(false);
  emptyState.hidden = true;
  document.querySelector("#replay-main").hidden = false;
  controlsGroup.hidden = false;
  roundSelectWrap.hidden = false;
  titleEl.textContent = `第 ${roundNumber} 局回放`;
  metaEl.textContent = "60fps 确定性重建中…";
  verifyBadge.className = "pill pill-muted";
  verifyBadge.textContent = "重建中…";

  const qs = new URLSearchParams({id: initial.series_id, round: String(roundNumber)});
  if (startTick > 0) qs.set("t", String(startTick));
  history.replaceState(null, "", "/replay?" + qs.toString());
  roundSelect.value = String(roundNumber);
  updateRoundNav();

  try {
    const res = await fetch(`/api/replay?id=${encodeURIComponent(initial.series_id)}&round=${roundNumber}`);
    if (!res.ok) throw Error("未找到该局的无损回放记录（历史旧局在升级前未录制动作流）。");
    replayData = await res.json();

    fxEvents = [];
    for (const item of replayData.frames) {
      for (const ev of item.events || []) {
        if (ev.kind in EFFECT_LIFE) fxEvents.push(ev);
      }
    }
    fxEvents.sort((a, b) => a.tick - b.tick);

    const names = replayData.roster.map(r => r.name);
    if (!arena) {
      arena = createArena(canvas, {
        arena: replayData.arena,
        frame: replayData.frames[0].frame,
        colors: replayData.colors,
        teams: replayData.teams || null,
        tank: replayData.tank,
        names,
      });
    } else {
      arena.setBoard(replayData.arena, names);
    }

    buildRosterCards(replayData.roster, replayData.colors, replayData.tank, replayData.ammo_capacity || 8);
    scrubber.max = String(replayData.ticks || 1);
    buildMarkersAndFeed();

    const ratio = replayData.raw_bytes > 0
      ? ` (${(replayData.raw_bytes / Math.max(1, replayData.replay_bytes)).toFixed(1)}× 压缩)`
      : "";
    metaEl.textContent =
      `60fps · 规则 v${replayData.ruleset} · 种子 ${replayData.map_seed} · ${REASONS[replayData.reason] || replayData.reason || "完成"} · `
      + `动作流 ${fmtBytes(replayData.replay_bytes)}${ratio}`;
    if (replayData.verified) {
      verifyBadge.className = "pill pill-win";
      verifyBadge.textContent = replayData.verification_scope === "outcomes" ? "✓ 终局与判定校验通过" : "✓ 旧版终局状态校验通过";
    } else {
      verifyBadge.className = "pill pill-warn";
      verifyBadge.textContent = "⚠ 回放与原始记录未通过校验";
    }

    renderTick(startTick);
    setPlaying(true);
  } catch (err) {
    document.querySelector("#replay-main").hidden = true;
    errorBox.textContent = err.message || "回放加载失败。";
    emptyState.hidden = false;
    metaEl.textContent = "无可用回放";
    verifyBadge.className = "pill pill-danger";
    verifyBadge.textContent = "无回放数据";
    roundSelectWrap.hidden = true;
    prevRoundBtn.hidden = true;
    nextRoundBtn.hidden = true;
  }
}

function loop(now) {
  requestAnimationFrame(loop);
  if (!playing || !replayData) return;
  if (lastRaf === null) {
    lastRaf = now;
    return;
  }
  const dt = Math.min(100, now - lastRaf);
  lastRaf = now;
  const tps = replayData.ticks_per_second || 60;
  const nextTick = currentTick + (dt / 1000) * tps * speed;
  if (nextTick >= replayData.ticks) {
    renderTick(replayData.ticks);
    setPlaying(false);
  } else {
    renderTick(nextTick);
    // Play subtle SFX during normal/slow replay speeds (skip at 4x fast-forward)
    if (speed <= 2 && fxEvents.length && nextTick > lastAudioTick) {
      const triggered = [];
      for (const ev of fxEvents) {
        if (ev.tick > lastAudioTick && ev.tick <= nextTick) triggered.push(ev);
        else if (ev.tick > nextTick) break;
      }
      if (triggered.length) audio.playEvents(triggered);
    }
    lastAudioTick = nextTick;
  }
}
requestAnimationFrame(loop);

playBtn.onclick = () => {
  if (!replayData) return;
  if (!playing && currentTick >= replayData.ticks) currentTick = 0;
  setPlaying(!playing);
};
stepBackBtn.onclick = () => {
  setPlaying(false);
  renderTick(currentTick - 2);
};
stepFwdBtn.onclick = () => {
  setPlaying(false);
  renderTick(currentTick + 2);
};
restartBtn.onclick = () => jumpToTick(0, true);
scrubber.oninput = () => {
  setPlaying(false);
  renderTick(Number(scrubber.value));
};
for (const btn of document.querySelectorAll(".speed-btn")) {
  btn.onclick = () => {
    speed = Number(btn.dataset.speed || 1);
    for (const b of document.querySelectorAll(".speed-btn")) {
      const active = b === btn;
      b.classList.toggle("active", active);
      b.setAttribute("aria-pressed", String(active));
    }
  };
}
roundSelect.onchange = () => loadRound(Number(roundSelect.value), 0);
prevRoundBtn.onclick = () => {
  const idx = replayRounds.indexOf(Number(roundSelect.value));
  if (idx > 0) loadRound(replayRounds[idx - 1], 0);
};
nextRoundBtn.onclick = () => {
  const idx = replayRounds.indexOf(Number(roundSelect.value));
  if (idx >= 0 && idx < replayRounds.length - 1) loadRound(replayRounds[idx + 1], 0);
};
window.addEventListener("keydown", e => {
  if (e.target && ["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName)) return;
  if (e.code === "Space") {
    e.preventDefault();
    playBtn.click();
  } else if (e.code === "ArrowLeft") {
    e.preventDefault();
    stepBackBtn.click();
  } else if (e.code === "ArrowRight") {
    e.preventDefault();
    stepFwdBtn.click();
  } else if (e.code === "KeyR") {
    e.preventDefault();
    restartBtn.click();
  }
});

mountAudioControl(document.querySelector("#replay-audio-slot"), {compact: true});
if (initial.has_replay && initial.round_number) {
  loadRound(initial.round_number, initial.start_tick || 0);
} else {
  document.querySelector("#replay-main").hidden = true;
  controlsGroup.hidden = true;
  errorBox.textContent = "本场比赛暂无录制的 60fps 动作流回放（请新开对局体验无损录制与回放）。";
  emptyState.hidden = false;
  metaEl.textContent = "无可用回放";
}
