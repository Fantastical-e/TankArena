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

fuse_hook='''                        if gap > 43:
                            continue
                        space = distance((x, y), plan.path[min(step, DODGE_TICKS)])'''
fuse_filter='''                        if gap > 43:
                            continue
                        # Prefer approaches that survive a stop or a change in drive.
                        # Relax the test with age so the weapon cannot lock our gun.
                        if self.age < 120 and not shield:
                            support = 0.0
                            for alternative in enemy.branches:
                                q = alternative.path[step]
                                if hypot(q[0] - x, q[1] - y) <= 49:
                                    support += alternative.weight
                            gate = 42 - min(20, step * 0.43) + max(0, self.age - 48) * 0.31
                            if gap > gate or (step > 23 and support < 0.60 and self.age < 64):
                                continue
                        space = distance((x, y), plan.path[min(step, DODGE_TICKS)])'''
fuse_track='''        if kind == "burst":
            if self.burst_at is None:
                self.burst_at = tick
            self.burst.age = tick - self.burst_at
        else:
            self.burst_at = None
'''
fuse_init='''        self.burst = Burst(p, self.gunnery)'''
fuse_item='''        kind = me["item"]
        if enemies:'''
fuse_changes=[(fuse_init,fuse_init+'\n        self.burst_at = None'),
    (fuse_item,'        kind = me["item"]\n'+fuse_track+'        if enemies:'),
    ('        self.p, self.gun = p, gun\n','        self.p, self.gun = p, gun\n        self.age = 0\n'),
    (fuse_hook,fuse_filter)]
variants['window']=fuse_changes
spacing_hook='''            if me["item"] in ("laser", "burst"):
                spacing = 148'''
burst_spacing='''            if me["item"] == "laser":
                spacing = 148
            elif me["item"] == "burst":
                spacing = 112 if exposed else 98'''
aim_hook='''                aim = bearing(pose, target.pose)
            elif kind == "guided" and not guided and not burst:'''
cross_aim='''                # A short lead keeps the first line useful when the carrier
                # is crossing a corridor. Avoid leading into a wall.
                p = self.p
                steps = min(14, max(1, round((distance(pose, target.pose) - p.muzzle_offset) / p.burst_step * 0.49)))
                lead = target.branches[0].path[steps]
                if p.maze.clear(*pose[:2], *lead[:2], p.burst_radius):
                    aim = bearing(pose, lead)
                else:
                    aim = bearing(pose, target.pose)
            elif kind == "guided" and not guided and not burst:'''
variants['cross']=fuse_changes+[(spacing_hook,burst_spacing),(aim_hook,cross_aim)]

protect_hook='''            if reward > 14 and plan.rank(shield, reward) > choice[0]:
                choice = plan.rank(shield, reward), plan, True'''
protect_check='''            if reward > 14 and plan.rank(shield, reward) > choice[0]:
                if shield < 12 and any(distance(pose, e.pose) < 116 for e in enemies):
                    unsafe = False
                    for first in p.legs(muzzle, v, 12, p.burst_radius, 0, p.burst_bounces):
                        for opponent in enemies:
                            if distance(pose, opponent.pose) > 125:
                                continue
                            for branch in opponent.branches[:2]:
                                t = self.gun.hit_time(first, branch.path, p.radius + p.burst_radius)
                                if t == float("inf"):
                                    continue
                                when = impact_tick(t)
                                contact = (first.x + (t - first.start) * first.vx,
                                           first.y + (t - first.start) * first.vy)
                                if shield <= when and distance(contact, plan.path[when]) < 64:
                                    unsafe = True
                                    break
                            if unsafe:
                                break
                        if unsafe:
                            break
                    if unsafe:
                        continue
                choice = plan.rank(shield, reward), plan, True'''
release_hook='''        discard = own > 155 and shot["life_ticks"] < p.burst_life - 32'''
release_check=release_hook+'''
        # End a missed pass before the parent can expire in our corridor.
        # As with every manual detonation, the full fragment test below is mandatory.
        if 1 < shot["life_ticks"] <= 36 and own > 92 and nearest > 88:
            discard = True'''
variants['fuseguard']=variants['cross']+[(protect_hook,protect_check),(release_hook,release_check)]

mother_hook='''            if shot["owner_id"] != self.seat or shot["life_ticks"] < 44:
                for step in (4, 10, 18):'''
mother_escape='''            if shot["owner_id"] == self.seat and shot["life_ticks"] >= 44:
                # Do not follow the parent into its own near-field fragments.
                for step in (8, 16):
                    gap = hypot(path[step][0] - x - step * shot["vx"] / self.p.rate,
                                path[step][1] - y - step * shot["vy"] / self.p.rate)
                    soft += 0.54 * max(0, 104 - gap)
            else:
                for step in (4, 10, 18):'''
variants['backoff']=variants['cross']+[(mother_hook,mother_escape)]
recall_marker='''        # Let the parent close the gap while it still has a clear approach.'''
recall_pre='''        own = distance(point, best.path[0])
        returning = False
        if (shot["bounces"] and 1 < shot["life_ticks"] < 69
                and own > 136 and nearest > 88):
            dx, dy = best.path[0][0] - point[0], best.path[0][1] - point[1]
            returning = dx * shot["vx"] + dy * shot["vy"] > 0.46 * own * p.burst_step * p.rate
'''
variants['recall']=variants['backoff']+[
    (protect_hook,protect_check.replace('plan.path[when]) < 64','plan.path[when]) < 84')),
    (recall_marker,recall_pre+recall_marker),
    ('        if 55 < nearest < 300 and shot["life_ticks"] > 3:',
     '        if not returning and 55 < nearest < 300 and shot["life_ticks"] > 3:'),
    ('''        own = distance(point, best.path[0])
        # Allow one more''','''        # Allow one more'''),
    ('        if (nearest > 84 and own > 100 and shot["life_ticks"] > 38',
     '        if (not returning and nearest > 84 and own > 100 and shot["life_ticks"] > 38'),
    (release_hook,release_check.replace('discard = own > 155 and shot["life_ticks"] < p.burst_life - 32',
        'discard = returning or (own > 155 and shot["life_ticks"] < p.burst_life - 32)'))]

sight_fn='''    def sight(self, plans, me, enemy, deadline):
        """Set up the next shot while releasing the trigger or turning to aim."""
        best = plans[0]
        p = self.p
        origin, target = best.path[0], enemy.pose
        gap = distance(origin, target)
        if (gap > 132 or gap < 30 or enemy.shield > 12 or
                abs(angle_error(origin[2], bearing(origin, target))) > 0.78 or
                not p.maze.clear(*origin[:2], *target[:2], p.bullet_radius)):
            return best
        shield = me["shield_ticks"]
        radius = p.radius + p.bullet_radius
        if not best.rank(shield)[0] or perf_counter() >= deadline:
            return best
        # Keep the target's measured movement for two steps. After our
        # hypothetical next trigger pull it may stop, reverse or turn.
        tr = enemy.track
        paths = [p.path(target, (tr.drive, tr.turn), 30, p.radius, (2, c))
                 for c in ((0, 0), (-1, 0), (1, 0), (-1, -1), (1, 1), (-1, 1), (1, -1))]
        selected, score = best, best.rank(shield)
        near = paths[0][2]
        for plan in distinct_controls(plans):
            if perf_counter() >= deadline:
                break
            if plan.rank(shield) < best.rank(shield, -31):
                break
            if plan.exposure.margin > best.exposure.margin + 0.5:
                continue
            first = plan.path[1]
            aim = bearing(first, near)
            reward = 0.0
            for turn in (0, -1, 1):
                if perf_counter() >= deadline:
                    break
                q = p.step(first, (plan.control[0], turn), p.radius)
                if abs(angle_error(q[2], aim)) > 0.57:
                    continue
                start = p.muzzle(q, p.bullet_radius)
                if start is None:
                    continue
                vel = p.bullet_step * cos(q[2]), p.bullet_step * sin(q[2])
                leg = next(iter(p.legs(start, vel, 29, p.bullet_radius, 0, p.bullet_bounces)), None)
                if leg is None:
                    continue
                hits = sum(self.gunnery.hit_time(leg, path, radius, 1) < 21 for path in paths)
                reward = max(reward, (0, 0, 1, 3, 6, 12, 21, 31)[hits])
                if hits == 7:
                    break
            rank = plan.rank(shield, reward)
            if rank > score:
                selected, score = plan, rank
        if selected is not best:
            selected.max_hold = 1
        return selected

'''
sight_call='''        if (not fire and not guided and not burst and not kind and enemies
                and me["ammo"] and route.purpose not in ("box", "evade")
                and not hazards.guided and not hazards.bursts and not hazards.beams):
            best = self.sight(plans, me, enemies[0], min(deadline, perf_counter() + 0.003))
'''
decision_hook='    def decide(self, obs):'
variants['sight']=[(decision_hook,sight_fn+decision_hook),(fire,sight_call+fire)]
variants['lock']=variants['sight']+check_replies(pin)

front_fn='''    def station_route(self, pose, enemies, tick):
        """Wait near the exit serving the most evenly contested routes."""
        maze = self.maze
        center = maze.cell(*pose[:2])
        if tick >= self.review_at or self.station is None:
            cutoff = perf_counter() + 0.0028
            self.review_at = tick + 26
            home = maze.distances[center]
            rivals = [maze.distances[maze.cell(*e.pose[:2])] for e in enemies]
            sites = []
            for i, links in enumerate(maze.links):
                if len(links) < 2:
                    continue
                r = sorted(other[i] for other in rivals)
                if not r[0]:
                    continue
                sites.append((i, r[0], r[1] if len(r) > 1 else 1000, r[-1]))
            # Recalculate the public neutral-site ranking for each reachable
            # junction. Use a coarse estimate, not a future drop or a seed.
            candidates = sorted((d, node) for node, d in enumerate(home)
                                if node == center or d <= 3 and len(maze.links[node]) > 1
                                and min(o[node] for o in rivals) >= 2)
            best, quality = pose[:2], -float("inf")
            for travel, node in candidates:
                if perf_counter() >= cutoff:
                    break
                scores = []
                ours = maze.distances[node]
                for i, first, second, far in sites:
                    d = ours[i]
                    if not d:
                        continue
                    gap = first - d if d <= first else min(second, d) - first
                    low = min(d, first)
                    cost = 60 * gap + 40 * (low <= 1) + 9 * (max(far, d) - low)
                    scores.append((cost, i, first - d))
                if not scores:
                    continue
                scores.sort()
                bound = scores[0][0] + 30
                span = min(len(scores), max(4, len(scores) // 5))
                while span < len(scores) and scores[span][0] <= bound:
                    span += 1
                exits = {neighbor: 0.0 for neighbor in maze.links[node]}
                value = 0.0
                for _, i, margin in scores[:span]:
                    value += 0.95 if margin > 0 else 0.33 if margin == 0 else 0.05 if margin == -1 else 0
                    if abs(margin) > 1:
                        continue
                    for neighbor in exits:
                        if maze.distances[neighbor][i] < ours[i]:
                            exits[neighbor] += (0.4 if margin == 0 else 0.09) / (1 + 0.08 * ours[i])
                if not exits:
                    continue
                side = max(exits, key=exits.get)
                x, y = maze.centers[node]
                a, b = maze.centers[side]
                # Keep a buffer for braking before crossing into the next cell.
                point = (x + 0.35 * (a - x), y + 0.35 * (b - y))
                value = ((value + exits[side]) / span - 0.021 * travel
                         - 0.0018 * self.danger(point, enemies) + 0.006 * min(3, len(exits)))
                if value > quality:
                    best, quality = point, value
            self.station = best
        return Route(self.waypoint(pose, self.station, enemies), "stage", 1.21)

'''
front_call=station_call.replace('len(enemies) >= 2 and not direct','not direct')
variants['front']=[(interval,interval+timers),(stage_marker,stage_marker+'\n'+stage_start.rstrip()),
                   (navmark,front_fn+navmark),(directmark,directmark+'\n'+front_call.rstrip())]

salvo_method='''    def surviving_paths(self, obs, origin, enemy, deadline):
        """Find drive choices still open after our most recent ordinary shot."""
        tr, p = enemy.track, self.p
        if (tr.shield or tr.guiding or distance(origin, enemy.pose) > 150
                or perf_counter() >= deadline
                or not p.maze.clear(*origin[:2], *enemy.pose[:2], p.bullet_radius)):
            return None
        trials = Enemy(enemy.seat, tr)
        options = ((0, 0), (1, 0), (-1, 0), (1, -1), (-1, -1), (1, 1), (-1, 1))
        for m, s in sorted(options, key=lambda c: (c[0] != tr.drive, c[1] != tr.turn)):
            path = p.path(enemy.pose, (m, s), SHOT_TICKS + 8, p.radius, (10, (m, 0)))
            trials.branches.append(Hypothesis(1.0, path))
        covered = self.existing_coverage(obs, origin, [trials], deadline)
        if perf_counter() >= deadline:
            return None
        safe = [b for idx, b in enumerate(trials.branches)
                if covered.get((enemy.seat, idx), 99) > 23]
        if not safe or len(safe) == len(options):
            return None
        # Preserve a mixture of nominal movement and immediate evasions.
        lead = len(safe)
        for j, b in enumerate(safe):
            b.weight = 0.71 / lead + (0.09 if j == 0 else 0.0)
        safe.extend(Hypothesis(b.weight * 0.20, b.path) for b in enemy.branches)
        return safe

'''
salvo_predict='''            self.opponents.predict(enemies, self.target, start + PREDICT_TIME)'''
salvo_probe='''            if (kind is None and me["ammo"] and me["active_projectiles"]
                    and 0 < tick - self.last_fire <= 20 and not guided and not burst):
                escape = self.gunnery.surviving_paths(
                    obs, pose, target, min(start + AIM_TIME, perf_counter() + 0.0018))
                if escape:
                    target.branches = escape
                    self.gunnery.refresh_at = 0
'''
variants['salvo']=[(reflex_hook,salvo_method+reflex_hook),
                   (salvo_predict,salvo_predict+'\n'+salvo_probe.rstrip())]
salvo_rating='''            if (not laser and gap < 145 and len(enemies[0].branches) > 5
                    and 0 < obs["tick"] - self.last_fire < 15 and me["ammo"] >= 3
                    and rating.value > 0.27):
                benefit += min(16, 23 * rating.value)
'''
variants['spread']=variants['salvo']+[(score_hook,salvo_rating+score_hook)]

variants['bridge']=variants['salvo']+variants['front']

# Only the defender changes. Keep the steering and launch controller fixed.
steer_loop='''            for lead, weight in ((0, 0.55), (8, 0.45)):'''
steer_options='''            policies = ((0, 0.55), (8, 0.45))
            if distance(origin, path[0]) < 152:
                policies = ((0, 0.32), (8, 0.34), (16, 0.34))
            for lead, weight in policies:'''
steer_end='''        return 0, max(0, 88 - hypot(x - xx, y - yy)) + max(0, 38 - nearest) * 2'''
steer_safety='''        # Once the missile has gone past us it cannot turn back immediately.
        # A receding missile close to the hull can be safer than a nose-on one.
        dx, dy = xx - x, yy - y
        gap = hypot(dx, dy)
        toward = dx * cos(angle) + dy * sin(angle)
        if toward < -4 and gap < 60:
            return 0, max(0, 24 - nearest) * 2
        return 0, max(0, 88 - gap) + max(0, 40 - nearest) * 2.8'''
variants['slip']=[(steer_loop,steer_options),(steer_end,steer_safety)]

screen_hook='''            if distance(origin, path[0]) > 95:
                soft += max(0, 330 - distance(origin, escape)) * 0.55
                if self.p.maze.clear(*origin, *escape[:2], self.p.bullet_radius):
                    soft += 35'''
screen_gate='''            separation = distance(origin, path[0])
            if separation > 95:
                soft += max(0, 330 - distance(origin, escape)) * 0.55
                if self.p.maze.clear(*origin, *escape[:2], self.p.bullet_radius):
                    soft += 35
            # Count the future escape route, including a second bend. A wall
            # breaks sight but a corridor that ends just behind it can trap us.
            if 68 < separation < 245:
                maze = self.p.maze
                here = maze.cell(*path[0][:2])
                origin_cell = maze.cell(*origin)
                dist = maze.distances[origin_cell]
                end = path[26]
                node = maze.cell(*end[:2])
                if node != here:
                    if len(maze.links[node]) <= 1:
                        soft += 80
                    elif not any(dist[q] > dist[node] for q in maze.links[node] if q != here):
                        soft += 26
                if maze.clear(*origin, *end[:2], self.p.bullet_radius):
                    soft += 38
                if distance(path[9], end) < 10:
                    soft += 28'''
variants['bend']=[(screen_hook,screen_gate)]

# Constrain the shot adjustment to multi-vehicle encounters. After the last
# elimination, use the same branch generator as the reference controller.
crowd_probe=salvo_probe.replace('if (kind is None','if (len(enemies) > 1 and kind is None')
variants['crowd']=[variants['salvo'][0],(salvo_predict,salvo_predict+'\n'+crowd_probe.rstrip())]
variants['relay']=variants['crowd']+variants['front']

# Follow the inside of a traversable bend instead of travelling through
# every cell centre. Keep the earlier route whenever even the entrance is blocked.
width_line='''        width = arena["wall_width"]'''
inset=width_line+'''
        self.inset = radius + width * 0.5 + 3.0'''
route_shape='''    purpose: str
    priority: float = 1.0'''
route_more=route_shape+'''
    follow: Point | None = None'''
race_box='''    def box(self, pose, enemies, box, protected=False):'''
race_return='''            return Route(self.waypoint(pose, target, enemies, race=True), "box", 2.45)'''
race_logic='''    def racing_line(self, pose, target, enemies):
        """Cut consecutive corners only if the hull has clearance to the new point."""
        maze, radius = self.maze, self.p.radius
        start = pose[:2]
        if maze.clear(*start, *target, radius):
            return Route(target, "box", 2.45)
        goal = maze.cell(*target)
        dist = maze.distances[goal]
        cells = [maze.cell(*start)]
        for _ in range(min(8, dist[cells[0]])):
            node = cells[-1]
            exits = [i for i in maze.links[node] if dist[i] < dist[node]]
            if not exits:
                break
            if len(exits) > 1:
                def cost(n):
                    point = maze.centers[n]
                    return (distance(pose, point) + 0.35 * distance(point, target)
                            + 14 * turn_to_drive(pose[2], bearing(pose, point))
                            + self.danger(point, enemies))
                cells.append(min(exits, key=cost))
            else:
                cells.append(exits[0])
        # Each corridor has a walkable strip for the centre of the hull.
        # Their intersection is a safe point on the inside of a right-angle turn.
        corners = []
        fraction = max(0.0, 0.5 - maze.inset / maze.size)
        for a, b, c in zip(cells, cells[1:], cells[2:]):
            u, v = maze.centers[a]
            x, y = maze.centers[b]
            w, z = maze.centers[c]
            if u != w and v != z:
                corners.append((x + fraction * (u + w - 2*x), y + fraction * (v + z - 2*y)))
        corners.append(target if cells[-1] == goal else maze.centers[cells[-1]])
        for i in range(min(3, len(corners) - 1), -1, -1):
            point = corners[i]
            if distance(point, start) < 6 or not maze.clear(*start, *point, radius + 0.1):
                continue
            after = corners[i + 1] if i + 1 < len(corners) else None
            if after:
                # Pull the target forward to avoid braking short at a corner.
                dx, dy = after[0] - point[0], after[1] - point[1]
                for step in (0.55, 0.23, 0.09):
                    nxt = point[0] + step * dx, point[1] + step * dy
                    if maze.clear(*start, *nxt, radius + 0.1):
                        point = nxt
                        break
            return Route(point, "box", 2.45, after)
        return Route(self.waypoint(pose, target, enemies, race=True), "box", 2.45)

'''
variants['apex']=[(width_line,inset),(route_shape,route_more),(race_box,race_logic+race_box),
                  (race_return,'            return self.racing_line(pose, target, enemies)')]
line_cost='''            if route.purpose == "box" and route.follow and gap < 66:
                # Continue past a bend once the next strip comes into view.
                if p.maze.clear(*middle[:2], *route.follow, p.radius):
                    passed = distance(destination, route.follow) - distance(middle, route.follow)
                    value += min(42.0, 19.0 + 2.0 * passed)
                elif gap > 20 and distance(middle, destination) > 10:
                    if not p.maze.clear(*middle[:2], *destination, p.radius):
                        value -= 25
'''
variants['flow']=variants['apex']+[(mark,line_cost+align)]

if __name__=='__main__':
    for arg in sys.argv[1:] or ['turnexit']:
        name,_,mode=arg.partition(':')
        build(name,variants[name],mode or 'solo')
