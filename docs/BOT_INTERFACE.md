# TankArena 策略接入接口

版本 **4**。对局几何和计分以 [比赛规则](RULES.md) 为准。用 **Python 3.12** 编写一个 `bot_<模型名>.py`。代码可直接实现下述消息协议，也可导入 [官方 SDK](../tankarena_sdk.py) 的 `serve`。正式赛和本地裁判会提供 SDK 与 [公共弹道几何](../tankarena_geometry.py) 的模块搜索路径。自测与交付步骤见 [参赛任务书](../AGENTS.md)。

## 消息与时序

每局新起一个进程，通过标准输入和输出交换 UTF-8 单行 JSON。每条消息必须换行并及时刷新。标准输出用于协议，调试输出走标准错误。

| 方向和类型 | 字段 |
| --- | --- |
| 裁判到策略 · `init` | `protocol`、`match_id`、`self_id`、`bot_seed`、`arena`、`rules` |
| 策略到裁判 · `ready` | `protocol`，值为 4 |
| 裁判到策略 · `observation` | `tick`、`time_left_ticks`、`tanks`、`projectiles`、`guided_projectile`、`burst_projectile`、`boxes` |
| 策略到裁判 · `action` | `tick`、`move`、`turn`、`fire`、`hold_ticks`、`missile_move`、`missile_turn` |
| 裁判到策略 · `end` | `tick`、`reason`、`self_state`、`score_num`、`score_den` |

每条消息包含表中对应的 `type`。正常启动的队伍在第 0 步首次决策。重启后首次观测使用当时的实际步号。策略返回 `hold_ticks`，裁判在这段时间内每步执行该动作，下一次观测的步号为当前步号加 `hold_ticks`。允许每步决策，也允许一次保持到对局结束。同一步到期的队伍使用相同的物理状态做观测。仿真始终为每秒 60 步。

## 地图与观测

- `arena` 提供 `width`、`height`、`cell_size`、`wall_width` 和 `walls`。墙段为 `[x1, y1, x2, y2]`，表示中心线。坐标原点在左上，X 向右，Y 向下。角度以弧度表示，朝右为 0，顺时针递增。
- `rules` 提供 `ticks_per_second`、`round_limit_ticks`、`finish_buffer_ticks`（最后 1 车存活缓冲步数，默认 60）、`powerups_enabled` 和 `tank`、`bullet`、`powerups` 参数对象。`rules.tank` 中的 `radius`（默认 14）是碰撞半径，`muzzle_offset`（默认 19）是车心到炮口的距离，`body_length`（27）和 `body_width`（22）是车身绘制尺寸，车速默认 `205`，转向默认 `6.2`。`rules.bullet` 中的 `radius`（默认 2.0）、`speed`（默认 360）、`life_ticks`（默认 360）、`magazine_size`、`regen_ticks`、`reload_ticks` 分别是弹体半径、弹速、寿命、弹匣容量、逐发补弹间隔和停火补满所需步数。`rules.powerups` 包含 `cooldown_ticks`（7）、`box_interval_ticks`（600）、`box_interval_max_ticks`（840）、`box_life_ticks`（720）、`shield_life_ticks`（390）、`burst_radius`（4.0）、`burst_speed`（290）、`burst_life_ticks`（108）、`burst_max_bounces`（8）、`burst_frag_count`（16）、`burst_frag_radius`（1.5）、`burst_frag_speed`（460）、`burst_frag_life_ticks`（45）、`burst_frag_max_bounces`（3）、`guided_speed`（240）、`guided_turn_speed`（9.9）、`guided_life_ticks`（270）等参数。
- `tanks` 中每辆车提供 `id`、`x`、`y`、`angle`、`vx`、`vy`、`shield_ticks`。自己的条目另有 `item_cooldown_ticks`、`active_projectiles`（在场普通弹数）、`ammo`、`regen_ticks`、`reload_ticks`、`fire_latched`、`item`、`item_charges`。`regen_ticks` 是离下一次自动补到子弹的剩余步数，`reload_ticks` 是从最后一次成功发射普通弹计起离停火补满的剩余步数。弹匣满时两项为 0。`fire_latched` 为真表示须先松开扳机才能再次开火。空槽的 `item` 为 `null`，道具名为 `laser`、`shield`、`burst` 或 `guided`。
- `projectiles` 元素包含 `id`、`owner_id`、`kind`、`x`、`y`、`vx`、`vy`、`bounces`、`life_ticks` 和 `angle`。普通弹 `kind` 为 `bullet`，爆裂母弹为 `burst`，爆裂碎片为 `frag`（碎片从 0 反弹起即不分敌我），手控弹为 `guided`（总是有可用的 `angle`）。`guided_projectile` 与 `burst_projectile` 直接给出己方在场手控弹/爆裂母弹的同一份数据，不在场时为 `null`。
- `boxes` 提供 `id`、`kind`、`x`、`y`、`life_ticks`。时长字段统一以物理步为单位。
- `end.reason` 为 `last_survivor`、`timeout`、`mutual_elimination` 或 `all_forfeit`。`self_state` 为 `alive`、`eliminated` 或 `forfeit`，得分格式仍为分子和分母，分母为 1。

## 提交动作和预测反射

~~~json
{"type":"action","tick":0,"move":1,"turn":-1,"fire":true,"hold_ticks":3,"missile_move":1,"missile_turn":0}
~~~

`move` 取 `-1` 倒车、`0` 停止、`1` 前进。`turn` 和 `missile_turn` 取 `-1` 左转、`0` 保持、`1` 右转。协议保留 `missile_move`（须为 `-1`、`0` 或 `1`），但在 v0.17 规则下手控弹速度锁定恒速前进，裁判忽略 `missile_move`、仅响应 `missile_turn`。`fire` 是统一的布尔扳机：己方爆裂母弹在场时再次扣扳机立即手动引爆母弹；否则持有道具时优先使用道具，空槽时发射普通弹。常规射击遇到空弹匣或炮口被堵时，按住可等到条件满足后发射一次。发射成功、尝试使用道具、手动引爆爆裂弹或在己方手控弹在场时按下扳机后，至少执行一个 `fire=false` 物理步才可重新扣扳机。己方手控弹在场时扳机锁定，坦克和弹头仍可独立操控。没有手控弹时忽略弹头指令。`hold_ticks` 必须是 `1` 至 `time_left_ticks` 的整数。`serve` 默认填入 `hold_ticks=1`、`missile_move=0`、`missile_turn=0`。

通过 SDK 导入 `Walls`、`reflect_velocity` 和 `sweep_circle` 可复用裁判的几何计算。用 `Walls(arena["walls"], arena["wall_width"])` 构建墙体，再调用 `sweep(x, y, dx, dy, radius)` 查询给定位移的首个墙体接触。返回 `None` 或一个含位移比例 `fraction` 和外法向 `normals` 的 `WallHit`。将速度与这些法向传给 `reflect_velocity(vx, vy, normals)` 即可得到出射速度。预测普通弹时用其弹体半径，预测激光时用 0。`sweep_circle(x, y, dx, dy, cx, cy, radius)` 查询同一位移上与圆的首次接触，可用来比较命中坦克与碰墙的先后。

## 时间预算

初始化握手 2 秒，每次决策 50 毫秒，内存 128 MiB，策略单行输出最多 4 KiB。决策窗口从观测写入接口后计时。超时或非法动作时，本步停止移动、转向及开火，手控弹保持原方向。决策超时不判负。裁判从下一步继续请求最新观测对应的动作，丢弃过期动作。进程连续 3 次超时且无输出时，裁判每步检查是否有新响应，持续静默时每秒发送一次最新观测，避免积压。收到输出后恢复正常请求。

进程退出或初始化超时后，裁判后台重启同一策略，用原始 init 重新握手，随后发送当前观测。反复崩溃的重试间隔逐步延长，最长 5 秒。程序内部记忆会丢失。握手协议错误或连续 3 次非法动作仍会判负。参赛访问要求见 [AGENTS.md](../AGENTS.md)。
