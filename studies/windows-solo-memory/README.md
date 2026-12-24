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

## 离线诊断

从以往三组各 80 局中提取 Current 席位的公开观测。learn 用于初步分析，check 用于第二组五车复查，duel 用于换座单挑复查。这些旧地图都不参加新图验收。只在本机缓存逐步观测。预测误差以结果位置和所预测位置的欧氏距离计，越小越好。

| 16 步后 | 五车位置误差（像素） | 单挑位置误差（像素） | 五车分布能量分数 | 五车射线覆盖 Brier 分数 |
| --- | ---: | ---: | ---: | ---: |
| main | 32.30 | 30.82 | 20.45 | 0.21168 |
| prior | 30.98 | 29.56 | 19.36 | 0.20079 |
| echo | 28.65 | 27.74 | 19.22 | 0.20169 |
| pointer | 28.81 | 28.05 | 20.45 | 0.21168 |

五车 check 组有 8077 个 16 步样本，单挑有 5937 个。同一局内的多个样本相关。能量分数评估整组预测轨迹，Brier 分数评估横向落在射线走廊的概率。位置更准仍可能误判开火机会。由 positions 文件按 n16 和 rays 加权汇总。cost 是离线机器计时。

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
python -B "$m/test_motion.py"
python -B "$m/check.py"
python -B "$m/notebook.py"
python -B "$m/report.py"
python -B "$m/directions.py"
python -B "$m/directions.py" echo
```

`records.py learn check duel` 可在本地重建历史观测缓存。按分组运行 `forecast.py check main prior echo pointer`、`cadence.py check`、`clips.py check tempo temper`。例如 `witness.py echo prior scout trial` 对比同样走法的固定概率版本。重新生成时保留原始证据的副本，脚本会复用已处理的对局。

`smoke.py` 用官方 4399 种子做同版自测。需要补赛时先核对本机所有参赛程序都可信，再用 `freeze.py` 检查固定指纹和种子，最后按计划运行官方 lab 命令或 `trial.py --workers 4 批次名`。并发仅发生在相互独立的局之间。工作目录中的 STOP 文件可阻止派发新局，已经开始的比赛自然结束后按事务保存。正式记录和实验记录分库存放。
