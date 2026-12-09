const {series} = JSON.parse(document.querySelector("#initial").textContent);
const archive = document.querySelector("#archive");
const format = new Intl.DateTimeFormat("zh-CN", {dateStyle:"medium", timeStyle:"short"});
const completed = series.reduce((total, match) => total + match.completed_rounds, 0);
document.querySelector("#archive-summary").textContent = series.length+" 场比赛 · "+completed+" 局已完成";
document.querySelector("#archive-empty").hidden = series.length !== 0;
document.querySelector("#archive-table").hidden = series.length === 0;

for (const match of series) {
  const row = document.createElement("tr");
  const mode = match.practice ? "道具练习" : match.mode === "human" ? "人机对战" : "全 AI 对战";
  const values = [format.format(new Date(match.started_at)), match.player ? mode+" · "+match.player : mode,
                  match.ruleset ? "v"+match.ruleset : "—", match.completed_rounds,
                  match.settled_at ? "已结算" : "未结算"];
  for (const value of values) {
    const cell = row.insertCell();
    cell.textContent = value;
  }
  const link = document.createElement("a");
  link.href = (match.settled_at ? "/results?id=" : "/battle?id=") + encodeURIComponent(match.id);
  link.textContent = match.settled_at ? "查看结果" : "打开比赛";
  row.insertCell().append(link);
  archive.append(row);
}
