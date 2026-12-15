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
  timeout: "时间到 · 无人得分",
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

const FORFEIT_REASONS = {
  timeout: "响应超时", invalid_ready: "初始化响应无效",
  invalid_action: "动作无效", process_exit: "策略进程中断",
};

export function forfeitLabel(reason) {
  return "判负" + (reason ? " · " + (FORFEIT_REASONS[reason] || reason) : "");
}

export function standbyLabel(state) {
  return state === "restarting" ? "待机 · 正在重启" : "待机 · 响应超时";
}

export function seatResult(entry) {
  return entry.state === "forfeit" ? forfeitLabel(entry.forfeit) : STATES[entry.state] || entry.state;
}

export function deathOrderLabel(order, state = "eliminated") {
  if (state === "alive") return "存活";
  const label = state === "forfeit" ? "判负" : "阵亡";
  return order ? `#${order} ${label}` : label;
}

export function analyticsQuery(filters) {
  const qs = new URLSearchParams({mode: filters.mode || "all", scope: filters.scope});
  if (filters.ruleset) qs.set("ruleset", filters.ruleset);
  if (filters.group_by === "version") qs.set("group_by", "version");
  for (const field of ["environment", "items", "date_from", "date_to"]) {
    if (filters[field]) qs.set(field, filters[field]);
  }
  return qs;
}

// Keep the latest entry in its usual color and distinguish older revisions
// in the standings, curves, head-to-head bars and diagnostic radar.
export function distinguishVersions(data) {
  if (data.filters.group_by !== "version") return;
  const seen = new Map();
  const alt = ["#4869aa", "#b25639", "#90539b", "#308488", "#b67822", "#aa4c72", "#596a31",
    "#455263", "#82432e", "#457bcb", "#90305a", "#6762bf", "#b05d19", "#54775a"];
  for (const r of [...data.leaderboard].sort((a, b) => b.last_played.localeCompare(a.last_played))) {
    const i = seen.get(r.name) || 0;
    if (i) r.color = data.colors[r.key] = alt[(i - 1) % alt.length];
    seen.set(r.name, i + 1);
  }
}

// Both pages use the same server-side cohort, including after refresh or Back.
export function setupAnalyticsFilters(filters) {
  const mode = document.querySelector("#filter-mode");
  const ruleset = document.querySelector("#filter-ruleset");
  const scope = document.querySelector("#filter-scope");
  ruleset.add(new Option("全部规则", ""));
  for (const rs of filters.rulesets) ruleset.add(new Option("v" + rs, rs));
  if (filters.ruleset && !filters.rulesets.includes(filters.ruleset)) {
    ruleset.add(new Option("v" + filters.ruleset, filters.ruleset));
  }
  if (filters.mode || filters.scope === "lineup") scope.add(new Option("最近同阵容", "lineup"));
  scope.add(new Option("近 20 局", "20"));
  scope.add(new Option("近 50 局", "50"));
  scope.add(new Option("全部历史", "all"));
  if (filters.mode !== "team") scope.add(new Option("历史按版本拆分", "version"));
  const more = el("details", "", "more-filters");
  const fields = el("form", "", "filter-bar");
  const controls = {};
  for (const [key, label] of Object.entries({
    items: "道具", environment: "系统 / Python / 引擎指纹", date_from: "起始日 UTC", date_to: "截止日 UTC",
  })) {
    const wrapper = el("label", label);
    const input = controls[key] = el(key.startsWith("date") ? "input" : "select");
    if (key === "items") {
      for (const [text, val] of [["全部", ""], ["开启", "on"], ["关闭", "off"]]) input.add(new Option(text, val));
    } else if (key === "environment") {
      input.add(new Option("全部环境", ""));
      for (const env of new Set([...filters.environments, filters.environment].filter(Boolean))) input.add(new Option(env, env));
    } else input.type = "date";
    wrapper.append(input);
    fields.append(wrapper);
  }
  const clear = el("button", "清除附加条件");
  clear.type = "button";
  clear.onclick = () => {
    for (const input of Object.values(controls)) input.value = "";
    fields.requestSubmit();
  };
  fields.append(el("button", "应用", "primary"), clear);
  const active = Object.keys(controls).some(k => filters[k]);
  more.open = active;
  more.append(el("summary", "更多筛选 · 道具、运行环境与日期" + (active ? "（已应用）" : "")), fields);
  (mode.closest(".page-heading") || mode.closest(".filter-bar")).after(more);
  function restoreFilters() {
    for (const [k, input] of Object.entries(controls)) input.value = filters[k] || "";
    mode.value = filters.mode || "all";
    ruleset.value = filters.ruleset;
    scope.value = filters.group_by === "version" ? "version" : filters.scope;
  }
  restoreFilters();
  window.addEventListener("pageshow", restoreFilters);

  function navigate(event) {
    event.preventDefault();
    const newMode = mode.value;
    let sample = scope.value;
    if (event.target === mode) sample = ["ai", "human"].includes(newMode) ? "lineup" : "all";
    const qs = analyticsQuery({
      ...Object.fromEntries(Object.entries(controls).map(([k, input]) => [k, input.value])),
      mode: newMode, ruleset: ruleset.value,
      group_by: sample === "version" ? "version" : "model",
      scope: sample === "version" ? "all" : sample,
    });
    for (const field of ["target", "compare"]) {
      const value = document.querySelector("#diag-" + field)?.value;
      if (value && value !== "__ALL__") qs.set(field, value);
    }
    // The history entry must retain the filters of the page being left.
    restoreFilters();
    location.assign(location.pathname + "?" + qs);
  }
  fields.onsubmit = navigate;
  for (const select of [mode, scope, ruleset]) select.onchange = navigate;
  for (const link of document.querySelectorAll("a[data-keep-filters]")) {
    link.search = analyticsQuery(filters);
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
