import {initialState, inLab, dataUrl, MODEL_COLORS, el, fmtBytes, fmtDate, modeLabel, saveArchiveState, syncHeaderLinks, teamDot} from "/shared.js";

let state = initialState();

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
  updateStorageSummary(st);
}

function updateStorageSummary(st) {
  const meta = document.querySelector("#storage-summary-meta");
  const panel = document.querySelector("#storage-panel");
  if (!meta || !st) return;
  const parts = [fmtBytes(st.file_bytes), `${st.replay_count || 0} 局回放`];
  if (st.noise_event_count > 0) parts.push(`${st.noise_event_count} 条可清理噪音`);
  const pending = state.sync?.pending || 0;
  meta.replaceChildren(el("span", parts.join(" · ")));
  if (state.sync_enabled && pending > 0) {
    meta.append(el("span", `待同步删除 ${pending} 场`, "pill pill-warn"));
  }
  if (panel) panel.classList.toggle("has-pending", Boolean(state.sync_enabled && pending > 0));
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
    const trial = m.experiment;
    const mode = trial
      ? [trial.owner, trial.batch, trial.arm, "#" + trial.case_no].filter(Boolean).join(" · ")
      : modeLabel(m.mode, m.practice);
    if (trial) tr.title = trial.note;
    const verTd = el("td", "", "archive-roster");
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
          const versionColor = inLab ? {Current: "#0d7467", Candidate: "#c4571b"}[name] : null;
          const color = versionColor || MODEL_COLORS[name];
          if (color) tag.append(teamDot(color));
          tag.append(name);
          wrap.append(tag);
        }
        verTd.append(wrap);
      } else {
        verTd.textContent = "—";
      }
    }

    const statusTd = el("td", "", "center archive-status");
    statusTd.append(el("span", m.settled_at ? "已结算" : "未结算", m.settled_at ? "pill pill-muted" : "pill pill-warn"));

    const opsTd = el("td", "", "archive-actions");
    const ops = el("div", "", "row-ops");
    if (m.replay_rounds > 0) {
      const rpLink = el("a", "▶ 回放", "button small primary");
      rpLink.href = dataUrl("/replay?id=" + encodeURIComponent(m.id));
      ops.append(rpLink);
    }
    const reviewLink = el("a", "复盘", "button small");
    reviewLink.href = dataUrl("/results?id=" + encodeURIComponent(m.id));
    ops.append(reviewLink);
    if (inLab && trial?.kind === "paired") {
      const compare = el("a", "同图对照", "button small");
      const query = new URLSearchParams({db: "lab", lab_owner: trial.owner, lab_batch: trial.batch});
      compare.href = "/compare?" + query + "#case=" + trial.case_no;
      compare.setAttribute("aria-label", "同图对照 " + trial.batch + " 第 " + trial.case_no + " 图");
      ops.append(compare);
    }
    if (!m.settled_at && !inLab) {
      const contLink = el("a", "继续", "button small");
      contLink.href = "/battle?id=" + encodeURIComponent(m.id);
      ops.append(contLink);
    }
    const delBtn = el("button", "删除", "button small danger-ghost");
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
    if (!inLab) ops.append(delBtn);
    opsTd.append(ops);

    tr.append(
      el("td", fmtDate(m.started_at), "archive-time"),
      el("td", m.player ? `${mode} · ${m.player}` : mode, "archive-mode"),
      el("td", m.ruleset ? `v${m.ruleset}` : "—", m.ruleset ? "archive-rule" : "archive-rule missing"),
      verTd,
      el("td", String(m.completed_rounds), "num archive-rounds"),
      el("td", m.replay_rounds > 0 ? `${m.replay_rounds} 局` : "—",
        m.replay_rounds > 0 ? "num archive-replays" : "num archive-replays missing"),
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
  history.replaceState(null, "", dataUrl("/archive?" + qs));
  saveArchiveState({
    ruleset: filterRuleset.value,
    mode: filterMode.value,
    status: filterStatus.value,
    page: pageNo,
  });
  try {
    const res = await fetch(dataUrl("/api/archive?" + qs));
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
if (inLab) {
  document.querySelector("#archive-table th:nth-child(2)").textContent = "提交方 · 批次 · 序号";
  compactBtn.hidden = true;
  syncBtn.textContent = "同步实验记录";
  document.querySelector("#sync-scope").textContent = "只向 lab-records 共享实验数据。正式库与 records 不受影响。";
}
function showSyncStatus() {
  const {synced_at, pending} = state.sync || {};
  const last = synced_at ? `上次同步 ${fmtDate(synced_at)}` : "尚未同步";
  document.querySelector("#sync-status").textContent = pending ? `${last} · 待同步删除 ${pending} 场` : last;
  if (state.sync_enabled && pending > 0 && compactToast.hidden) {
    compactToast.className = "status-toast warn";
    compactToast.textContent = `本机有 ${pending} 场待同步删除记录，可展开下方「存储与同步管理」执行同步。`;
    compactToast.hidden = false;
  }
  updateStorageSummary(state.db_stats);
}
showSyncStatus();
syncBtn.onclick = async () => {
  if (inLab && !confirm("要把本机已结算的实验记录和回放公开到 GitHub 的 lab-records 分支吗？只需下载时请使用上方的「拉取实验记录」。")) return;
  syncBtn.disabled = true;
  syncBtn.textContent = "正在同步…";
  compactToast.hidden = true;
  try {
    const res = await fetch(dataUrl("/api/db/sync"), {method:"POST", headers:{"X-TankArena-Sync":"1"}});
    const body = await res.json();
    if (!res.ok) throw new Error(body.error);
    compactToast.className = "status-toast";
    const delta = body.unchanged ? "已是最新" :
      `上传 ${body.uploaded} 局，下载 ${body.downloaded} 局，云端删除 ${body.published} 场，本机删除 ${body.removed} 场`;
    compactToast.textContent = `${delta}。本机与 GitHub 各有 ${body.rounds} 局。`;
    if (inLab && body.downloaded) location.reload();
    else await loadPage(1);
  } catch (err) {
    compactToast.className = "status-toast error";
    compactToast.textContent = err.message || "同步失败，请稍后重试。";
  } finally {
    compactToast.hidden = false;
    syncBtn.disabled = false;
    syncBtn.textContent = inLab ? "同步实验记录" : "同步 GitHub";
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
filterRuleset.value = state.filters?.ruleset || "";
filterMode.value = state.filters?.mode || "";
filterStatus.value = state.filters?.status || "";
saveArchiveState({
  ruleset: filterRuleset.value,
  mode: filterMode.value,
  status: filterStatus.value,
  page: state.page || 1,
});
syncHeaderLinks();
renderDbStats(state.db_stats);
renderTable();

filterRuleset.onchange = () => loadPage(1);
filterMode.onchange = () => loadPage(1);
filterStatus.onchange = () => loadPage(1);
prevBtn.onclick = () => { if (state.page > 1) loadPage(state.page - 1); };
nextBtn.onclick = () => { if (state.page < state.total_pages) loadPage(state.page + 1); };
