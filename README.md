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

## 战力天梯、战术诊断与 60fps 确定性回放

所有对局结果、结构化阵亡归因、行为遥测与压缩动作流统一存储在 `out/tankarena.sqlite3`（WAL 模式）：
- **`/analytics` 战力天梯**：OpenSkill Plackett-Luce FFA 评分与 3 视图交互曲线（战力分 / 实力倍率 / 预计吃鸡率）、1v1 残局胜率、一血/首出率、决策耗时监控。
- **`/diagnostics` 战术诊断**：六维行为雷达图、细分死因/地形/姿态/时段下钻分析、空间阵亡热力图、道具 ROI 转化率与击杀对阵矩阵。
- **`/replay` 60fps 战场回放**：按动作字节流确定性重建全帧画面并进行终态哈希无损校验，支持倍速、单步与关键事件快跳。
- **`/archive` 对局档案**：分页检索、单场删除、旧噪声事件压缩（VACUUM）与 SQLite 导出。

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
