const {summary,ruleset} = JSON.parse(document.querySelector("#initial").textContent);
const ranking = document.querySelector("#ranking");
const rounds = document.querySelector("#rounds");
function entrantName(entry) {
  return entry.kind === "human" && entry.name !== "玩家" ? entry.name + " · 玩家" : entry.name;
}
const names = Object.fromEntries(summary.ranking.map(entry => [entry.seat,entrantName(entry)]));
const states = {alive:"存活", eliminated:"淘汰", forfeit:"判负"};
const reasons = {last_survivor:"决出胜者", timeout:"时间到", mutual_elimination:"全灭", all_forfeit:"全部判负",
                 practice_eliminated:"玩家出局"};
const labels = summary.labels || {weapon:{}, terrain:{}, cause:{}};
const itemNames = {laser:"激光", shield:"护盾", burst:"爆裂弹", guided:"手控弹"};

function node(tag, value, className) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (value !== undefined) element.textContent = value;
  return element;
}
function tableRow(values, tag = "td") {
  const row = node("tr");
  row.append(...values.map(value => node(tag, value)));
  return row;
}
function duration(ticks) {
  const seconds = Math.floor(ticks / summary.ticks_per_second);
  return Math.floor(seconds/60) + ":" + String(seconds%60).padStart(2,"0");
}
function fmtStatus(el) {
  const parts = [`弹药 ${el.victim_ammo}/8`];
  if (el.victim_item) parts.push("持" + (itemNames[el.victim_item] || el.victim_item));
  if (el.victim_controlling) parts.push("操" + (itemNames[el.victim_controlling] || el.victim_controlling));
  if (el.nearby_enemies >= 2) parts.push(`${el.nearby_enemies}敌近身`);
  return parts.join(" · ");
}

const mode = summary.practice ? "道具练习" : summary.mode === "human" ? "人机对战" : "全 AI 对战";
document.querySelector("#summary").textContent = mode + " · 已完成 " + summary.rounds.length + " 局 · 规则 v"+ruleset;
ranking.append(...summary.ranking.map(row => {
  const deaths = row.deaths ?? 0;
  const kd = deaths > 0 ? (row.kills / deaths).toFixed(2) : String(row.kills.toFixed(2));
  return tableRow([
    row.rank, names[row.seat], row.sha8 || "—",
    row.score, row.kills, deaths, kd, row.self_kills ?? 0,
  ]);
}));
if (!summary.rounds.length) {
  const empty = node("p","这场比赛没有已完成的回合。");
  empty.className = "hint";
  empty.style.padding = "0 15px 14px";
  rounds.append(empty);
}
for (const round of [...summary.rounds].reverse()) {
  const detail = node("details");
  detail.className = "round-detail";
  const winner = round.entrants.find(entry => entry.score === 1);
  detail.append(node("summary", "第 "+round.number+" 局 · "+duration(round.duration_ticks)+" · "+
                                (winner ? names[winner.seat]+"获胜" : reasons[round.reason])));
  const seed = node("p", "地图种子 "+round.map_seed, "hint");
  const table = node("table"), head = node("thead"), body=node("tbody");
  head.append(tableRow(["坦克","积分","击杀","死亡","结果"], "th"));
  body.append(...round.entrants.map(entry => tableRow([
    names[entry.seat], entry.score, entry.kills, entry.deaths ?? (entry.state === "alive" ? 0 : 1),
    states[entry.state]+(entry.forfeit ? " · "+entry.forfeit : ""),
  ])));
  table.append(head, body);
  detail.append(seed, table);

  if (round.eliminations && round.eliminations.length) {
    detail.append(node("h3", "本局阵亡归因", "sub-heading"));
    const etable = node("table"), ehead = node("thead"), ebody = node("tbody");
    ehead.append(tableRow(["时间","阵亡方","击杀方","武器","死亡地形","死因概括","临终状态"], "th"));
    ebody.append(...round.eliminations.map(ev => {
      const killer = ev.is_self_kill
        ? "自杀"
        : (ev.killer_name || (ev.weapon === "forfeit" ? "裁判" : "多人合击"));
      const wLabel = (labels.weapon[ev.weapon] || ev.weapon)
        + (ev.bounces > 0 ? ` (${ev.bounces}跳)` : "")
        + (ev.shooter_dist ? ` · ${Math.round(ev.shooter_dist)}u` : "");
      const tLabel = (labels.terrain[ev.terrain_tag] || ev.terrain_tag)
        + (ev.dead_end_depth > 0 ? `(深${ev.dead_end_depth})` : "");
      return tableRow([
        duration(ev.tick),
        ev.victim_name,
        killer,
        wLabel,
        tLabel,
        labels.cause[ev.cause_tag] || ev.cause_tag,
        fmtStatus(ev),
      ]);
    }));
    etable.append(ehead, ebody);
    detail.append(etable);
  }
  rounds.append(detail);
}
