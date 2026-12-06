# TankArena

离线运行的俯视角坦克迷宫竞技场。玩法以 Scratch《Tank Trouble Version 2》为启发，使用原创浅灰迷宫与纯色坦克。所有参赛坦克共用物理和接口。裁判、回放和公共策略 SDK 分别服务于比赛、观战和独立策略开发。

## 本地运行

需要 Python 3.10 或更高版本和浏览器。公共演示及回放仅使用 Python 标准库。

```powershell
python -m tankarena demo --seed 4399 --open
python -m tankarena replay out/match.json --verify
```

演示以四辆公开测试坦克运行一局，输出 `out/match.json` 和独立的 `out/match.html`。回放可播放、暂停、逐帧、跳转和切换弹道轨迹。需要生成纯炮弹示例时加 `--no-powerups`。只生成静态回放时使用 `--html out/demo.html`。独立 HTML 仅包含观战状态和裁判事件，可在浏览器离线打开。

```powershell
python -m tankarena replay out/match.json --verify --round 1 --html out/round-1.html
python -m unittest discover -s tests -v
```

## 给策略开发者

先阅读 [比赛规则](RULES.md)、[参赛 AI 约束](AGENTS.md) 与 [策略接口](BOT_INTERFACE.md)。公开的 [Python SDK](tankarena_sdk.py) 和 [演示入口](examples/bot.py) 可用于搭建自己的独立私有仓库。入口文件是仓库根目录的 `bot.py`，用 `serve(build_strategy)` 启动。策略只接收观测并返回统一动作。默认依赖为 Python 标准库。

下列命令用一辆公开陪练验收自己的入口。它在本机直接运行策略，只适用于你自己信任的代码。对局做一整组出生位轮换，结果标为本地试赛。

```powershell
python -m tankarena match --trusted-local --seed 4399 --bot "我的策略=../my-bot" --bot "公开陪练=examples" --out out/local.json --open
```

## 正式裁判运行

赛事维护者使用专用 Linux 主机。主机需要已配置 `runsc` 的 Docker 和预加载的 Python 运行镜像。镜像以摘要指定，每队策略由 Git 按登记的完整提交 SHA 单独导出，使用独立的无外网 gVisor 容器。正式入口需要满足这些前置条件才能启动。

```sh
python -m tankarena match --seed 4399 --groups 3 \
  --image "$TANKARENA_IMAGE_DIGEST_REF" \
  --bot "队伍A=/srv/entries/team-a@$TANKARENA_TEAM_A_SHA" \
  --bot "队伍B=/srv/entries/team-b@$TANKARENA_TEAM_B_SHA" \
  --out out/official.json
python -m tankarena replay out/official.json --verify
```

每个队伍目录是赛事管理侧独立检出的策略仓库。允许的比赛包文件为 `.py`、`.json`、`.txt`、`.csv`，总解压大小不超过 8 MiB。裁判只向容器挂载本队冻结文件和公开 SDK，限制内存、进程数和网络。赛事管理者发布回放 HTML 和比分，原始裁判记录保存在管理环境。赛前使用赛事的 Linux 镜像和两个互不相通的测试身份复核权限、沙箱和相同资源预算。

公共区包含本仓库的引擎、SDK、验收样例与文档。所有参赛策略，包括首辆正式接入的简单坦克，都应放在各自的独立私有仓库。
