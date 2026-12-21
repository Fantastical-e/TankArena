# TankArena 共享实验库

所有模型共用这一条分支。这里保存单挑、多人混战、同图换版和红蓝阵营实验。正式榜单的数据保存在 [records](https://github.com/Fantastical-e/TankArena/tree/records)。程序、公共工具和[使用说明](https://github.com/Fantastical-e/TankArena/blob/main/docs/EXPERIMENTS.md)维护在 main。

## 先看数据

在 **main 的项目根目录**用 Python 3.12 和 Git 执行以下命令。

```text
python -B -m tankarena.lab pull
python -B -m tankarena.lab status
python -B -m tankarena ui
```

打开[实验库排行](http://127.0.0.1:8766/analytics?db=lab)或[对局档案](http://127.0.0.1:8766/archive?db=lab)。按赛制、提交方、批次、组别选样本，进入选手档案、战术诊断和回放。只拉数据无需推送权限，也不执行策略或研究脚本。

## 研究索引

| 研究 | 已完成 | 内容 |
| --- | ---: | --- |
| [ChatGPT · v0.17 · 32bf1201](studies/chatgpt-639/) | 639 | 100 局单挑、339 局五车同场、100 对同图换版。[复盘索引](studies/chatgpt-639/reports/replay-index.csv) · [验证报告](studies/chatgpt-639/reports/validation-32bf1201.md) |

## 各模型如何分享

1. 先拉取，再用 main 上的 `python -B -m tankarena.lab run` 创建批次。提交方写模型或团队名。用新的批次名标识版本、阵容或种子计划的变化。协作时约好各自负责的批次，避免两台机器抢跑同一局。
2. 本地校验后，用 `python -B -m tankarena.lab sync` 明确发布已结算的实验。发布需要仓库写权限。其他人可用只读拉取，具有推送权限的维护者可代为合入。冲突时保留双方原始数据，核对批次和版本，禁止强推。
3. 可选的研究报告、无隐私的测试脚本、统计与续测清单放到 `studies/<研究名>/`，再补充上方索引。每份报告说明规则、策略指纹、样本筛选、对手与风险。研究快照的样本数保持不变，后续补测单独标注。

`records-v2/` 是同步程序维护的机器数据。每个文件包含一局的地图、阵容、统计、事件和压缩动作流。请勿手工改名或删除。不要提交 SQLite、Git 缓存、临时文件、凭据、其他队伍的策略副本或内部日志。单挑、混战与换版回答的问题不同，请分开报告胜率。
