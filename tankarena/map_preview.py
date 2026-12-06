from pathlib import Path
from json import dumps

from .rules import COLORS

PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,">
<title>TankArena 地图预览</title>
<style>
* { box-sizing: border-box }
body { margin: 0; background: #f8f7f4; color: #30303c;
       font: 14px system-ui, "Microsoft YaHei", sans-serif }
main { max-width: 1500px; margin: auto; padding: 14px }
header { display: flex; justify-content: space-between; align-items: baseline;
         flex-wrap: wrap; gap: 6px 12px; margin: 0 0 9px }
h1, p { margin: 0 }
h1 { font-size: 17px }
p { color: #52525b }
canvas { display: block; width: 100%; height: min(88vh, 920px) }
</style>
</head>
<body>
<main>
<header><h1>TankArena 地图预览</h1><p id="details"></p></header>
<canvas aria-label="浅灰迷宫和坦克出生位"></canvas>
</main>
<script id="map" type="application/json">__MAP__</script>
<script>
"use strict";
const map = JSON.parse(document.getElementById("map").textContent);
const canvas = document.querySelector("canvas");
const ctx = canvas.getContext("2d");
document.getElementById("details").textContent =
  map.spawns.length + " 辆坦克 · " + map.columns + " × " + map.rows + " 格 · 种子 " + map.seed;

function fillCircle(x, y, radius, color) {
  ctx.fillStyle = color;
  ctx.beginPath();
  ctx.arc(x, y, radius, 0, Math.PI * 2);
  ctx.fill();
}

function draw() {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const scale = Math.min((width - 12) / map.width, (height - 12) / map.height);
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.translate((width - map.width * scale) / 2, (height - map.height * scale) / 2);
  ctx.scale(scale, scale);
  ctx.fillStyle = "#e7e6e2";
  ctx.fillRect(0, 0, map.width, map.height);
  ctx.strokeStyle = "#323240";
  ctx.lineWidth = map.wall_width;
  ctx.lineCap = "round";
  ctx.beginPath();
  for (const [x1, y1, x2, y2] of map.walls) {
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
  }
  ctx.stroke();
  for (const [index, [x, y, angle]] of map.spawns.entries()) {
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    ctx.fillStyle = "#30313e";
    ctx.fillRect(-13, -9, 26, 4);
    ctx.fillRect(-13, 5, 26, 4);
    ctx.fillRect(-12, -6, 24, 12);
    const color = map.colors[index];
    ctx.fillStyle = color;
    ctx.fillRect(-10, -5, 20, 10);
    ctx.fillRect(3, -2, 14, 4);
    ctx.strokeStyle = "#30313e";
    ctx.lineWidth = 1.4;
    ctx.strokeRect(4, -2, 13, 4);
    fillCircle(-1, 0, 6.1, "#30313e");
    fillCircle(-1, 0, 4.9, color);
    ctx.restore();
    ctx.fillStyle = "#30313e";
    ctx.font = "bold 13px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(String(index + 1), x, y - 18);
  }
}

new ResizeObserver(draw).observe(canvas);
draw();
</script>
</body>
</html>
"""


def export_map(path, arena, seed):
    payload = {**arena.public(), "columns": arena.columns, "rows": arena.rows,
               "spawns": arena.spawns, "seed": str(seed), "colors": COLORS}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PAGE.replace("__MAP__", dumps(payload, separators=(",", ":"))),
                    encoding="utf-8")
