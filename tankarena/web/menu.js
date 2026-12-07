const initial = JSON.parse(document.querySelector("#initial").textContent);
const practice = document.querySelector("#practice");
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
  const swatch = document.createElement("span");
  swatch.className = "seat-color";
  swatch.style.backgroundColor = initial.colors[seat];
  swatch.setAttribute("aria-hidden", "true");
  const label = document.createElement("strong");
  label.textContent = name;
  option.append(radio, swatch, label);
  options.append(option);
}

async function createSeries(seat) {
  if (creating) return;
  creating = true;
  practice.disabled = true;
  confirm.disabled = cancel.disabled = true;
  seatError.hidden = true;
  try {
    const response = await fetch("/api/series", {
      method: "POST", headers: {"Content-Type":"application/json"},
      body: JSON.stringify({mode:"human", player_seat:seat}),
    });
    if (!response.ok) throw Error("create");
    const {id} = await response.json();
    location.href = "/battle?id=" + encodeURIComponent(id);
  } catch {
    creating = false;
    practice.disabled = false;
    cancel.disabled = false;
    confirm.disabled = !form.elements.player_seat.value;
    seatError.textContent = "创建比赛失败，请重试。";
    seatError.hidden = false;
  }
}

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
  if (seat && !confirm.disabled) createSeries(Number(seat));
};
cancel.onclick = () => picker.close();
picker.addEventListener("cancel", event => { if (creating) event.preventDefault(); });
