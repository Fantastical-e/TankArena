# Windows 个人赛 · 对手记忆实验

基于 v0.17 的 `184f799fe7d4bcad445e14db82d3fdfc853682cc`，个人策略为 `32bf1201`，团队策略为 `e9fd2ad5`。本研究只使用己方策略、公开观测和公开裁判产生的对局结果。规则、物理和协议保持不变。

- [个人实战](REPORT.md)列出每批胜负、相互击杀、各类武器、耗时和异常。
- [优化记忆](MEMORY.md)按指纹索引假设、结论和下一步。查询文件为 [memory.json](memory.json)，人工判断单独保存在 [decisions.json](decisions.json)。
- [试验计划](plan.json)保存冻结的候选指纹、阵容、局数、命令和种子。逐局计划在 frozen 目录，实际结算清单见 [fixtures.json](fixtures.json)。
- [逐局指标](results.csv)、[各批对比](trials.json)和[按阶段汇总](stages.json)可从 lab-records 重建。缺局按原编号补赛。胜率统计不包括回放片段、同版自测或团队赛。

## 两类记忆

局内每个对手各有一份短期记录，只用当前局公开的席位、位置和动作迹象，无需账号或程序名称。每次初始化策略都会清空。局外研究笔记由离线脚本从既有实战结果整理，比赛中的程序不会读写它。这样跨批次可以复查失败方向，同时遵守正式赛的内存限制。

| 版本 | 单一试验 | 对照要点 |
| --- | --- | --- |
| prior | 近处首选目标改用五种走法和固定概率 | 保留相同的采样开销，预测时忽略累积次数 |
| echo | 用同期观测给五种走法重新分配概率 | 每 5 步至多取样一次，14 至 18 步后按实际位移分类，过期记录丢弃。相同情形下旧计数乘 0.94，再加入本次结果 |
| pointer | 只替换提前瞄准所参考的路径，保留原有开火评估 | 初始计划写的是普通弹。实际改动落在共享的 Gunnery.lead 上，激光的一步瞄准也可能变化 |
| tempo | 对转向中的对手，附加一条预期枪线 | 以近期可开火时的出弹频率估算危险度 |
| temper | 仅按对手实测开火频率调整原有枪线权重 | 观测不足时沿用原权重 |
| ledger | 按上一轮预测误差调整原有轨迹的权重 | 仅更新距离小于 220 像素的首选目标，按席位分开记忆 |
| trace | 把相同的预测复核方法用于 prior 的五种走法 | 按估计飞行时间等待 8 至 18 步，再用该步观测计算每条轨迹的偏差 |

ledger 和 trace 的候选轨迹先经过墙体碰撞计算。若各条路径落点相近、全部明显偏离、预测未覆盖五条路径或观测迟到超过 4 步，这次不更新记忆。一次记录只影响后续出手。与原始 prior 相比，trace 还使用到我方的距离作为触发条件，分支顺序保留生成顺序。witness 中的 uncalibrated 仅停用回顾打分对预测的影响，保持本版候选走法和触发条件。

## 离线诊断

从以往三组各 80 局中提取 Current 席位的公开观测。learn 用于初步分析，check 用于第二组五车复查，duel 用于换座单挑复查。这些旧地图都不参加新图验收。只在本机缓存逐步观测。预测误差以结果位置和所预测位置的欧氏距离计，越小越好。

| 16 步后 | 五车位置误差（像素） | 单挑位置误差（像素） | 五车分布能量分数 | 五车射线覆盖 Brier 分数 |
| --- | ---: | ---: | ---: | ---: |
| main | 32.30 | 30.82 | 20.45 | 0.21168 |
| prior | 30.98 | 29.56 | 19.36 | 0.20079 |
| echo | 28.65 | 27.74 | 19.22 | 0.20169 |
| pointer | 28.81 | 28.05 | 20.45 | 0.21168 |
| ledger | 31.56 | 29.49 | 19.92 | 0.20754 |
| trace | 29.71 | 27.50 | 19.13 | 0.19843 |

五车 check 组有 8077 个 16 步样本，单挑有 5937 个。同一局内的多个样本相关。能量分数评估整组预测轨迹，Brier 分数评估横向落在射线走廊的概率。位置更准仍可能误判开火机会。由 positions 文件按 n16 和 rays 加权汇总。cost 是离线机器计时。

[逐局配对复查](forecast_pairs.json)按历史局而非按单帧重抽样 4000 次，报告加权差及 95% 区间。五车 check 有 79 局包含可用射线，其中 trace 的 Brier 分数在 73 局低于 main，61 局低于 prior。相对 prior 的平均差为 −0.00235，区间从 −0.00315 至 −0.00160。单挑的差为 −0.00311，区间从 −0.00411 至 −0.00212。新方案已参考过这批旧地图的总结，因此这些数值只作诊断。

cadence 文件从可见新弹估算接下来两步的出弹频率，出生后立即消失的子弹可能漏计。clips 三组共 170 个近战片段。固定其他席位历史输入，基线重算得到 115 次击杀、49 次阵亡，tempo 为 113、45，temper 为 115、47。片段从原局交火附近截取，无法代替全程实战。

witness 逐局寻找局内记忆改变操作的实例。在同一组历史公开观测上重算带记忆和去掉指定环节的动作，关闭离线测试进程中的计时截断。confirmed 表示两者的移动、转向、开火或弹头操作有差异，且带记忆版与该步记录相符。最多检查 160 次符合条件的决策，找到首个实例就停。原记录不含全部决策调用时间、内部状态或原始持有步数，不能据此推断胜因。

## 复核

使用 Python 3.12，在固定基线的工作副本根目录运行。先按仓库说明通过 `python -B -m tankarena.lab pull` 获取已共享的对局。将本研究目录复制到 `out/chatgpt-research/windows/memory`，另将相邻的 windows-solo-close/plan.json 放入 `out/chatgpt-research/windows/close` 用于回顾前一轮。策略文件以原始 LF 字节核对。

```powershell
$env:PYTHONPATH=$PWD.Path
$env:PYTHONUTF8='1'
$m='out/chatgpt-research/windows/memory'
python -B "$m/echo.py"
python -B "$m/timing.py"
python -B "$m/grade.py"
python -B "$m/test_motion.py"
python -B "$m/test_grade.py"
python -B "$m/check.py"
python -B "$m/notebook.py"
python -B "$m/report.py"
python -B "$m/directions.py"
python -B "$m/directions.py" echo
```

`records.py learn check duel` 可在本地重建历史观测缓存。按分组运行 `forecast.py check main prior echo pointer`、`cadence.py check`、`clips.py check tempo temper`。例如 `witness.py echo prior scout trial` 对比同样走法的固定概率版本。对同样三个分组另运行 `forecast.py check main ledger trace`，再运行 `forecast_pairs.py` 汇总。重新生成时保留原始证据的副本，脚本会复用已处理的对局。

`smoke.py` 用官方 4399 种子做同版自测。需要补赛时先核对本机所有参赛程序都可信，再用 `freeze.py` 检查固定指纹和种子，最后按计划运行官方 lab 命令或 `trial.py --workers 4 批次名`。并发仅发生在相互独立的局之间。工作目录中的 STOP 文件可阻止派发新局，已经开始的比赛自然结束后按事务保存。正式记录和实验记录分库存放。

## 最小团队复核

团队版本复用对应的个人改动，保留官方友军保护和发射首步的手控弹检查。另加普通弹发射首步的队友移动余量检查。按计划中的名称运行 `team_build.py temper` 生成匹配版本并重放历史 win-quick-team-01 第 2 局第 883 步。测试要求有队友时不误发且道具仍保留，移走队友后允许发射。首版 temper 的 team-01 第 1 局第 1151 步，两车重叠时出现普通弹误伤。team-02 版本还会复核这一步，确认保留子弹和队友。已发生的误伤保留在原始统计。再运行 `team_results.py` 输出 [团队自测](teams.json)。每版两局 2 对 2 镜像只检查回归。
