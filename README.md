# TankArena

2–4 辆坦克的俯视角迷宫竞技场。地图使用原创浅灰底和深灰细墙。道具、反弹、出生位和计分规则见 [RULES.md](RULES.md)。

## 看地图

需要 Python 3.10 或更高版本。运行以下命令可以在浏览器看静态地图和出生位。

```powershell
python -m tankarena map --players 4 --seed 4399 --open
```

| 坦克数量 | 地图 | 示例种子 |
| --- | --- | --- |
| 2 | 10×6 | 61 |
| 3 | 12×7 | 129 |
| 4 | 14×8 | 4399 |

`--out out/map.html` 指定保存位置。预览的第一张图对应指定种子，点「下一张地图」可查看同人数的其他随机布局。方框标出按开局站位算出的首箱示意点。正式比赛每局生成一张不同的图，成绩文件里每局的 `map_seed` 可直接用于预览该局地形和出生分区。

## 裁判与策略接入

公共仓库发布地图、裁判、[公开 SDK](tankarena_sdk.py)、[策略接口](BOT_INTERFACE.md) 和 [参赛 AI 约束](AGENTS.md)。每队使用独立私有仓库和独立沙箱。

```powershell
python -m unittest discover -s tests -v
```

赛事维护者在配置了 Docker 和 gVisor 的 Linux 主机上运行正式比赛，按 SHA 导出各队独立的策略检出，使用已预加载的 Python 镜像摘要。每队只挂载本队冻结文件和公开 SDK，使用独立的无外网运行环境。

```sh
python -m tankarena match --seed 4399 \
  --image "$TANKARENA_IMAGE_DIGEST_REF" \
  --bot "队伍A=/srv/entries/team-a@$TANKARENA_TEAM_A_SHA" \
  --bot "队伍B=/srv/entries/team-b@$TANKARENA_TEAM_B_SHA" \
  --out out/result.json
```

两到四队完成一整组出生分区轮换后，裁判输出成绩、每局地图种子和出生分区分配。需要纯炮弹试赛时使用 `--no-powerups`。比赛包入口为 `bot.py`，可包含 `.py`、`.json`、`.txt`、`.csv` 文件，总解压大小不超过 8 MiB。公开陪练位于 [examples/bot.py](examples/bot.py)，用于接口验收。`--trusted-local` 会在本机直接运行策略，只用于自己信任的代码。
