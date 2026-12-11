import {audio, mountAudioControl} from "/audio.js";

const initial = JSON.parse(document.querySelector("#initial").textContent);
const practice = document.querySelector("#practice");
const watch = document.querySelector("#watch");
const matchError = document.querySelector("#match-error");
let creating = false;

const canWatch = initial.ai_count >= 2 && initial.ai_count <= initial.names.length;
watch.disabled = !canWatch;
if (initial.notice) {
  matchError.textContent = initial.notice;
  matchError.hidden = false;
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
mountAudioControl(document.querySelector("#menu-audio-slot"), {dark: true, compact: true});
audio.setScene("menu", 1.8);
