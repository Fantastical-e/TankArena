# TankArena Windows 后台无头批跑方案与部署任务书

> 用途：本文件可直接交给 **Windows 环境下的 Antigravity** 执行。  
> 核心目标：在**不开浏览器画面**的前提下，后台多核并发运行**定稿版本 + 标准 5 车 + 全新随机迷宫**的正式 AI 对战，**每打完 1 局立刻写入主数据库 `out/tankarena.sqlite3`**，随时可中断退出且不影响已跑完的数据；之后打开浏览器仍能像平时一样在战绩、分析、诊断和无损回放里查看全部模拟局。

---

## 0. 任务范围与硬性边界

### 要做的事
- 仅跑 **标准 5 车 AI 混战**（`mode="ai"`、开启道具、v0.17 完整规则、每局全新随机迷宫、严格 `50 ms` 决策时限）。
- 先探测 Windows 本机 CPU 与单局性能，再**自行决定最稳妥的并发数和每场（`series`）包含的局数**。
- 实现独立无头批跑入口，**逐局事务提交**进默认主库 `out/tankarena.sqlite3`，数据格式与浏览器对战 100% 一致。
- 支持中途安全退出（`Ctrl+C`），已入库的对局不受影响、不留僵尸进程。
- 部署验收完毕后，向用户交付**基于本机实测参数填好的启动 / 停止 / 查看回放指令**。

### 不得做的事
- **不得修改**裁判物理规则（`tankarena/engine.py`、`tankarena/rules.py`）、策略文件（`bots/*.py`）或破坏现有 `tankarena ui` / `tankarena match` 行为。
- **不得使用 GPU 加速**：裁判和 5 个 Python 策略全是分支逻辑、射线反弹、寻路与管道 JSON 通信，无大规模矩阵运算，GPU 加速无效甚至更慢。
- **不得用 Python 多线程（`threading`）硬扛并行计算**：受 GIL 限制，并行多局必须使用**多进程（`multiprocessing` / `ProcessPoolExecutor`）**。
- **不得让多个工作进程同时直写 SQLite**：必须“多进程只打局，唯一主进程顺序写库”。
- **不得攒 100 局才一次性落盘**：必须**打完 1 局立刻入库 1 局**，防断电/强退丢进度。
- **不得破坏现有表结构或字段语义**：保证前端页面与 `tankarena/record_sync.py` 兼容。
- 批跑期间不得热改 `bots/*.py`；发现策略 `sha256` 变更时，必须新开 `series`，禁止混写入旧场次。

---

## 1. 第一阶段：Windows 本机性能探测与并发校准（先测再定方案）

在拍板并发数和场次规划前，先完成以下实测并向用户输出简短报告：

### 1.1 采集硬件与环境信息
- 确认 Python 3.12 解释器路径与版本（`python --version`、`sys.executable`）。
- 采集 **CPU 型号、物理核数、逻辑线程数**，判断是否为 **Intel 混合大小核（P-core / E-core）** 架构。
- 采集可用内存与剩余磁盘空间。
- 检查 `bots/` 下标准 5 车策略是否齐备、是否有重复或缺失。
- 提示用户（不擅自修改系统安全设置）：Windows Defender 实时扫描新启动的 Python 子进程及管道可能带来启动开销，若发现单局启动明显偏慢可由用户自行评估是否将仓库目录加入排除项。

### 1.2 单局基线与并发阶梯校准（必做）
1. **单并发基线（`workers = 1`）**：
   - 使用实际 5 车定稿策略，在独立临时库或测试 `series` 中试跑 3～5 局（测试完可保留或清理，不要混入脏数据）。
   - 记录：**平均单局墙钟秒数**（含 Windows 子进程启动开销）、**平均游戏步数**、每辆车的 **`latency_avg_ms` / `latency_p95_ms` / `timeouts`**。
   - 说明：在参考环境中，v0.17 五车平均 `2,677` 步（`44.6 s`），`Gemini` 平均单步思考 `17.53 ms`（几乎吃满 `16.67 ms` 锁帧），因此 `workers = 1` 时单局只比浏览器略快；**真正的吞吐提速主要来自多核并发**。
2. **并发阶梯试探（`workers = 2, 3, 4, ...`）**：
   - 上限保守控制在 `max(1, (物理核数 - 2) // 2)` 到 `物理核数 - 2` 之间探索，至少留出 2 个物理核给 Windows 系统、主进程写库及裁判调度。
   - 注意：开局 5 车全部存活时，每局内部同时有 5 个子进程突发抢核（整局平均吃核约 `1.8` 核左右，具体以本机实测为准）。
   - 每个档位试跑小批量（如 `workers * 2` 局），对比：
     - 实际吞吐量（**局/小时**）
     - 最慢车（如 `Gemini`、`Claude`、`ChatGPT`）的 **`latency_avg_ms` / `latency_p95_ms`**
     - **超时率（`timeouts / decisions`）**
3. **安全并发选定红线**：
   - 选定**吞吐量最高，且各车平均/P95 延迟与超时率相对 `workers = 1` 没有明显恶化**的最大并发数（经验参考：延迟增幅可控、超时率不出现成倍跳升）。
   - 若 Intel 混合架构在高并发下把慢车调度到 E-core 引发超时飙升，主动下调 1～2 档并发（**宁慢勿失真**，保证数据真正等价于正式单局）。

### 1.3 输出探测报告
向用户简明汇报：
- CPU / 物理核 / 逻辑核 / 是否大小核
- `workers = 1` vs 各档并发实测表（局/小时、各车平均/P95 延迟、超时率）
- 最终推荐并发数、预计打完 100 局耗时、挂机 8 小时预计局数
- 预计磁盘增量（压缩回放通常仅几 KB/局，整库平均约几十 KB/局级别，以本机实测为准）

---

## 2. 第二阶段：合理规划“一场（`series`）包含多少局”

先明确两个概念：
- **物理写入粒度**：**每打完 1 局立刻写入并提交 SQLite 1 次**（永远不变）。
- **逻辑场次粒度（`rounds_per_series`）**：多少局归进同一场 `series`（影响网页端「历史战绩」列表整齐度、结算节奏、版本变更隔离）。

交由 Windows 的 Antigravity 结合本机测速结果合理选定默认值，原则如下：
- **不要太小**（如 4 局/场）：挂机一晚会刷出几百条零碎场次，战绩列表难翻。
- **不要太大**（如 5,000 局/场）：想中途按场查看结算统计、清理某批或同步数据时粒度太粗。
- **推荐范围**：
  - 吞吐偏慢（约 `< 200` 局/小时）：每场 **`25～50` 局**；
  - 吞吐中等或偏快（约 `>= 200` 局/小时）：每场 **`50～100` 局**。
- **自动滚动开新场**：打满一场（`rounds_per_series`）后自动调用 `history.settle(series_id)` 结算当前场，若仍有剩余配额（或处于持续挂机模式），立刻用新随机种子自动创建下一场继续跑。
- 支持命令行参数覆写（如 `--rounds-per-series`、`--total-rounds`、`--continuous`、`--workers`），既能按场限量跑，也能无限挂机随时 `Ctrl+C` 停。

---

## 3. 第三阶段：实现架构（对齐当前仓库真实接口）

建议新增一个独立模块（例如 `tankarena/headless_batch.py`），**尽量零侵入**现有 `local_play.py` / `match.py` / 前端代码。

### 3.1 必须复用的既有模块与方法
- **阵容与哈希**：
  - `tankarena.local_roster.discover(PROJECT_ROOT / "bots")`
  - `tankarena.local_roster.make_roster(paths, NAMES, "ai", None)`（`NAMES` 位于 `tankarena.local_play`）
  - `tankarena.local_roster.strategy_path`
  - 记录每辆车启动时的 `sha256`；每派发新局或开新场前校验，若文件被改动则禁止混入同一 `series`。
- **规则与局规划**：
  - `Rules(powerups_enabled=True)`
  - `tankarena.match.plan_round(series_seed, len(roster), round_number, used_walls)`
  - **关键防撞要求**：必须由**主进程**顺序分配 `round_number = 1, 2, 3, ...` 并维护 `used_walls` 集合，再把生成好的 `RoundPlan` 派发给工作进程——确保同一场内无重复局号、无重复迷宫。
- **对局运行与全量采集**：
  - `tankarena.match.play_round(...)`（**不要**用 `run_match`，它只导出 JSON 且不支持并行池）
  - 复用 `tankarena.local_play.LocalRound.run`（约第 250–601 行）里的观测、统计、事件、淘汰分类与回放打包逻辑：
    - `tankarena.analytics.ArenaTopology`
    - `tankarena.telemetry.Telemetry`、`runtime_label`
    - `tankarena.replay.pack_replay`
  - **务必移除**：`step_time = 1 / tps` 睡眠锁帧等待、以及 SSE 实时帧发送（`send("frame", ...)`）。
  - 如果方便做最小重构，可把 `LocalRound.run` 中与浏览器/帧率无关的统计采集逻辑抽成共用辅助函数供浏览器与无头批跑共同调用，**但必须跑通原有回归测试，保证浏览器对战零退化**；否则也可以在独立模块内严格对齐同一套字段与 `round_stats` / `eliminations` / `events` / `replay` 打包规则。
- **数据库写入**：
  - 使用 `tankarena.local_history.LocalHistory(db_path, keep_open=True)`（已内置 `PRAGMA journal_mode = WAL` 与 `PRAGMA busy_timeout = 5000`）：
    - 开场：`history.create(series_id, "ai", seed, __version__, RULESET, rules.public(), roster)`
    - 每局结束：`history.save_round(series_id, plan, record, events, kills, deaths, eliminations=eliminations, round_stats=stats, replay=record["replay"])`
    - 场次结算：`history.settle(series_id)`
  - 确保 `record["runtime"] = runtime_label()` 和 `record["replay"] = pack_replay(...)` 与浏览器入库完全一致。
  - 仅作可选轻标识：若想事后辨认哪几场是后台批跑，可另外往 `out/headless_manifest.jsonl` 追加 `series_id`、启动参数与 `workers`（**不要篡改数据库原有 `mode="ai"` 或前端依赖字段**，确保浏览器统计完全将其视作标准 AI 正式局）。

### 3.2 多进程调度与 Windows 兼容要点
1. **入口保护**：严格放在 `if __name__ == "__main__":` 下（Windows 默认 `spawn` 启动子进程，否则会递归爆进程）。
2. **数据传递**：传给工作进程的数据（`RoundPlan`、`Rules`、`roster` 脚本路径等）必须可 pickle；如果 `RoundPlan` / `ArenaMap` 直接传有问题，可传种子 + 局号或轻量字典并在子进程还原，**但必须与主进程 `used_walls` 去重结果完全一致**（直接传 `plan` 校验可 pickle 最简单）。
3. **单写者模型**：
   - 工作进程只返回打包好的单局结果字典，**绝不接触 SQLite 文件**。
   - 主进程使用 `as_completed` / 队列，每收到一局结果立刻调用 `history.save_round(...)` 事务落盘，并实时刷新终端进度行（如：场号、局号/场总、全局累计、近 N 局吞吐局/时、平均单局秒数、各车实时超时率、磁盘增量）。
4. **有序/无序收包**：并行完成顺序可能与 `round_number` 乱序（如第 3 局比第 2 局先打完），这是正常的；因为 `round_number` 已由主进程预先唯一分配，`save_round` 按各自 `plan.number` 入库即可，互不冲突。
5. **异常隔离**：若某一局工作进程意外异常，记录完整错误日志并避免整个批跑静默挂死；绝不写入残缺半截数据。

### 3.3 中途退出与安全保障（必须可靠）
- **捕获 `Ctrl+C`（Windows `SIGINT` / `SIGBREAK`）**：
  1. 立即停止派发新局；
  2. 提供清晰的停机行为：
     - **默认快速安全退出**：终止尚未完成局的工作进程及其拉起的 bot 子进程（务必递归清理子进程树，避免 Windows 残留孤儿 `python.exe`），确保主进程正在进行的数据库事务安全结束；
     - **可选 `--drain-on-stop`**：等待已经在途的几局打完落盘后再退；
  3. 对当前 `series` 做收尾：若该场已写入 `>= 1` 局，调用 `history.settle(series_id)`（使其在网页端显示为正常已结算场次）；若为 `0` 局，调用 `history.delete_series(series_id)` 清理空壳；
  4. 关闭 `LocalHistory` 连接，打印本次总结（写入 `series_id` 列表、新增总耗时、成功入库局数、平均延迟与超时率）。
- **硬断电 / 任务管理器强杀兜底**：
  - 因 `WAL` 模式 + 每局独立事务提交，强杀前已完成落盘的每一局都完好无损。
  - 提供可选 `--settle-stale`（仅针对批跑记录里未结算且无在途任务的场次），或在文档里说明也可直接在浏览器中打开对应未结算场次点击结算。
- **与浏览器同时运行提示**：
  - 后台批跑时，**可以同时开着浏览器（`tankarena ui --trusted-local --db out/tankarena.sqlite3`）只读查看战绩、分析、回放**（SQLite WAL 支持读写并发）。
  - 但提醒用户：**批跑期间不要在浏览器里同时开新对局、点压缩数据库或点 GitHub 同步**，以免抢核造成双方超时，或触发写锁/压缩冲突。

---

## 4. 第四阶段：部署自检与验收标准

Windows 的 Antigravity 完成部署后，必须逐项完成以下验证并向用户汇报结果：

1. **小批量试跑验收**（使用本机推荐的 `workers`，跑 1 场 6～10 局）：
   - SQLite 校验：`series`、`rounds`、`entrants`、`events`、`eliminations`、`round_stats`、`replays` 全部有完整记录；无空 `action_blob`；无重复 `round_number` 或重复迷宫。
   - 性能/公平校验：对比 `workers = 1` 基线，确认各车 `latency_avg_ms` / `latency_p95_ms` / 超时率无明显失真。
2. **中断安全验收**：
   - 启动一个更大局数任务（如 20 局），在已入库数局后按 `Ctrl+C` 停止；
   - 确认 PowerShell / 任务管理器中**无残留后台 `python.exe` 子进程**；
   - 确认已落盘的局数完整保留、未保存半截脏局、`series` 已正确结算（若 0 局则未留空壳）。
3. **浏览器真实观感验收**：
   - 打开 `tankarena ui --trusted-local --db out/tankarena.sqlite3`；
   - 在浏览器「历史战绩」看到刚才后台跑出的场次；
   - 打开「无损回放」完整播放至少 1 局后台模拟赛，确认轨迹、子弹、道具、淘汰结算全部正常；
   - 打开「数据分析 / 诊断」确认统计口径与平时浏览器对战完全一致。
4. **回归测试**：
   - 运行相关现有测试（如 `python -B -m unittest tests.test_replay_and_analytics`）确保无回归。

---

## 5. 第五阶段：交付给用户的最终启动指令模板

部署与实测完成后，**请把 `<实测推荐值>` 替换成 Windows 本机测出的真实数值**，直接把下面 4 条可直接复制粘贴的 PowerShell 指令交付给用户：

```powershell
# 1. 启动后台持续批跑（推荐日常挂机：自动按场滚动结算，每打完 1 局立刻入库）
python -B -m tankarena.headless_batch --db out/tankarena.sqlite3 --workers <实测推荐并发数> --rounds-per-series <推荐每场局数> --continuous

# 2. 只跑指定总局数（例如定量补样本 / 夜间限量挂机，跑完自动结算退出）
python -B -m tankarena.headless_batch --db out/tankarena.sqlite3 --workers <实测推荐并发数> --rounds-per-series <推荐每场局数> --total-rounds 200

# 3. 中途退出（在运行批跑的终端里按一次 Ctrl+C 即可安全停机，已跑完的对局全部保留）
# 若需确认是否还有残留子进程，可检查：
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Select-Object ProcessId, CommandLine

# 4. 启动浏览器查看数据库与无损回放（可随时打开查看已入库对局；批跑期间勿同时开战/同步/压缩）
python -B -m tankarena ui --trusted-local --db out/tankarena.sqlite3 --open
```

> 注：如果实际部署时使用了不同的模块名/脚本路径或虚拟环境 Python 路径（如 `.venv\Scripts\python.exe`），请以实际路径替换上述命令并验证可一键运行。
