# v0.17 · ChatGPT 32bf1201 的 639 局验证

[完整报告](reports/validation-32bf1201.md) · [逐席统计](reports/validation-32bf1201-games.csv) · [逐局复盘链接](reports/replay-index.csv) · [策略指纹与计划](manifest.json) · [余下 81 局](pending-81.json)

2026-12-21 固定快照。规则 v0.17、协议 v4，单人策略提交 [0bc4f24](https://github.com/Fantastical-e/TankArena/commit/0bc4f24)。合并前 main 对照为 331de3a1。639 局共 539 个地图种子，32bf1201 参加 539 局，所有车辆合计 0 次技术判负。

| 批次 | 场次 | 设计 |
| --- | ---: | --- |
| main10a / main10b | 100 + 100 | 新版与 331de3a1 同场五车，胜局 100 比 62，击杀 330 比 230 |
| old10a | 60 | 与 e160fc3a 同场五车 |
| old10b / old10c | 60 + 19 | 与 372ce414 同场五车，后一个批次计划 100 局 |
| duel10 | 100 | 与 331de3a1 换座单挑，胜局 66 比 34 |
| standard10 · A / B | 100 + 100 | A 使用新版，B 使用 331de3a1，地图、道具种子、席位与另四辆车固定 |

进入[实验库](http://127.0.0.1:8766/analytics?db=lab&lab_owner=ChatGPT)，按表筛选。批次内第 1 局对应原始编号 0。对手轮换和换座使每局都有自己的阵容，故在库内每场只保存一局。数据源使用 macOS、Python 3.12.13。原记录含决策计数、总耗时、P95、峰值和异常计数。缺失的逐次计时和 P99 无法从动作流恢复。完赛时间由原回放文件修改时间推算，开始时间结合实测用时估计。分析性能时分开比较不同设备。

## 从项目根目录接手

保留程序在 main。完整克隆后在项目根目录执行，已有工作树时跳过 add。Windows 建议初次克隆使用 `git -c core.autocrlf=false clone`，避免工作区换行改变指纹。

```text
git fetch origin main lab-records
git worktree add --detach out/lab-records origin/lab-records
python -B -m tankarena.lab pull
python -B out/lab-records/studies/chatgpt-639/resume.py --restore
```

`--restore` 在 `out/lab-work/chatgpt-639/` 恢复原始分析目录，逐份校验 639 个文件的 SHA-256，从 main 历史恢复本队四个固定对照。已有不同内容的文件会被保留并报错。浅克隆缺少历史时先补齐历史。仅查看数据无需运行此脚本或下载策略历史。

`resume.py` 默认仅预检。它检查原 19 局、余下 81 局的地图、道具、席位和全部策略的字节指纹。继续同一计划前核实版本及本机代码来源。指纹不符就先确认换行和版本，换了策略请开新批次。确认要实战才执行以下命令，每次至多新增 5 局。

```text
python -B out/lab-records/studies/chatgpt-639/resume.py --trusted-local --limit 5
```

重新运行会跳过已完成的局。新结果保存在实验库中，由用户主动选择同步。原 639 局及 `pending-81.json` 保留交接时的快照。以数据库为准计算实际缺局数，避免重复跑。PowerShell 下若要用原统计工具查看交接快照，可执行以下命令。

```powershell
$env:PYTHONPATH = (Get-Location).Path
$env:PYTHONUTF8 = "1"
python -B out/lab-work/chatgpt-639/match-v017/arena.py show main10a main10b duel10 standard10A standard10B old10c
```

## 资料说明

- `archive/` 保存原始 JSONL、统计 CSV、批次验证和回放摘要。原始动作流存于本分支的 `records-v2/`，可从实验库还原。全库离线复核用 `python -B -m tankarena.lab verify`。
- `scripts/` 是本次历史工具快照。部分脚本依赖当时的路径或开发批次，原调度器按本地文件时间检查对手。跨机器续测请用上方的 `resume.py`。
- `experiments/` 保存两项短场景的原始结果和相对 v10.py 的独立候选补丁。crisp 对应爆裂弹，confident 对应空弹窗口。它们尚未通过完整对照赛，未计入 639 局，也未合入正式策略。
