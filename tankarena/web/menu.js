import {createArena} from "/arena.js";

const initial = JSON.parse(document.querySelector("#initial").textContent);
createArena(document.querySelector("canvas"), initial);
const choices = [...document.querySelectorAll("[data-mode]")];
const error = document.querySelector("#error");
const picker = document.querySelector("#seat-picker");
const form = document.querySelector("#seat-form");
const confirm = document.querySelector("#confirm-seat");
const cancel = document.querySelector("#cancel-seat");
const seatError = document.querySelector("#seat-error");
const options = document.querySelector("#seat-options");
let creating = false;

for (const [seat, name] of initial.names.entries()) {
  const option = document.createElement("label");
  option.className = "seat-option";
  const radio = document.createElement("input");
  radio.type = "radio";
  radio.name = "player_seat";
  radio.value = seat;
  radio.required = true;
  const icon = document.createElement("canvas");
  icon.width = 62;
  icon.height = 72;
  icon.setAttribute("aria-hidden", "true");
  drawTank(icon.getContext("2d"), 31, 38, -Math.PI/2, initial.colors[seat], initial.tank);
  const title = document.createElement("strong");
  title.textContent = name;
  option.append(radio, icon, title);
  options.append(option);
}

async function createSeries(payload, feedback) {
  if (creating) return;
  creating = true;
  for (const choice of choices) choice.disabled = true;
  confirm.disabled = cancel.disabled = true;
  feedback.hidden = true;
  try {
    const response = await fetch("/api/series", {
      method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(payload),
    });
    if (!response.ok) throw Error("create");
    const {id} = await response.json();
    location.href = "/battle?id=" + encodeURIComponent(id);
  } catch {
    creating = false;
    for (const choice of choices) choice.disabled = false;
    cancel.disabled = false;
    confirm.disabled = !form.elements.player_seat.value;
    feedback.textContent = "创建比赛失败，请重试。";
    feedback.hidden = false;
  }
}

document.querySelector('[data-mode="ai"]').onclick = () => createSeries({mode:"ai"}, error);
document.querySelector('[data-mode="human"]').onclick = () => {
  form.reset();
  seatError.hidden = true;
  confirm.disabled = true;
  picker.showModal();
};
form.onchange = () => { confirm.disabled = creating || !form.elements.player_seat.value; };
form.onsubmit = event => {
  event.preventDefault();
  const seat = form.elements.player_seat.value;
  if (seat && !confirm.disabled) createSeries({mode:"human", player_seat:Number(seat)}, seatError);
};
cancel.onclick = () => picker.close();
picker.addEventListener("cancel", event => { if (creating) event.preventDefault(); });
