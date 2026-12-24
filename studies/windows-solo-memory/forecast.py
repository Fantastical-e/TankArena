"""Out-of-sample position and probability scoring. Future frames are scoring targets only."""
from records import *
from importlib import import_module
import os,time,csv
from collections import Counter
from math import hypot

def point(t):
    return t['x'],t['y'],t['angle']

def energy(trials,target):
    # E |X-y| - 0.5 E |X-X'|, lower is better.
    return (sum(w*base.distance(x,target) for x,w in trials)
           -sum(w*q*base.distance(x,z) for i,(x,w) in enumerate(trials) for z,q in trials[:i]))

def write_csv(name,rows):
    with (root/(name+'.csv')).open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for row in rows for k in row)),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)

def work(args):
    rec,labels=args
    init,frames,ev=read(rec)
    seat=init['self_id']
    objs={key:(base if key=='main' else import_module('solo_'+key)).Strategy(init) for key in labels}
    byid=[{v['id']:v for v in obs['tanks']} for obs in frames]
    result={k:Counter() for k in labels}
    for tick in range(0,len(frames)-8,2):
        obs=frames[tick]
        alive=byid[tick]
        me=alive[seat]
        target=min((v for s,v in alive.items() if s!=seat),key=lambda q:dist(q,me),default=None)
        if target is None:break
        ts=target['id']
        gap=dist(target,me)
        use=tick%6==0 and 36<gap<211 and objs[labels[0]].p.maze.clear(me['x'],me['y'],target['x'],target['y'],2)
        for key,obj in objs.items():
            opp=obj.opponents
            started=time.perf_counter_ns()
            enemies=opp.observe(obs)
            totals=result[key]
            totals['cost']+=time.perf_counter_ns()-started
            totals['steps']+=1
            if not use:continue
            enemy=next(e for e in enemies if e.seat==ts)
            opp.predict([enemy],ts,math.inf)
            branches=enemy.branches
            for n in (8,16,24):
                if tick+n>=len(frames) or ts not in byid[tick+n]: continue
                truth=point(byid[tick+n][ts])
                points=[(b.path[n],b.weight) for b in branches]
                totals['n'+str(n)]+=1
                lead=getattr(enemy,'sight',None)
                totals['lead'+str(n)]+=base.distance(lead[n] if lead else points[0][0],truth)
                totals['energy'+str(n)]+=energy(points,truth)
                # Compare on the same bearings relative to the observed line of sight.
                if abs((gap-19)/6-n)>5:continue
                dx,dy=(target['x']-me['x'])/gap,(target['y']-me['y'])/gap
                def across(pos):return dx*(pos[1]-me['y'])-dy*(pos[0]-me['x'])
                ys=[(across(v),w) for v,w in points]
                actual=across(truth)
                for offset in (-32,-16,0,16,32):
                    predicted=sum(w for y,w in ys if abs(y-offset)<=16)
                    totals['rays']+=1
                    totals['brier']+=(predicted-int(abs(actual-offset)<=16))**2
    return [dict(batch=rec['batch'],case=rec['case_no'],version=k,**v) for k,v in result.items()]

def report(data,labels):
    for key in labels:
        totals=Counter()
        for row in data:
            if row['version']==key:totals.update({k:v for k,v in row.items() if type(v) in (float,int)})
        print(key,'n',totals['n16'],'lead/energy',
              *[(round(totals['lead'+n]/totals['n'+n],2),round(totals['energy'+n]/totals['n'+n],2)) for n in ('8','16','24')],
              'brier',round(totals['brier']/totals['rays'],5),'observe_us',round(totals['cost']/totals['steps']/1000,1),flush=True)
if __name__=='__main__':
    labels=sys.argv[2:] or ['main','prior','echo']
    part=sys.argv[1]
    data=list(itertools.chain.from_iterable(maps(work,((r,labels) for r in subjects(part)),n=int(os.environ.get("TA_FORECAST_WORKERS",1)))))
    report(data,labels)
    write_csv('positions-'+part+'-'+labels[-1],data)
