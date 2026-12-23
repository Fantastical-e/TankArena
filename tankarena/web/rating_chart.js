import {colorForKey, el, teamDot} from "/shared.js";

export function setupRatingChart(data, displayedRows) {
  const eloCanvas = document.querySelector("#elo-canvas");
  const cursor = document.querySelector("#elo-cursor");
  const cursorCtx = cursor.getContext("2d");
  const eloLegend = document.querySelector("#elo-legend");
  const chartTooltip = document.querySelector("#chart-tooltip");
  const bandToggle = document.querySelector("#chart-band-toggle");
  const bandToggleWrap = document.querySelector("#band-toggle-wrap");
  const methodNote = document.querySelector("#chart-method-note");

  let chartMode = "points";
  let focusKey = null;
  let hoverIdx = null;
  let chartGeom = null;
  let nextFrame = null;
  let pointer = null;

  function fmtChartVal(val, mode) {
    if (val === null || val === undefined) return "—";
    if (mode === "strength") return `${Number(val).toFixed(2)}×`;
    if (mode === "win_share" || mode === "form") return `${Number(val).toFixed(1)}%`;
    if (mode === "points") return val + " 分";
    return String(Math.round(val));
  }

  function hexToRgba(hex, alpha) {
    const m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex || "");
    if (!m) return `rgba(36,78,67,${alpha})`;
    return `rgba(${parseInt(m[1], 16)},${parseInt(m[2], 16)},${parseInt(m[3], 16)},${alpha})`;
  }

  function renderMethodNote() {
    methodNote.textContent = {
      points: "每赢一局加 1 分，横轴为样本内局序。未参赛的局沿用已有得分。点击图例可突出一条曲线。",
      form: "按每位选手最近 10 次出场统计胜率，不足 10 次时用已有记录。未参赛时沿用上次结果。",
      rating: "从 1500 分起，逐局按名次和对手更新。色带显示估计的不确定性，分数不能直接相除。",
      strength: "各选手的夺冠权重以几何平均值为 1。可在同一时点比较，不能换算成能打几辆车。",
      win_share: "按当时已出场选手的权重分配 100% 夺冠概率。这里假定每局有一位赢家，实际比赛可能无人得分。",
    }[chartMode];
  }

  function relaxLabels(items, minY, maxY, minGap = 18) {
    if (items.length <= 1) return;
    items.sort((a, b) => a.y - b.y);
    for (let pass = 0; pass < 8; pass++) {
      for (let i = 1; i < items.length; i++) {
        const gap = items[i].y - items[i - 1].y;
        if (gap < minGap) {
          const push = (minGap - gap) / 2;
          items[i - 1].y -= push;
          items[i].y += push;
        }
      }
      if (items[0].y < minY) items[0].y = minY;
      for (let i = 1; i < items.length; i++) {
        if (items[i].y < items[i - 1].y + minGap) items[i].y = items[i - 1].y + minGap;
      }
      if (items.at(-1).y > maxY) {
        items.at(-1).y = maxY;
        for (let i = items.length - 2; i >= 0; i--) {
          if (items[i].y > items[i + 1].y - minGap) items[i].y = items[i + 1].y - minGap;
        }
      }
    }
  }

  function renderEloChart() {
    clearHover();
    const hist = data.elo_history || {labels: [], series: {}};
    const labels = hist.labels || [];
    const activeMap = hist[chartMode];
    const sigmaMap = hist.sigma || {};
    const keys = displayedRows().map(r => r.key).filter(k => activeMap[k]?.some(v => v != null));
    const hasData = labels.length >= 2 && keys.length > 0;

    document.querySelector("#elo-wrap").hidden = !hasData;
    document.querySelector("#elo-empty").hidden = hasData;
    bandToggleWrap.hidden = chartMode !== "rating";
    renderMethodNote();
    if (!hasData) {
      chartGeom = null;
      chartTooltip.hidden = true;
      return;
    }
    if (focusKey && !keys.includes(focusKey)) focusKey = null;

    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const rect = eloCanvas.getBoundingClientRect();
    const w = Math.max(252, Math.round(rect.width || 960));
    const h = 320;
    eloCanvas.width = w * dpr;
    eloCanvas.height = h * dpr;
    cursor.width = eloCanvas.width;
    cursor.height = eloCanvas.height;
    cursorCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const ctx = eloCanvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const showBand = chartMode === "rating" && bandToggle.checked;

    // Compute clean Y bounds
    let minV = Infinity, maxV = -Infinity;
    for (const k of keys) {
      const arr = activeMap[k] || [];
      const sArr = sigmaMap[k] || [];
      for (let i = 0; i < arr.length; i++) {
        const v = arr[i];
        if (v === null || v === undefined) continue;
        const pad = (showBand && sArr[i] != null && (!focusKey || focusKey === k)) ? sArr[i] : 0;
        if (v - pad < minV) minV = v - pad;
        if (v + pad > maxV) maxV = v + pad;
      }
    }
    if (chartMode === "rating") {
      minV = Math.min(minV, 1450);
      maxV = Math.max(maxV, 1550);
      const pad = Math.max(40, (maxV - minV) * 0.1);
      minV = Math.floor((minV - pad) / 50) * 50;
      maxV = Math.ceil((maxV + pad) / 50) * 50;
    } else if (chartMode === "points") {
      minV = 0;
      maxV = Math.max(4, Math.ceil(maxV / 4) * 4);
    } else if (chartMode === "form") {
      minV = 0;
      maxV = 100;
    } else if (chartMode === "strength") {
      minV = 0;
      maxV = Math.max(2.0, Math.ceil((maxV * 1.12) * 2) / 2);
    } else {
      minV = 0;
      maxV = Math.min(100, Math.max(40, Math.ceil((maxV + 6) / 10) * 10));
    }

    const showLabels = w >= 620 && keys.length <= 14;
    const rightMargin = showLabels ? (data.filters.group_by === "version" ? 202 : 130) : 18;
    const padL = 56, padR = rightMargin, padT = 18, padB = 30;
    const plotW = Math.max(120, w - padL - padR);
    const plotH = h - padT - padB;
    const numbers = labels.map(label => Number(label.slice(1)));
    const xOf = i => padL + (numbers[i] - numbers[0]) / (numbers.at(-1) - numbers[0]) * plotW;
    const yOf = v => padT + (1 - (v - minV) / Math.max(1e-6, maxV - minV)) * plotH;

    chartGeom = {w, h, padL, padR, padT, padB, plotW, plotH, labels, keys, hist, activeMap, xOf, yOf};

    // Horizontal grid lines
    ctx.strokeStyle = "#e8e7de";
    ctx.lineWidth = 1;
    ctx.fillStyle = "#66706c";
    ctx.font = "11px system-ui";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    const gridSteps = 4;
    for (let i = 0; i <= gridSteps; i++) {
      const val = minV + ((maxV - minV) * i) / gridSteps;
      const y = yOf(val);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(padL + plotW, y);
      ctx.stroke();
      const labelStr = chartMode === "strength"
        ? `${val.toFixed(1)}×`
        : chartMode === "win_share" || chartMode === "form"
          ? `${Math.round(val)}%`
          : String(Math.round(val));
      ctx.fillText(labelStr, padL - 8, y);
    }

    const refVal = {rating: 1500, strength: 1, win_share: 100 / data.leaderboard.length}[chartMode];
    if (refVal != null && refVal >= minV && refVal <= maxV) {
      const ry = yOf(refVal);
      ctx.save();
      ctx.setLineDash([5, 5]);
      ctx.strokeStyle = "#96a09a";
      ctx.beginPath();
      ctx.moveTo(padL, ry);
      ctx.lineTo(padL + plotW, ry);
      ctx.stroke();
      ctx.restore();
    }

    // Dense single-round batches can have several dividers per pixel. Drawing
    // them all makes the dashes merge into misleading horizontal stripes.
    const breaks = hist.series_breaks || [];
    if (breaks.length && breaks.length * 8 <= plotW) {
      ctx.save();
      ctx.setLineDash([3, 4]);
      ctx.strokeStyle = "#d4d3c9";
      ctx.beginPath();
      for (const brk of breaks) {
        if (brk <= 0 || brk >= labels.length) continue;
        const bx = xOf(brk);
        ctx.moveTo(bx, padT);
        ctx.lineTo(bx, padT + plotH);
      }
      ctx.stroke();
      ctx.restore();
    }

    // X-axis labels (up to 5 ticks)
    ctx.fillStyle = "#66706c";
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    const xCount = Math.min(w < 500 ? 3 : 5, labels.length);
    for (let t = 0; t < xCount; t++) {
      const tick = Math.round(numbers[0] + t * (numbers.at(-1) - numbers[0]) / (xCount - 1));
      ctx.fillText("#" + tick, padL + (tick - numbers[0]) * plotW / (numbers.at(-1) - numbers[0]), h - padB + 9);
    }

    // 1. Confidence bands (±1σ) drawn underneath lines
    if (showBand) {
      keys.forEach((k, idx) => {
        const color = colorForKey(k, idx, data.colors);
        const dimmed = focusKey && focusKey !== k;
        const arr = activeMap[k] || [];
        const sArr = sigmaMap[k] || [];
        const seg = [];
        for (let i = 0; i < arr.length; i++) {
          if (arr[i] !== null && arr[i] !== undefined && sArr[i] !== null && sArr[i] !== undefined) {
            seg.push({i, v: arr[i], s: sArr[i]});
          }
        }
        if (seg.length < 2) return;
        ctx.fillStyle = hexToRgba(color, dimmed ? 0.03 : (focusKey === k ? 0.18 : 0.09));
        ctx.beginPath();
        seg.forEach((pt, j) => {
          const x = xOf(pt.i), y = yOf(Math.min(maxV, pt.v + pt.s));
          if (j === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        });
        for (let j = seg.length - 1; j >= 0; j--) {
          const pt = seg[j];
          ctx.lineTo(xOf(pt.i), yOf(Math.max(minV, pt.v - pt.s)));
        }
        ctx.closePath();
        ctx.fill();
      });
    }

    // 2. Curves + debut ring + end dot
    const endLabels = [];
    keys.forEach((k, idx) => {
      const color = colorForKey(k, idx, data.colors);
      const dimmed = focusKey && focusKey !== k;
      const arr = activeMap[k] || [];
      const pts = [];
      for (let i = 0; i < arr.length; i++) {
        if (arr[i] !== null && arr[i] !== undefined) pts.push({i, v: arr[i]});
      }
      if (!pts.length) return;

      ctx.save();
      ctx.strokeStyle = dimmed ? hexToRgba(color, 0.24) : color;
      ctx.lineWidth = focusKey === k ? 3.0 : (dimmed ? 1.5 : 2.3);
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      ctx.beginPath();
      pts.forEach((pt, j) => {
        const x = xOf(pt.i), y = yOf(pt.v);
        if (j === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();

      // Mark mid-series debut with an open ring
      const first = pts[0];
      if (first.i > 0) {
        ctx.fillStyle = "#fbfaf6";
        ctx.strokeStyle = dimmed ? hexToRgba(color, 0.35) : color;
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(xOf(first.i), yOf(first.v), 3.8, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      }

      const last = pts.at(-1);
      const lx = xOf(last.i), ly = yOf(last.v);
      ctx.fillStyle = dimmed ? hexToRgba(color, 0.3) : color;
      ctx.beginPath();
      ctx.arc(lx, ly, focusKey === k ? 4.5 : 3.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();

      const shortText = `${k} ${fmtChartVal(last.v, chartMode)}`;
      endLabels.push({key: k, color, dimmed, rawY: ly, y: ly, text: shortText});
    });

    // 3. Direct end-of-line labels on right margin (collision-free)
    if (showLabels) {
      relaxLabels(endLabels, padT + 8, padT + plotH - 8, 18);
      ctx.font = "600 11.5px system-ui";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const item of endLabels) {
        // Subtle connector tick when relaxed away from line end
        if (Math.abs(item.y - item.rawY) > 3) {
          ctx.strokeStyle = hexToRgba(item.color, item.dimmed ? 0.15 : 0.45);
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(padL + plotW + 3, item.rawY);
          ctx.lineTo(padL + plotW + 10, item.y);
          ctx.stroke();
        }
        ctx.fillStyle = item.dimmed ? hexToRgba(item.color, 0.35) : item.color;
        ctx.fillText(item.text, padL + plotW + 12, item.y, padR - 16);
      }
    }

    // Clickable legend
    eloLegend.replaceChildren();
    keys.forEach((k, idx) => {
      const color = colorForKey(k, idx, data.colors);
      const arr = activeMap[k] || [];
      const lastVal = arr.findLast(v => v != null);
      const btn = el("button", "", "legend-btn" + (focusKey === k ? " active" : (focusKey ? " dimmed" : "")));
      btn.type = "button";
      btn.setAttribute("aria-pressed", String(focusKey === k));
      btn.title = focusKey === k ? "点击恢复显示全部模型" : `点击单独聚焦 ${k}`;
      btn.append(teamDot(color), el("span", `${k} · ${fmtChartVal(lastVal, chartMode)}`));
      btn.onclick = () => {
        focusKey = focusKey === k ? null : k;
        renderEloChart();
      };
      eloLegend.append(btn);
    });
  }

  function clearHover() {
    if (nextFrame !== null) cancelAnimationFrame(nextFrame);
    nextFrame = pointer = null;
    if (hoverIdx !== null && chartGeom) cursorCtx.clearRect(0, 0, chartGeom.w, chartGeom.h);
    hoverIdx = null;
    chartTooltip.hidden = true;
  }

  // Search the displayed coordinates, including sampled, non-uniform histories.
  function nearestIndex(x) {
    const {labels, xOf} = chartGeom;
    let lo = 0, hi = labels.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (xOf(mid) < x) lo = mid + 1;
      else hi = mid;
    }
    return lo && Math.abs(xOf(lo - 1) - x) <= Math.abs(xOf(lo) - x) ? lo - 1 : lo;
  }

  function paintCursor(idx) {
    const {w, h, padT, plotH, xOf, yOf, labels, keys, hist, activeMap} = chartGeom;
    const ctx = cursorCtx;
    ctx.clearRect(0, 0, w, h);
    const hx = xOf(idx);
    ctx.save();
    ctx.setLineDash([4, 3]);
    ctx.strokeStyle = "#6c7671";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(hx, padT);
    ctx.lineTo(hx, padT + plotH);
    ctx.stroke();
    ctx.restore();

    const rows = [];
    keys.forEach((k, i) => {
      const val = (activeMap[k] || [])[idx];
      if (val === null || val === undefined) return;
      const color = colorForKey(k, i, data.colors);
      ctx.fillStyle = "#fff";
      ctx.strokeStyle = color;
      ctx.lineWidth = 2.4;
      ctx.beginPath();
      ctx.arc(hx, yOf(val), 4.6, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      rows.push({
        key: k,
        color,
        val,
        rating: (hist.rating || hist.series || {})[k]?.[idx],
        sigma: (hist.sigma || {})[k]?.[idx],
        strength: (hist.strength || {})[k]?.[idx],
        win: (hist.win_share || {})[k]?.[idx],
      });
    });
    rows.sort((a, b) => b.val - a.val);

    chartTooltip.replaceChildren();
    chartTooltip.append(el("div", `局数进度 ${labels[idx]}`, "tt-head"));
    const visible = focusKey ? rows.filter(r => r.key === focusKey) : rows.slice(0, 9);
    for (const r of visible) {
      const line = el("div", "", "tt-row");
      const left = el("span", "", "tt-name");
      left.append(teamDot(r.color), r.key);
      const sigTxt = r.sigma != null ? `±${Math.round(r.sigma)}` : "";
      const rightTxt = chartMode === "points" || chartMode === "form"
        ? fmtChartVal(r.val, chartMode)
        : chartMode === "strength"
        ? `${r.strength.toFixed(2)}× · ${Math.round(r.rating)}分`
        : chartMode === "win_share"
          ? `${r.win.toFixed(1)}% · ${r.strength.toFixed(2)}×`
          : `${Math.round(r.rating)} (${sigTxt}) · ${r.strength != null ? r.strength.toFixed(2) + "×" : ""}`;
      line.append(left, el("span", rightTxt, "tt-val"));
      chartTooltip.append(line);
    }
    if (rows.length > visible.length && !focusKey) chartTooltip.append(el("div", "仅显示前 9 名，可点击图例聚焦"));
    chartTooltip.hidden = !visible.length;
  }

  function updateTooltip(clientX, clientY, index = null) {
    if (!chartGeom) return;
    const {w, padL, plotW} = chartGeom;
    const wrapRect = eloCanvas.parentElement.getBoundingClientRect();
    const relX = (clientX - wrapRect.left) * w / wrapRect.width;
    if (relX < padL - 10 || relX > padL + plotW + 10) return clearHover();
    const idx = index ?? nearestIndex(relX);
    if (idx !== hoverIdx) {
      hoverIdx = idx;
      paintCursor(idx);
    }
    const ttW = chartTooltip.offsetWidth || 210;
    let leftPx = (clientX - wrapRect.left) + 14;
    if (leftPx + ttW > wrapRect.width - 8) leftPx = (clientX - wrapRect.left) - ttW - 14;
    leftPx = Math.max(8, leftPx);
    const topPx = Math.max(8, Math.min(wrapRect.height - (chartTooltip.offsetHeight || 120) - 8, (clientY - wrapRect.top) - 24));
    chartTooltip.style.left = `${leftPx}px`;
    chartTooltip.style.top = `${topPx}px`;
  }

  function queuePointer(event) {
    pointer = {x: event.clientX, y: event.clientY};
    if (nextFrame === null) nextFrame = requestAnimationFrame(() => {
      nextFrame = null;
      updateTooltip(pointer.x, pointer.y);
    });
  }

  eloCanvas.addEventListener("mousemove", queuePointer);
  eloCanvas.addEventListener("mouseleave", clearHover);
  for (const type of ["pointerdown", "pointermove"]) {
    eloCanvas.addEventListener(type, event => {
      if (event.pointerType !== "mouse") queuePointer(event);
    });
  }
  eloCanvas.addEventListener("pointercancel", clearHover);
  eloCanvas.addEventListener("blur", clearHover);
  eloCanvas.addEventListener("keydown", event => {
    if (!chartGeom || event.ctrlKey || event.altKey || event.metaKey) return;
    const last = chartGeom.labels.length - 1;
    let index = hoverIdx;
    if (event.key === "Home") index = 0;
    else if (event.key === "End") index = last;
    else if (event.key === "ArrowLeft") index = Math.max(0, (index ?? last + 1) - 1);
    else if (event.key === "ArrowRight") index = Math.min(last, (index ?? -1) + 1);
    else if (event.key === "Escape") return clearHover();
    else return;
    event.preventDefault();
    clearHover();
    const rect = eloCanvas.getBoundingClientRect();
    updateTooltip(rect.left + chartGeom.xOf(index) * rect.width / chartGeom.w, rect.top + 35, index);
  });

  for (const btn of document.querySelectorAll("#chart-mode-group .seg-btn")) {
    btn.onclick = () => {
      chartMode = btn.dataset.mode || "rating";
      for (const b of document.querySelectorAll("#chart-mode-group .seg-btn")) {
        b.classList.toggle("active", b === btn);
        b.setAttribute("aria-pressed", String(b === btn));
      }
      renderEloChart();
    };
  }
  bandToggle.onchange = renderEloChart;
  renderEloChart();
  window.addEventListener("resize", renderEloChart);
  return renderEloChart;
}
