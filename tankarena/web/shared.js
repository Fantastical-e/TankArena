/* Shared helpers for TankArena multi-page analytics, review, archive, and replay UIs. */

export const MODEL_COLORS = {
  ChatGPT: "#2baa65",
  Codex: "#2baa65",
  MiniMax: "#e34849",
  DeepSeek: "#387de0",
  Gemini: "#b678e1",
  Claude: "#f28c28",
  Player: "#1e2028",
  黑车: "#1e2028",
  绿车: "#2baa65",
  红车: "#e34849",
  蓝车: "#387de0",
  紫车: "#b678e1",
  橘车: "#f28c28",
};

export const FALLBACK_PALETTE = [
  "#2baa65", "#e34849", "#387de0", "#b678e1", "#f28c28",
  "#0f766e", "#ca8a04", "#db2777", "#4f46e5", "#475569",
];

export const ITEM_NAMES = {
  laser: "反弹激光",
  shield: "无敌护盾",
  burst: "爆裂弹",
  guided: "手控弹",
};

export const REASONS = {
  last_survivor: "决出胜者",
  team_victory: "阵营获胜",
  timeout: "时间到",
  mutual_elimination: "同归于尽",
  all_forfeit: "全部判负",
  practice_eliminated: "玩家出局",
};

export const STATES = {
  alive: "存活",
  eliminated: "淘汰",
  forfeit: "判负",
};

export function el(tag, text, className) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

export function fmtOpt(val, suffix = "") {
  return val === null || val === undefined || Number.isNaN(val) ? "—" : String(val) + suffix;
}

export function fmtDuration(ticks, tps = 60, withTenths = false) {
  const sec = Math.max(0, (ticks || 0) / Math.max(1, tps));
  const mins = Math.floor(sec / 60);
  const rem = sec - mins * 60;
  if (withTenths) {
    return `${mins}:${rem.toFixed(1).padStart(4, "0")}`;
  }
  return `${mins}:${String(Math.floor(rem)).padStart(2, "0")}`;
}

export function fmtBytes(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

export function fmtDate(iso) {
  if (!iso) return "—";
  try {
    return new Intl.DateTimeFormat("zh-CN", {dateStyle: "medium", timeStyle: "short"}).format(new Date(iso));
  } catch {
    return iso;
  }
}

export function colorForKey(key, index = 0, colorMap = null) {
  if (colorMap && colorMap[key]) return colorMap[key];
  const base = String(key || "").split("@")[0];
  if (MODEL_COLORS[base]) return MODEL_COLORS[base];
  return FALLBACK_PALETTE[index % FALLBACK_PALETTE.length];
}

export function modeLabel(mode, practice = false) {
  if (practice) return "道具练习";
  if (mode === "team") return "阵营对战";
  if (mode === "human") return "玩家对战";
  return "AI 对战";
}

export function deathOrderLabel(order, state = "eliminated") {
  if (!order || state === "alive") return "存活";
  return `第 ${order} 阵亡`;
}

export function syncFilterNavLinks(params) {
  const qs = new URLSearchParams();
  if (params.ruleset) qs.set("ruleset", params.ruleset);
  if (params.mode) qs.set("mode", params.mode);
  if (params.group_by && params.group_by !== "model") qs.set("group_by", params.group_by);
  const suffix = qs.toString() ? "?" + qs.toString() : "";
  for (const a of document.querySelectorAll("a[data-keep-filters]")) {
    const base = a.dataset.baseHref || a.getAttribute("href").split("?")[0];
    a.dataset.baseHref = base;
    a.href = base + suffix;
  }
}

export function renderBarList(container, counts, labelMap, emptyText = "暂无记录") {
  container.replaceChildren();
  const entries = Object.entries(counts || {}).sort((a, b) => b[1] - a[1]);
  const total = entries.reduce((sum, [, c]) => sum + c, 0);
  if (!total) {
    container.append(el("p", emptyText, "hint"));
    return;
  }
  for (const [key, count] of entries) {
    const pct = ((100 * count) / total).toFixed(1);
    const row = el("div", "", "bar-row");
    const head = el("div", "", "bar-head");
    head.append(el("span", labelMap[key] || key), el("span", `${count} 次 (${pct}%)`, "muted"));
    const track = el("div", "", "bar-track");
    const fill = el("div", "", "bar-fill");
    fill.style.width = `${pct}%`;
    track.append(fill);
    row.append(head, track);
    container.append(row);
  }
}

export function teamDot(color) {
  const dot = el("span", "", "team-dot");
  dot.style.background = color;
  return dot;
}
