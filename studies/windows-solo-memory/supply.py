"""Generate one public-observation positioning policy with two lead times."""
from builder import make

FIELDS = '''
        self.last_box = 0
        self.pick_position = None
        self.reconsider = 0
'''

METHOD = '''
    def prepare_box(self, pose, enemies, tick):
        """Choose an accessible exit using current positions. No knowledge of the drop."""
        p, maze = self.p, self.maze
        if self.pick_position is None or tick >= self.reconsider:
            cutoff = perf_counter() + 0.00255
            self.reconsider = tick + 21
            ours = maze.cell(*pose[:2])
            home = maze.distances[ours]
            reach = max(0, self.last_box + p.box_interval - tick)
            radius = max(1, min(5, round(reach / 29)))
            them = [(e.pose, maze.distances[maze.cell(*e.pose[:2])]) for e in enemies]
            sites = []
            size = maze.size
            for i, (x, y) in enumerate(maze.centers):
                if len(maze.links[i]) < 2:
                    continue
                if any((o[0] - x)**2 + (o[1] - y)**2 < size*size for o,d in them):
                    continue
                ranks = sorted(d[i] for _,d in them)
                sites.append((i, ranks[0], ranks[1] if len(ranks)>1 else 1000, ranks[-1]))
            # Adjacent cells can have very different proportions of tied shortest paths.
            candidates = [(n,i) for i,n in enumerate(home) if i==ours
                          or n<=radius and len(maze.links[i])>1 and all(d[i]>=2 for o,d in them)]
            candidates.sort()
            best, quality = pose[:2], -float("inf")
            for steps, cell in candidates:
                if perf_counter() >= cutoff or not maze.links[cell]:
                    break
                dist = maze.distances[cell]
                pool = []
                for i,a,b,c in sites:
                    d = dist[i]
                    if not d:
                        continue
                    low = min(d,a)
                    gap = a - d if d <= a else min(b, d) - a
                    cost = 60 * gap + 40 * (low <= 1) + 9 * (max(d,c)-low)
                    pool.append((cost,i,a-d))
                if not pool:
                    continue
                pool.sort()
                floor = pool[0][0] + 30
                span = min(len(pool),max(4,len(pool)//5))
                while span<len(pool) and pool[span][0]<=floor:
                    span+=1
                # For each exit, count paths it would shorten, discounting distant
                # sites where turns and enemy fire matter more than the first step.
                exits = maze.links[cell]
                scores = [0.0] * len(exits)
                value = 0.0
                for _,i,lead in pool[:span]:
                    d = dist[i]
                    strength = 1 / (1 + 0.065 * max(0, d-3))
                    if lead>=2:
                        value += 0.94 * strength
                        continue
                    if lead<-1:
                        continue
                    value += (0.72 if lead>0 else 0.26 if not lead else 0.06) * strength
                    edge = (0.45 if not lead else 0.15) * strength
                    for j,exit_cell in enumerate(exits):
                        if maze.distances[exit_cell][i] < d:
                            scores[j] += edge
                j = max(range(len(exits)),key=scores.__getitem__)
                x,y = maze.centers[cell]
                u,v = maze.centers[exits[j]]
                position = x+0.39*(u-x), y+0.39*(v-y)
                cost = 0.009*steps + 0.0026*self.danger(position,enemies)
                if self.pick_position and distance(position,self.pick_position)<8:
                    cost -= 0.035
                if any(distance(position,o)<156 for o,d in them):
                    cost += 0.16
                merit = (value + scores[j]) / span - cost
                if merit > quality:
                    best, quality = position, merit
            self.pick_position = best
        dest = self.waypoint(pose, self.pick_position, enemies, race=True)
        return Route(dest, "prepare", 1.22)
'''

TRIGGER='''
        if obs["boxes"]:
            self.last_box = tick - self.p.box_life + obs["boxes"][0]["life_ticks"]
            self.pick_position = None
        elif (not direct and not shield and not me["item"] and not obs["guided_projectile"]
              and not obs["burst_projectile"] and self.p.box_interval-LEAD <= tick - self.last_box <= self.p.box_latest
              and all(e.track.item not in ("guided","laser","burst")
                      and distance(pose,e.pose)>170 for e in enemies)):
            return self.prepare_box(pose,enemies,tick)
'''
def edits(name):
    horizon={'caddy':115,'reserve':250}[name]
    base='        self.magazine = bullet["magazine_size"]'
    nav='        self.anchor = None\n        self.flank = None'
    shield='        shield = me["shield_ticks"] > 16 or me["item"] == "shield"'
    plan='    def plan(self, pose, me, enemies, obs):'
    return [(base,base+'''
        self.box_interval = items["box_interval_ticks"]
        self.box_latest = items["box_interval_max_ticks"]
        self.box_life = items["box_life_ticks"]'''),
        (nav,nav+FIELDS.rstrip()),(plan,METHOD.strip('\n')+'\n\n'+plan),
        (shield,shield+TRIGGER.replace('LEAD',str(horizon)).rstrip())]
if __name__=='__main__':
    for v in ('caddy','reserve'):make(v,edits(v))
