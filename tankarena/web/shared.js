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

// Source and experiment selection travel with the URL, independently in every tab.
const source = new URLSearchParams(location.search);
export const inLab = source.get("db") === "lab";
const labKeys = ["kind", "owner", "batch", "arm"];
function withSource(qs) {
  if (inLab) {
    qs.set("db", "lab");
    for (const key of labKeys) {
      const field = "lab_" + key;
      if (source.get(field)) qs.set(field, source.get(field));
    }
  }
  return qs;
}

export function dataUrl(href) {
  if (!inLab) return href;
  const url = new URL(href, location.origin);
  withSource(url.searchParams);
  return url.pathname + url.search + url.hash;
}

const store = inLab ? "tankarena.lab." + withSource(new URLSearchParams()) + "." : "tankarena.";
const COHORT_STORE_KEY = store + "dc_cohort";
const ARCHIVE_STORE_KEY = store + "dc_archive";
const RESULTS_STORE_PREFIX = store + "dc_results:";

export function initialState() {
  const state = JSON.parse(document.querySelector("#initial").textContent);
  if (inLab) setupLab(state.lab);
  return state;
}

function setupLab(lab) {
  for (const link of document.querySelectorAll("a[href]")) {
    if (link.closest(".db-switch")) continue;
    if (["/analytics", "/diagnostics", "/profile", "/archive", "/api/database"].includes(link.pathname)) {
      link.href = dataUrl(link.href);
    }
  }
  if (!lab) return;
  const bar = el("section", null, "lab-tools");
  bar.setAttribute("aria-label", "实验库筛选");
  const selected = key => source.get("lab_" + key) || "";
  const matches = (row, fields) => fields.every(key => !selected(key) || row[key] === selected(key));
  const rows = lab.groups.filter(row => matches(row, labKeys));
  const mode = document.querySelector("#filter-mode");
  mode?.querySelector('option[value="human"]')?.remove();
  if (mode && selected("kind")) mode.closest("label").hidden = true;
  const count = rows.reduce((n, r) => n + r.rounds, 0);
  const summary = el("div", null, "lab-summary");
  summary.append(el("strong", "实验库"), el("span", count.toLocaleString() + " 局"));
  bar.append(summary);
  const labels = {kind: "赛制", owner: "提交方", batch: "批次", arm: "组别"};
  for (const [i, key] of labKeys.entries()) {
    const choices = new Map();
    for (const row of lab.groups) {
      if (row[key] && matches(row, labKeys.slice(0, i))) {
        choices.set(row[key], (choices.get(row[key]) || 0) + row.rounds);
      }
    }
    if (key === "arm" && !choices.size && !selected(key)) continue;
    const label = el("label", labels[key]);
    const select = el("select");
    select.id = "lab-" + key;
    select.add(new Option("全部" + labels[key], ""));
    if (selected(key) && !choices.has(selected(key))) choices.set(selected(key), 0);
    for (const [value, n] of choices) {
      const name = key === "kind" ? lab.kinds[value] : value;
      select.add(new Option(name + " · " + n, value));
    }
    select.value = selected(key);
    select.onchange = () => {
      const qs = new URLSearchParams(location.search);
      for (const drop of labKeys.slice(i)) qs.delete("lab_" + drop);
      if (select.value) qs.set("lab_" + key, select.value);
      for (const reset of ["page", "target", "compare", "scope"]) qs.delete(reset);
      const subset = lab.groups.filter(row => labKeys.every(field =>
        !qs.get("lab_" + field) || qs.get("lab_" + field) === row[field]));
      if (subset.length && subset.every(row => row.kind === "team")) qs.set("mode", "team");
      else qs.delete("mode");
      location.assign(location.pathname + "?" + qs);
    };
    label.append(select);
    bar.append(label);
  }
  const hint = el("span", "", "lab-note");
  hint.setAttribute("role", "status");
  const notes = [...new Set(rows.map(r => r.note).filter(Boolean))];
  if (notes.length === 1) hint.textContent = notes[0];
  if (!lab.groups.length) hint.textContent = lab.sync_enabled ? "拉取共享实验记录后即可复盘。" : "运行 python -B -m tankarena.lab pull 获取实验记录。";
  bar.append(hint);
  if (lab.sync_enabled) {
    const pull = el("button", "拉取实验记录", "button small");
    pull.type = "button";
    pull.title = "从 lab-records 下载记录，不上传本地数据";
    pull.onclick = async () => {
      pull.disabled = true;
      hint.textContent = "正在拉取 lab-records…";
      try {
        const response = await fetch("/api/db/pull?db=lab", {method: "POST", headers: {"X-TankArena-Sync":"1"}});
        const result = await response.json();
        if (!response.ok) throw Error(result.error);
        if (result.downloaded) location.reload();
        else hint.textContent = "已是最新，共 " + result.rounds + " 局。";
      } catch (err) {
        hint.textContent = err.message || "拉取失败，请检查 Git 连接。";
      } finally {
        pull.disabled = false;
      }
    };
    bar.append(pull);
  }
  if (source.get("mode") !== "team" && rows.some(row => row.kind === "paired")) {
    const link = el("a", "同图对照", "button small");
    const query = new URLSearchParams({db: "lab"});
    for (const key of ["owner", "batch"]) {
      if (selected(key)) query.set("lab_" + key, selected(key));
    }
    link.href = "/compare?" + query;
    link.title = "对比同一地图、同一座位的两个版本并同步回看";
    bar.append(link);
  }
  document.querySelector(".page-heading").after(bar);
}

function readStore(key) {
  try {
    const raw = sessionStorage.getItem(key);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function writeStore(key, value) {
  try {
    sessionStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Ignore storage quota or privacy-mode restrictions.
  }
}

export function el(tag, text, className) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

export function fmtOpt(val, suffix = "") {
  return val === null || val === undefined || Number.isNaN(val) ? "—" : String(val) + suffix;
}

export function fmtFixed(val, digits = 2, suffix = "") {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  return Number(val).toFixed(digits) + suffix;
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
  const qs = new URLSearchParams({mode: filters.mode || "all", scope: filters.scope || "all"});
  if (filters.ruleset) qs.set("ruleset", filters.ruleset);
  if (filters.group_by === "version") qs.set("group_by", "version");
  for (const field of ["environment", "items", "date_from", "date_to"]) {
    if (filters[field]) qs.set(field, filters[field]);
  }
  return withSource(qs);
}

export function archiveQuery(state) {
  const qs = new URLSearchParams();
  if (state?.ruleset) qs.set("ruleset", state.ruleset);
  if (state?.mode && ["ai", "human", "team"].includes(state.mode)) qs.set("mode", state.mode);
  if (state?.status) qs.set("status", state.status);
  if (state?.page && Number(state.page) > 1) qs.set("page", String(state.page));
  return withSource(qs);
}

export function saveCohortState(filters, extras = {}) {
  const prev = readStore(COHORT_STORE_KEY) || {};
  const next = {
    mode: filters.mode || "all",
    scope: filters.scope || "all",
    ruleset: filters.ruleset || "",
    group_by: filters.group_by === "version" ? "version" : "model",
    environment: filters.environment || "",
    items: filters.items || "",
    date_from: filters.date_from || "",
    date_to: filters.date_to || "",
    target: extras.target !== undefined ? extras.target : (prev.target || ""),
    compare: extras.compare !== undefined ? extras.compare : (prev.compare || ""),
  };
  writeStore(COHORT_STORE_KEY, next);
  syncHeaderLinks(next);
}

export function saveArchiveState(state) {
  writeStore(ARCHIVE_STORE_KEY, {
    ruleset: state.ruleset || "",
    mode: state.mode || "",
    status: state.status || "",
    page: Number(state.page || 1),
  });
  syncHeaderLinks();
}

export function saveResultsState(seriesId, state) {
  if (!seriesId) return;
  writeStore(RESULTS_STORE_PREFIX + seriesId, {
    orderMode: state.orderMode || "desc",
    currentPage: Number(state.currentPage || 1),
  });
}

export function loadResultsState(seriesId) {
  return seriesId ? readStore(RESULTS_STORE_PREFIX + seriesId) : null;
}

export function syncHeaderLinks(cohortOverride = null) {
  const cohort = cohortOverride || readStore(COHORT_STORE_KEY);
  const archive = readStore(ARCHIVE_STORE_KEY);

  for (const link of document.querySelectorAll("a[data-keep-filters]")) {
    if (!cohort) continue;
    const qs = analyticsQuery(cohort);
    const targetPath = new URL(link.getAttribute("href") || link.href, location.origin).pathname;
    if ((targetPath === "/diagnostics" || targetPath === "/profile") && cohort.target && cohort.target !== "__ALL__") {
      qs.set("target", cohort.target);
      if (cohort.compare && cohort.compare !== cohort.target) qs.set("compare", cohort.compare);
    }
    link.search = qs.toString();
  }

  for (const link of document.querySelectorAll("a[data-keep-archive]")) {
    if (!archive) continue;
    const qs = archiveQuery(archive);
    link.search = qs.toString();
  }
}

// Keep the latest entry in its usual color and distinguish older revisions
// in the standings, curves, head-to-head bars and diagnostic radar.
export function distinguishVersions(data) {
  if (data.filters.group_by !== "version" && !inLab) return;
  const seen = new Map();
  const alt = ["#4869aa", "#b25639", "#90539b", "#308488", "#b67822", "#aa4c72", "#596a31",
    "#455263", "#82432e", "#457bcb", "#90305a", "#6762bf", "#b05d19", "#54775a"];
  for (const r of [...data.leaderboard].sort((a, b) => b.last_played.localeCompare(a.last_played))) {
    const name = inLab ? r.name.replace(/-[a-f0-9]{8}$/i, "") : r.name;
    const i = seen.get(name) || 0;
    if (i) r.color = data.colors[r.key] = alt[(i - 1) % alt.length];
    else if (inLab && name === "Current") r.color = data.colors[r.key] = "#0d7467";
    else if (inLab && name === "Candidate") r.color = data.colors[r.key] = "#c4571b";
    else if (name !== r.name && MODEL_COLORS[name]) r.color = data.colors[r.key] = MODEL_COLORS[name];
    seen.set(name, i + 1);
  }
}

// All three analytics pages share the same server-side cohort, drawer & active filter chips.
export function setupAnalyticsFilters(filters) {
  const mode = document.querySelector("#filter-mode");
  const ruleset = document.querySelector("#filter-ruleset");
  const scope = document.querySelector("#filter-scope");
  const bar = mode.closest(".filter-bar");
  const shell = mode.closest(".filter-shell") || bar;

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

  const metaFields = [
    ["items", "道具"],
    ["environment", "系统 / Python / 引擎指纹"],
    ["date_from", "起始日 UTC"],
    ["date_to", "截止日 UTC"],
  ];
  const hasActiveExtras = metaFields.some(([k]) => Boolean(filters[k]));

  const toggle = el("button", hasActiveExtras ? "更多筛选（已应用）▾" : "更多筛选 ▾",
    "button small more-filters-toggle" + (hasActiveExtras ? " has-active" : ""));
  toggle.type = "button";
  toggle.setAttribute("aria-expanded", hasActiveExtras ? "true" : "false");
  const drawerId = "more-filters-drawer";
  toggle.setAttribute("aria-controls", drawerId);

  const drawer = el("div", "", "more-filters-drawer");
  drawer.id = drawerId;
  drawer.hidden = !hasActiveExtras;

  const fields = el("form", "", "filter-bar");
  const controls = {};
  for (const [key, label] of metaFields) {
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
  const applyBtn = el("button", "应用", "button primary");
  applyBtn.type = "submit";
  const clearBtn = el("button", "清除附加条件", "button");
  clearBtn.type = "button";
  clearBtn.onclick = () => {
    for (const input of Object.values(controls)) input.value = "";
    fields.requestSubmit();
  };
  const drawerActions = el("div", "", "actions");
  drawerActions.append(applyBtn, clearBtn);
  fields.append(drawerActions);
  drawer.append(fields);
  bar.append(toggle);

  // Active extra-filter chips remain visible even when the drawer is collapsed.
  const chipsRow = el("div", "", "active-filter-chips");
  chipsRow.hidden = !hasActiveExtras;
  const itemText = {on: "开启", off: "关闭"};
  if (hasActiveExtras) {
    for (const [key, label] of metaFields) {
      const val = filters[key];
      if (!val) continue;
      const displayVal = key === "items" ? (itemText[val] || val) : val;
      const chip = el("span", `${label}：${displayVal}`, "filter-chip");
      const removeBtn = el("button", "×");
      removeBtn.type = "button";
      removeBtn.setAttribute("aria-label", `移除${label}筛选`);
      removeBtn.onclick = () => {
        controls[key].value = "";
        fields.requestSubmit();
      };
      chip.append(removeBtn);
      chipsRow.append(chip);
    }
    const resetLink = el("button", "重置全部附加条件", "text-button");
    resetLink.type = "button";
    resetLink.onclick = clearBtn.onclick;
    chipsRow.append(resetLink);
  }
  shell.append(chipsRow, drawer);

  toggle.onclick = () => {
    const open = drawer.hidden;
    drawer.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    toggle.textContent = (hasActiveExtras ? "更多筛选（已应用）" : "更多筛选") + (open ? " ▴" : " ▾");
  };
  if (hasActiveExtras) {
    toggle.textContent = "更多筛选（已应用）▴";
  }

  function restoreFilters() {
    for (const [k, input] of Object.entries(controls)) input.value = filters[k] || "";
    mode.value = filters.mode || "all";
    ruleset.value = filters.ruleset;
    scope.value = filters.group_by === "version" ? "version" : filters.scope;
  }
  restoreFilters();
  window.addEventListener("pageshow", restoreFilters);

  const curQs = new URLSearchParams(location.search);
  saveCohortState(filters, {
    target: curQs.has("target") ? curQs.get("target") : undefined,
    compare: curQs.has("compare") ? curQs.get("compare") : undefined,
  });

  function navigate(event) {
    event.preventDefault();
    const newMode = mode.value;
    let sample = scope.value;
    if (event.target === mode) sample = !inLab && ["ai", "human"].includes(newMode) ? "lineup" : "all";
    const nextFilters = {
      ...Object.fromEntries(Object.entries(controls).map(([k, input]) => [k, input.value])),
      mode: newMode,
      ruleset: ruleset.value,
      group_by: sample === "version" ? "version" : "model",
      scope: sample === "version" ? "all" : sample,
    };
    const qs = analyticsQuery(nextFilters);
    const extras = {};
    for (const field of ["target", "compare"]) {
      const value = document.querySelector("#diag-" + field)?.value;
      if (value && value !== "__ALL__") {
        qs.set(field, value);
        extras[field] = value;
      } else {
        extras[field] = "";
      }
    }
    saveCohortState(nextFilters, extras);
    // The history entry must retain the filters of the page being left.
    restoreFilters();
    location.assign(location.pathname + "?" + qs);
  }
  fields.onsubmit = navigate;
  for (const select of [mode, scope, ruleset]) select.onchange = navigate;

  const emptyClear = document.querySelector("#empty-clear-filters");
  if (emptyClear) {
    emptyClear.hidden = !hasActiveExtras;
    emptyClear.onclick = clearBtn.onclick;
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
