import {dataUrl, el, fmtOpt, colorForKey, teamDot, ITEM_NAMES, fmtDuration} from "/shared.js";

const styleAxes = [
  ["rpm", "每分钟发射", " 发"], ["avg_speed", "平均移速", " u/s"],
  ["reverse_pct", "倒车占比", "%"], ["turn_pct", "转向占比", "%"],
  ["near_pct", "近距击杀", "%"], ["bank_pct", "跳弹占比", "%"],
  ["boxes_min", "每分钟拾箱", " 次"], ["avg_ammo", "平均余弹", " 发"],
];

export function table(headers, rows) {
  const node = el("table");
  const head = node.createTHead().insertRow();
  for (const title of headers) head.append(el("th", title));
  const body = node.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const value of row) {
      const td = tr.insertCell();
      if (value === null || value === undefined || value === "—") {
        td.textContent = "—";
        td.className = "missing";
      } else {
        td.append(value);
      }
    }
  }
  return node;
}

export function renderRadar(data, target, compareKey) {
  const wrap = document.querySelector("#radar-wrap");
  const legend = document.querySelector("#radar-legend");
  const styleBox = document.querySelector("#style-metrics");
  wrap.replaceChildren();
  legend.replaceChildren();
  styleBox.replaceChildren();

  const radarMap = data.radar || {};
  const lb = data.leaderboard || [];
  let primaryKey = target;
  if (primaryKey === "__ALL__") {
    primaryKey = lb.find(r => radarMap[r.key])?.key || "";
  }
  const seriesKeys = [primaryKey, compareKey].filter((k, i, arr) => k && radarMap[k] && arr.indexOf(k) === i);
  if (!seriesKeys.length) {
    wrap.append(el("p", "暂无足够的行为统计数据生成雷达图。", "hint"));
    return;
  }

  const rows = seriesKeys.map(k => lb.find(r => r.key === k));
  const axes = styleAxes.filter(([axis]) => seriesKeys.every(k => radarMap[k][axis] != null));
  if (target === "__ALL__") styleBox.append(el("p", "全体视图默认展示 " + seriesKeys[0] + " 的风格，可切换主诊断对象。", "hint"));
  styleBox.append(table(["行为", ...seriesKeys], styleAxes.map(([axis, label, unit]) =>
    [label, ...rows.map(r => fmtOpt(r[axis], unit))])));
  if (axes.length < 3) {
    wrap.append(el("p", "至少需要三个可比较的维度。每项需有三位选手的记录。", "hint"));
    return;
  }
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 320 260");
  svg.classList.add("radar-svg");
  const cx = 160, cy = 132, R = 88;
  const angleOf = idx => -Math.PI / 2 + (idx * Math.PI * 2) / axes.length;

  for (const level of [0.25, 0.5, 0.75, 1.0]) {
    const poly = document.createElementNS(NS, "polygon");
    const pts = axes.map((_, i) => {
      const a = angleOf(i);
      return `${(cx + Math.cos(a) * R * level).toFixed(1)},${(cy + Math.sin(a) * R * level).toFixed(1)}`;
    }).join(" ");
    poly.setAttribute("points", pts);
    poly.setAttribute("fill", "none");
    poly.setAttribute("stroke", "#d8d8ce");
    poly.setAttribute("stroke-width", "1");
    svg.append(poly);
  }

  axes.forEach(([, label], i) => {
    const a = angleOf(i);
    const line = document.createElementNS(NS, "line");
    line.setAttribute("x1", cx);
    line.setAttribute("y1", cy);
    line.setAttribute("x2", (cx + Math.cos(a) * R).toFixed(1));
    line.setAttribute("y2", (cy + Math.sin(a) * R).toFixed(1));
    line.setAttribute("stroke", "#e3e2d9");
    svg.append(line);

    const txt = document.createElementNS(NS, "text");
    const lx = cx + Math.cos(a) * (R + 22);
    const ly = cy + Math.sin(a) * (R + 18);
    txt.setAttribute("x", lx.toFixed(1));
    txt.setAttribute("y", ly.toFixed(1));
    txt.setAttribute("text-anchor", "middle");
    txt.setAttribute("dominant-baseline", "middle");
    txt.setAttribute("font-size", "11");
    txt.setAttribute("fill", "#4c5451");
    txt.textContent = label;
    svg.append(txt);
  });

  seriesKeys.forEach((key, sIdx) => {
    const color = colorForKey(key, sIdx, data.colors);
    const vals = radarMap[key];
    const poly = document.createElementNS(NS, "polygon");
    const pts = axes.map(([axis], i) => {
      const a = angleOf(i);
      const frac = Math.max(0, Math.min(1, (vals[axis] || 0) / 100));
      return `${(cx + Math.cos(a) * R * frac).toFixed(1)},${(cy + Math.sin(a) * R * frac).toFixed(1)}`;
    }).join(" ");
    poly.setAttribute("points", pts);
    poly.setAttribute("fill", color);
    poly.setAttribute("fill-opacity", sIdx === 0 ? "0.24" : "0.14");
    poly.setAttribute("stroke", color);
    poly.setAttribute("stroke-width", "2.2");
    svg.append(poly);

    const item = el("span", "", "legend-item");
    item.append(teamDot(color), el("span", key));
    legend.append(item);
  });

  wrap.append(svg);

}

const kinds = ["laser", "shield", "burst", "guided"];
const pct = (n, d) => d ? (100 * n / d).toFixed(1) + "% (" + n + "/" + d + ")" : "—";

export function renderItems(data, target) {
  const roi = data.powerup_roi[target];
  const panel = document.querySelector("#item-panel");
  const grid = document.querySelector("#item-grid");
  const note = document.querySelector("#box-win-compare");
  note.textContent = "";
  panel.replaceChildren();
  if (!roi || !roi.with_box_rounds && !roi.no_box_rounds) {
    panel.append(el("p", "暂无开启道具的详细记录。", "hint"));
  } else {
    note.textContent = "拾箱胜率 " + pct(roi.with_box_wins, roi.with_box_rounds)
      + " · 未拾箱 " + pct(roi.no_box_wins, roi.no_box_rounds);
    panel.append(el("p", "存活更久也更容易拾箱，胜率差不能直接归因于道具。有效使用指至少击杀一名对手或成功挡伤。单次收益保留多杀。有效率、等待和细节仅统计新记录。", "hint"));
    const wrap = el("div", "", "table-scroll");
    wrap.append(table(["道具", "拾取", "使用", "使用率", "有效率", "击杀 / 挡伤", "单次收益", "拾取至使用", "细节"],
      kinds.map(k => {
        const v = roi.items[k];
        const detail = {
          shield: "未挡伤 " + (v.tracked - v.effective),
          laser: "多杀 " + v.multi,
          burst: "手动 " + v.manual + " · 多杀 " + v.multi,
          guided: "撞墙 " + v.wall + " · 到期 " + v.expired,
        };
        return [ITEM_NAMES[k], v.picked, v.used, fmtOpt(v.use_rate_pct, "%"), pct(v.effective, v.tracked),
          k === "shield" ? v.blocks : v.kills, v.yield, v.tracked ? (v.delay / v.tracked).toFixed(2) + " 秒" : null,
          v.tracked ? detail[k] : null];
      })));
    panel.append(wrap);
  }
  if (!grid || grid.childElementCount) return;
  const select = el("select");
  select.setAttribute("aria-label", "道具比较指标");
  for (const text of ["有效率", "使用率", "单次收益"]) select.add(new Option(text));
  function draw() {
    const rows = data.leaderboard.filter(r => data.powerup_roi[r.key]);
    grid.replaceChildren(select, table(["选手", ...kinds.map(k => ITEM_NAMES[k])], rows.map(r =>
      [r.key, ...kinds.map(k => {
        const v = data.powerup_roi[r.key].items[k];
        const span = el("span", [pct(v.effective, v.tracked), pct(v.used, v.picked), fmtOpt(v.yield)][select.selectedIndex], "roi-value");
        const fraction = [v.effective / v.tracked, v.used / v.picked, v.yield][select.selectedIndex];
        if (fraction) span.style.backgroundColor = "rgba(35,146,100," + Math.min(.36, .36 * fraction) + ")";
        return span;
      })])));
  }
  select.onchange = draw;
  draw();
}

export function replayLink(sid, rn, tick, tps, title) {
  const link = el("a", "▶ " + title + " · 第 " + rn + " 局 " + fmtDuration(tick, tps), "clip-link");
  link.href = dataUrl("/replay?" + new URLSearchParams({id: sid, round: rn, t: Math.max(0, tick - 4 * tps)}));
  return link;
}

export function renderClips(data, target) {
  const box = document.querySelector("#clips");
  const select = el("select");
  select.setAttribute("aria-label", "精彩回放分类");
  const list = el("div", "", "clip-list");
  const groups = Object.entries(data.insights.clips).map(([tag, items]) =>
    [tag, items.filter(c => target === "__ALL__" || c.slice(4).includes(target))]).filter(([, items]) => items.length);
  if (!groups.length) {
    box.replaceChildren(el("p", "当前分类的近期样本中没有相关回放。", "hint"));
    return;
  }
  for (const [tag, items] of groups) select.add(new Option(tag + " · " + items.length));
  select.onchange = () => list.replaceChildren(...groups[select.selectedIndex][1].map(([sid, rn, tick, tps, who, other]) =>
    replayLink(sid, rn, tick, tps, [who, other].filter(Boolean).join(" / "))));
  box.replaceChildren(select, el("p", "每类从最近 12 条中筛选，提前 4 秒播放。", "hint"), list);
  select.onchange();
}
