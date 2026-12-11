import {audio, mountAudioControl} from "/audio.js";

const initial = JSON.parse(document.querySelector("#initial").textContent);
const practice = document.querySelector("#practice");
const watch = document.querySelector("#watch");
const teamBtn = document.querySelector("#team-battle");
const matchError = document.querySelector("#match-error");

const teamModal = document.querySelector("#team-modal");
const teamModalClose = document.querySelector("#team-modal-close");
const teamModalCancel = document.querySelector("#team-modal-cancel");
const teamModalStart = document.querySelector("#team-modal-start");
const teamModalError = document.querySelector("#team-modal-error");
const redModelSel = document.querySelector("#red-model");
const blueModelSel = document.querySelector("#blue-model");
const redCountsEl = document.querySelector("#red-counts");
const blueCountsEl = document.querySelector("#blue-counts");
const blueCapPill = document.querySelector("#blue-cap-pill");
const teamPreview = document.querySelector("#team-preview-line");

let creating = false;
const teamModels = initial.team_models || [];
const maxTotal = initial.team_max_total || 6;

const canWatch = initial.ai_count >= 2 && initial.ai_count <= initial.names.length;
const canTeam = teamModels.length >= 1;
watch.disabled = !canWatch;
teamBtn.disabled = !canTeam;
if (initial.notice) {
  matchError.textContent = initial.notice;
  matchError.hidden = false;
}

let redCount = Math.min(3, Math.max(1, maxTotal - 1));
let blueCount = Math.min(3, maxTotal - redCount);

function populateTeamSelects() {
  redModelSel.replaceChildren();
  blueModelSel.replaceChildren();
  for (const m of teamModels) {
    const o1 = document.createElement("option");
    o1.value = m.name;
    o1.textContent = m.name;
    redModelSel.append(o1);
    const o2 = document.createElement("option");
    o2.value = m.name;
    o2.textContent = m.name;
    blueModelSel.append(o2);
  }
  const names = teamModels.map(m => m.name);
  if (names.includes("Gemini")) redModelSel.value = "Gemini";
  if (names.includes("ChatGPT")) blueModelSel.value = "ChatGPT";
  else if (names.length > 1) blueModelSel.value = names[1];
}

function renderCountPills() {
  const maxRed = maxTotal - 1;
  redCount = Math.max(1, Math.min(maxRed, redCount));
  const maxBlue = maxTotal - redCount;
  if (blueCount > maxBlue) blueCount = maxBlue;
  blueCount = Math.max(1, blueCount);

  redCountsEl.replaceChildren();
  for (let n = 1; n <= maxRed; n++) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "count-pill" + (n === redCount ? " active" : "");
    btn.textContent = `${n} 辆`;
    btn.setAttribute("aria-pressed", String(n === redCount));
    btn.onclick = () => {
      redCount = n;
      renderCountPills();
    };
    redCountsEl.append(btn);
  }

  blueCountsEl.replaceChildren();
  for (let n = 1; n <= maxRed; n++) {
    const btn = document.createElement("button");
    btn.type = "button";
    const allowed = n <= maxBlue;
    btn.disabled = !allowed;
    btn.className = "count-pill" + (n === blueCount ? " active" : "");
    btn.textContent = `${n} 辆`;
    btn.setAttribute("aria-pressed", String(n === blueCount));
    btn.onclick = () => {
      if (!allowed) return;
      blueCount = n;
      renderCountPills();
    };
    blueCountsEl.append(btn);
  }

  blueCapPill.textContent = maxBlue === 1 ? "剩余仅可选 1 辆" : `剩余可选 1–${maxBlue} 辆`;
  const rm = redModelSel.value || "—";
  const bm = blueModelSel.value || "—";
  const total = redCount + blueCount;
  teamPreview.textContent =
    `对阵预览：红队 ${redCount}×${rm}（1–${redCount}号） vs 蓝队 ${blueCount}×${bm}（1–${blueCount}号） · 共 ${total}/${maxTotal} 辆`;
}

if (canTeam) {
  populateTeamSelects();
  renderCountPills();
  redModelSel.onchange = renderCountPills;
  blueModelSel.onchange = renderCountPills;
}

function openTeamModal() {
  if (!canTeam) return;
  teamModalError.hidden = true;
  renderCountPills();
  teamModal.hidden = false;
}

function closeTeamModal() {
  if (creating) return;
  teamModal.hidden = true;
}

async function createSeries(mode, extra = {}, errorTarget = matchError) {
  if (creating) return;
  creating = true;
  practice.disabled = true;
  watch.disabled = true;
  teamBtn.disabled = true;
  teamModalStart.disabled = true;
  errorTarget.hidden = true;
  try {
    const response = await fetch("/api/series", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({mode, player_seat: null, ...extra}),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw Error(error.error || "创建比赛失败，请重试。");
    }
    const {id} = await response.json();
    location.href = "/battle?id=" + encodeURIComponent(id);
  } catch (error) {
    creating = false;
    practice.disabled = false;
    watch.disabled = !canWatch;
    teamBtn.disabled = !canTeam;
    teamModalStart.disabled = false;
    errorTarget.textContent = error.message || "创建比赛失败，请重试。";
    errorTarget.hidden = false;
  }
}

watch.onclick = () => createSeries("ai");
practice.onclick = () => createSeries("human");
teamBtn.onclick = openTeamModal;
teamModalClose.onclick = closeTeamModal;
teamModalCancel.onclick = closeTeamModal;
teamModal.onclick = event => {
  if (event.target === teamModal) closeTeamModal();
};
window.addEventListener("keydown", event => {
  if (event.key === "Escape" && !teamModal.hidden) closeTeamModal();
});
teamModalStart.onclick = () => createSeries("team", {
  red_model: redModelSel.value,
  red_count: redCount,
  blue_model: blueModelSel.value,
  blue_count: blueCount,
}, teamModalError);

mountAudioControl(document.querySelector("#menu-audio-slot"), {dark: true, compact: true});
audio.setScene("menu", 1.8);
