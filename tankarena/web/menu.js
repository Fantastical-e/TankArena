const initial = JSON.parse(document.querySelector("#initial").textContent);
const practice = document.querySelector("#practice");
const watch = document.querySelector("#watch");
const watchStatus = document.querySelector("#watch-status");
const matchError = document.querySelector("#match-error");
const picker = document.querySelector("#seat-picker");
const form = document.querySelector("#seat-form");
const confirm = document.querySelector("#confirm-seat");
const cancel = document.querySelector("#cancel-seat");
const seatError = document.querySelector("#seat-error");
const options = document.querySelector("#seat-options");
let creating = false;
const canWatch = initial.ai_count >= 2 && initial.ai_count <= initial.names.length;
watch.disabled = !canWatch;
watchStatus.textContent = canWatch ? initial.ai_count + " 个策略" : "需要 2 至 4 个策略";
if (initial.green_reserved) practice.firstChild.textContent = "玩家对战 AI ";
if (initial.notice) {
  matchError.textContent = initial.notice;
  matchError.hidden = false;
}

for (const [seat, name] of initial.names.entries()) {
  const option = document.createElement("label");
  option.className = "seat-option";
  const radio = document.createElement("input");
  radio.type = "radio";
  radio.name = "player_seat";
  radio.value = seat;
  radio.required = true;
  radio.disabled = initial.green_reserved && seat === 1;
  const swatch = document.createElement("span");
  swatch.className = "seat-color";
  swatch.style.backgroundColor = initial.colors[seat];
  swatch.setAttribute("aria-hidden", "true");
  const label = document.createElement("strong");
  label.textContent = radio.disabled ? name + " · AI" : name;
  option.append(radio, swatch, label);
  options.append(option);
}

async function createSeries(mode, seat = null) {
  if (creating) return;
  creating = true;
  practice.disabled = true;
  watch.disabled = true;
  confirm.disabled = cancel.disabled = true;
  seatError.hidden = true;
  matchError.hidden = true;
  try {
    const response = await fetch("/api/series", {
      method: "POST", headers: {"Content-Type":"application/json"},
      body: JSON.stringify({mode, player_seat:seat}),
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
    cancel.disabled = false;
    confirm.disabled = !form.elements.player_seat.value;
    const feedback = mode === "human" ? seatError : matchError;
    feedback.textContent = error.message || "创建比赛失败，请重试。";
    feedback.hidden = false;
  }
}

watch.onclick = () => createSeries("ai");
practice.onclick = () => {
  form.reset();
  seatError.hidden = true;
  confirm.disabled = true;
  picker.showModal();
};
form.onchange = () => { confirm.disabled = creating || !form.elements.player_seat.value; };
form.onsubmit = event => {
  event.preventDefault();
  const seat = form.elements.player_seat.value;
  if (seat && !confirm.disabled) createSeries("human", Number(seat));
};
cancel.onclick = () => picker.close();
picker.addEventListener("cancel", event => { if (creating) event.preventDefault(); });
