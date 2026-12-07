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

function node(tag, value) {
  const element = document.createElement(tag);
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
const mode = summary.practice ? "道具练习" : summary.mode === "human" ? "人机对战" : "全 AI 对战";
document.querySelector("#summary").textContent = mode + " · 已完成 " + summary.rounds.length + " 局 · 规则 v"+ruleset;
ranking.append(...summary.ranking.map(row => tableRow([row.rank,names[row.seat],row.score,row.kills])));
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
  const seed = node("p", "地图种子 "+round.map_seed);
  seed.className = "hint";
  const table = node("table"), head = node("thead"), body=node("tbody");
  head.append(tableRow(["坦克","积分","击杀","结果"], "th"));
  body.append(...round.entrants.map(entry => tableRow([
    names[entry.seat], entry.score, entry.kills,
    states[entry.state]+(entry.forfeit ? " · "+entry.forfeit : ""),
  ])));
  table.append(head, body);
  detail.append(seed, table);
  rounds.append(detail);
}
