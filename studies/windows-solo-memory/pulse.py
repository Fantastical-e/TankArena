"""Estimate short burst timing independently for each visible shooter."""
from builder import make

UPDATE='''
            if old is not None:
                track.cadence, track.repeats = old.cadence, old.repeats
                if old.last_shot != track.last_shot:
                    delta = track.last_shot - old.last_shot
                    if 2 <= delta <= 18 and 0 < tick-old.tick <= 3:
                        track.cadence += (delta - track.cadence) * (0.48 if track.repeats < 3 else 0.29)
                        track.repeats = min(8, track.repeats + 1)
                    elif delta > 90:
                        track.repeats = max(0, track.repeats - 1)
'''

METHOD='''
    def followup(self, pose, enemies, shield):
        """A possible second shot only affects scoring among survivable plans."""
        if shield > 12:
            return []
        p = self.p
        for enemy in enemies:
            tr = enemy.track
            age = tr.tick - tr.last_shot
            if not (1 <= age <= 16 and tr.ammo and not tr.item and not tr.guiding):
                continue
            gap = distance(pose, tr.pose)
            if not 35 < gap < 164:
                continue
            error = angle_error(tr.pose[2], bearing(tr.pose, pose))
            if abs(error) > 0.77 or not p.maze.clear(*tr.pose[:2], *pose[:2], p.bullet_radius):
                continue
            cadence = CADENCE
            release = 1 + min(6, max(0, round(cadence) - age))
            origin = enemy.branches[0].path[release]
            turn = max(-release, min(release, round(error / p.turn_step)))
            angle = tr.pose[2] + turn * p.turn_step
            muzzle = p.muzzle((*origin[:2],angle),p.bullet_radius)
            if muzzle is None:
                continue
            x,y = muzzle
            dx,dy = p.bullet_step*cos(angle),p.bullet_step*sin(angle)
            n = DODGE_TICKS + 1 - release
            wall = p.maze.sweep(x,y,dx*n,dy*n,p.bullet_radius)
            limit = wall.fraction*n if wall else n
            out = []
            for i in range(ceil(limit)):
                width = min(1.,limit-i)
                step = release+i
                reach = step*p.speed[1]+32
                if step>shield and abs(x-pose[0])<=reach and abs(y-pose[1])<=reach:
                    out.append((step,x,y,dx*width,dy*width))
                x,y=x+dx,y+dy
            return out
        return []
'''

SCORE='''
            if followup:
                margin = 25.0 ** 2
                for step,x,y,dx,dy in followup:
                    xx,yy,_ = path[step]
                    if abs(xx-x)<32 and abs(yy-y)<32:
                        margin = min(margin,unit_clearance(x,y,dx,dy,xx,yy))
                value -= 1.82 * (25 - margin**0.5)
'''
def edits(name):
    cadence={'wake':'5.0','pulse':'tr.cadence if tr.repeats else 5.0'}[name]
    plan='    def plan(self, pose, route, aim, hazards, enemies, shield, deadline):'
    ranked='        lanes = self.lanes(pose, enemies)'
    order='            if len(nearby) > 1:'
    s='            seen[seat] = track'
    anchor='    anchored_at: int = 0'
    return [(anchor,anchor+'\n    cadence: float = 5.0\n    repeats: int = 0'),
        (s,UPDATE.strip('\n')+'\n'+s),
        (plan,METHOD.strip('\n').replace('CADENCE',cadence)+'\n\n'+plan),
        (ranked,ranked+'\n        followup = self.followup(pose, enemies, shield)'),
        (order,SCORE.strip('\n')+'\n'+order)]

if __name__=='__main__':
    for name in ('pulse','wake'):make(name,edits(name))
