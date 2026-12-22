"""Rebuild this study's single-file strategies byte for byte from the pinned base."""
from pathlib import Path
from hashlib import sha256
import sys

root=Path(__file__).resolve().parent
fingerprints={'solo':'32bf12012c5b6f15be6e14484850b1a34e8daf94352559c6aba1fe79bbf279cf',
              'team':'e9fd2ad56812a0cf1cff2113926c8ab64ca94b53fd0531ce3ee813bb27b59b2f'}

def build(name,edits,mode='solo'):
    source=Path('bots/' + ('team/' if mode=='team' else '')+'bot_chatgpt.py').read_bytes()
    if sha256(source).hexdigest()!=fingerprints[mode]: raise ValueError('unexpected '+mode+' baseline')
    for key,value in edits:
        if source.count(key.encode())!=1:
            raise ValueError(key[:68])
        source=source.replace(key.encode(),value.encode())
    path=root/(mode+'_'+name+'.py')
    compile(source,str(path),'exec')
    if path.exists() and path.read_bytes()!=source:
        raise ValueError('never overwrite a frozen file: '+str(path))
    if not path.exists():
        path.write_bytes(source)
    print(path.name,sha256(source).hexdigest()[:8])
    return source

drive='    def plan(self, pose, route, aim, hazards, enemies, shield, deadline):'
fire='        if fire and not burst:\n'
turn='''    def next_shots(self, pose, enemies, deadline):
        """Direct shots from nearby guns after a short, reachable turn."""
        p = self.p
        for enemy in enemies:
            tr = enemy.track
            if tr.guiding or tr.item or (not tr.ammo and tr.regen_at - tr.tick > 5):
                continue
            gap = distance(pose, tr.pose)
            if not 23 < gap < 158:
                continue
            angle = angle_error(tr.pose[2], bearing(tr.pose, pose))
            if abs(angle) > 1.04 or not p.maze.clear(*tr.pose[:2], *pose[:2], p.bullet_radius):
                continue
            # One turn and one translation precede the trigger. A recent shot
            # needs a release first. Check a sustained turn out to five ticks.
            ready = max(1, tr.last_shot + 3 - tr.tick, tr.regen_at - tr.tick + 1 if not tr.ammo else 1)
            side = 1 if angle > 0 else -1
            for turn in (0, side, -side):
                if perf_counter() >= deadline:
                    return
                if turn == -side and abs(angle) > 0.48:
                    continue
                state = tr.pose
                for step in range(1, 6):
                    state = p.step(state, (tr.drive, turn), p.radius)
                    if step < ready or step not in (ready, 3, 5):
                        continue
                    if abs(angle_error(state[2], bearing(state, pose))) > 0.70:
                        continue
                    start = p.muzzle(state, p.bullet_radius)
                    if start:
                        vel = p.bullet_step * cos(state[2]), p.bullet_step * sin(state[2])
                        ray = next(p.legs(start, vel, 18 - step, p.bullet_radius, 0, 0), None)
                        if ray:
                            yield ray, step - 1
                    if not turn:
                        break

    def preempt(self, plans, enemies, gun, deadline):
        """Prefer an existing escape only if the current path loses a race to a shot."""
        best = plans[0]
        risk = best.exposure
        if risk.contacts or risk.first_likely or perf_counter() >= deadline:
            return best
        # Keep the original lane scores. Only compare paths that already clear
        # every real projectile, without giving up margin or soft protection.
        choices = [best]
        for plan in distinct_controls(plans):
            test = plan.exposure
            if (plan is best or test.contacts or test.first_likely or test.margin > risk.margin
                    or test.soft > risk.soft or plan.rank(0)[2] < best.rank(0)[2] - 42):
                continue
            choices.append(plan)
            if len(choices) == 3:
                break
        if len(choices) == 1:
            return best
        arrival = [float("inf")] * len(choices)
        radius = self.p.radius + self.p.bullet_radius
        for ray, delay in self.next_shots(best.path[0], enemies, deadline):
            if perf_counter() >= deadline:
                return best
            for i, plan in enumerate(choices):
                if delay < arrival[i]:
                    hit = gun.hit_time(ray, plan.path, radius + (1.0 if i else 0.0), delay)
                    arrival[i] = min(arrival[i], delay + hit)
        if arrival[0] <= 14 and perf_counter() < deadline:
            for i in range(1, len(choices)):
                if arrival[i] == float("inf"):
                    return choices[i]
        return best

'''
call='''        if (not fire and len(enemies) >= 2 and not me["shield_ticks"] and me["ammo"]
                and not kind and not guided and not burst and not hazards.incomplete):
            # The shot decision is final. Never cancel a countershot to avoid
            # speculative fire. Use only the unspent part of the driving budget.
            best = self.driving.preempt(plans, enemies, self.gunnery, start + DRIVE_TIME)
'''

def guard(code,invoke=call):
    return [(drive,code+drive),(fire,invoke+fire)]

variants={'turnexit':guard(turn)}

bend='''                    for u in (0.7, 0.45, 0.23):
                        bend = (best[0] + u * (point[0] - best[0]), best[1] + u * (point[1] - best[1]))
                        if maze.clear(*pose[:2], *bend, radius + 0.1):
                            return bend'''
portal='''                    # Try a point across the opening when the center line
                    # touches the nearer corner. Do not turn back to our own cell.
                    dx, dy = point[0] - best[0], point[1] - best[1]
                    cross = (pose[1] - best[1]) * dx - (pose[0] - best[0]) * dy
                    bias = -0.22 if cross > 0 else 0.22
                    for u, v in ((0.84, bias), (0.7, 0), (0.62, bias), (0.45, 0),
                                 (0.41, bias), (0.23, 0)):
                        bend = best[0] + u * dx - v * dy, best[1] + u * dy + v * dx
                        if maze.clear(*pose[:2], *bend, radius + 0.1):
                            return bend'''
mark='''            if gap > 8:
                value -= (5 if tactical else 12) * turn_to_drive(early[2], heading)'''
look='''                if gap > 27 and distance(middle, destination) > 12:
                    if not p.maze.clear(*middle[:2], *destination, p.radius):
                        value -= 24
'''
align='''            if route.purpose == "box" and gap > 18:
                # Estimate the remaining heading error at the end of our first
                # command. Reverse and forward are equally fast in this arena.
                angle = abs(angle_error(early[2], bearing(early, destination)))
                value -= 21 * min(angle, pi - angle)
            elif gap > 8:
                value -= (5 if tactical else 12) * turn_to_drive(early[2], heading)'''
variants.update(portal=[(bend,portal)],look=[(mark,look+mark)],align=[(mark,align)])

# Look and align were each faster than the baseline on the archived routes.
variants['arc']=[(mark,look+align)]
# At partly blocked gates retain the original target when visible; guard loss of
# line of sight before choosing the next turn. This is a separate route test.
variants['gate']=[(bend,portal),(mark,look+align)]
ll='        beams = self.laser_lines(enemies, pose, deadline)\n'
forecast='    def forecast(self, obs, pose, enemies, deadline):'
prelaser='''    def pickup_lines(self, box, pose, enemies, deadline):
        """An exposed crate can become a loaded laser on the very next observation."""
        p = self.p
        goal = box["x"], box["y"]
        reach = p.radius + p.box_radius
        ours = distance(pose, goal)
        best, rival = 10, None
        for enemy in enemies:
            tr = enemy.track
            gap = distance(tr.pose, goal)
            if (tr.guiding or tr.item or gap > reach + 9 * p.speed[1] or gap + 3 >= ours
                    or not tr.drive):
                continue
            # Project the drive to the edge of pickup range. The incoming
            # movement determines the starting line for future reflections.
            route = p.path(tr.pose, (tr.drive, tr.turn), 9, p.radius, (2, (tr.drive, 0)))
            for step in range(1, min(len(route), best)):
                if distance(route[step], goal) <= reach + 0.5:
                    best, rival = step, (enemy.seat, route[step])
                    break
        if not rival or best >= box["life_ticks"] or perf_counter() >= deadline:
            return []
        seat, origin = rival
        future = Enemy(seat, Track(origin, 0, 0, item="laser"))
        beams = self.laser_lines([future], pose, deadline)
        return [(step + best, x, y, dx, dy) for step, x, y, dx, dy in beams]

'''
beamcall='''        if (not beams and not incomplete and obs["boxes"] and obs["boxes"][0]["kind"] == "laser"
                and perf_counter() < deadline):
            beams = self.pickup_lines(obs["boxes"][0], pose, enemies,
                                      min(deadline, perf_counter() + 0.0025))
'''
variants['prelaser']=[(forecast,prelaser+forecast),(ll,ll+beamcall)]

stage_marker='''        self.anchor = None
        self.flank = None'''
stage_start='''        self.box_gap = physics.rate * 10
        self.box_life = physics.rate * 12
        self.last_drop = 0
        self.station = None
        self.review_at = 0
'''
stage_fn='''    def station_route(self, pose, enemies, tick):
        """Approach an open junction before a likely crate drop, never a predicted seed."""
        maze = self.maze
        if tick >= self.review_at or self.station is None:
            self.review_at = tick + 24
            center = maze.cell(*pose[:2])
            home = maze.distances[center]
            opponents = [maze.distances[maze.cell(*e.pose[:2])] for e in enemies]
            # Neutral sites tend to be similarly far from the two leading tanks.
            # A junction reaching many such sites leaves more exits when shots arrive.
            sites = []
            for loc, exits in enumerate(maze.links):
                if len(exits) < 2:
                    continue
                nearest = min(row[loc] for row in opponents)
                if 1 <= nearest <= 10:
                    sites.append((loc, nearest))
            options = [center]
            for i, d in enumerate(home):
                if 1 <= d <= 3 and len(maze.links[i]) >= 2 and min(o[i] for o in opponents) >= 2:
                    options.append(i)
            def score(node):
                own = maze.distances[node]
                reach = 0.0
                for i, other in sites:
                    delta = other - own[i]
                    if delta >= -1 and own[i] > 0:
                        reach += (0.18 if delta == -1 else 0.5 if not delta else 0.84) / (2 + other)
                danger = self.danger(maze.centers[node], enemies)
                return reach + 0.15 * len(maze.links[node]) - 0.14 * home[node] - 0.018 * danger
            self.station = maze.centers[max(options, key=score)]
        return Route(self.waypoint(pose, self.station, enemies), "stage", 0.84)

'''
navmark='    def plan(self, pose, me, enemies, obs):'
directmark='''        shield = me["shield_ticks"] > 16 or me["item"] == "shield"'''
station_call='''        if obs["boxes"]:
            b = obs["boxes"][0]
            self.last_drop = tick - self.box_life + b["life_ticks"]
            self.station = None
        elif (len(enemies) >= 2 and not direct and not shield and not me["item"]
              and not obs["guided_projectile"] and not obs["burst_projectile"]
              and self.box_gap - 115 <= tick - self.last_drop <= self.drop_latest
              and not any(e.track.item in ("guided", "burst", "laser")
                          or distance(pose, e.pose) < 170 for e in enemies)):
            return self.station_route(pose, enemies, tick)
'''
stage_start=stage_start.replace('physics.rate * 10','physics.box_interval').replace('physics.rate * 12','physics.box_life')+'        self.drop_latest = physics.box_latest\n'
interval='''        self.box_radius = items["box_radius"]'''
timers='''
        self.box_interval = items["box_interval_ticks"]
        self.box_latest = items["box_interval_max_ticks"]
        self.box_life = items["box_life_ticks"]'''
variants['station']=[(interval,interval+timers),(stage_marker,stage_marker+'\n'+stage_start.rstrip()),
                     (navmark,stage_fn+navmark),(directmark,directmark+'\n'+station_call.rstrip())]

reflex_method='''    def replies(self, pose, enemies, moves, deadline):
        """Count simple evasions of a direct shot after one reaction tick."""
        p = self.p
        if perf_counter() >= deadline:
            return None
        x, y, angle = pose
        target, cost = None, float("inf")
        for enemy in enemies:
            gap = distance(pose, enemy.pose)
            if gap > 215:
                continue
            error = angle_error(angle, bearing(pose, enemy.pose))
            if abs(error) > 0.55:
                continue
            value = gap * (1 + 1.6 * abs(sin(error)))
            if value < cost and p.maze.clear(x, y, *enemy.pose[:2], 0):
                target, cost = enemy, value
        if target is None:
            return None
        ray = self.ray(pose, False)
        if not ray:
            return None
        leg = ray[0]
        gap = distance(pose, target.pose)
        if gap > leg.end * p.bullet_step + p.muzzle_offset + 28:
            return None
        paths = moves.get(target.seat)
        if paths is None:
            t = target.track
            paths = []
            for m, s in ((-1, -1), (-1, 0), (-1, 1), (0, 0), (1, -1), (1, 0), (1, 1)):
                if perf_counter() >= deadline:
                    return None
                paths.append(p.path(target.pose, (t.drive, t.turn), SHOT_TICKS, p.radius,
                                    (1, (m, s))))
            moves[target.seat] = paths
        radius = p.radius + p.bullet_radius
        escape = sum(self.hit_time(leg, path, radius) == float("inf") for path in paths)
        return escape, gap

'''
reflex_hook='    def existing_coverage(self, obs, origin, enemies, deadline):'
score_hook='''            if benefit <= 0:
                continue
            risk = plan.exposure'''
react='''            if (not laser and not shield and gap <= 215 and benefit > 0
                    and (me["active_projectiles"] or me["ammo"] <= 4)):
                response = self.gunnery.replies(pose, enemies, replies, deadline)
                if response is not None:
                    escape, reach = response
                    # Preserve pressure, especially when our magazine is full.
                    if escape >= 3 and (reach >= 80 or rating.urgent < 0.52):
                        scale = 0.45 if me["ammo"] >= 6 else 1 if me["ammo"] <= 3 else 0.75
                        benefit -= min(32, (escape - 2) * 9) * scale
'''
pin='''            if not laser and gap <= 215 and benefit > -5:
                response = self.gunnery.replies(pose, enemies, replies, deadline)
                if response is not None:
                    escape, reach = response
                    if escape <= 1 and reach <= 139:
                        benefit += 24 if not escape else 11
                    elif (escape >= 4 and reach > 88 and me["active_projectiles"]
                          and me["ammo"] <= 5 and not shield):
                        benefit -= min(22, 7 * (escape - 3))
'''
def check_replies(tactic):
    return [(reflex_hook,reflex_method+reflex_hook),
            ('        coverage = {}','        replies = {}\n        coverage = {}'),
            (score_hook,tactic+score_hook)]
variants['trap']=check_replies(react)
variants['pin']=check_replies(pin)

edge_fn='''    def screen(self, pose, enemies):
        """In a free-for-all, leave one open exit and fight near cover."""
        maze = self.maze
        here = maze.cell(*pose[:2])
        rivals = [(e, maze.distances[maze.cell(*e.pose[:2])]) for e in enemies]
        nearest = min(steps[here] for _, steps in rivals)
        if nearest > 4:
            return None
        # Do not pull out of a point-blank counterattack, an exposed empty
        # magazine or an undefended missile operator.
        for e, steps in rivals:
            gap = distance(pose, e.pose)
            if gap < 106 or (gap < 195 and not e.shield
                             and (e.track.guiding or not e.track.ammo)):
                return None
        best, score = None, -float("inf")
        for node in (here, *maze.links[here]):
            point = maze.centers[node]
            if node != here and not maze.clear(*pose[:2], *point, self.p.radius):
                continue
            links = maze.links[node]
            exits = sum(len(maze.links[i]) > 1 for i in links)
            depth = min(steps[node] for _, steps in rivals)
            value = -23 * abs(depth - 3) + 12 * min(exits, 3) - 56 * (len(links) <= 1)
            value -= distance(pose, point) * 0.12
            visible = 0
            for e, steps in rivals:
                gap = distance(e.pose, point)
                if gap > 325 or not maze.clear(*e.pose[:2], *point, self.p.bullet_radius):
                    continue
                visible += 1
                facing = abs(angle_error(e.pose[2], bearing(e.pose, point)))
                value -= max(0.0, 220 - gap) * 0.38 + 30 * max(0.0, 1.1 - facing)
                value -= 48 if e.shield or e.track.item == "laser" else 8
            value -= 75 * max(0, visible - 1)
            if value > score:
                best, score = point, value
        if best is not None:
            self.flank = None
            return Route(best, "cover", 1.18)
        return None

'''
edge_hook='''        exposed = abs(angle_error(target[2], bearing(target, pose))) < 0.92'''
edge_call='''        if (len(enemies) >= 2 and not shield and not obs["boxes"]
                and not me["item"] and not obs["burst_projectile"]
                and not obs["guided_projectile"] and obs["time_left_ticks"] > 900):
            screen = self.screen(pose, enemies)
            if screen is not None:
                return screen
'''
variants['edge']=[(navmark,edge_fn+navmark),(edge_hook,edge_call+edge_hook)]

hub_fn='''    def junction(self, pose, enemies, tick):
        """Wait for a pickup at well connected ground instead of pursuing behind walls."""
        maze = self.maze
        here = maze.cell(*pose[:2])
        if any(distance(pose, e.pose) < 145 or
               (distance(pose, e.pose) <= 305 and maze.clear(*pose[:2], *e.pose[:2], 0))
               for e in enemies):
            self.hub = None
            return None
        if self.hub is None or tick >= self.hub[1]:
            # Global path length favors short routes to a still unknown pickup.
            # Penalize a junction if all its exits immediately dead-end.
            if self.access is None:
                self.access = []
                for idx, links in enumerate(maze.links):
                    exits = sum(len(maze.links[i]) > 1 for i in links)
                    mean = sum(maze.distances[idx]) / len(maze.links)
                    self.access.append(mean - 0.72 * min(3, exits) + 4.5 * (exits < 2))
            rivals = [maze.distances[maze.cell(*e.pose[:2])] for e in enemies]
            best, score = here, float("inf")
            for i, d in enumerate(maze.distances[here]):
                if d > 6:
                    continue
                gap = min(steps[i] for steps in rivals)
                cost = self.access[i] + 0.43 * d + 2.6 * max(0, 3 - gap)
                if cost < score:
                    best, score = i, cost
            self.hub = best, tick + 40
        self.flank = None
        point = maze.centers[self.hub[0]]
        return Route(self.waypoint(pose, point, enemies), "fight", 1.2)

'''
hub_call='''        if (len(enemies) >= 2 and not shield and not obs["boxes"]
                and not me["item"] and not obs["burst_projectile"]
                and not obs["guided_projectile"] and obs["time_left_ticks"] > 900):
            wait = self.junction(pose, enemies, tick)
            if wait is not None:
                return wait
        else:
            self.hub = None
'''
variants['hub']=[(stage_marker,stage_marker+'\n        self.hub = self.access = None'),
                 (navmark,hub_fn+navmark),(edge_hook,hub_call+edge_hook)]

if __name__=='__main__':
    for arg in sys.argv[1:] or ['turnexit']:
        name,_,mode=arg.partition(':')
        build(name,variants[name],mode or 'solo')
