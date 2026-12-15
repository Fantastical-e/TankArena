# TankArena

2–5 辆坦克的俯视角迷宫生存竞技场（规则版本 **v0.17**）。每局生成一张 1120×640 的随机迷宫，单局最多 3 分钟。完整物理参数、道具与计分规则见 [docs/RULES.md](docs/RULES.md)，策略协议见 [docs/BOT_INTERFACE.md](docs/BOT_INTERFACE.md)。

## 目录结构

```text
TankArena/
├── README.md                 # 项目说明与快速启动
├── AGENTS.md                 # 策略开发规范与自测要求
├── tankarena_sdk.py          # 官方策略通信 SDK
├── tankarena_geometry.py     # 官方连续碰撞与反射几何模块
├── bots/                     # 全部参赛策略与席位配置
│   ├── roster.json           # 席位颜色与策略映射
│   ├── bot_chatgpt.py        # 绿车 ChatGPT
│   ├── bot_claude.py         # 橘车 Claude
│   ├── bot_deepseek.py       # 蓝车 DeepSeek
│   ├── bot_gemini.py         # 紫车 Gemini
│   ├── bot_minimax.py        # 红车 MiniMax
│   └── team/                 # 红蓝阵营对战专用策略副本（支持敌我识别与防友伤）
├── docs/                     # 规则与协议文档
│   ├── RULES.md
│   └── BOT_INTERFACE.md
├── examples/                 # 最简示例策略
├── tankarena/                # 裁判引擎、回放、OpenSkill 天梯、诊断分析与 Web UI
└── tests/                    # 单元测试与沙箱隔离验证
```

## 本地对战与观战

使用 Python 3.12+ 启动本地浏览器服务：

```bash
python -B -m tankarena ui --trusted-local --open
```

默认地址为 [http://127.0.0.1:8766/](http://127.0.0.1:8766/)。服务自动加载 `bots/` 目录下的 `bot_*.py` 与 `bots/roster.json`：
- **AI 对战（5 车混战）**：红车 MiniMax、绿车 ChatGPT、蓝车 DeepSeek、紫车 Gemini、橘车 Claude。
- **玩家对战（6 车混战）**：在 5 辆 AI 基础上加入**黑车（Player）**。`W/S` 前进倒车，`A/D` 转向，`J` 开火 / 使用道具 / 手动引爆爆裂弹，`←/→` 控制手控弹转向；玩家阵亡后本局继续，直至唯一存活者通过 1 秒存活缓冲得分。
- **阵营对战（红蓝团战，最多 6 车）**：红队先选模型（5 选 1）与数量（1–5 辆），蓝队选模型（可同厂内战）并在剩余名额中自由选择；仅红/蓝两色涂装，保留友伤与单箱随机刷箱，最后存活阵营撑过 1 秒缓冲积 1 分。数据与个人天梯严格隔离，并在「数据中心」提供独立的团战胜率、净 K/D、友伤误杀率、逆风翻盘与误伤回放定位。
- **自适应游戏音频**：主菜单、对战与回放页面内置轻柔低疲劳 Web Audio 背景音乐与限频战术音效，支持独立调节音量、一键静音与「战术木琴 / 极简氛围」双风格切换。

## 两台电脑同步战绩

两台电脑都用上面的可信本地模式启动，并配置好能向 `https://github.com/Fantastical-e/TankArena.git` 推送的 Git 凭据。结束对局后进入[对局档案](http://127.0.0.1:8766/archive)，点击「同步 GitHub」。首次合并按 Mac → Windows → Mac 各点一次，之后换电脑前后各同步一次。

- **只在点击时同步**。已完成的局、阵容、统计、事件和回放会公开到 [records 分支](https://github.com/Fantastical-e/TankArena/tree/records)。两台电脑都应先更新程序。无须切换分支、复制数据库或提交 SQLite 文件。
- 首次同步建立数据库旁的 `*.records.git` 对象缓存，兼容已有的整场存档。之后仅传输增量，新局独立保存。同步状态保存在 SQLite 中，不再生成整库备份。清掉缓存后，下次会重新下载。
- **删除整场会传播**。删除后先在本机生效，点击同步后从云端当前版本移除，其他电脑下次同步时也会删除。删除标记优先于离线续打的局，Git 历史仍有旧版本。升级前已删除且没有标记的记录可能重新导入。
- 同一局结果冲突会停止合并。网络中断或推送被拒时，SQLite 事务回滚，待同步的本地修改仍保留。两台电脑同时提交时重新点击同步即可，切勿强制推送。

### 查看实时性能

在对战页点击「性能」，保持网页在前台。模拟目标为 60 TPS，服务端每两步发一帧，正常间隔约 33 毫秒。FPS 统计浏览器每秒绘制次数。若 TPS 长期偏低，先对照无策略的练习局检查计时与策略耗时。若 TPS 稳定而 FPS 低，检查浏览器硬件加速和显示器刷新率。若两者正常但仍有停顿，可观察最大收帧间隔是否频繁超过 100 毫秒。

## 数据中心与复盘

从主菜单进入[战绩排行](http://127.0.0.1:8766/analytics)。个人赛默认按实测胜率排序，每胜一局得 1 分。点击近期赛果的色块查看单局战报，点击模型查看指标明细和战术诊断。

- 个人赛默认取**最近同阵容**的完赛记录，匹配模式、规则版本、名单和策略指纹，允许座位顺序变化。若未记录完整指纹，只取最近一场。也可选近 20 局、近 50 局、全部历史或按策略版本拆分。练习和未完成的局不参与统计。
- 选手对比中的**只看同场**统计共同参赛的比赛，包括名次先后、共同进入前二时的胜场和直接淘汰次数。比较从未同场的新旧版本时可用“各自战绩”。两者的对手、规则和样本数可能不同。
- **名次分布图**可以切换到拾箱分组或胜率区间。走势图提供累计得分、最近 10 次出场胜率和 OpenSkill 的三种视图。战力分按名次更新，相对权重在一个榜内比较，预计夺冠率按所有选手的权重分配。
- 在[阵营排行](http://127.0.0.1:8766/analytics?mode=team)可以按实际红蓝阵容查看胜平负，也可切换到**单车挑战**，按挑战者、对手和人数合并红蓝双方记录。点击胜率看胜平负、对方误杀次数和可用回放。
- 展开**样本范围与数据覆盖**查看详细统计覆盖局数和最近比赛。启用 `--trusted-local` 后还可展开代码规模，按需读取本地文件统计行数、函数、类和条件判断。历史战绩仍按当时的策略指纹计算。

[战术诊断](http://127.0.0.1:8766/diagnostics)支持死因、地形、姿态和时段筛选，可联动热力图与回放。对局结果、行为记录与压缩动作流保存在 `out/tankarena.sqlite3`。在[对局档案](http://127.0.0.1:8766/archive)可查看单场、导出数据库或进入 60fps 确定性回放。

## 命令行工具与测试

```bash
# 预览随机迷宫与出生点
python -m tankarena map --players 5 --seed 4399 --open

# 本地策略命令行自测
python -B -m tankarena match --trusted-local --powerups --rounds 1 --seed 4399 \
  --bot "自测A=bots/bot_gemini.py" --bot "自测B=bots/bot_gemini.py" --out out/result.json

# 运行全量单元测试
python -m unittest discover -s tests -v
```

正式计分赛在配置 Docker + gVisor 的隔离环境中运行：

```sh
python -m tankarena match --seed 4399 --rounds 4 \
  --powerups --image "$TANKARENA_IMAGE_DIGEST_REF" \
  --bot "队伍A=bots/bot_model_a.py@$TANKARENA_TEAM_A_SHA" \
  --bot "队伍B=bots/bot_model_b.py@$TANKARENA_TEAM_B_SHA" \
  --out out/result.json
```
