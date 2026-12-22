import {dataUrl} from "/shared.js";

const $ = id => document.getElementById(id);
const labels = {bullet: "普通弹", guided: "手控弹", laser: "激光", burst: "爆裂弹", frag: "碎片", multi: "多弹命中"};
const dialog = $("highlights");
const buttons = [...dialog.querySelectorAll("button[data-kind]")];
const canvas = $("scout-map"), ctx = canvas.getContext("2d");
let rows = [], index = 0, request, kind = "recent";

function draw(row) {
  const {width: w, height: h, walls, wall_width: line} = row?.arena ||
    {width:1120, height:640, walls:[], wall_width:6};
  canvas.width = w * 2;
  canvas.height = h * 2;
  ctx.scale(2, 2);
  const fill = ctx.createRadialGradient(w*.55,h*.4,50,w*.5,h*.5,w*.65);
  fill.addColorStop(0, "#22483f");
  fill.addColorStop(1, "#0d2421");
  ctx.fillStyle = fill;
  ctx.fillRect(0,0,w,h);
  ctx.fillStyle = "#b6f5d63c";
  for (let x=20;x<w;x+=20) for(let y=20;y<h;y+=20) ctx.fillRect(x,y,2,2);
  if (!row) return;
  ctx.lineCap = "square";
  for (const [dy, color, size] of [[6,"#081d1a",line+3],[0,"#9dc1aa",line+2],[-2,"#d5e3c5",2]]) {
    ctx.beginPath();
    for (const [x,y,u,v] of walls) {
      ctx.moveTo(x,y+dy);
      ctx.lineTo(u,v+dy);
    }
    ctx.strokeStyle = color;
    ctx.lineWidth = size;
    ctx.stroke();
  }
  const {x,y} = row;
  const halo = ctx.createRadialGradient(x,y,4,x,y,95);
  halo.addColorStop(0,"#ff9226bb");
  halo.addColorStop(1,"#ff642100");
  ctx.fillStyle = halo;
  ctx.fillRect(x-95,y-95,190,190);
  ctx.translate(x,y);
  ctx.strokeStyle = "#ff943e";
  ctx.lineWidth = 4;
  ctx.beginPath();
  ctx.arc(0,0,31,0,2*Math.PI);
  ctx.stroke();
  for (let i=0;i<4;i++) {
    ctx.fillStyle = "#ffbb78";
    ctx.fillRect(21,-2,25,4);
    ctx.rotate(Math.PI/2);
  }
  ctx.fillStyle = "#fff1b7";
  ctx.beginPath();
  ctx.arc(0,0,10,0,2*Math.PI);
  ctx.fill();
}

function render(message) {
  const row = rows[index];
  draw(row);
  $("scout-empty").hidden = !!row;
  $("scout-empty").textContent = message || "当前分类暂无回放";
  $("clip-count").textContent = (row ? index+1 : 0) + " / " + rows.length;
  $("clip-prev").disabled = $("clip-next").disabled = rows.length < 2;
  $("play-clip").hidden = !row;
  $("duel").textContent = row ? row.killer + "  →  " + row.victim : "战场回放";
  $("duel").title = $("duel").textContent;
  $("details").textContent = "";
  if (!row) {
    $("play-clip").removeAttribute("href");
    return;
  }
  const sec = Math.floor(row.tick / row.rate);
  const clock = Math.floor(sec/60) + ":" + String(sec%60).padStart(2, "0");
  const meta = [clock, labels[row.weapon] || row.weapon];
  if (row.bounces) meta.push(row.bounces + " 次反弹");
  if (row.distance != null) meta.push(row.distance + " px");
  $("details").textContent = meta.join("  ·  ");
  const args = new URLSearchParams({id:row.id, round:row.round, t:Math.max(0,row.tick-4*row.rate)});
  $("play-clip").href = dataUrl("/replay?" + args);
}

async function load() {
  request?.abort();
  const current = request = new AbortController();
  for (const b of buttons) b.setAttribute("aria-pressed", String(kind === b.dataset.kind));
  // Keep the archive filters across all pages, independent of the current page number.
  const params = new URLSearchParams({kind});
  for (const field of ["mode", "ruleset", "status"]) {
    const value = $("filter-" + field).value;
    if (value) params.set(field, value);
  }
  index = 0;
  rows = [];
  render("读取战绩中…");
  try {
    const response = await fetch(dataUrl("/api/highlights?" + params), {signal: current.signal});
    if (!response.ok) throw Error(response.status);
    const data = await response.json();
    if (current !== request) return;
    rows = data.items;
    render("当前筛选范围内暂无此类回放");
  } catch {
    if (current === request) render("读取失败，点击分类重试");
  }
}

$("open-highlights").onclick = () => {
  dialog.showModal();
  load();
};
dialog.addEventListener("close", () => {
  request?.abort();
  request = null;
});
for (const b of buttons) b.onclick = () => {
  kind = b.dataset.kind;
  load();
};
function move(step) {
  if (!rows.length) return;
  index = (index + step + rows.length) % rows.length;
  render();
}
$("clip-prev").onclick = () => move(-1);
$("clip-next").onclick = () => move(1);
