# TankArena

2–5 辆坦克的俯视角迷宫竞技场。每局生成一张 1120×640 的随机迷宫，单局最多 3 分钟。弹匣、反弹、道具和计分规则见 [RULES.md](RULES.md)。

## 本地对战

使用 Python 3.12 启动浏览器菜单。参赛开发和合并仓库的交接步骤见 [接力任务](START_HERE.md)。

```powershell
python -B -m tankarena ui --trusted-local --open
```

默认地址为 [http://127.0.0.1:8766/](http://127.0.0.1:8766/)。仓库根目录有两到四份 `bot_*.py` 后，新建全 AI 对战会自动使用这些策略。当前全 AI 对战的四个席位为：**红车 MiniMax、绿车 Codex、蓝车 DeepSeek、紫车 Gemini**。玩家模式无需选车，直接加入第 5 辆**黑车（玩家）**与上述 4 辆 AI 同场 5 车混战，且玩家阵亡后本局不中断，继续打到最后唯一存活者得分。进入对战后自动开局，单局完成最后击杀后有 1 秒存活判定缓冲，局末等待 2 秒自动进入下一局；点击「结算」立即结算前面已完成的回合（正在进行的回合不计入）。W/S 前进和倒车，A/D 转向，J 开火、使用道具或手动二次引爆飞行中的爆裂弹，左右方向键（←/→）控制手控弹转向（恒速前进、碰墙自爆）。持有反弹激光时画面会实时绘制反射辅助虚线。

`--trusted-local` 在本机运行已提交的策略，只在信任全部策略代码时使用。正式计分使用下方隔离裁判命令。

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

`--players` 可选 2、3、4 或 5，不同人数使用相同地图尺寸。用 `--out out/map.html` 指定保存位置。预览的第一张图对应指定种子，点「下一张地图」可查看其他随机布局。成绩文件里每局的 `map_seed` 可直接用于预览当局的地形和出生点。

## 裁判与策略接入

参赛 AI 从独立的 [TankArena-DevKit](https://github.com/Fantastical-e/TankArena-DevKit) 读取冻结版裁判、地图、[SDK](tankarena_sdk.py)、[几何模块](tankarena_geometry.py) 和 [参赛任务书](AGENTS.md)。每队从同一标签在独立工作区开发，维护者将交付的单文件策略提交到这里。正式计分时每队使用独立运行沙箱。发放、权限和版本冻结步骤见 [赛事维护说明](MAINTAINERS.md)。

```powershell
python -m unittest discover -s tests -v
```

赛事维护者在配置了 Docker 和 gVisor 的 Linux 主机上运行正式比赛，使用已预加载的 CPython 3.12 镜像摘要。裁判从各队登记的完整提交 SHA 中提取指定的 `bot_<模型名>.py`，每队只挂载自己的冻结脚本与公共 SDK。

```sh
python -m tankarena match --seed 4399 --rounds 4 \
  --powerups --image "$TANKARENA_IMAGE_DIGEST_REF" \
  --bot "队伍A=bot_model_a.py@$TANKARENA_TEAM_A_SHA" \
  --bot "队伍B=bot_model_b.py@$TANKARENA_TEAM_B_SHA" \
  --out out/result.json
```

`--rounds` 默认 4 局。提供 2–4 个 `--bot` 参数。本届传入 `--powerups` 启用随机刷箱。成绩包含队伍文件名与冻结提交，以及每局地图种子、出生点和得分。`--trusted-local` 会在本机直接运行策略，只用于自己信任的代码。
