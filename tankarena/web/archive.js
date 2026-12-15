import {MODEL_COLORS, el, fmtBytes, fmtDate, modeLabel, teamDot} from "/shared.js";

let state = JSON.parse(document.querySelector("#initial").textContent);

const filterRuleset = document.querySelector("#filter-ruleset");
const filterMode = document.querySelector("#filter-mode");
const filterStatus = document.querySelector("#filter-status");
const compactBtn = document.querySelector("#compact-btn");
const compactToast = document.querySelector("#compact-toast");
const prevBtn = document.querySelector("#prev-page");
const nextBtn = document.querySelector("#next-page");

function populateRulesets(rulesets, selected) {
  filterRuleset.replaceChildren(el("option", "全部规则"));
  filterRuleset.options[0].value = "";
  for (const rs of rulesets) {
    const opt = el("option", "v" + rs);
    opt.value = rs;
    filterRuleset.append(opt);
  }
  filterRuleset.value = selected || "";
}

function renderDbStats(st) {
  if (!st) return;
  document.querySelector("#db-size").textContent = fmtBytes(st.file_bytes);
  document.querySelector("#db-rounds").textContent = `${st.series_count} 场 / ${st.round_count} 局`;
  const ratio = st.replay_raw_bytes > 0
    ? ` (${(st.replay_raw_bytes / Math.max(1, st.replay_bytes)).toFixed(1)}× 压缩)`
    : "";
  document.querySelector("#db-replays").textContent =
    st.replay_count > 0 ? `${st.replay_count} 局 · ${fmtBytes(st.replay_bytes)}${ratio}` : "0 局";
  document.querySelector("#db-events").textContent =
    `${st.semantic_event_count} 语义 / ${st.noise_event_count} 噪音`;
  compactBtn.disabled = st.noise_event_count === 0;
  compactBtn.textContent = st.noise_event_count > 0
    ? `清理 ${st.noise_event_count} 条噪音并压缩 (VACUUM)`
    : "数据库已处于精简状态";
}

function renderTable() {
  const items = state.items || [];
  const tbody = document.querySelector("#archive-body");
  tbody.replaceChildren();
  document.querySelector("#archive-table").hidden = items.length === 0;
  document.querySelector("#archive-empty").hidden = items.length !== 0;

  document.querySelector("#archive-summary").textContent =
    `筛选命中 ${state.total} 场比赛 · 每页 ${state.page_size} 条`;
  document.querySelector("#page-meta").textContent =
    `第 ${state.page} / ${state.total_pages} 页`;

  const pager = document.querySelector("#pager");
  pager.hidden = state.total <= state.page_size;
  document.querySelector("#pager-info").textContent =
    `共 ${state.total} 场比赛，当前第 ${state.page} / ${state.total_pages} 页`;
  prevBtn.disabled = state.page <= 1;
  nextBtn.disabled = state.page >= state.total_pages;

  for (const m of items) {
    const tr = document.createElement("tr");
    const mode = modeLabel(m.mode, m.practice);
    const verTd = document.createElement("td");
    if (m.mode === "team" && m.team_matchup) {
      const wrap = el("div", "", "ver-list");
      const rTag = el("span", "", "ver-tag");
      rTag.append(teamDot("#e34849"), `红 ${m.red_count}×${m.red_model}`);
      const bTag = el("span", "", "ver-tag");
      bTag.append(teamDot("#387de0"), `蓝 ${m.blue_count}×${m.blue_model}`);
      wrap.append(rTag, bTag);
      verTd.append(wrap);
    } else {
      const tankNames = (m.tanks && m.tanks.length)
        ? m.tanks
        : (m.versions || []).map(v => v.name);
      if (tankNames.length) {
        const wrap = el("div", "", "ver-list");
        for (const name of tankNames) {
          const tag = el("span", "", "ver-tag");
          if (MODEL_COLORS[name]) tag.append(teamDot(MODEL_COLORS[name]));
          tag.append(name);
          wrap.append(tag);
        }
        verTd.append(wrap);
      } else {
        verTd.textContent = "—";
      }
    }

    const statusTd = document.createElement("td");
    statusTd.append(el("span", m.settled_at ? "已结算" : "未结算", m.settled_at ? "pill pill-muted" : "pill pill-warn"));

    const opsTd = document.createElement("td");
    const ops = el("div", "", "actions");
    const reviewLink = el("a", "战后复盘", "button small");
    reviewLink.href = "/results?id=" + encodeURIComponent(m.id);
    ops.append(reviewLink);
    if (m.replay_rounds > 0) {
      const rpLink = el("a", "▶ 回放", "button small primary");
      rpLink.href = "/replay?id=" + encodeURIComponent(m.id);
      ops.append(rpLink);
    }
    if (!m.settled_at) {
      const contLink = el("a", "继续对局", "button small");
      contLink.href = "/battle?id=" + encodeURIComponent(m.id);
      ops.append(contLink);
    }
    const delBtn = el("button", "删除", "button small");
    delBtn.type = "button";
    delBtn.onclick = async () => {
      if (!confirm(`确定永久删除这场「${mode}」（${m.completed_rounds} 局）的记录吗？下次手动同步时，GitHub 和其他电脑也将删除整场比赛，包括其他电脑追加的局。`)) {
        return;
      }
      delBtn.disabled = true;
      try {
        const res = await fetch("/api/series/delete", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({id: m.id}),
        });
        const body = await res.json().catch(() => ({}));
        if (!res.ok) throw Error(body.error || "删除失败");
        compactToast.className = "status-toast";
        compactToast.textContent = "本机已删除。下次手动同步时将同步删除。";
        compactToast.hidden = false;
        await loadPage(state.page);
      } catch (err) {
        compactToast.className = "status-toast error";
        compactToast.textContent = err.message || "删除失败，请稍后重试。";
        compactToast.hidden = false;
        delBtn.disabled = false;
      }
    };
    ops.append(delBtn);
    opsTd.append(ops);

    tr.append(
      el("td", fmtDate(m.started_at)),
      el("td", m.player ? `${mode} · ${m.player}` : mode),
      el("td", m.ruleset ? `v${m.ruleset}` : "—"),
      verTd,
      el("td", String(m.completed_rounds)),
      el("td", m.replay_rounds > 0 ? `${m.replay_rounds} 局` : "—"),
      statusTd,
      opsTd,
    );
    tbody.append(tr);
  }
}

async function loadPage(pageNo) {
  const qs = new URLSearchParams();
  qs.set("page", String(pageNo));
  qs.set("page_size", String(state.page_size || 15));
  if (filterRuleset.value) qs.set("ruleset", filterRuleset.value);
  if (filterMode.value) qs.set("mode", filterMode.value);
  if (filterStatus.value) qs.set("status", filterStatus.value);
  history.replaceState(null, "", "/archive?" + qs.toString());
  try {
    const res = await fetch("/api/archive?" + qs.toString());
    if (!res.ok) return;
    state = await res.json();
    showSyncStatus();
    renderDbStats(state.db_stats);
    renderTable();
  } catch {
    // Preserve current page on network hiccup.
  }
}

const syncBtn = document.querySelector("#sync-btn");
syncBtn.hidden = document.querySelector("#sync-hint").hidden = !state.sync_enabled;
function showSyncStatus() {
  const {synced_at, pending} = state.sync || {};
  const last = synced_at ? `上次同步 ${fmtDate(synced_at)}` : "尚未同步";
  document.querySelector("#sync-status").textContent = pending ? `${last} · 待同步删除 ${pending} 场` : last;
}
showSyncStatus();
syncBtn.onclick = async () => {
  syncBtn.disabled = true;
  syncBtn.textContent = "正在同步…";
  compactToast.hidden = true;
  try {
    const res = await fetch("/api/db/sync", {method:"POST", headers:{"X-TankArena-Sync":"1"}});
    const body = await res.json();
    if (!res.ok) throw new Error(body.error);
    compactToast.className = "status-toast";
    const delta = body.unchanged ? "已是最新" :
      `上传 ${body.uploaded} 局，下载 ${body.downloaded} 局，云端删除 ${body.published} 场，本机删除 ${body.removed} 场`;
    compactToast.textContent = `${delta}。本机与 GitHub 各有 ${body.rounds} 局。`;
    await loadPage(1);
  } catch (err) {
    compactToast.className = "status-toast error";
    compactToast.textContent = err.message || "同步失败，请稍后重试。";
  } finally {
    compactToast.hidden = false;
    syncBtn.disabled = false;
    syncBtn.textContent = "同步 GitHub";
  }
};

compactBtn.onclick = async () => {
  const noise = state.db_stats?.noise_event_count || 0;
  if (!noise) return;
  if (!confirm(`确定清理 ${noise} 条历史高频噪音事件（shot/bounce/projectile_end/reloaded）并压缩数据库吗？\n\n所有历史比赛记录、排名、死因归因、语义战报和回放都将完整保留。`)) {
    return;
  }
  compactBtn.disabled = true;
  compactBtn.textContent = "正在清理并压缩…";
  compactToast.hidden = true;
  try {
    const res = await fetch("/api/db/compact", {method: "POST"});
    const body = await res.json();
    if (!res.ok) throw Error(body.error || "压缩失败");
    state.db_stats = body.stats;
    renderDbStats(body.stats);
    compactToast.className = "status-toast";
    compactToast.textContent =
      `已完成瘦身！共清理 ${body.deleted_rows} 条高频噪音事件，体积从 ${fmtBytes(body.before_bytes)} 降至 ${fmtBytes(body.after_bytes)}（节省 ${fmtBytes(body.saved_bytes)}）。`;
    compactToast.hidden = false;
  } catch (err) {
    compactToast.className = "status-toast error";
    compactToast.textContent = err.message || "压缩数据库失败，请稍后重试。";
    compactToast.hidden = false;
    renderDbStats(state.db_stats);
  }
};

populateRulesets(state.filters?.rulesets || [], state.filters?.ruleset);
filterMode.value = state.filters?.mode || "";
filterStatus.value = state.filters?.status || "";
renderDbStats(state.db_stats);
renderTable();

filterRuleset.onchange = () => loadPage(1);
filterMode.onchange = () => loadPage(1);
filterStatus.onchange = () => loadPage(1);
prevBtn.onclick = () => { if (state.page > 1) loadPage(state.page - 1); };
nextBtn.onclick = () => { if (state.page < state.total_pages) loadPage(state.page + 1); };
