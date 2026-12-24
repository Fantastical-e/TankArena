"""Profile and compare our own controllers on recorded public observations offline.

Disable the soft cutoff only for equivalence tests. The generated controller
keeps the actual per-decision budgets in all matches.
"""
from records import *
from importlib import import_module
from hashlib import sha256
import csv,time,cProfile,pstats

def starts(part,count):
    items=[]
    for rec in subjects(part):
        init,frames,_=read(rec)
        if len(frames)<480:continue
        items.append((rec,init,frames))
        if len(items)>=count:break
    return items

def actions(mod,init,frames,stride=13):
    mod.perf_counter=lambda:0.0
    bot=mod.Strategy(init)
    data=[]
    due=0
    for i in range(0,len(frames),stride or 1):
        if i<due:continue
        now=time.perf_counter_ns()
        obs=frames[i]
        act=bot.decide(obs)
        if not stride:due=i+act['hold_ticks']
        dt=(time.perf_counter_ns()-now)*1e-6
        data.append((i,tuple(sorted(act.items())),dt))
    return data

def profile(part):
    inputs=starts(part,5)
    profiler=cProfile.Profile()
    profiler.enable()
    for r,init,frames in inputs:actions(base,init,frames,19)
    profiler.disable()
    stat=pstats.Stats(profiler).strip_dirs()
    stat.sort_stats('time').print_stats(15)
    stat.sort_stats('cumulative').print_stats(14)

def compare(part,first,second,n,count):
    modules=[base if v=='main' else import_module('solo_'+v) for v in (first,second)]
    recs=starts(part,count)
    out=[]
    for j,(r,init,frames) in enumerate(recs):
        ref={}
        for i in (j%2,1-j%2):
            data=actions(modules[i],init,frames,n)
            if ref and set(t for t,_,_ in data)!=set(ref):raise ValueError('response ticks differ')
            for tick,ctrl,ms in data:
                if tick in ref and ctrl!=ref[tick]:
                    raise ValueError((r['batch'],r['case_no'],tick,ctrl,ref[tick]))
                ref[tick]=ctrl
            elapsed=sorted(row[2] for row in data)
            out.append(dict(batch=r['batch'],case=r['case_no'],part=part,version=(first,second)[i],
                stride=n,n=len(data),milliseconds=round(sum(elapsed),3),p95=round(elapsed[int(.95*len(data))],3),
                p99=round(elapsed[int(.99*len(data))],3),peak=round(elapsed[-1],3),
                hash=sha256(str(sorted(ref.items())).encode()).hexdigest()))
    with (root/f'performance-{part}-{second}-{n}.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=out[0],lineterminator='\n')
        w.writeheader()
        w.writerows(out)
    for tag in (first,second):
        values=[r for r in out if r['version']==tag]
        decisions=sum(r['n'] for r in values)
        print(part,tag,'same controls',decisions,round(sum(r['milliseconds'] for r in values)/decisions,3),'ms maxp95',max(r['p95'] for r in values))

if __name__=='__main__':
    if len(sys.argv)==2:profile(sys.argv[1])
    else:compare(*sys.argv[1:4],int(sys.argv[4]),int(sys.argv[5]))
