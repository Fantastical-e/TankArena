import {createReplayTrack} from "/arena.js";
import {initialState, dataUrl, el, fmtDuration} from "/shared.js";

const {options, chosen, players, pairs, skipped = {}} = initialState();
const id = key => document.getElementById(key);
const sides = ["a", "b"];
const labels = {all: "全部", a: "仅 A 胜", b: "仅 B 胜", both: "均胜", neither: "均未胜", flagged: "异常"};
const origins = {target: "对照席", other: "其他车辆", both: "多席同时"};
const outcome = pair => pair.a.win ? (pair.b.win ? "both" : "a") : (pair.b.win ? "b" : "neither");
const flagged = pair => pair.a.flagged || pair.b.flagged;
const available = pair => pair.a.replay && pair.b.replay;
const groups = {
  all: pairs, a: [], b: [], both: [], neither: [], flagged: pairs.filter(flagged),
};
for (const pair of pairs) groups[outcome(pair)].push(pair);

function setupBatches() {
  const picker = id("batch");
  if (!chosen) picker.add(new Option(options.length ? "请选择批次" : "暂无批次", ""));
  options.forEach(({owner, batch, cases}, index) => {
    const active = owner === chosen?.owner && batch === chosen?.batch;
    picker.add(new Option(owner + " · " + batch + " (" + cases + ")", index, active, active));
  });
  picker.disabled = !options.length;
  picker.onchange = () => {
    const selected = options[picker.value];
    if (!selected) return;
    const query = new URLSearchParams({db: "lab", lab_owner: selected.owner, lab_batch: selected.batch});
    location.assign("/compare?" + query);
  };
  if (chosen) id("sample-size").textContent = chosen.owner + " · " + pairs.length + " 对有效记录";
  const notes = [];
  if (skipped.pending) notes.push(skipped.pending + " 张尚未配齐");
  if (skipped.mismatch) notes.push(skipped.mismatch + " 张条件不一致，已排除");
  if (groups.flagged.length) notes.push(groups.flagged.length + " 对存在超时、重启或判负");
  id("sample-notes").textContent = notes.join(" · ");
  id("sample-notes").hidden = !notes.length;
  if (!pairs.length) {
    id("empty-batch").hidden = false;
    id("empty-batch").textContent = !options.length ? "实验库中还没有同图对照记录。"
      : chosen ? "这个批次暂无符合配对条件的记录。" : "未找到指定批次，请重新选择。";
  }
}

function setupOverview() {
  id("pair-summary").hidden = id("review").hidden = false;
  sides.forEach((key, index) => {
    const player = players[index];
    id(key + "-name").textContent = player.name;
    id(key + "-sha").textContent = player.sha;
    id(key + "-wins").append(groups[key].length + groups.both.length, el("small", "胜"));
  });
  const delta = groups.b.length - groups.a.length;
  id("result-delta").textContent = !delta ? "胜局持平"
    : (delta > 0 ? "B" : "A") + " 多赢 " + Math.abs(delta) + " 局";
  for (const key of ["a", "both", "neither", "b"]) {
    const color = "var(--" + key + ")";
    const count = groups[key].length;
    if (count) {
      const bar = el("span");
      bar.style.flex = String(count);
      bar.style.background = color;
      id("breakdown").append(bar);
    }
    const label = el("span", labels[key] + " " + count);
    label.style.setProperty("--swatch", color);
    id("legend").append(label);
  }
  const sourceLabels = {all: "全部动作", target: "对照席先变", other: "其他车辆先变",
    both: "同时改变", same: "动作一致", unavailable: "缺少动作"};
  for (const [value, label] of Object.entries(sourceLabels)) {
    const count = withOrigin(pairs, value).length;
    if (count) id("origin").add(new Option(label + " " + count, value));
  }
  id("origin").onchange = () => filterBy(filter, selected.number);
  for (const [key, records] of Object.entries(groups)) {
    if (!records.length) continue;
    const button = el("button", labels[key] + " " + records.length);
    button.type = "button";
    button.dataset.filter = key;
    button.onclick = () => filterBy(key, selected.number);
    id("filters").append(button);
  }
}

let selected = null, filter = "all", pending = null, visible = [];
let tracks = [], tick = 0, end = 0, tps = 60, raf = null, previous = null;
const boards = document.querySelector(".pair-boards");

function withOrigin(records, origin) {
  return origin === "all" ? records
    : records.filter(pair => (pair.difference?.origin ?? "unavailable") === origin);
}

function filterBy(key, wanted) {
  const origin = id("origin").value;
  filter = Object.hasOwn(groups, key) && withOrigin(groups[key], origin).length ? key : "all";
  for (const button of id("filters").children) {
    const value = button.dataset.filter;
    const count = withOrigin(groups[value], origin).length;
    button.textContent = labels[value] + " " + count;
    button.disabled = !count;
    button.setAttribute("aria-pressed", String(value === filter));
  }
  visible = withOrigin(groups[filter], origin);
  id("case").replaceChildren(...visible.map(pair => {
    const label = "第 " + pair.number + " 图 · " + labels[outcome(pair)] + (flagged(pair) ? " · 异常" : "");
    return new Option(label, pair.number);
  }));
  const pair = visible.find(p => p.number === wanted) ||
    visible.find(p => available(p) && p.a.win !== p.b.win) || visible.find(available) || visible[0];
  choose(pair);
}

function showMessage(message, error = false) {
  const box = id("compare-message");
  box.textContent = message;
  box.classList.toggle("error", error);
  box.hidden = !message;
}

async function readReplay(entry, signal) {
  const query = new URLSearchParams({id: entry.id, round: "1"});
  const response = await fetch(dataUrl("/api/replay?" + query), {signal});
  if (response.status === 422) throw Error("回放记录损坏或格式不兼容，无法同步播放。");
  if (!response.ok) throw Error("回放读取失败，请稍后重试。");
  const data = await response.json();
  if (data.series_id !== entry.id || !data.frames?.length || !data.verified || data.ticks !== entry.duration) {
    throw Error("回放未通过原始记录校验，已停用同步播放。可单独回看核实。");
  }
  return data;
}

function describeControls([move, turn, fire, missile]) {
  const controls = [move ? (move > 0 ? "前进" : "后退") : "",
    turn ? (turn > 0 ? "右转" : "左转") : "", fire ? "扣扳机" : "",
    missile ? (missile > 0 ? "弹头右转" : "弹头左转") : ""];
  return controls.filter(Boolean).join("＋") || "无操作";
}

function describe(pair) {
  const diff = pair.difference;
  id("map-label").textContent = "席位 " + (pair.seat + 1) + " · 地图 " + pair.map + " · v" + pair.ruleset;
  const label = id("diff-label");
  if (diff?.tick == null) {
    label.textContent = diff ? "共同区间内动作一致" : "缺少可比较的动作流";
  } else {
    const who = origins[diff.origin] + (diff.count > 1 ? "，展示席位 " : " ") + (diff.seat + 1);
    label.textContent = "第 " + (diff.tick + 1) + " 步首次分歧 · " + who;
    for (const key of sides) label.append(el("span", key.toUpperCase() + " " + describeControls(diff[key]), "side-" + key));
  }
  id("first-diff").disabled = diff?.tick == null;
  for (const key of sides) {
    const arm = pair[key];
    id(key + "-result").textContent = arm.win ? "获胜" : "未胜";
    id(key + "-stats").textContent = arm.kills + " 击杀 · " + (arm.boxes ?? "—") + " 拾取";
    id(key + "-death").disabled = arm.death == null;
    const link = id(key + "-link");
    link.hidden = !arm.replay;
    link.href = dataUrl("/replay?" + new URLSearchParams({id: arm.id, round: "1"}));
    const canvas = id(key + "-board");
    canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
  }
}

async function choose(pair) {
  const index = visible.indexOf(pair);
  id("case").selectedIndex = index;
  id("prev").disabled = index === 0;
  id("next").disabled = index === visible.length - 1;
  const params = new URLSearchParams({case: pair.number, filter});
  if (id("origin").value !== "all") params.set("origin", id("origin").value);
  history.replaceState(null, "", "#" + params);
  if (selected === pair && tracks.length) return;
  pause();
  pending?.abort();
  tracks = [];
  selected = pair;
  tick = 0;
  id("controls").disabled = true;
  id("time").textContent = id("tick").textContent = "";
  id("scrub").value = "0";
  boards.setAttribute("aria-busy", "false");
  describe(pair);
  if (!available(pair)) {
    showMessage("这组记录缺少完整回放，仍可查看胜负和统计。");
    return;
  }
  const request = pending = new AbortController();
  boards.setAttribute("aria-busy", "true");
  showMessage("正在重建两局回放…");
  try {
    const replays = await Promise.all(sides.map(key => readReplay(pair[key], request.signal)));
    if (request.signal.aborted) return;
    tps = replays[0].ticks_per_second;
    if (!tps || tps !== replays[1].ticks_per_second) throw Error("两局时间基准不一致。");
    end = Math.max(...replays.map(r => r.ticks));
    const style = getComputedStyle(boards);
    tracks = replays.map((r, i) => createReplayTrack(id(sides[i] + "-board"), r, {
      seat: pair.seat, color: style.getPropertyValue("--" + sides[i]).trim(),
    }));
    id("scrub").max = String(end);
    id("controls").disabled = false;
    showMessage("");
    seek(pair.difference?.tick == null ? 0 : pair.difference.tick + 1);
  } catch (err) {
    if (request.signal.aborted) return;
    request.abort();
    tracks = [];
    id("controls").disabled = true;
    showMessage(err.message || "回放重建失败。", true);
  } finally {
    if (pending === request) boards.setAttribute("aria-busy", "false");
  }
}

function draw(time) {
  tick = Math.min(end, Math.max(0, time));
  for (const track of tracks) track.draw(tick);
  id("scrub").value = String(Math.round(tick));
  id("tick").textContent = "步 " + Math.round(tick) + " / " + end;
  id("time").textContent = fmtDuration(tick, tps, true) + " / " + fmtDuration(end, tps, true);
}

function pause() {
  if (raf !== null) cancelAnimationFrame(raf);
  raf = previous = null;
  id("play").textContent = "播放";
}

function seek(time) {
  pause();
  if (tracks.length) draw(time);
}

function animate(now) {
  const elapsed = previous === null ? 0 : Math.min(100, now - previous);
  previous = now;
  draw(tick + elapsed * tps * Number(id("speed").value) / 1000);
  if (tick >= end) pause();
  else raf = requestAnimationFrame(animate);
}

function toggle() {
  if (!tracks.length) return;
  if (raf !== null) return pause();
  if (tick >= end) draw(0);
  id("play").textContent = "暂停";
  raf = requestAnimationFrame(animate);
}

id("case").onchange = () => choose(visible[id("case").selectedIndex]);
id("prev").onclick = () => choose(visible[id("case").selectedIndex - 1]);
id("next").onclick = () => choose(visible[id("case").selectedIndex + 1]);
id("scrub").oninput = event => seek(Number(event.target.value));
id("play").onclick = toggle;
id("back").onclick = () => seek(Math.round(tick) - 1);
id("forward").onclick = () => seek(Math.round(tick) + 1);
id("begin").onclick = () => seek(0);
id("first-diff").onclick = () => seek(selected.difference.tick + 1);
for (const key of sides) {
  id(key + "-death").onclick = () => seek(selected[key].death - tps * 2);
  const syncLink = () => {
    const link = id(key + "-link");
    const url = new URL(link.href);
    url.searchParams.set("t", Math.min(selected[key].duration, Math.round(tick)));
    link.href = url.href;
  };
  id(key + "-link").onpointerdown = syncLink;
  id(key + "-link").onclick = syncLink;
}
document.addEventListener("visibilitychange", () => { if (document.hidden) pause(); });
window.addEventListener("keydown", event => {
  if (!tracks.length || event.metaKey || event.altKey || event.ctrlKey ||
      event.target.closest("input,select,button,summary,a,[contenteditable]")) return;
  if (event.code === "Space") toggle();
  else if (event.key === "ArrowLeft") seek(Math.round(tick) - 1);
  else if (event.key === "ArrowRight") seek(Math.round(tick) + 1);
  else return;
  event.preventDefault();
});

setupBatches();
if (pairs.length) {
  setupOverview();
  const params = new URLSearchParams(location.hash.slice(1));
  const wanted = params.has("case") ? Number(params.get("case")) : null;
  id("origin").value = params.get("origin") || "all";
  if (!id("origin").value) id("origin").value = "all";
  filterBy(params.get("filter"), wanted);
  if (Number.isInteger(wanted) && !pairs.some(p => p.number === wanted)) {
    const note = id("sample-notes");
    if (note.textContent) note.append(" · ");
    note.append("第 " + wanted + " 图未配齐或条件不一致，已切换到其他有效记录。");
    note.hidden = false;
  }
}
