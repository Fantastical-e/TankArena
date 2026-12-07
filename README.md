# TankArena

2–4 辆坦克的俯视角迷宫竞技场。统一使用 1120×640 的随机迷宫，每局换图，默认 3 分钟纯炮弹赛。弹匣、反弹、道具和计分规则见 [RULES.md](RULES.md)。

## 本地对战

需要 Python 3.10 或更高版本。在项目目录启动浏览器菜单。

```powershell
python -m tankarena ui --open
```

默认地址为 [http://127.0.0.1:8766/](http://127.0.0.1:8766/)。从主菜单选择全 AI 对战，或选择一辆坦克进入道具练习。新建练习中，其余三辆车保持静止。用 W/S 前进和倒车、A/D 转向、J 开火。开局后在底栏选道具并点击「装备」，按 K 使用，方向键控制已射出的手控弹。战场随窗口等比缩放并居中，两侧显示各车弹匣、积分和累计击杀。底栏可切换全屏、开始下一局或结算。各局使用不同的随机迷宫，结算统计已完成的局。`--seed` 可复现地图和 AI 的随机选择。

### 本地比赛数据

已完成的回合及其裁判事件统一保存在 `out/tankarena.sqlite3`，结算只更新这一个库。主菜单的「数据库」可打开历史成绩，点击「导出 SQLite 文件」才生成下载副本。`--db` 可指定另一份 SQLite 数据库。macOS 可用相同的 `python3 -m tankarena ui` 命令运行，也可用 `sqlite3` 打开导出的文件。

| 表 | 记录内容 |
| --- | --- |
| `series` | 赛制、系列种子、开赛与结算时间、引擎和规则版本、参数、座位与策略文件摘要。玩家座位记录实际操作者及被替代的 AI 身份 |
| `rounds` | 局号、地图和道具种子、墙体、出生点、各策略种子、时长和结束原因 |
| `entrants` | 各车每局积分、击杀、最终状态和判负原因 |
| `events` | 仿真步、顺序和裁判原始事件，如开火、反弹、拾取、道具使用、淘汰及命中来源 |

击杀只计入能归因给单一对手的淘汰。自伤、判负或同一步多个不同来源命中的淘汰不计击杀，原始事件仍保留。排行依据积分，同分并列。开始结算时仍在进行的回合会停止，已完成的回合已入库。

## 看地图

需要 Python 3.10 或更高版本。运行以下命令可以在浏览器看静态地图和出生位。

```powershell
python -m tankarena map --players 4 --seed 4399 --open
```

`--players` 可选 2、3 或 4，三种人数使用相同地图尺寸。用 `--out out/map.html` 指定保存位置。预览的第一张图对应指定种子，点「下一张地图」可查看其他随机布局。成绩文件里每局的 `map_seed` 可直接用于预览当局的地形和出生点。

## 裁判与策略接入

公共仓库发布地图、裁判、[公开 SDK](tankarena_sdk.py)、[公共弹道几何](tankarena_geometry.py)、[策略接口](BOT_INTERFACE.md) 和 [参赛 AI 约束](AGENTS.md)。每队使用独立私有仓库和独立沙箱。

```powershell
python -m unittest discover -s tests -v
```

赛事维护者在配置了 Docker 和 gVisor 的 Linux 主机上运行正式比赛，按 SHA 导出各队独立的策略检出，使用已预加载的 Python 镜像摘要。每队只挂载本队冻结文件和公开 SDK，使用独立的无外网运行环境。

```sh
python -m tankarena match --seed 4399 --rounds 4 \
  --image "$TANKARENA_IMAGE_DIGEST_REF" \
  --bot "队伍A=/srv/entries/team-a@$TANKARENA_TEAM_A_SHA" \
  --bot "队伍B=/srv/entries/team-b@$TANKARENA_TEAM_B_SHA" \
  --out out/result.json
```

`--rounds` 默认 4 局。加上 `--powerups` 可启用延迟刷箱。成绩包含每局地图种子、实际出生点和得分。比赛包入口为 `bot.py`，可包含 `.py`、`.json`、`.txt`、`.csv` 文件，总解压大小不超过 8 MiB。公开陪练位于 [examples/bot.py](examples/bot.py)，用于接口验收。`--trusted-local` 会在本机直接运行策略，只用于自己信任的代码。
