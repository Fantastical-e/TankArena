"""Opponent-dependent turn-in risk. No access to identities or files in a match."""
from builder import make

fields = '''
    offered: float = 0.0
    launched: float = 0.0
    window: bool = False
'''
observe = '''
            # Count only previously seen, unobstructed opportunities. A hidden
            # instant hit can go uncounted, so keep the existing gun lane too.
            if old is not None:
                track.offered, track.launched = old.offered, old.launched
                elapsed = tick - old.tick
                if old.window and 1 <= elapsed <= 3:
                    decay = 1.0 - 0.008 * elapsed
                    track.offered = decay * track.offered + elapsed
                    track.launched = decay * track.launched + int(track.last_shot != old.last_shot)
            if track.ammo and not track.guiding and not track.item:
                x, y, a = pose
                for other in obs["tanks"]:
                    if other["id"] == seat:
                        continue
                    dx, dy = other["x"] - x, other["y"] - y
                    if (23**2 < dx*dx + dy*dy < 215**2
                            and abs(angle_error(a, atan2(dy, dx))) < 0.75
                            and p.maze.clear(x, y, other["x"], other["y"], p.bullet_radius)):
                        track.window = True
                        break
'''
lanes = '''
            # A gun turning toward us often fires before it reaches the current
            # bearing. Penalize crossing its next lane, not a hypothetical hit.
            tr = enemy.track
            if tr.turn and tr.ammo and not tr.item and tr.window:
                offset = tr.turn * angle_error(shooter[2], bearing(shooter, pose))
                if (0.08 < offset < 0.70 and distance(shooter, pose) < 183
                        and self.p.maze.clear(*shooter[:2], *pose[:2], self.p.bullet_radius)):
                    ticks = min(3, max(1, round(offset / self.p.turn_step)))
                    a = shooter[2] + tr.turn * ticks * self.p.turn_step
                    start = self.p.muzzle((*shooter[:2], a), self.p.bullet_radius)
                    if start is not None:
                        dx, dy = 178 * cos(a), 178 * sin(a)
                        hit = self.p.maze.sweep(*start, dx, dy, self.p.bullet_radius)
                        span = hit.fraction if hit else 1.0
                        rate = (tr.launched + 1.2) / (tr.offered + 18)
                        certainty = min(1.08, max(0.24, 9 * rate))
                        lanes.append((*start, dx * span, dy * span, weight * certainty))
'''
drive = '            lanes.append((*start, dx * span, dy * span, weight))'
def edits(name):
    rules=[
        ('    anchored_at: int = 0', '    anchored_at: int = 0'+fields.rstrip()),
        ('            seen[seat] = track',observe.strip('\n')+'\n            seen[seat] = track')]
    if name=='tempo':
        return rules+[(drive,drive+lanes.rstrip())]
    if name=='temper':
        # Adjust weight of the original lane only when the opponent has a reliable history.
        return rules+[(drive,'''            tr = enemy.track
            if tr.offered >= 22 and tr.ammo and not tr.item:
                rate = (tr.launched + 1.2) / (tr.offered + 18)
                weight *= min(1.4, max(0.68, 0.5 + 8 * rate))
''' +drive)]
    raise KeyError(name)
if __name__=='__main__':
    for kind in ('tempo','temper'):make(kind,edits(kind))
