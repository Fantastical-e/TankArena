import {fmtBytes} from "/shared.js";

const initial = JSON.parse(document.querySelector("#initial").textContent);
const practice = document.querySelector("#practice");
const watch = document.querySelector("#watch");
const watchStatus = document.querySelector("#watch-status");
const matchError = document.querySelector("#match-error");
const archiveMeta = document.querySelector("#archive-meta");
let creating = false;

const canWatch = initial.ai_count >= 2 && initial.ai_count <= initial.names.length;
watch.disabled = !canWatch;
watchStatus.textContent = canWatch ? initial.ai_count + " 个策略" : "需要 2 至 " + initial.names.length + " 个策略";
if (initial.has_ai) practice.firstChild.textContent = "玩家对战 AI（黑车） ";
if (initial.notice) {
  matchError.textContent = initial.notice;
  matchError.hidden = false;
}
if (initial.archive_stats && archiveMeta) {
  const st = initial.archive_stats;
  const parts = [`${st.series_count} 场`, `${st.round_count} 局`];
  if (st.replay_count > 0) parts.push(`${st.replay_count} 局可回放`);
  parts.push(fmtBytes(st.file_bytes));
  archiveMeta.textContent = parts.join(" · ") + " →";
}

async function createSeries(mode) {
  if (creating) return;
  creating = true;
  practice.disabled = true;
  watch.disabled = true;
  matchError.hidden = true;
  try {
    const response = await fetch("/api/series", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({mode, player_seat: null}),
    });
    if (!response.ok) {
      const error = await response.json();
      throw Error(error.error || "创建比赛失败，请重试。");
    }
    const {id} = await response.json();
    location.href = "/battle?id=" + encodeURIComponent(id);
  } catch (error) {
    creating = false;
    practice.disabled = false;
    watch.disabled = !canWatch;
    matchError.textContent = error.message || "创建比赛失败，请重试。";
    matchError.hidden = false;
  }
}

watch.onclick = () => createSeries("ai");
practice.onclick = () => createSeries("human");
