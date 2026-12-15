// One definition drives the board, the sortable columns, and the detail panel.
// The second and third columns in each view stay visible on narrow screens.
export const personalViews = {
  "战绩": ["win_rate", "wins", "rounds", "avg_placement", "top2_rate", "kd", "streak"],
  "弹药": ["shots_avg", "rpm", "avg_ammo", "zero_ammo_pct", "full_pct", "shots_per_kill", "hit_pct", "bank_pct"],
  "收官": ["buffer_rate", "buffers", "buffer_hit", "buffer_self", "posthumous", "death_ammo", "unused"],
  "恢复": ["timeout_rate", "p99_peak", "episodes", "resume_rate", "recovery_avg", "idle_deaths", "restarts"],
  "进攻": ["kills_avg", "first_blood_rate", "kills", "multi_kill_rounds", "shots_per_kill", "kd"],
  "生存": ["top2_rate", "clutch_1v1_rate", "first_out_rate", "avg_survival_s", "avg_survival_pct", "self_kills", "dead_end_pct"],
  "道具": ["boxes_avg", "first_box_pct", "no_box_win_rate", "with_box_win_rate", "boxes_picked", "items_used", "shield_blocks"],
  "性能": ["latency_avg_ms", "latency_p95_ms", "latency_max_ms", "decisions", "timeouts", "forfeits"],
  "评分": ["elo", "pred_win_pct", "strength", "rating_sigma", "win_rate", "rounds"],
};

export const teamViews = {
  "战绩": ["win_rate", "wins", "rounds", "net_kd", "enemy_kills", "friendly_kills", "comeback_rate"],
  "配合": ["friendly_fire_pct", "friendly_kills", "self_kills", "deaths", "comeback_entries", "comeback_wins", "avg_survivors_on_win"],
};

// label, definition, unit, decimals, sort lower values first
const metrics = {
  shots_avg: ["局均发射", "每局成功发射普通弹的平均次数。", " 发", 1],
  rpm: ["每分钟", "普通弹发射数除以存活分钟数。", " 发", 1],
  avg_ammo: ["平均余弹", "每个存活步结束时的平均余弹。", " 发", 2],
  zero_ammo_pct: ["空仓", "存活步中没有余弹的比例。", "%", 1, true],
  full_pct: ["满仓", "存活步中达到当局弹匣上限的比例。", "%", 1],
  hit_pct: ["对敌命中", "命中过对手的普通弹占发射数的比例。含被盾挡下的命中，同一发只计一次。", "%", 1],
  bank_pct: ["跳弹占比", "至少反弹一次的普通弹击杀占普通弹击杀的比例。", "%", 1],
  buffer_rate: ["守住率", "进入最后一车缓冲后得分的比例。", "%", 1],
  buffers: ["进入缓冲", "成为唯一幸存者且比赛继续至少一步的局数。"],
  buffer_hit: ["缓冲遭击", "缓冲期内出局，排除自毁和判负。", "", 0, true],
  buffer_self: ["缓冲自毁", "缓冲期内因自己的攻击出局。", "", 0, true],
  posthumous: ["阵亡后击杀", "在自己被淘汰的后续步骤击杀对手，不含同一步互换。"],
  death_ammo: ["阵亡余弹", "被击毁时的平均余弹。", " 发", 2],
  unused: ["带道具阵亡", "持有未使用的道具时被击毁。", "", 0, true],
  first_box_pct: ["首箱率", "首箱出现时仍在场的局中，拿到该箱的比例。包括未被拾取的首箱。", "%", 1],
  timeout_rate: ["每万次超时", "每一万次决策请求中的超时数。", "", 2, true],
  p99_peak: ["最高 P99", "各局第 99 百分位耗时的最大值，仅含有计时的响应。", " ms", 2, true],
  episodes: ["待机段", "连续待机只计一次。", "", 0, true],
  resume_rate: ["恢复率", "待机后重新接受有效动作的比例。", "%", 1],
  recovery_avg: ["恢复用时", "成功恢复的待机段平均经过的游戏秒数。", " 秒", 2, true],
  idle_deaths: ["待机阵亡", "尚未恢复控制时被击毁的次数。", "", 0, true],
  restarts: ["重启尝试", "策略进程退出后发起重启的次数。", "", 0, true],
  win_rate: ["胜率", "胜场除以参赛局数，平局也计入分母。按原始比例排序。", "%", 1],
  wins: ["胜场", "个人赛每局独自存活并通过缓冲得 1 分，阵营赛按队伍获胜计 1 次。"],
  rounds: ["局数", "每一张地图算一局，一场比赛可以包含多局。阵营赛同模型内战时，两队分别计一次。"],
  avg_placement: ["平均名次", "仅统计能确定名次的局。相同时刻出局可并列，多车同时存活也可并列。", "", 2, true],
  top2_rate: ["前二率", "三车及以上、名次可还原的比赛中，排在前两名的比例。", "%", 1],
  kd: ["K/D", "总击杀除以总死亡，零死亡时分母按 1 算。详情中可查看原始击杀与死亡。", "", 2],
  streak: ["最长连胜", "按所选样本中的出场顺序统计，平局或失利都会中断连胜。", " 局"],
  kills_avg: ["场均击杀", "总击杀除以参赛局数。不同参赛车数会影响可取得的击杀数。", "", 2],
  first_blood_rate: ["首杀率", "有详细记录的局中，获得首次有效对手击杀的比例。同一步可以多人共享。", "%", 1],
  kills: ["击杀", "淘汰对手的次数，不含自己和队友。"],
  deaths: ["死亡", "累计死亡次数，包括自毁和被队友误伤，不含技术判负。", "", 0, true],
  multi_kill_rounds: ["多杀局", "有淘汰明细且单局击杀至少两名对手的局数。"],
  shots_per_kill: ["每杀耗弹", "同一批完整记录中的普通弹发射数除以普通弹击杀数，包含跳弹。无击杀时留空。", " 发", 1, true],
  clutch_1v1_rate: ["残局胜率", "至少三车参赛，最终恰好两辆排在前二且未超时，统计其中得分的比例。可能包含同归于尽。", "%", 1],
  first_out_rate: ["首出率", "有详细记录的局中，第一批出局的比例，含判负。", "%", 1, true],
  avg_survival_s: ["平均存活", "每局平均存活时长。整局长短会影响这个数。", " 秒", 1],
  avg_survival_pct: ["存活进度", "逐局计算存活时间占该局总时长的比例，再取平均。", "%", 1],
  self_kills: ["自毁", "因自身攻击而出局的次数。", "", 0, true],
  dead_end_pct: ["死胡同时间", "全部存活时间中处于死胡同的比例。", "%", 1, true],
  boxes_avg: ["场均拾箱", "拾箱总数除以有详细记录的局数。一局可以多次拾箱。", "", 2],
  no_box_win_rate: ["未拾箱胜率", "整局没有拾过箱时的胜率。其他人仍可能拿到道具。", "%", 1],
  with_box_win_rate: ["拾箱胜率", "至少拾过一次箱子的局中得分的比例。存活更久也会增加拾箱机会。", "%", 1],
  boxes_picked: ["拾箱数", "有详细记录的比赛中拾取道具箱的总次数。"],
  items_used: ["使用次数", "所有道具的使用次数。"],
  shield_blocks: ["护盾挡伤", "护盾实际抵挡命中的次数。"],
  latency_avg_ms: ["平均耗时", "单次决策的平均耗时，按决策次数加权。机器负载和运行环境也会影响它。", " ms", 2, true],
  latency_p95_ms: ["P95 耗时", "单局约 95% 的决策耗时不超过该值。多局时取各局 P95 排序后居中的值，偶数局取偏大的一个。", " ms", 2, true],
  latency_max_ms: ["峰值耗时", "所选比赛记录的最大单次决策耗时。", " ms", 2, true],
  decisions: ["计时样本", "已记录耗时的决策次数。动作可跨步保持，决策数和物理步数不同。"],
  timeouts: ["超时", "已记录的决策超时次数。", "", 0, true],
  forfeits: ["判负", "技术判负的局数。历史记录包含旧规则下的超时判负。", "", 0, true],
  elo: ["战力分", "OpenSkill 从 1500 分起，按每局完整名次及对手更新。S+、S、A、B、C 的下限分别为 1850、1700、1550、1400、1250，以下为 D。"],
  pred_win_pct: ["预计夺冠率", "按榜上所有选手相对权重分配的估计概率。合计约 100%，没有为平局预留概率。", "%", 1],
  strength: ["相对权重", "几何平均值为 1，只能在同一榜单中相除。人数、版本和估计误差会影响权重，不能由此推算一打几。", "×", 2],
  rating_sigma: ["不确定性 σ", "战力估计的标准差，单位与战力分相同。分差比不确定性小时，名次可能波动。", "", 1, true],
  net_kd: ["净 K/D", "击杀敌人数减去误杀队友数，再除以阵亡数。零阵亡按 1 算。", "", 2],
  enemy_kills: ["敌方击杀", "该模型所有队员合计淘汰的敌人数。"],
  friendly_kills: ["误杀队友", "该模型所有队员合计误杀队友的次数。", "", 0, true],
  friendly_fire_pct: ["误杀占比", "误杀队友除以敌方击杀与误杀之和，不计自毁。没有击杀时留空。", "%", 1, true],
  comeback_entries: ["人数劣势局", "开局或途中己方存活人数曾少于对方的局数。"],
  comeback_wins: ["逆转胜场", "己方人数曾落后，最终获胜的局数。"],
  comeback_rate: ["逆转率", "人数劣势局中的胜率，含开局就以少打多的比赛。", "%", 1],
  avg_survivors_on_win: ["胜局存活", "获胜时己方平均存活的坦克数量。", " 辆", 1],
};

export function metric(key) {
  const [label, explanation, unit = "", digits = 0, low = false] = metrics[key];
  return {label, explanation, unit, digits, low};
}

export function format(row, key) {
  const {unit, digits} = metric(key);
  const value = row[key];
  if (value == null) return "—";
  const number = value.toLocaleString("zh-CN", {
    maximumFractionDigits: digits,
    minimumFractionDigits: digits === 2 ? digits : 0,
  });
  return number + unit;
}

export function fraction(row, key) {
  switch (key) {
    case "clutch_1v1_rate": return [row.clutch_wins, row.clutch_1v1_n];
    case "top2_rate": return [row.top2_rounds, row.top2_eligible];
    case "with_box_win_rate": return [row.with_box_wins, row.with_box_rounds];
    case "no_box_win_rate": return [row.no_box_wins, row.no_box_rounds];
    case "comeback_rate": return [row.comeback_wins, row.comeback_entries];
    case "shots_per_kill": return [row.matched_shots, row.bullet_kills];
    case "hit_pct": return [row.hit, row.sample_shots];
    case "bank_pct": return [row.bank_kills, row.bullet_kills];
    case "buffer_rate": return [row.buffer_wins, row.buffers];
    case "resume_rate": return [row.resumes, row.episodes];
    case "first_box_pct": return [row.first_box, row.eligible];
    case "kd": return [row.kills, row.deaths];
    default: return null;
  }
}
