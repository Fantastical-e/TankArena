"""Shared team-mode enemy filtering and referee-exact friendly-fire guard for bots/team/."""

from __future__ import annotations

from math import atan2, cos, hypot, sin, tau

from tankarena_sdk import Walls, reflect_velocity, serve as _sdk_serve, sweep_circle

EPS = 1e-8


class TeamFireGuard:
    """Geometry-exact ally friendly-fire guard for bullet, laser, burst, and guided missile."""

    def __init__(self, init_msg: dict):
        self.self_id = int(init_msg["self_id"])
        self.self_team = init_msg.get("self_team")
        arena = init_msg["arena"]
        rules = init_msg["rules"]
        self.walls = Walls(arena["walls"], float(arena["wall_width"]))
        self.diag = hypot(float(arena["width"]), float(arena["height"])) + 16.0
        self.tps = float(rules["ticks_per_second"])
        self.dt = 1.0 / self.tps

        tk = rules["tank"]
        self.tank_r = float(tk["radius"])
        self.muzzle_offset = float(tk["muzzle_offset"])
        self.fwd_speed = float(tk["forward_speed"])
        self.rev_speed = float(tk["reverse_speed"])
        self.turn_speed = float(tk["turn_speed"])

        bl = rules["bullet"]
        self.bullet_r = float(bl["radius"])
        self.bullet_speed = float(bl["speed"])

        pw = rules["powerups"]
        self.laser_max_b = int(pw.get("laser_max_bounces", 12))
        self.burst_r = float(pw.get("burst_radius", 4.0))
        self.burst_speed = float(pw.get("burst_speed", 290.0))
        self.burst_max_b = int(pw.get("burst_max_bounces", 8))
        self.frag_count = int(pw.get("burst_frag_count", 16))
        self.frag_r = float(pw.get("burst_frag_radius", 1.5))
        self.frag_speed = float(pw.get("burst_frag_speed", 460.0))
        self.frag_life = float(pw.get("burst_frag_life_ticks", 45)) * self.dt
        self.frag_max_b = int(pw.get("burst_frag_max_bounces", 3))
        self.guided_speed = float(pw.get("guided_speed", 240.0))
        self.guided_turn = float(pw.get("guided_turn_speed", 9.9))

    def _post_self(self, self_tank: dict, move: int, turn: int) -> tuple[float, float, float]:
        a = (float(self_tank["angle"]) + turn * self.turn_speed * self.dt) % tau
        spd = move * (self.fwd_speed if move >= 0 else self.rev_speed)
        dx = cos(a) * spd * self.dt
        dy = sin(a) * spd * self.dt
        x, y = float(self_tank["x"]), float(self_tank["y"])
        hit = self.walls.sweep(x, y, dx, dy, self.tank_r)
        span = hit.fraction if hit is not None else 1.0
        return x + dx * span, y + dy * span, a

    def _muzzle(self, x: float, y: float, angle: float, proj_r: float) -> tuple[float, float] | None:
        mx = x + cos(angle) * self.muzzle_offset
        my = y + sin(angle) * self.muzzle_offset
        if self.walls.sweep(x, y, mx - x, my - y, proj_r) is not None:
            return None
        return mx, my

    def _bullet_hits_ally(
        self, px: float, py: float, angle: float, allies: list[dict], enemies: list[dict]
    ) -> bool:
        start = self._muzzle(px, py, angle, self.bullet_r)
        if start is None:
            return False
        x, y = start
        vx, vy = cos(angle) * self.bullet_speed, sin(angle) * self.bullet_speed
        rem = 0.72
        t_cur = 0.0
        bnc = 0
        ally_r = self.tank_r + self.bullet_r + 3.2
        enemy_r = self.tank_r + self.bullet_r
        while rem > EPS and bnc <= 1:
            dx, dy = vx * rem, vy * rem
            wall = self.walls.sweep(x, y, dx, dy, self.bullet_r)
            wf = wall.fraction if wall is not None else 1.0
            sdx, sdy = dx * wf, dy * wf
            sdt = rem * wf

            enemy_t = 2.0
            for e in enemies:
                ex = float(e["x"]) + float(e["vx"]) * t_cur
                ey = float(e["y"]) + float(e["vy"]) * t_cur
                ht = sweep_circle(
                    x, y, sdx - float(e["vx"]) * sdt, sdy - float(e["vy"]) * sdt, ex, ey, enemy_r
                )
                if ht is not None and ht < enemy_t:
                    enemy_t = ht

            ally_t = 2.0
            for a in allies:
                ax, ay = float(a["x"]), float(a["y"])
                avx, avy = float(a["vx"]), float(a["vy"])
                ax0, ay0 = ax + avx * t_cur, ay + avy * t_cur
                ht = sweep_circle(x, y, sdx - avx * sdt, sdy - avy * sdt, ax0, ay0, ally_r)
                ht0 = sweep_circle(x, y, sdx, sdy, ax, ay, ally_r - 0.8) if bnc == 0 else None
                best_a = min(v for v in (ht, ht0, 2.0) if v is not None)
                if best_a < ally_t:
                    t_imp = t_cur + best_a * sdt
                    if int(a.get("shield_ticks", 0)) <= int(t_imp * self.tps) + 6:
                        ally_t = best_a

            if ally_t < enemy_t and ally_t <= 1.0:
                return True
            if enemy_t <= 1.0:
                return False
            if wall is None or bnc >= 1:
                break
            x += sdx
            y += sdy
            t_cur += sdt
            bnc += 1
            vx, vy = reflect_velocity(vx, vy, wall.normals)
            rem *= (1.0 - wf)
        return False

    def _laser_hits_ally(
        self, px: float, py: float, angle: float, allies: list[dict], enemies: list[dict]
    ) -> bool:
        start = self._muzzle(px, py, angle, 0.0)
        if start is None:
            return False
        x, y = start
        vx, vy = cos(angle), sin(angle)
        budget = (self.laser_max_b + 1) * self.diag
        bnc = 0
        ally_r = self.tank_r + 2.5
        enemy_r = self.tank_r
        while budget > EPS:
            dx, dy = vx * budget, vy * budget
            wall = self.walls.sweep(x, y, dx, dy, 0.0)
            wf = wall.fraction if wall is not None else 1.0
            sdx, sdy = dx * wf, dy * wf

            best_t = 2.0
            hit_ally = False
            for a in allies:
                if int(a.get("shield_ticks", 0)) > 6:
                    continue
                ht = sweep_circle(x, y, sdx, sdy, float(a["x"]), float(a["y"]), ally_r)
                if ht is not None and ht < best_t:
                    best_t = ht
                    hit_ally = True
            for e in enemies:
                ht = sweep_circle(x, y, sdx, sdy, float(e["x"]), float(e["y"]), enemy_r)
                if ht is not None and ht < best_t - EPS:
                    best_t = ht
                    hit_ally = False

            if best_t <= 1.0:
                return hit_ally
            if wall is None or bnc >= self.laser_max_b:
                break
            x += sdx
            y += sdy
            bnc += 1
            vx, vy = reflect_velocity(vx, vy, wall.normals)
            budget *= (1.0 - wf)
        return False

    def _frags_hit_ally(
        self, bx: float, by: float, bvx: float, bvy: float, allies: list[dict], advance_s: float = 0.0
    ) -> bool:
        base = atan2(bvy, bvx) if (bvx or bvy) else 0.0
        ally_r = self.tank_r + self.frag_r + 3.5
        unshielded = [
            (
                float(a["x"]) + float(a["vx"]) * advance_s,
                float(a["y"]) + float(a["vy"]) * advance_s,
                float(a["vx"]),
                float(a["vy"]),
            )
            for a in allies
            if int(a.get("shield_ticks", 0)) <= int((advance_s + 0.4) * self.tps)
        ]
        if not unshielded:
            return False
        for idx in range(self.frag_count):
            ang = (base + idx * tau / self.frag_count) % tau
            x, y = bx, by
            vx, vy = cos(ang) * self.frag_speed, sin(ang) * self.frag_speed
            rem = self.frag_life
            t_cur = 0.0
            bnc = 0
            while rem > EPS:
                dx, dy = vx * rem, vy * rem
                wall = self.walls.sweep(x, y, dx, dy, self.frag_r)
                wf = wall.fraction if wall is not None else 1.0
                sdx, sdy = dx * wf, dy * wf
                sdt = rem * wf
                for ax, ay, avx, avy in unshielded:
                    if sweep_circle(x, y, sdx, sdy, ax, ay, ally_r) is not None:
                        return True
                    if sweep_circle(
                        x, y, sdx - avx * sdt, sdy - avy * sdt,
                        ax + avx * t_cur, ay + avy * t_cur, ally_r - 0.5,
                    ) is not None:
                        return True
                if wall is None or bnc >= self.frag_max_b:
                    break
                x += sdx
                y += sdy
                t_cur += sdt
                bnc += 1
                vx, vy = reflect_velocity(vx, vy, wall.normals)
                rem *= (1.0 - wf)
        return False

    def _burst_launch_hits_ally(
        self, px: float, py: float, angle: float, allies: list[dict]
    ) -> bool:
        start = self._muzzle(px, py, angle, self.burst_r)
        if start is None:
            return False
        x, y = start
        vx, vy = cos(angle) * self.burst_speed, sin(angle) * self.burst_speed
        rem = 0.85
        t_cur = 0.0
        bnc = 0
        hit_r = self.tank_r + self.burst_r + 4.0
        while rem > EPS and bnc <= 1:
            dx, dy = vx * rem, vy * rem
            wall = self.walls.sweep(x, y, dx, dy, self.burst_r)
            wf = wall.fraction if wall is not None else 1.0
            sdx, sdy = dx * wf, dy * wf
            sdt = rem * wf
            for a in allies:
                if int(a.get("shield_ticks", 0)) > int((t_cur + sdt) * self.tps) + 12:
                    continue
                ax = float(a["x"]) + float(a["vx"]) * t_cur
                ay = float(a["y"]) + float(a["vy"]) * t_cur
                if sweep_circle(
                    x, y, sdx - float(a["vx"]) * sdt, sdy - float(a["vy"]) * sdt, ax, ay, hit_r
                ) is not None:
                    return True
                if sweep_circle(x, y, sdx, sdy, float(a["x"]), float(a["y"]), hit_r) is not None:
                    return True
            if wall is None or bnc >= 1:
                break
            x += sdx
            y += sdy
            t_cur += sdt
            bnc += 1
            vx, vy = reflect_velocity(vx, vy, wall.normals)
            rem *= (1.0 - wf)
        return False

    def _safe_guided_turn(self, guided: dict, chosen_turn: int, allies: list[dict]) -> int:
        gx, gy = float(guided["x"]), float(guided["y"])
        ga = float(guided.get("angle", 0.0))
        unshielded = [
            a for a in allies
            if int(a.get("shield_ticks", 0)) <= 18 and hypot(float(a["x"]) - gx, float(a["y"]) - gy) < 120.0
        ]
        if not unshielded:
            return chosen_turn

        def eval_turn(tn: int) -> tuple[bool, bool, float]:
            x, y, a = gx, gy, ga
            min_d = 9999.0
            hit_wall = False
            hit_ally = False
            for step in range(1, 15):
                a = (a + tn * self.guided_turn * self.dt) % tau
                dx = cos(a) * self.guided_speed * self.dt
                dy = sin(a) * self.guided_speed * self.dt
                if self.walls.sweep(x, y, dx, dy, self.bullet_r) is not None:
                    hit_wall = True
                    break
                x += dx
                y += dy
                for al in unshielded:
                    ax = float(al["x"]) + float(al["vx"]) * (step * self.dt)
                    ay = float(al["y"]) + float(al["vy"]) * (step * self.dt)
                    d = hypot(x - ax, y - ay)
                    if d < min_d:
                        min_d = d
                    if d <= self.tank_r + self.bullet_r + 6.0:
                        hit_ally = True
                        break
                if hit_ally:
                    break
            return hit_ally, hit_wall, min_d

        ha, _, _ = eval_turn(chosen_turn)
        if not ha:
            return chosen_turn
        best_tn = chosen_turn
        best_key = (-1, -1, -1.0)
        for tn in (chosen_turn, -1, 0, 1):
            a_hit, w_hit, md = eval_turn(tn)
            key = (0 if a_hit else 1, 0 if w_hit else 1, md)
            if key > best_key:
                best_key = key
                best_tn = tn
        return best_tn

    def filter_action(
        self, obs: dict, self_tank: dict, allies: list[dict], enemies: list[dict], action: dict
    ) -> dict:
        if not allies:
            return action
        out = dict(action)
        move = int(out.get("move", 0))
        turn = int(out.get("turn", 0))
        fire = bool(out.get("fire", False))
        own_guided = obs.get("guided_projectile")
        own_burst = obs.get("burst_projectile")

        if own_guided is not None:
            m_turn = int(out.get("missile_turn", 0))
            out["missile_turn"] = self._safe_guided_turn(own_guided, m_turn, allies)

        if fire and not bool(self_tank.get("fire_latched")) and own_guided is None:
            px, py, pa = self._post_self(self_tank, move, turn)
            held_item = self_tank.get("item")
            item_ready = int(self_tank.get("item_cooldown_ticks", 0)) == 0
            if own_burst is not None:
                if self._frags_hit_ally(
                    float(own_burst["x"]), float(own_burst["y"]),
                    float(own_burst["vx"]), float(own_burst["vy"]),
                    allies, advance_s=self.dt,
                ):
                    out["fire"] = False
            elif held_item == "laser" and item_ready:
                if self._laser_hits_ally(px, py, pa, allies, enemies):
                    out["fire"] = False
            elif held_item == "burst" and item_ready:
                if self._burst_launch_hits_ally(px, py, pa, allies):
                    out["fire"] = False
            elif held_item is None and int(self_tank.get("ammo", 0)) > 0:
                if self._bullet_hits_ally(px, py, pa, allies, enemies):
                    out["fire"] = False
        return out


def wrap_team_strategy(build_strategy):
    """Wrap any single-file TankArena build_strategy for team battles (Scheme B)."""
    def wrapped_build(init_msg, rng):
        self_team = init_msg.get("self_team")
        inner = build_strategy(init_msg, rng)
        if not self_team:
            return inner
        guard = TeamFireGuard(init_msg)
        self_id = guard.self_id

        def decide(obs):
            tanks = obs.get("tanks", [])
            self_tank = None
            allies = []
            enemies = []
            for t in tanks:
                tid = t["id"]
                if tid == self_id:
                    self_tank = t
                elif t.get("team") == self_team:
                    allies.append(t)
                else:
                    enemies.append(t)
            if self_tank is None:
                return inner(obs)
            filtered_obs = {**obs, "tanks": [self_tank, *enemies]}
            action = inner(filtered_obs)
            return guard.filter_action(obs, self_tank, allies, enemies, action)

        return decide

    return wrapped_build


def serve_team(build_strategy):
    """Drop-in replacement for tankarena_sdk.serve with team awareness."""
    return _sdk_serve(wrap_team_strategy(build_strategy))


def install_stdio_team_hook():
    """Intercept protocol v4 JSONL on sys.stdin/sys.stdout for bots with custom I/O loops."""
    import json
    import sys

    real_in = sys.stdin
    real_out = sys.stdout
    state = {"guard": None, "last": None}

    def _transform_in(line):
        if not line:
            return line
        try:
            msg = json.loads(line)
        except Exception:
            return line
        if not isinstance(msg, dict):
            return line
        mtype = msg.get("type")
        if mtype == "init" and msg.get("self_team"):
            state["guard"] = TeamFireGuard(msg)
            return line
        if mtype == "observation" and state["guard"] is not None:
            g = state["guard"]
            self_id = g.self_id
            self_team = g.self_team
            self_tank = None
            allies = []
            enemies = []
            for t in msg.get("tanks", []):
                if t["id"] == self_id:
                    self_tank = t
                elif t.get("team") == self_team:
                    allies.append(t)
                else:
                    enemies.append(t)
            if self_tank is not None:
                state["last"] = (msg, self_tank, allies, enemies)
                filtered = {**msg, "tanks": [self_tank, *enemies]}
                return json.dumps(filtered, separators=(",", ":"), allow_nan=False) + "\n"
        return line

    class _TeamStdin:
        def readline(self, *args, **kwargs):
            return _transform_in(real_in.readline(*args, **kwargs))

        def __iter__(self):
            for line in real_in:
                yield _transform_in(line)

        def __getattr__(self, name):
            return getattr(real_in, name)

    class _TeamStdout:
        def __init__(self):
            self._buf = ""

        def write(self, data):
            if state["guard"] is None or state["last"] is None:
                return real_out.write(data)
            self._buf += data
            if "\n" not in self._buf:
                return len(data)
            lines = self._buf.split("\n")
            self._buf = lines.pop()
            for raw in lines:
                out_line = raw
                if raw.startswith("{") and '"action"' in raw:
                    try:
                        act = json.loads(raw)
                        if isinstance(act, dict) and act.get("type") == "action":
                            obs, self_tank, allies, enemies = state["last"]
                            safe = state["guard"].filter_action(obs, self_tank, allies, enemies, act)
                            out_line = json.dumps(safe, separators=(",", ":"), allow_nan=False)
                    except Exception:
                        pass
                real_out.write(out_line + "\n")
            return len(data)

        def flush(self):
            return real_out.flush()

        def __getattr__(self, name):
            return getattr(real_out, name)

    sys.stdin = _TeamStdin()
    sys.stdout = _TeamStdout()
