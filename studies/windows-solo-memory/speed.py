"""Pure per-arena geometry caches and a conservative one-tick rejection test."""
from builder import make

def changes(tag):
    keys={'memo':'ptr','tiles':'s','stream':'psrt','cull':'x','swift':'ptrx'}[tag]
    edits=[]
    def add(anchor,attr,n):
        edits.append((anchor,anchor+f'\n        self.{attr} = lru_cache(maxsize={n})(self.{attr})'))
    if keys!='x':
        line='from collections import deque'
        edits.append((line,line+'\nfrom functools import lru_cache'))
    if 's' in keys:add('        self.local = list(windows(48))','sweep',3072)
    if 'p' in keys:add('        self.medium = list(windows(136))','clear',768)
    if 't' in keys:add('        self.maze = Maze(arena, self.radius)','step',2048)
    if 'r' in keys:add('        self.aim_laser = False','ray',128)
    if 'x' in keys:
        point='''            for step in range(block, end + 1):
                t0, t1 = max(leg.start, step - 1), min(leg.end, step)
                x, y, dx, dy = leg.segment(t0, t1)
                xx, yy = path[delay + step][:2]
'''
        test='''            # The actual leg can occupy only a subset of this tick. Skip a
            # disk outside the entire untrimmed segment's bounding rectangle.
            rx, ry = radius + abs(leg.vx) * 0.5 + EPS, radius + abs(leg.vy) * 0.5 + EPS
            for step in range(block, end + 1):
                xx, yy, _ = path[delay + step]
                offset = step - 0.5 - leg.start
                if abs(xx-leg.x-offset*leg.vx) > rx or abs(yy-leg.y-offset*leg.vy) > ry:
                    continue
                t0, t1 = max(leg.start, step - 1), min(leg.end, step)
                x, y, dx, dy = leg.segment(t0, t1)
'''
        edits.append((point,test))
    return edits

if __name__=='__main__':
    for tag in ('memo','tiles','stream','cull','swift'):make(tag,changes(tag))
