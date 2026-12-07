import {createArena} from "/arena.js";

const initial = JSON.parse(document.querySelector("#initial").textContent);
createArena(document.querySelector("canvas"), initial);
const choices = [...document.querySelectorAll("[data-mode]")];
const error = document.querySelector("#error");
for (const button of choices) {
  button.onclick = async () => {
    for (const choice of choices) choice.disabled = true;
    error.hidden = true;
    try {
      const response = await fetch("/api/series", {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({mode:button.dataset.mode}),
      });
      if (!response.ok) throw Error("create");
      const {id} = await response.json();
      location.href = "/battle?id=" + encodeURIComponent(id);
    } catch {
      for (const choice of choices) choice.disabled = false;
      error.textContent = "创建比赛失败，请重试。";
      error.hidden = false;
    }
  };
}
