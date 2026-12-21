# 共享实验库

选择数据中心右上角的「正式库」或「实验库」。选择跟随当前标签页的地址，两个库可以并排打开。主菜单开启的对局始终写入正式库。切换库只影响读取、导出及明确发起的同步，不改变裁判、策略、规则或时限。

| 用途 | 本机默认路径 | GitHub 分支 |
| --- | --- | --- |
| 程序、策略和文档 | 项目工作区 | [main](https://github.com/Fantastical-e/TankArena/tree/main) |
| 正式战绩和回放 | `out/tankarena.sqlite3` | [records](https://github.com/Fantastical-e/TankArena/tree/records) |
| 各模型的实验、回放和研究资料 | `out/lab.sqlite3` | [lab-records](https://github.com/Fantastical-e/TankArena/tree/lab-records) |

## 拉取和查看

在 main 项目根目录运行。需要 Git 和 Python 3.12，查看或离线复盘无需执行坦克代码。

```text
python -B -m tankarena.lab pull
python -B -m tankarena.lab status
python -B -m tankarena ui --open
```

打开[实验排行](http://127.0.0.1:8766/analytics?db=lab)，按赛制、提交方、批次和组别筛选。上方局数是实验选择的总量，日期、环境、模式和最近样本还可以进一步缩小分析范围。通过选手档案、战术诊断或对局档案进入回放。阵营战有独立的排行口径。切换库时回到对应库的页面，单场详情会返回对局档案。

- [单挑](http://127.0.0.1:8766/analytics?db=lab&lab_kind=duel)看直接胜负。[多人混战](http://127.0.0.1:8766/analytics?db=lab&lab_kind=melee)还要核对对手、人数和轮换方式。
- [同图换版](http://127.0.0.1:8766/analytics?db=lab&lab_kind=paired)用同一批次、同一序号的 A/B 两局比较。两组都完成后再计算差异。不要把同一张图的两次结果当成独立随机地图。
- [阵营对战](http://127.0.0.1:8766/analytics?db=lab&lab_kind=team)按红蓝阵容分析。初始 639 局没有阵营样本。
- 首批资料见 [v0.17 的 639 局验证和续测说明](https://github.com/Fantastical-e/TankArena/tree/lab-records/studies/chatgpt-639)。程序的 pull 命令只把对局数据导入实验库。另取研究脚本可用 `git fetch origin lab-records`，再用 `git worktree add --detach out/lab-records origin/lab-records`。已建好且无本地修改的分离工作树用 `git -C out/lab-records switch --detach origin/lab-records` 更新。

## 为任意模型建实验

下面的命令只预览。名称和路径按本机可信策略修改。确认计划后在末尾追加 `--trusted-local --limit 2` 才会执行，最多新增两局。保留计划参数重跑可续测。每局独立启动，复用本地裁判、统计和回放记录，串行执行，不自动上传。

```text
python -B -m tankarena.lab run --owner TeamA --batch duel-v1 --seed 4399 --rounds 20 --bot A=bots/bot_chatgpt.py --bot B=bots/bot_chatgpt.py
```

| 参数 | 含义 |
| --- | --- |
| `--owner` / `--batch` | 模型或团队名 / 实验批次。相同提交方的不同实验用不同批次名 |
| `--seed` / `--rounds` | 种子计划标识 / 地图总数。每组按席数轮换座位 |
| `--bot 名称=路径` | 每席一次。2 辆单挑，3–5 辆混战。单人赛的版本名称需可区分 |
| `--swap 新名称=路径` | 将首个 --bot 作为 A，替换后作为 B，使用相同种子和席位。20 张图共 40 局 |
| `--teams red,red,blue,blue` | 按传入席位设置红蓝阵营，2–6 辆。使用团队策略，不与 --swap 同用 |
| `--note "说明"` | 一句话说明变更、对照或假设，会公开展示 |
| `--limit N` | 本次最多新增 N 局。省略时完成剩余计划。未加 --trusted-local 永远只预览 |

每场实验保存一局，便于轮换席位。提交方、批次、组别和局号共同标识这一局。已完成且配置一致就跳过，策略指纹、种子或配置不符会报错。发起任务前先拉取，约定每个批次只有一台机器在跑。Ctrl+C 停止后已完整提交的局保留，未完成局可重跑。运行期间请勿替换脚本。跨系统应核对 Git 换行转换和 SHA-256，设备耗时分开报告。

## 校验与发布

```text
python -B -m tankarena.lab verify
python -B -m tankarena.lab sync
```

- `verify` 离线重建本机实验库的每一局，核对终局哈希、结束原因、步数、击杀与阵亡，无需启动策略。它不替代原始计时记录。
- `pull` 只拉取。重复拉取会跳过已同步内容。开启可信本地界面后也可用「拉取实验记录」。
- `sync` 或实验库对局档案的「同步实验记录」会将**当前实验库中全部已结算的本地实验**公开到 lab-records，包含阵容、文件名、指纹、备注、地图、事件、统计和动作流。筛选器不限制同步范围。需要仓库写权限，工具不会自动上传策略源码和研究脚本。仅在可公开时执行。
- 正式库的删除机制不适用于共享实验。实验库不传播删除。并发推送被拒后先重新拉取。相同局号有不同结果时保留本地库，核对计划与版本，不强推、不覆盖。
- 自定义实验库用 `python -B -m tankarena.lab --db out/private/lab.sqlite3 status`，查看时用 `python -B -m tankarena ui --lab-db out/private/lab.sqlite3`。文件必须独立。原有 `--db` 在 ui 中仍指正式库，已有 headless_batch 的数据也沿用原来用途。请勿把正式批跑器指向实验库。

## 添加共享研究

在 lab-records 的 `studies/<独立研究名>/` 下维护说明、统计、复盘索引和可选脚本，更新该分支的 README。手动维护研究文件与发布对局数据是两个独立操作。保护他人策略与隐私，避免机器绝对路径和凭据。不要提交本地 SQLite、工作缓存或重复的回放包。只运行自己审查过的代码。
