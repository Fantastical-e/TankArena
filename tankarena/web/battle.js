import {forfeitLabel, seatResult, standbyLabel, REASONS} from "/shared.js";
import {createArena} from "/arena.js";
import {audio, mountAudioControl} from "/audio.js";

const initial = JSON.parse(document.querySelector("#initial").textContent);
const canvas = document.querySelector("canvas");
const settle = document.querySelector("#settle");
const status = document.querySelector("#status");
const clockDisplay = document.querySelector("#clock");
const completed = document.querySelector("#completed");
const reviewLink = document.querySelector("#review-link");
const fullscreen = document.querySelector("#fullscreen");
const keys = new Set();
const driverKeys = new Set(["KeyW", "KeyA", "KeyS", "KeyD", "KeyJ",
                            "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"]);
let renderedSummary;
let summary = initial.summary;
const roster = [...summary.ranking].sort((a,b) => a.seat-b.seat);
const isTeamMode = summary.mode === "team";
const player = roster.find(row => row.kind === "human");
const id = summary.id;
const names = roster.map(row => row.name);
const arena = createArena(canvas, {...initial,names});
const teamBoardEl = document.querySelector("#team-scoreboard");
let run = null, settling = false, lastScoreboard = "";
let nextTimer = null, countdownTimer = null;
let inputQueue = Promise.resolve();
const AUTO_NEXT_MS = 2000;

fullscreen.hidden = !document.fullscreenEnabled;
fullscreen.onclick = async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
    canvas.focus({preventScroll:true});
  } catch {
    fullscreen.hidden = true;
  }
};
document.addEventListener("fullscreenchange", () => {
  fullscreen.textContent = document.fullscreenElement ? "退出全屏" : "全屏";
});

function clock(ticks) {
  const seconds = Math.ceil(ticks/summary.ticks_per_second);
  return Math.floor(seconds/60)+":"+String(seconds%60).padStart(2,"0");
}
function text(tag, value, className) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.textContent = value;
  return node;
}
function displayName({seat,kind,name}, color) {
  const card = document.createElement("article");
  card.className = "team";
  card.style.setProperty("--team-color", color);
  card.dataset.seat = seat;
  const header = document.createElement("header");
  const state = text("span", "", "team-state");
  header.append(text("strong", name));
  if (kind === "human" && name !== "玩家" && name !== "Player") header.append(text("span", "玩家", "player-badge"));
  header.append(state);
  const icon = document.createElement("canvas");
  icon.className = "tank-icon";
  icon.width = 62;
  icon.height = 72;
  icon.setAttribute("aria-hidden", "true");
  drawTank(icon.getContext("2d"), 31, 38, -Math.PI/2, color, initial.tank);
  const stats = document.createElement("div");
  stats.className = "metrics";
  const score = text("strong", "0"), kills = text("strong", "0"), deaths = text("strong", "0");
  const scoreLabel = text("span", isTeamMode ? "误伤" : "积分");
  const killLabel = text("span", "击杀"), deathLabel = text("span", "死亡");
  scoreLabel.prepend(score);
  killLabel.prepend(kills);
  deathLabel.prepend(deaths);
  stats.append(isTeamMode ? killLabel : scoreLabel, isTeamMode ? deathLabel : killLabel, isTeamMode ? scoreLabel : deathLabel);
  const ammo = document.createElement("div");
  ammo.className = "ammo";
  const bars = document.createElement("div");
  bars.className = "ammo-bars";
  bars.setAttribute("aria-hidden", "true");
  const cells = Array.from({length:initial.ammo_capacity}, () => document.createElement("i"));
  bars.append(...cells);
  const ammoLabel = text("span", "弹药");
  ammo.append(bars, ammoLabel);
  const body = document.createElement("div");
  body.className = "team-body";
  body.append(icon, stats, ammo);
  card.append(header, body);
  const heldItem = text("p", "", "held-item");
  heldItem.hidden = true;
  card.append(heldItem);
  return {card,state,score,kills,deaths,ammoLabel,cells,heldItem};
}
const cards = roster.map(row => displayName(row, initial.colors[row.seat]));
document.body.classList.toggle("five-teams", cards.length >= 5);
document.body.classList.toggle("team-mode", isTeamMode);
if (isTeamMode) {
  const redCards = cards.filter((_, idx) => roster[idx].team === "red");
  const blueCards = cards.filter((_, idx) => roster[idx].team === "blue");
  const leftList = redCards.slice(0, 3);
  const rightList = blueCards.slice(0, 3);
  if (redCards.length > 3) rightList.unshift(...redCards.slice(3));
  if (blueCards.length > 3) leftList.push(...blueCards.slice(3));
  document.querySelector("#teams-left").replaceChildren(...leftList.map(entry => entry.card));
  document.querySelector("#teams-right").replaceChildren(...rightList.map(entry => entry.card));
} else {
  const split = Math.ceil(cards.length / 2);
  document.querySelector("#teams-left").replaceChildren(...cards.slice(0, split).map(entry => entry.card));
  document.querySelector("#teams-right").replaceChildren(...cards.slice(split).map(entry => entry.card));
}

let teamPanelNodes = null;
if (isTeamMode && teamBoardEl) {
  teamBoardEl.hidden = false;
  const buildSide = (tm, title, color) => {
    const box = document.createElement("div");
    box.className = `team-banner team-banner-${tm}`;
    box.style.setProperty("--team-color", color);
    const meta = document.createElement("div");
    meta.className = "team-banner-meta";
    const nameEl = text("strong", title, "team-banner-title");
    const aliveEl = text("span", "存活 —", "team-banner-alive");
    meta.append(nameEl, aliveEl);
    const nums = document.createElement("div");
    nums.className = "team-banner-stats";
    const killsEl = text("strong", "0");
    const deathsEl = text("strong", "0");
    const ffEl = text("strong", "0");
    const kSpan = text("span", "击杀"); kSpan.prepend(killsEl);
    const dSpan = text("span", "死亡"); dSpan.prepend(deathsEl);
    const fSpan = text("span", "友伤"); fSpan.prepend(ffEl);
    nums.append(kSpan, dSpan, fSpan);
    const scoreBox = document.createElement("div");
    scoreBox.className = "team-banner-score";
    const scoreVal = text("strong", "0");
    const scoreLbl = text("span", "队分");
    scoreBox.append(scoreVal, scoreLbl);
    if (tm === "red") box.append(meta, nums, scoreBox);
    else box.append(scoreBox, nums, meta);
    return {box, nameEl, aliveEl, killsEl, deathsEl, ffEl, scoreVal};
  };
  const redSide = buildSide("red", "红队", "#e34849");
  const vsBadge = text("div", "VS", "team-vs-badge");
  const blueSide = buildSide("blue", "蓝队", "#387de0");
  teamBoardEl.replaceChildren(redSide.box, vsBadge, blueSide.box);
  teamPanelNodes = {red: redSide, blue: blueSide};
}

function scoreboard(frame, liveKills = [], finished = false, liveDeaths = [], liveFF = []) {
  const final = summary.rounds.at(-1)?.entrants;
  const state = names.map((_, seat) => {
    if (!frame || finished) return final ? seatResult(final.find(row => row.seat === seat)) : "待开局";
    if (frame.forfeits?.[seat]) return forfeitLabel(frame.forfeits[seat]);
    if (!frame.tanks.some(tank => tank.id === seat)) return "淘汰";
    if (frame.standby?.[seat]) return standbyLabel(frame.standby[seat]);
    return roster[seat].controller === "stationary" ? "暂停" : "存活";
  });
  const ammo = frame?.ammo || names.map(() => final ? null : initial.ammo_capacity);
  const signature = JSON.stringify([state, ammo, liveKills, liveDeaths, liveFF]);
  if (summary !== renderedSummary || signature !== lastScoreboard) {
    renderedSummary = summary;
    lastScoreboard = signature;
    for (const row of summary.ranking) {
      const {card, state:label, score, kills, deaths, ammoLabel, cells} = cards[row.seat];
      const remaining = ammo[row.seat];
      label.textContent = state[row.seat];
      const forfeited = state[row.seat].startsWith("判负");
      card.classList.toggle("forfeited", forfeited);
      card.classList.toggle("standby", state[row.seat].startsWith("待机"));
      card.classList.toggle("eliminated", forfeited || state[row.seat] === "淘汰");
      score.textContent = isTeamMode
        ? (row.friendly_kills || 0) + (liveFF[row.seat] || 0)
        : row.score;
      kills.textContent = row.kills + (liveKills[row.seat] || 0);
      deaths.textContent = (row.deaths || 0) + (liveDeaths[row.seat] || 0);
      ammoLabel.textContent = remaining === null ? "弹药 —" : "弹药 "+remaining+"/"+initial.ammo_capacity;
      for (const [index, cell] of cells.entries()) cell.classList.toggle("loaded", index < remaining);
    }
    if (isTeamMode && teamPanelNodes && summary.team_summary) {
      for (const tm of ["red", "blue"]) {
        const info = summary.team_summary[tm];
        const ui = teamPanelNodes[tm];
        if (!info || !ui) continue;
        const members = roster.filter(r => r.team === tm);
        const aliveNow = frame && !finished
          ? members.filter(m => frame.tanks.some(tk => tk.id === m.seat)).length
          : (final ? members.filter(m => final.find(e => e.seat === m.seat)?.state === "alive").length : members.length);
        const addK = members.reduce((s, m) => s + (liveKills[m.seat] || 0), 0);
        const addD = members.reduce((s, m) => s + (liveDeaths[m.seat] || 0), 0);
        const addF = members.reduce((s, m) => s + (liveFF[m.seat] || 0), 0);
        ui.nameEl.textContent = `${info.label} · ${info.count}×${info.model}`;
        ui.aliveEl.textContent = `存活 ${aliveNow}/${info.count}`;
        ui.scoreVal.textContent = String(info.score);
        ui.killsEl.textContent = String(info.kills + addK);
        ui.deathsEl.textContent = String(info.deaths + addD);
        ui.ffEl.textContent = String((info.friendly_kills || 0) + addF);
      }
    }
  }
  const progress = "已完成 " + summary.rounds.length + " 局";
  if (completed.textContent !== progress) completed.textContent = progress;
  if (reviewLink) {
    reviewLink.href = "/results?id=" + encodeURIComponent(id);
    reviewLink.hidden = summary.rounds.length === 0;
  }
}
function showPlayerItem(frame) {
  const tps = summary.ticks_per_second || 60;
  const active = new Map();
  for (const shot of frame?.projectiles || []) {
    if (shot.kind === "guided" || shot.kind === "burst") active.set(shot.owner_id, shot.kind);
  }
  for (const row of roster) {
    const {heldItem} = cards[row.seat];
    if (!heldItem) continue;
    const vehicle = frame?.tanks?.find(tank => tank.id === row.seat);
    const item = frame?.items ? frame.items[row.seat] : (row.seat === player?.seat ? frame?.player_item : null);
    const parts = [];
    if (vehicle?.shield_ticks > 0) {
      parts.push("护盾激活 " + (vehicle.shield_ticks / tps).toFixed(1) + "s");
    }
    if (item?.kind) {
      const hint = row.kind === "human"
        ? (item.kind === "shield" ? " (按J开启)" : item.kind === "burst" ? " (按J发射)" : "")
        : "";
      parts.push(initial.items[item.kind] + " ×" + item.charges + hint);
    }
    if (active.get(row.seat) === "guided") {
      parts.push("手控弹飞行中");
    }
    if (active.get(row.seat) === "burst") {
      parts.push(row.kind === "human" ? "爆裂弹飞行中 (按J引爆)" : "爆裂弹飞行中");
    }
    const label = parts.join(" · ");
    if (label !== heldItem.textContent) heldItem.textContent = label;
    heldItem.classList.toggle("shield-active", Boolean(vehicle?.shield_ticks > 0));
    heldItem.hidden = !label;
  }
}
function showClock(ticks) {
  const message = "第 " + run.number + " 局 · " + clock(ticks);
  if (clockDisplay.textContent !== message) clockDisplay.textContent = message;
  clockDisplay.hidden = false;
}
function showBufferStatus(frame) {
  const ticks = frame?.buffer_ticks || 0;
  const tps = summary.ticks_per_second || 60;
  const message = ticks > 0 ? "存活判定中 " + (ticks / tps).toFixed(1) + "s…" : "";
  if (status.textContent !== message) status.textContent = message;
}
function cancelAutoNext() {
  if (nextTimer !== null) {
    clearTimeout(nextTimer);
    nextTimer = null;
  }
  if (countdownTimer !== null) {
    clearInterval(countdownTimer);
    countdownTimer = null;
  }
}
function scheduleNextRound(prefix) {
  cancelAutoNext();
  if (settling || !initial.can_start) return;
  let remaining = Math.ceil(AUTO_NEXT_MS / 1000);
  const renderCountdown = () => {
    status.textContent = prefix + " · " + remaining + " 秒后进入下一局";
  };
  renderCountdown();
  countdownTimer = setInterval(() => {
    remaining = Math.max(1, remaining - 1);
    renderCountdown();
  }, 1000);
  nextTimer = setTimeout(() => {
    cancelAutoNext();
    if (!settling && initial.can_start) startRound();
  }, AUTO_NEXT_MS);
}
function sendInput() {
  if (!run?.token || !player) return;
  const body = JSON.stringify({token:run.token, round:run.number, keys:[...keys]});
  inputQueue = inputQueue.then(() => fetch("/api/input", {
    method:"POST", headers:{"Content-Type":"application/json"}, body,
  })).catch(() => {});
}
function releaseKeys() {
  if (!keys.size) return;
  keys.clear();
  sendInput();
}
function handleKey(event, pressed) {
  if (settling || !run?.token || !player || !driverKeys.has(event.code)) return;
  event.preventDefault();
  if (pressed === keys.has(event.code)) return;
  if (pressed) keys.add(event.code);
  else keys.delete(event.code);
  sendInput();
}
window.addEventListener("keydown", event => handleKey(event, true));
window.addEventListener("keyup", event => handleKey(event, false));
window.addEventListener("blur", releaseKeys);
document.addEventListener("visibilitychange", () => { if (document.hidden) releaseKeys(); });

function closeRound() {
  run?.stream.close();
  run = null;
  keys.clear();
  showPlayerItem();
  clockDisplay.hidden = true;
}
async function refreshSummary() {
  try {
    const response = await fetch("/api/summary?id=" + encodeURIComponent(id));
    if (!response.ok) return;
    summary = await response.json();
    if (summary.settled_at) {
      location.replace("/results?id=" + encodeURIComponent(id));
      return;
    }
    scoreboard();
  } catch {
    // The current screen remains usable if the connection comes back.
  }
}
let lastBoxCount = 0;
function updateAudioScene(frame) {
  if (!frame) return;
  const aliveCount = frame.tanks ? frame.tanks.length : 0;
  const hasBoxes = Boolean(frame.boxes && frame.boxes.length > 0);
  if ((frame.boxes?.length || 0) > lastBoxCount) {
    audio.playEvents([{kind: "box_spawned"}]);
  }
  lastBoxCount = frame.boxes?.length || 0;
  if (frame.buffer_ticks > 0) {
    audio.setScene("buffer", 0.9);
  } else if (aliveCount <= 2 || hasBoxes) {
    audio.setScene("duel", 1.5);
  } else {
    audio.setScene("battle", 1.8);
  }
}

function startRound() {
  cancelAutoNext();
  if (settling || !initial.can_start || run) return;
  status.textContent = "正在准备本局…";
  const stream = new EventSource("/api/live?id=" + encodeURIComponent(id));
  run = {stream};
  canvas.focus({preventScroll:true});
  stream.onmessage = event => {
    if (settling || run?.stream !== stream) return;
    const packet = JSON.parse(event.data);
    if (packet.type === "round") {
      run.token = packet.token;
      run.number = packet.number;
      keys.clear();
      lastBoxCount = packet.frame?.boxes?.length || 0;
      arena.start(packet.arena, packet.frame, names);
      scoreboard(packet.frame, packet.kills, false, packet.deaths, packet.friendly_kills);
      showPlayerItem(packet.frame);
      status.textContent = "";
      showClock(packet.frame.time_left_ticks);
      updateAudioScene(packet.frame);
    } else if (packet.type === "frame") {
      arena.update(packet.frame, packet.events);
      scoreboard(packet.frame, packet.kills, false, packet.deaths, packet.friendly_kills);
      showPlayerItem(packet.frame);
      showClock(packet.frame.time_left_ticks);
      showBufferStatus(packet.frame);
      updateAudioScene(packet.frame);
      audio.playEvents(packet.events);
    } else if (packet.type === "round_end") {
      summary = packet.summary;
      arena.finish(packet.frame, packet.events);
      audio.playEvents(packet.events);
      closeRound();
      scoreboard(packet.frame, [], true, [], []);
      const finished = summary.rounds.at(-1);
      const winner = finished.entrants.find(row => row.score === 1);
      audio.playRoundEnd(Boolean(winner));
      audio.setScene("menu", 1.4);
      let outcome = REASONS[finished.reason] || "无人得分";
      if (isTeamMode && finished.winner_team) {
        outcome = (finished.winner_team === "red" ? "红队" : "蓝队") + "获胜 · 得 1 分";
      } else if (winner) {
        outcome = names[winner.seat] + "得 1 分";
      }
      const prefix = "第 " + finished.number + " 局结束 · " + outcome;
      status.textContent = prefix;
      scheduleNextRound(prefix);
    } else if (packet.type === "failed") {
      cancelAutoNext();
      arena.finish();
      closeRound();
      status.textContent = packet.message;
    }
  };
  stream.onerror = () => {
    if (settling || run?.stream !== stream) return;
    cancelAutoNext();
    arena.finish();
    closeRound();
    status.textContent = "对战连接已中断。";
    refreshSummary();
  };
}
settle.onclick = async () => {
  settling = true;
  cancelAutoNext();
  settle.disabled = true;
  try {
    const response = await fetch("/api/settle", {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({id}),
    });
    if (!response.ok) throw Error("settle");
    closeRound();
    location.href = "/results?id=" + encodeURIComponent(id);
  } catch {
    settling = false;
    settle.disabled = false;
    status.textContent = "结算失败，请重试。";
  }
};
window.addEventListener("pagehide", () => {
  cancelAutoNext();
  closeRound();
});

mountAudioControl(document.querySelector("#battle-audio-slot"), {compact: true});
scoreboard();
if (initial.can_start) startRound();
else status.textContent = "历史对战";
