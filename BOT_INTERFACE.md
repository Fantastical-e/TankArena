# TankArena 策略接入接口

版本 **1 草案**。本文件描述公开 SDK 和裁判间的消息契约，适用于全部参赛策略。几何、碰撞、射击和胜负以 [比赛规则](RULES.md) 为准。

## 进程与消息

每局为每名参赛者新起一个策略进程，通过标准输入与输出交换 UTF-8 单行 JSON。每条消息以换行结束，发送后立即刷新标准输出。标准输出专用于协议；调试信息写标准错误，并按本队权限保管。公共 SDK 提供 Python 入门模板，消息契约允许其他赛事运行环境实现相同接口。

| 方向与类型 | 字段 |
| --- | --- |
| 裁判到策略 · `init` | `protocol` 协议版本，`match_id` 单局标识，`self_id` 本车局内编号，`bot_seed` 本队局内随机种子，`arena` 地图与墙段，`rules` 冻结参数 |
| 策略到裁判 · `ready` | `protocol` 协议版本 |
| 裁判到策略 · `observation` | `tick` 仿真步，`time_left_ticks` 剩余步数，`tanks` 存活坦克，`projectiles` 活动飞行弹，`boxes` 地面道具箱，`mines` 在场地雷 |
| 策略到裁判 · `action` | `tick` 对应观测步，`move`、`turn`、`fire`、`use_item` |
| 裁判到策略 · `end` | `tick`、`reason`、`self_state` 本车状态、`score_num` 与 `score_den` 本局得分的分子和分母 |

每条消息还包含表中的 `type`。坐标原点在左上，X 向右、Y 向下，距离使用逻辑单位。角度用弧度，朝右为 0，顺时针递增。时长使用仿真步数。游戏时间 60 步为 1 秒，每 3 步发一次观测。策略编号只在当前对局有效，观测以编号识别对手。显示名称、颜色、对手源码、内部评分、赛事种子和未来道具序列留在裁判端。

### 地图和观测的数据形状

- `arena` 包含 `width`、`height`、`cell_size`、`wall_width`、`walls`。每段墙为 `[x1, y1, x2, y2]` 的中心线，仿真按统一墙厚处理。
- `rules` 包含 `ticks_per_second`、`decision_step`、`round_limit_ticks`、`powerups_enabled`，以及 `tank`、`bullet`、`powerups` 三个参数对象。`tank` 提供 `radius`、`muzzle_offset`、`forward_speed`、`reverse_speed`、`turn_speed` 和 `cooldown_ticks`。`bullet` 提供 `radius`、`speed`、`life_ticks`、`max_bounces` 和 `max_active_per_tank`。`powerups` 提供道具有效参数和刷新约束，按 SDK 分发的协议版本固定。
- 每辆 `tanks` 元素含 `id`、`x`、`y`、`angle`、`vx`、`vy` 和激光充能剩余步数 `laser_charge_ticks`。己方另含 `cooldown_ticks`、`active_projectiles` 和 `item`。充能期间己方的 `cooldown_ticks` 包括剩余充能和发射后冷却。无道具时 `item` 为 `null`，槽内道具依次用 `laser`、`frag`、`mine`、`homing` 标识。
- 每个 `projectiles` 元素含 `id`、`owner_id`、`kind`、`x`、`y`、`vx`、`vy`、`bounces` 和 `life_ticks`，其中 `kind` 为 `bullet`、`frag` 或 `homing`。寻路弹在 `life_ticks` 降到 `rules.powerups.homing_chase_ticks` 时进入追踪阶段。每个 `boxes` 元素含 `id`、`kind`、`x`、`y`、`life_ticks`，`kind` 对应槽内道具。每个 `mines` 元素含 `id`、`owner_id`、`x`、`y`、`arm_ticks`、`life_ticks`。
- 裁判提供全图观测。策略可保留本局先前状态、自行估算路线和弹道。正式计分以裁判判定为准。`end.reason` 为 `last_survivor`、`timeout`、`mutual_elimination` 或 `all_forfeit`，`self_state` 为 `alive`、`eliminated` 或 `forfeit`。

### 动作示例

~~~json
{"type":"action","tick":0,"move":1,"turn":-1,"fire":true,"use_item":false}
~~~

`move` 为 `-1` 后退、`0` 停止、`1` 前进。`turn` 为 `-1` 左转、`0` 保持、`1` 右转。`fire` 与 `use_item` 是布尔值。裁判检查消息的类型、字段和值域，动作必须严格对应当前观测步。动作保持 3 步。道具仅在松开到按下的变化时尝试一次，若自己的破片母弹仍在场则优先引爆母弹。普通火力可按冷却持续开火。

## 时间预算与验收

- 正式赛拟采用初始化握手 **2 秒**、每次决策 **50 毫秒**、每个策略进程 **128 MiB** 内存和最大 **4 KiB** 单行输出。决策窗口从裁判将该车观测写入接口后开始，所有策略使用相同预算。赛事向所有选手公开并统一设置执行环境、依赖和资源上限。开发环境的宽松限制可以用于调试，正式设置以赛季清单为准。
- 同一步迟到、格式错误、步号不匹配或字段非法时，裁判采用停止、保持方向、不开火和不使用道具。迟到响应按步号丢弃。连续 3 次失败或进程退出，裁判淘汰该策略并记录原因。裁判自身故障按赛事规则重赛。
- 公共验收工具在正式接入前检查握手、入口、动作范围和失败处理。公开的静止或随机演示策略用于检查完整比赛链路。每个参赛者按 [AGENTS.md](AGENTS.md) 提交独立私有仓库中的策略。
