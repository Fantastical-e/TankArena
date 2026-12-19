import {
  analyticsQuery, colorForKey, distinguishVersions, el, fmtDate, fmtOpt, saveCohortState, setupAnalyticsFilters, teamDot,
} from "/shared.js";
import {renderRadar, renderItems, renderClips, table} from "/insight_views.js";
import {format, metric} from "/rank_metrics.js";

const $ = id => document.getElementById(id);
const data = JSON.parse($("initial").textContent).analytics;
const {leaderboard: rows, filters, insights} = data;
const main = $("diag-target"), compare = $("diag-compare");
const query = new URLSearchParams(location.search);
distinguishVersions(data);
setupAnalyticsFilters(filters);
compare.add(new Option("不对比", ""));
for (const r of rows) {
  main.add(new Option(r.key, r.key));
  compare.add(new Option(r.key, r.key));
}
const target = query.get("target") || "";
const selected = rows.find(r => r.key === target) || rows.filter(r => r.name === target || target.startsWith(r.name + "@"))
  .sort((a, b) => b.last_played.localeCompare(a.last_played))[0];
if (selected) main.value = selected.key;
compare.value = query.get("compare") || "";
$("profile-empty").hidden = !!rows.length;
$("profile").hidden = !rows.length;

function facts(id, r, fields) {
  $(id).replaceChildren(...fields.map(k => {
    const item = el("div", "", "metric-fact");
    item.title = metric(k).explanation;
    item.append(el("span", metric(k).label), el("strong", format(r, k)));
    return item;
  }));
}

function opponents(r) {
  const pairs = data.standings?.pairs[r.key] || {};
  const duel = rows.filter(o => o.key !== r.key).map(o => {
    const n = data.matrix[r.key]?.[o.key]?.total || 0;
    const m = data.matrix[o.key]?.[r.key]?.total || 0;
    return {key: o.key, n, m, total: n + m, share: n / (n + m), pair: pairs[o.key]};
  }).filter(o => o.pair || o.total).sort((a, b) => b.total - a.total);
  const summary = $("summary");
  summary.replaceChildren();
  const reliable = duel.filter(o => o.total >= 5).sort((a, b) => b.share - a.share);
  const describe = o => o.key + "（" + o.n + " 比 " + o.m + "）";
  const notes = [];
  if (reliable[0]?.share >= .6) notes.push("直接交锋占优　" + describe(reliable[0]));
  if (reliable.at(-1)?.share <= .4) notes.push("直接交锋吃亏　" + describe(reliable.at(-1)));
  const cause = Object.entries(data.causes[r.key] || {}).sort((a, b) => b[1] - a[1])[0];
  if (cause) notes.push("最常见出局原因　" + (data.labels.cause[cause[0]] || cause[0]) + " · " + cause[1] + " 次");
  summary.append(...notes.map(n => el("p", n)));
  summary.append(el("p", "仅标出互相击杀至少 5 次、占比达到 60% 的一方。多人混战中直接击杀占比与同场胜率含义不同。", "hint"));
  $("opponents").replaceChildren(table(["对手", "同场", "我方夺冠", "名次领先", "击杀 / 被杀", "直接击杀占比", "同进前二获胜"],
    duel.map(({key, n, m, total, share, pair}) => {
      const btn = el("button", key, "pair-cell");
      btn.onclick = () => {
        compare.value = key;
        draw();
        $("radar-wrap").scrollIntoView({block: "center"});
      };
      return [btn, pair?.rounds, pair?.wins, pair?.ranked ? pair.ahead + "/" + pair.ranked : null,
        total || pair?.tracked ? n + " / " + m : null, total ? (100 * share).toFixed(1) + "%" : null,
        pair?.finals ? pair.final_wins + "/" + pair.finals : null];
    })));
}

function draw() {
  const r = rows.find(item => item.key === main.value);
  if (!r) return;
  if (compare.value === main.value) compare.value = "";
  const qs = analyticsQuery(filters);
  qs.set("target", r.key);
  if (compare.value) qs.set("compare", compare.value);
  history.replaceState(null, "", "/profile?" + qs);
  saveCohortState(filters, {target: r.key, compare: compare.value || ""});
  $("diagnose").href = "/diagnostics?" + qs;
  $("scope-note").textContent = r.rounds + " 局 · " + r.stat_rounds + " 局有明细 · " + r.tracked_new + " 局有新增记录 · 最近出场 " + fmtDate(r.last_played);
  const banner = $("profile-banner");
  if (banner) banner.style.setProperty("--player-color", colorForKey(r.key, 0, data.colors));
  $("player").replaceChildren(teamDot(colorForKey(r.key, 0, data.colors)), r.key);
  $("tags").textContent = r.tags.join("　·　") || "尚无突出风格标签";
  facts("headline", r, ["win_rate", "kills_avg", "kd", "avg_survival_s"]);
  opponents(r);
  const windows = filters.mode === "team" ? [] : Object.entries(insights.trends[r.key] || {});
  $("windows").replaceChildren(windows.length
    ? table(["窗口", "胜率", "每分钟发射", "空仓时间占比", "局均拾箱", "自毁"],
      windows.map(([n, [wins, rpm, empty, boxes, self]]) => ["近 " + n + " 局", wins + "%", rpm, fmtOpt(empty, "%"), boxes, self]))
    : el("p", filters.mode === "team" ? "阵营赛请在总览查看队伍走势。" : "详细记录满 10 局后展示近期表现。", "hint"));
  const version = filters.group_by === "version";
  $("versions").hidden = filters.mode === "team";
  $("versions").textContent = version ? "按模型合并 →" : "比较历史版本 →";
  const versions = analyticsQuery({...filters, scope: "all", group_by: version ? "model" : "version"});
  versions.set("target", r.name);
  $("versions").href = "/profile?" + versions;
  const revisions = rows.filter(o => o.name === r.name).sort((a, b) => b.last_played.localeCompare(a.last_played));
  $("history").replaceChildren();
  if (version) $("history").append(table(["版本", "最近出场", "局数", "胜率", "每杀耗弹", "平均耗时", "空仓", "局均击杀"],
    revisions.map(o => [o.sha8 || "未知", fmtDate(o.last_played), o.rounds,
      ...["win_rate", "shots_per_kill", "latency_avg_ms", "zero_ammo_pct", "kills_avg"].map(k => format(o, k))])));
  const stages = Object.entries(insights.stages[r.key] || {}).reverse();
  $("stages").replaceChildren(stages.length ? table(["在场", "进入", "在场击杀", "阵亡"],
    stages.map(([n, s]) => [n + " 车", s.entries || 0, s.kills || 0, s.deaths || 0])) : el("p", "暂无可还原的个人赛。", "hint"));
  facts("closeout", r, ["buffers", "buffer_rate", "buffer_hit", "buffer_self", "posthumous", "unused"]);
  facts("ammo", r, ["shots_avg", "shots_per_kill", "hit_pct", "bank_pct", "zero_ammo_pct", "full_pct"]);
  facts("health", r, ["latency_avg_ms", "p99_peak", "timeout_rate", "restarts", "resume_rate", "idle_deaths"]);
  renderRadar(data, r.key, compare.value);
  renderItems(data, r.key);
  renderClips(data, r.key);
  const itemRoi = data.powerup_roi?.[r.key];
  const itemSum = $("profile-items-summary");
  if (itemSum) {
    itemSum.textContent = itemRoi && (itemRoi.with_box_rounds || itemRoi.no_box_rounds)
      ? `拾箱 ${itemRoi.with_box_rounds} 局 / 未拾箱 ${itemRoi.no_box_rounds} 局 · 展开明细`
      : "暂无开启道具记录";
  }
  const clipCount = Object.values(data.insights?.clips || {}).reduce(
    (sum, items) => sum + items.filter(c => c.slice(4).includes(r.key)).length, 0,
  );
  const clipSum = $("profile-clips-summary");
  if (clipSum) clipSum.textContent = clipCount ? `共 ${clipCount} 条相关片段 · 展开查看` : "暂无相关片段";
}
main.onchange = compare.onchange = draw;
draw();
