"""One public decision stream per local clip, count distinct rounds, not just ticks."""
import csv, json, gzip, sys, time, importlib
from collections import Counter
from contacts import root, cache, scene_key, tank, subject, base
from escape import windows, warm

class Probe:
    """Hook the candidate in this process only. The deployed bot has no instrumentation."""
    def __init__(self,bot):
        self.bot=bot
        self.c=Counter()
        self.times=[]
        self.samples=[]
        drive=bot.driving
        if not hasattr(drive,'preempt'): return
        rays=drive.next_shots
        def collect(*a):
            for r in rays(*a):
                self.ray=True
                yield r
        drive.next_shots=collect
        before=drive.preempt
        def compare(*a):
            self.c['eligible']+=1
            self.baseline=a[0][0].control
            t=time.perf_counter_ns()
            pick=before(*a)
            self.times.append(round((time.perf_counter_ns()-t)/1e6,4))
            if self.ray: self.c['trigger']+=1
            if pick.control!=self.baseline:
                self.c['reorder']+=1
            return pick
        drive.preempt=compare

    def decide(self,obs):
        self.baseline=None
        self.ray=False
        output=self.bot.decide(obs)
        self.c['decisions']+=1
        if self.baseline is not None and self.baseline!=(output['move'],output['turn']):
            self.c['changed']+=1
            self.samples.append((obs['tick'],self.baseline,(output['move'],output['turn'])))
        return output

def save(path,rows):
    with path.open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for row in rows for k in row)),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)

def run(name):
    mod=importlib.import_module('solo_'+name)
    rows=[]
    timings=[]
    for r,w in windows():
        bot=mod.Strategy(w['init'])
        meter=Probe(bot)
        start=r['fire']-24
        warm(bot,w['window'],start)
        due=start
        for obs in w['window']:
            if obs['tick']<due or obs['tick']>r['fire']: continue
            a=meter.decide(obs)
            due=obs['tick']+a['hold_ticks']
        timings.extend(meter.times)
        row={k:r[k] for k in ('batch','case_no','series_id','side','fire','tick','alive','straight_miss')}
        row.update(meter.c)
        row['ticks']=' '.join(str(t) for t,_,_ in meter.samples)
        rows.append(row)
        if subject(r): print(r['case_no'],r['tick'],meter.c,meter.samples[:3],flush=True)
    save(root/('probe-'+name+'.csv'),rows)
    for group in ('loss','kill','all'):
        records=[r for r in rows if group=='all' or r['side']==group]
        print(group,len(records),'windows',
              {k:len({r['series_id'] for r in records if r.get(k,0)}) for k in ('decisions','eligible','trigger','reorder','changed')})
    times=sorted(timings)
    if times:
        print('cost ms mean,p95,max',round(sum(times)/len(times),4),times[int(len(times)*.95)],times[-1])
if __name__=='__main__':
    for name in sys.argv[1:]: run(name)
