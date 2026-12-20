# TankArena v0.17 · Windows 无头批跑部署与验收

交给 Windows 端执行者。仓库已有 `tankarena.headless_batch`，先验证现有入口。目标是在不打开浏览器的情况下批量运行标准五车 AI 混战，逐局保存，可在数据中心查询、诊断和回放。本文区分程序现状、建议操作和待验证风险。下列并发数为示例，尚未在目标机器上测定。

## 1. 运行前检查

- 在仓库根目录使用 CPython 3.12，确认运行环境、可用内存、数据库所在卷的剩余空间和程序版本。用当前命令帮助核对选项，不绕过版本检查。
- 仅由有权运行五份定稿程序的操作者执行。当前入口经 `LocalRound` 启动可信本地进程，无正式赛的隔离沙箱。只运行已确认可信的策略。保持系统防护设置不变。
- 核对五个席位、名称、文件和预期指纹。文件名不同也可能内容相同。启动后冻结策略、阵容配置、SDK 与裁判，更新前先停机。派发前的文件检查无法消除检查与子进程加载之间的竞态。
- 主库先做可恢复备份。可在停写后使用对局档案的数据库导出，验证备份可打开。主库同一时间只安排一个批跑实例。校准、故障注入及试跑一律使用独立临时库和独立清单。试跑写进主库也会影响排行、评分与后续同步。
- 本文所称后台指无画面运行。以下命令仍占用当前 PowerShell，关窗口、注销或系统休眠都不能当作正常停机。

```powershell
python --version
python -B -c "import sys; from tankarena import __version__; from tankarena.rules import RULESET; print(sys.executable, __version__, RULESET)"
python -B -m tankarena.headless_batch --help
Get-CimInstance Win32_Processor | Select-Object Name, NumberOfCores, NumberOfLogicalProcessors
Get-PSDrive -PSProvider FileSystem | Select-Object Name, Free
python -B -m unittest tests.test_headless_batch tests.test_replay_and_analytics
```

## 2. 先校准，再决定并发

### 快速筛查

```powershell
python -B -m tankarena.headless_batch --benchmark --bench-workers 1,2,3 --bench-rounds-per-worker 4
```

内置校准使用临时库。按输入顺序将首档作为基线，务必从 1 开始。上例依次计划 4、8、12 局，出现警告可能提前结束。校准时各档独立随机选种，CPU 和内存阈值用于档后判断，档内未启用常规派发限制。资源紧张时缩短阶梯。即使打印了推荐值，也要检查每档状态、实际完成数和单车数据。基线失败或告警时暂停排查。

### 同种子复核

短样本易受地图长短、开局碰撞、散热和后台负载影响。用相同的策略版本、种子、局数、优先级及资源限制，比较单并发和候选档。以下脚本建立全新的临时目录，单次比较限一场，因为 `--seed` 仅指定第一场。再换一组种子并对调顺序，确认结果可复现。

```powershell
$Trial = Join-Path $env:TEMP ("tankarena-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $Trial | Out-Null
foreach ($Run in @("4399-1","4399-2","8741-2","8741-1")) {
    $SeedValue, $Workers = $Run.Split("-")
    python -B -m tankarena.headless_batch --db "$Trial/$Run.sqlite3" --manifest "$Trial/$Run.jsonl" --seed $SeedValue --workers $Workers --rounds-per-series 20 --total-rounds 20 --drain-on-stop
    if ($LASTEXITCODE -ne 0) { throw "批跑异常，先检查 $Run" }
}
```

比较前核对每组对应局号的地图、出生位、道具种子和策略指纹。失败重试、换场或局号缺失时，以实际配对为准。相同种子能复现初始条件，不能保证不同机器或负载下限时决策完全相同。

| 指标 | 计算与判断 |
| --- | --- |
| 吞吐量 | 成功提交局数 × 3600 ÷ 整批墙钟秒数。含进程启动、等待和收尾。单局墙钟均值不能直接换算并行吞吐 |
| 单车响应 | 各车分别报告请求数、计时样本数、按样本加权的平均耗时、各局 P95 的分布、超时次数、待机段、重启和判负。批跑摘要的 P95 为各局 P95 的平均值，网页使用各局 P95 中位位置，两者均非合并所有请求的 P95 |
| 单车超时 | 新记录按 `sum(timeouts) / sum(requests)` 计算。请求数在 `round_stats.powerup_json` 的 `_metrics.requests`，网页「恢复」按每万次展示。分母缺失或为零记为不可用。当前终端 TO% 用计时样本 `decisions` 作分母，不能当成真实超时率 |
| 磁盘 | 统计数据库及 WAL、SHM、清单峰值和关闭连接后净增量。回放压缩字节仅占一部分。留足临时文件和备份空间，按剩余空间设置有限任务 |
| 环境 | 记录 CPU、物理核、逻辑线程、可用内存、优先级、程序和策略指纹。拓扑探测不确定时标为未知。每个并行局都有独立裁判工作进程和最多五个并发策略席位 |

**选档原则**　先排除运行失败、资源告警和反复出现单车退化的档位。若某车基线零超时而候选反复超时，或延迟尾部逼近 50 ms，降低并发并复测。吞吐接近时取较低档。短测不足以分辨时扩大样本或沿用单并发。CPU 限制只控制新任务派发，空闲时还有首局例外，不保证实时占用上限。不要据核数或历史平均耗时直接推算最优并发。

## 3. 启动、查看与停止

通过验收后才写主库。下例以保守的单并发、每场 50 局演示。按校准结果设置变量。每场局数影响归档与结算，逐局提交不变。若要模拟四局赛制，设为 4。每场使用独立种子并在场内去重迷宫，不承诺跨场永不重复。

```powershell
$Workers = 1
$PerSeries = 50
$BatchArgs = @("--db","out/tankarena.sqlite3","--manifest","out/headless_manifest.jsonl","--workers",$Workers,"--rounds-per-series",$PerSeries,"--drain-on-stop")
# 三种启动方式任选一条，首次建议有限局数
python -B -m tankarena.headless_batch @BatchArgs --total-rounds 200
# python -B -m tankarena.headless_batch @BatchArgs --max-minutes 480
# python -B -m tankarena.headless_batch @BatchArgs --continuous
```

- **正常停机**　上述命令带 `--drain-on-stop`。第一次 Ctrl+C 停派，等待在途局完成并写库后收尾。到达 `--max-minutes` 也会等待在途局，实际结束可能晚于设定时间。持续模式需另行监测磁盘和负载。
- **快速中断**　再次 Ctrl+C，或未带该选项时第一次 Ctrl+C，会尝试终止工作进程并收取队列中可读的结果。尚未提交的局可能丢失，已分配局号可能有空缺。不要以最大局号代替已保存数。只核查本次进程树，禁止按名称批量结束所有 Python 进程。
- **查看**　在另一个终端运行下列命令。查看历史记录无需 `--trusted-local`。UI 仍有写操作，不能视为只读连接。运行中只浏览，避免开赛、续局、结算、删除、压缩、同步以及高负载回放。校准期关闭 UI。

```powershell
python -B -m tankarena ui --db out/tankarena.sqlite3 --open
```

## 4. 异常恢复与实现边界

当前流程见 `tankarena/headless_batch.py`、`local_play.py`、`local_history.py`。维护时复用已有入口，保留协议、计时、策略、表结构、事件含义与回放格式。

1. 主进程按局号调用 `plan_round`，由地图生成逻辑更新场内去重集合。工作进程通过 spawn 接收完整计划，调用 `LocalRound(throttle=False, emit_frames=False)`。只关闭观战等待和帧发送，保留决策时限及异常恢复逻辑。不要复制一套裁判或统计逻辑。
2. 主进程收到完整结果后调用 `save_round` 逐局提交，完成顺序可以不同于局号。当前工作进程失败最多重试一次，连续失败达到四次会中止。数据库忙锁重试有上限。写库失败、空间不足或进度长期停滞要查明原因，核对库内实际结果，不能只看进程退出码。
3. SQLite 当前配置为 WAL 和 `synchronous=NORMAL`。工作进程完成、消息入队、事务提交与断电后可恢复是不同阶段。不能承诺突然断电后零损失。异常后先停止写入，保留库文件及其伴随文件，备份并检查完整性。不要手动删除 WAL。
4. 确认原批跑进程和子进程均已退出。核对清单中的场次、进程、启动时间和目标库。以下命令会修改数据库，仅在确认需要恢复后单独执行。清单会记录启动参数，勿在参数中放置凭据。

```powershell
python -B -m tankarena.headless_batch --db out/tankarena.sqlite3 --manifest out/headless_manifest.jsonl --settle-stale
```

恢复仅处理清单中可识别、未结算且原进程已不在的场次。有记录则结算，空场删除。它不会补跑缺局、还原未提交结果或自动续跑原配额。清单缺失、PID 复用或场次归属不明时先人工核实。启动新批次前按数据库已保存数重新计算剩余量。

### 待验证的可靠性风险

- 工作进程重建后可复用 worker ID。当前 `_handle_result` 在核对局号前就清除在途状态，且只检查场次。应测试同场旧结果迟到的情形。若可复现，修复时应先核对场次、局号和派发代次，再修改槽位并写库。
- 工作进程存活却长期无结果时，死亡检测未必能发现。监测最长在途墙钟时间和最后提交时间，记录诊断信息。避免用游戏时间的 3 分钟直接强杀正常慢局。
- 策略变化会触发停派、排空及换场，但不能证明在途进程加载了原文件。发现变更应暂停并单独核实受影响场次。对版本一致性有硬要求时，在运行前准备受控、不可热改的定稿环境。

## 5. 验收与交付

所有故障演练只在临时目录进行。以下检查有失败项时先报告，停止向主库写入新样本。

- **正常与跨场**　例如每场 4 局、总计 9 局。验证三场分别保存 4、4、1 局，均已结算。每局恰有五份席位和统计、一份非空压缩回放。事件与淘汰按实际发生核对，允许合法零击杀、零淘汰和无人得分。场内局号和墙体布局唯一。
- **一致性**　对验收局逐一执行 `reconstruct_round` 并核对 `verified`、步数和结果。用脚本化动作对照浏览器与无头模式。动作、结算、事件和回放应一致，机器计时不要求相等。另在浏览器实际播放至少一局并查看排行、档案和诊断。
- **停止与恢复**　覆盖首局提交前停机、部分完成、乱序返回、正常排空、快速停止、异常退出和重复恢复。核对每局关联记录、无重复写入、无孤儿进程、无误结算其他场次。临时库执行 `PRAGMA integrity_check` 与 `PRAGMA foreign_key_check`。
- **交付**　列出 Windows 实测环境、各档吞吐与每车超时、可用并发、每场局数、磁盘预算及估算范围。附填好本机参数的定量、限时、持续、停止、查看和恢复步骤。明确区分实测结果、估算和未验证项目。
