"""Solo-only candidates for the second Windows session. Use on 184f799."""
from pathlib import Path
from hashlib import sha256

root=Path(__file__).resolve().parent
base=Path('bots/bot_chatgpt.py').read_bytes()
assert sha256(base).hexdigest().startswith('32bf1201')
def build(name, edits, source=base):
    for old,new in edits:
        if source.count(old.encode())!=1:
            raise ValueError(old[:70])
        source=source.replace(old.encode(),new.encode())
    path=root/('solo_'+name+'.py')
    compile(source,str(path),'exec')
    if path.exists() and path.read_bytes()!=source:
        raise ValueError('candidate already exists with a different hash: '+name)
    if not path.exists():
        path.write_bytes(source)
    print(name,sha256(source).hexdigest()[:8])
    return source

route='''    def box_bend(self, pose, target, enemies):
        """Shorten the path through turns, testing each shortcut at vehicle radius."""
        maze, radius = self.maze, self.p.radius
        if maze.clear(*pose[:2], *target, radius):
            return target
        cell = maze.cell(*pose[:2])
        steps = maze.distances[maze.cell(*target)]
        node, approach = cell, None
        pivots = []
        offset = 0.5 * maze.size - radius - 5
        for _ in range(min(steps[node], 10)):
            choices = [n for n in maze.links[node] if steps[n] < steps[node]]
            if not choices:
                break
            if len(choices) == 1:
                nxt = choices[0]
            else:
                def cost(n):
                    point = maze.centers[n]
                    return (distance(pose, point) + 0.35 * distance(point, target)
                            + 14 * turn_to_drive(pose[2], bearing(pose, point))
                            + self.danger(point, enemies))
                nxt = min(choices, key=cost)
            x, y = maze.centers[node]
            a, b = maze.centers[nxt]
            direction = (a - x) / maze.size, (b - y) / maze.size
            if approach and direction != approach:
                pivots.append((x + offset * (direction[0] - approach[0]),
                               y + offset * (direction[1] - approach[1])))
                if len(pivots) == 3:
                    break
            node, approach = nxt, direction
        pivots.append(maze.centers[node])
        for i in range(len(pivots) - 1, -1, -1):
            point = pivots[i]
            if not maze.clear(*pose[:2], *point, radius + 0.1):
                continue
            if i + 1 < len(pivots):
                other = pivots[i + 1]
                for fraction in (0.75, 0.5, 0.25, 0.125):
                    beyond = (point[0] + fraction * (other[0] - point[0]),
                              point[1] + fraction * (other[1] - point[1]))
                    if maze.clear(*pose[:2], *beyond, radius + 0.1):
                        return beyond
            return point
        return self.waypoint(pose, target, enemies, race=True)

'''
marker='    def arrival(self, pose, target):'
boxpath='self.waypoint(pose, target, enemies, race=True), "box"'
bend=build('bend',[(marker,route+marker),(boxpath,'self.box_bend(pose, target, enemies), "box"')])

# When the target is already lined up, leaning into the shot narrows its dodge window.
# A gun that has to turn further than its opponent instead opens the range.
mark='''            if risk.contacts:
                value -= min(28, 40 - risk.contacts[0][0])'''
initiative='''                # Reward closing only if our barrel can bear before the other one.
                lead = min(1.4, exposure) - min(1.4, swing)
                advance = distance(pose, rival) - distance(middle, rival)
                value += min(1.1, max(-1.15, 2.25 * lead - 0.25)) * advance
'''
angle=build('angle',[(mark,initiative+mark)])
mark='''            if enemy.track.item == "burst" and not shield:
                spacing = max(spacing, 158)'''
refill='''            # Preserve an exit when we cannot trade a second shot.
            if (not shield and not me["item"] and me["ammo"] <= 2
                    and me["regen_ticks"] > 9 and enemy.track.ammo and not enemy.track.guiding):
                spacing = max(spacing, 185 if me["ammo"] <= 1 else 154)
'''
keep=build('keep',[(mark,refill+mark)])
# With multiple opponents in view do not reduce our distance just for a flanking shot.
mark='''            if len(enemies) > 1 and not shield and not vulnerable:
                spacing = 215 if exposed else 148'''
standoff='''            if not shield and not vulnerable and enemy.track.ammo and not enemy.track.guiding:
                spacing = 177 if exposed else 112
'''
reach=build('reach',[(mark,standoff+mark)])
# Anticipate an opponent's next trigger pull. Do not mark hypothetical fire as
# a collision. Paths that survive real projectiles still rank first.
gunmark='''        def evaluate(control, path, max_hold=REACTION):'''
guns='''        threats = []
        if shield < 10:
            for enemy in enemies:
                tr = enemy.track
                if tr.guiding or not tr.ammo or tr.item or tr.tick - tr.last_shot < 2:
                    continue
                gap = distance(pose, tr.pose)
                if gap > 190 or gap < 21:
                    continue
                heading = tr.pose[2]
                if abs(angle_error(heading, bearing(tr.pose, pose))) > 0.82:
                    continue
                if not p.maze.clear(*tr.pose[:2], *pose[:2], p.bullet_radius):
                    continue
                eta = max(1, round((gap - p.muzzle_offset) / p.bullet_step))
                threats.append((*tr.pose[:2], cos(heading), sin(heading), eta))

'''
guard='''            for x, y, ux, uy, eta in threats:
                # One turn of barrel travel, plus the direct shot's contact radius.
                dx, dy = path[eta][0] - x, path[eta][1] - y
                along = dx * ux + dy * uy
                step = min(horizon, max(1, round((along - p.muzzle_offset) / p.bullet_step)))
                dx, dy = path[step][0] - x, path[step][1] - y
                along = dx * ux + dy * uy
                if along > 12:
                    clearance = abs(dx * uy - dy * ux) - along * p.turn_step
                    value -= max(0, p.radius + p.bullet_radius + 4 - clearance) * max(0.3, 1.8 - step * 0.06)
'''
parry=build('parry',[(gunmark,guns+gunmark),('            if risk.contacts:\n                value -= min(28, 40 - risk.contacts[0][0])',guard+'            if risk.contacts:\n                value -= min(28, 40 - risk.contacts[0][0])')])
