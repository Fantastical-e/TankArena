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
const labels = {alive:"存活", eliminated:"已淘汰", forfeit:"判负"};
let summary = initial.summary;
const roster = [...summary.ranking].sort((a,b) => a.seat-b.seat);
const player = roster.find(row => row.kind === "human");
const id = summary.id;
const names = roster.map(row => row.name);
const arena = createArena(canvas, {...initial,names});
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
  const scoreLabel = text("span", "积分"), killLabel = text("span", "击杀"), deathLabel = text("span", "死亡");
  scoreLabel.prepend(score);
  killLabel.prepend(kills);
  deathLabel.prepend(deaths);
  stats.append(scoreLabel, killLabel, deathLabel);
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
const split = Math.ceil(cards.length / 2);
document.querySelector("#teams-left").replaceChildren(...cards.slice(0, split).map(entry => entry.card));
document.querySelector("#teams-right").replaceChildren(...cards.slice(split).map(entry => entry.card));

function scoreboard(frame, liveKills = [], finished = false, liveDeaths = []) {
  const final = summary.rounds.at(-1)?.entrants;
  const state = frame && !finished
    ? names.map((_,seat) => frame.tanks.some(tank => tank.id === seat)
      ? (roster[seat].controller === "stationary" ? "暂停" : "存活") : "已出局")
    : names.map((_,seat) => final ? labels[final.find(row => row.seat === seat).state] : "待开局");
  const ammo = frame?.ammo || names.map(() => final ? null : initial.ammo_capacity);
  const signature = JSON.stringify([summary.ranking, state, ammo, liveKills, liveDeaths]);
  if (signature !== lastScoreboard) {
    lastScoreboard = signature;
    for (const row of summary.ranking) {
      const {card, state:label, score, kills, deaths, ammoLabel, cells} = cards[row.seat];
      const remaining = ammo[row.seat];
      label.textContent = state[row.seat];
      card.classList.toggle("eliminated", ["淘汰", "已淘汰", "判负", "已出局"].includes(state[row.seat]));
      score.textContent = row.score;
      kills.textContent = row.kills + (liveKills[row.seat] || 0);
      deaths.textContent = (row.deaths || 0) + (liveDeaths[row.seat] || 0);
      ammoLabel.textContent = remaining === null ? "弹药 —" : "弹药 "+remaining+"/"+initial.ammo_capacity;
      for (const [index, cell] of cells.entries()) cell.classList.toggle("loaded", index < remaining);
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
    if (frame?.projectiles?.some(shot => shot.kind === "guided" && shot.owner_id === row.seat)) {
      parts.push("手控弹飞行中");
    }
    if (frame?.projectiles?.some(shot => shot.kind === "burst" && shot.owner_id === row.seat)) {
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
      scoreboard(packet.frame, packet.kills, false, packet.deaths);
      showPlayerItem(packet.frame);
      status.textContent = "";
      showClock(packet.frame.time_left_ticks);
      updateAudioScene(packet.frame);
    } else if (packet.type === "frame") {
      arena.update(packet.frame, packet.events);
      scoreboard(packet.frame, packet.kills, false, packet.deaths);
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
      scoreboard(packet.frame, [], true, []);
      const finished = summary.rounds.at(-1);
      const winner = finished.entrants.find(row => row.score === 1);
      audio.playRoundEnd(Boolean(winner));
      audio.setScene("menu", 1.4);
      const outcome = winner ? names[winner.seat]+"得 1 分" : "无人得分";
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
