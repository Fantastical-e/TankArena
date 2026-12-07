import {createArena} from "/arena.js";

const initial = JSON.parse(document.querySelector("#initial").textContent);
const canvas = document.querySelector("canvas");
const next = document.querySelector("#next");
const settle = document.querySelector("#settle");
const status = document.querySelector("#status");
const completed = document.querySelector("#completed");
const controls = document.querySelector("#controls");
const practiceControls = document.querySelector("#practice");
const itemSelect = document.querySelector("#practice-item");
const equip = document.querySelector("#equip");
const heldItem = document.querySelector("#held-item");
const fullscreen = document.querySelector("#fullscreen");
const keys = new Set();
const driverKeys = new Set(["KeyW", "KeyA", "KeyS", "KeyD", "KeyJ"]);
const labels = {alive:"存活", eliminated:"已淘汰", forfeit:"判负"};
let summary = initial.summary;
const roster = [...summary.ranking].sort((a,b) => a.seat-b.seat);
const player = roster.find(row => row.kind === "human");
const practice = summary.practice;
const mode = practice ? "道具练习" : player ? "人机对战" : "全 AI 对战";
const id = summary.id;
const names = roster.map(row => row.name);
const arena = createArena(canvas, {...initial,names});
let run = null, settling = false, lastScoreboard = "";
let inputQueue = Promise.resolve();
controls.hidden = !player;
practiceControls.hidden = !practice;
if (practice) {
  for (const code of ["KeyK", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"]) driverKeys.add(code);
  for (const [kind, name] of Object.entries(initial.items)) itemSelect.add(new Option(name, kind));
}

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
  if (kind === "human" && name !== "玩家") header.append(text("span", "玩家", "player-badge"));
  header.append(state);
  const icon = document.createElement("canvas");
  icon.className = "tank-icon";
  icon.width = 62;
  icon.height = 72;
  icon.setAttribute("aria-hidden", "true");
  drawTank(icon.getContext("2d"), 31, 38, -Math.PI/2, color, initial.tank);
  const stats = document.createElement("div");
  stats.className = "metrics";
  const score = text("strong", "0"), kills = text("strong", "0");
  const scoreLabel = text("span", "积分"), killLabel = text("span", "累计击杀");
  scoreLabel.prepend(score);
  killLabel.prepend(kills);
  stats.append(scoreLabel, killLabel);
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
  return {card,state,score,kills,ammoLabel,cells};
}
const cards = roster.map(row => displayName(row, initial.colors[row.seat]));
document.querySelector("#teams-left").replaceChildren(...cards.slice(0, 2).map(entry => entry.card));
document.querySelector("#teams-right").replaceChildren(...cards.slice(2).map(entry => entry.card));

function scoreboard(frame, liveKills = [], finished = false) {
  const final = summary.rounds.at(-1)?.entrants;
  const state = frame && !finished
    ? names.map((_,seat) => frame.tanks.some(tank => tank.id === seat)
      ? (practice && seat !== player.seat ? "暂停" : "存活") : "已出局")
    : names.map((_,seat) => final ? labels[final.find(row => row.seat === seat).state] : "待开局");
  const ammo = frame?.ammo || names.map(() => final ? null : initial.ammo_capacity);
  const signature = JSON.stringify([summary.ranking, state, ammo, liveKills]);
  if (signature !== lastScoreboard) {
    lastScoreboard = signature;
    for (const row of summary.ranking) {
      const {card, state:label, score, kills, ammoLabel, cells} = cards[row.seat];
      const remaining = ammo[row.seat];
      label.textContent = state[row.seat];
      card.classList.toggle("eliminated", ["淘汰", "判负", "已出局"].includes(state[row.seat]));
      score.textContent = row.score;
      kills.textContent = row.kills + (liveKills[row.seat] || 0);
      ammoLabel.textContent = remaining === null ? "弹药 —" : "弹药 "+remaining+"/"+initial.ammo_capacity;
      for (const [index, cell] of cells.entries()) cell.classList.toggle("loaded", index < remaining);
    }
  }
  const progress = mode + " · 已完成 " + summary.rounds.length + " 局";
  if (completed.textContent !== progress) completed.textContent = progress;
}
function showPracticeItem(frame) {
  if (!practice) return;
  equip.disabled = !run?.token || !frame?.tanks.some(tank => tank.id === player.seat);
  const item = frame?.practice_item;
  const label = item?.kind ? initial.items[item.kind] + " ×" + item.charges : "当前无道具";
  if (label !== heldItem.textContent) heldItem.textContent = label;
}
function showReady() {
  next.disabled = false;
  next.textContent = summary.rounds.length ? "下一局" : "开始首局";
}
function sendInput(action) {
  if (!run?.token || !player) return;
  const body = JSON.stringify({token:run.token, round:run.number, ...action});
  inputQueue = inputQueue.then(() => fetch("/api/input", {
    method:"POST", headers:{"Content-Type":"application/json"}, body,
  })).catch(() => {});
}
equip.onclick = () => {
  sendInput({item:itemSelect.value});
  canvas.focus({preventScroll:true});
};
function releaseKeys() {
  if (!keys.size) return;
  keys.clear();
  sendInput({keys:[...keys]});
}
function handleKey(event, pressed) {
  if (settling || !run?.token || !player || !driverKeys.has(event.code)) return;
  if (event.target === itemSelect) return;
  event.preventDefault();
  if (pressed === keys.has(event.code)) return;
  if (pressed) keys.add(event.code);
  else keys.delete(event.code);
  sendInput({keys:[...keys]});
}
window.addEventListener("keydown", event => handleKey(event, true));
window.addEventListener("keyup", event => handleKey(event, false));
window.addEventListener("blur", releaseKeys);
document.addEventListener("visibilitychange", () => { if (document.hidden) releaseKeys(); });

function closeRound() {
  run?.stream.close();
  run = null;
  keys.clear();
  showPracticeItem();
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
    showReady();
  } catch {
    // The current screen remains usable if the connection comes back.
  }
}
next.onclick = () => {
  next.disabled = true;
  next.textContent = "下一局";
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
      arena.start(packet.arena, packet.frame, names);
      scoreboard(packet.frame);
      showPracticeItem(packet.frame);
    } else if (packet.type === "frame") {
      arena.update(packet.frame, packet.events);
      scoreboard(packet.frame, packet.kills);
      showPracticeItem(packet.frame);
      const message = "第 " + run.number + " 局 · 剩余 " + clock(packet.frame.time_left_ticks);
      if (status.textContent !== message) status.textContent = message;
    } else if (packet.type === "round_end") {
      summary = packet.summary;
      arena.finish(packet.frame, packet.events);
      closeRound();
      scoreboard(packet.frame, [], true);
      const finished = summary.rounds.at(-1);
      const winner = finished.entrants.find(row => row.score === 1);
      const outcome = winner ? names[winner.seat]+"得 1 分" :
        finished.reason === "practice_eliminated" ? "玩家出局" : "无人得分";
      status.textContent = "第 " + finished.number + " 局结束 · " + outcome;
      showReady();
    } else if (packet.type === "failed") {
      arena.finish();
      closeRound();
      status.textContent = packet.message;
      showReady();
    }
  };
  stream.onerror = () => {
    if (settling || run?.stream !== stream) return;
    arena.finish();
    closeRound();
    status.textContent = "对战连接已中断。";
    showReady();
    refreshSummary();
  };
};
settle.onclick = async () => {
  settling = true;
  settle.disabled = next.disabled = true;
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
    if (!run) showReady();
  }
};

scoreboard();
showReady();
if (summary.rounds.length) status.textContent = "已恢复这场比赛，可继续下一局或结算。";
