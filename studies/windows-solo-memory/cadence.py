"""Estimate trigger rates from successive public observations alone. No names."""
from records import *
from math import atan2,hypot,cos,sin
from collections import Counter,defaultdict

def sight(maze,pose,other):
    x,y,a=pose
    dx,dy=other['x']-x,other['y']-y
    gap=hypot(dx,dy)
    if gap>215 or gap<23:return
    off=base.angle_error(a,atan2(dy,dx))
    if abs(off)>.75 or not maze.clear(x,y,x+dx,y+dy,2):return
    return gap,off

def analyze(rec):
    init,frames,_=read(rec)
    main=init['self_id']
    p=base.Physics(init['arena'],init['rules'])
    opp=base.Opponents(p,main)
    history=defaultdict(lambda:[0,0])
    past={}
    stats=defaultdict(Counter)
    # Every two physical steps. Results count visible launches only and will
    # understate immediately absorbed rounds at very short range.
    for tick in range(0,len(frames),2):
        obs=frames[tick]
        me=tank(obs,main)
        for enemy in opp.observe(obs):
            k=enemy.seat
            tr=enemy.track
            pair=history[k]
            seen=int(tr.last_shot==tick-1)
            if k in past:
                relevant,group=past.pop(k)
                if relevant:
                    stats[group]['launch']+=seen
                    stats[group]['seen']+=1
                pair[0]=.984*pair[0]+seen
                pair[1]=.984*pair[1]+1
            if not tr.ammo or tr.guiding or tr.item:continue
            own=sight(p.maze,tr.pose,me)
            if not own and not any(sight(p.maze,tr.pose,v) for v in obs['tanks'] if v['id'] not in (k,main)):continue
            group=None
            if own:
                gap,off=own
                delta=tick-tr.last_shot
                band=0 if abs(off)<0.16 else 1 if abs(off)<.35 else 2
                recent=0 if delta<=1 else 1 if delta<=5 else 2 if delta<=13 else 3
                rate=(pair[0]+1.2)/(pair[1]+6)
                level=0 if rate<.12 else 1 if rate<.25 else 2 if rate<.4 else 3
                group=band,recent,level,int(off*tr.turn>0),int(gap<100)
            past[k]=bool(own),group
    return stats

def report(part):
    data=defaultdict(Counter)
    for r in map(analyze,subjects(part)):
        for k,v in r.items():data[k].update(v)
    out=[]
    for k in sorted(data):out.append([*k,data[k]['seen'],data[k]['launch']])
    (root/('cadence-'+part+'.json')).write_text(json.dumps(out)+'\n',encoding='utf8')
    for index in (1,2,3,4):
        rates=defaultdict(Counter)
        for k,v in data.items():rates[k[0],k[index]].update(v)
        for band in range(3):
            def rate(v):return (v['seen'],round(v['launch']/max(1,v['seen']),3))
            print(part,index,band,*(rate(rates[band,i]) for i in range(2 if index>2 else 4)),flush=True)
if __name__=='__main__':
    for part in sys.argv[1:]:report(part)
