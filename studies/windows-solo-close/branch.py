"""Compare short live branches of archived fights; other seats follow recorded controls.

This is a mechanism check only. It does not measure match win rates. Run
contacts.py first. Each scene starts 24 ticks before a close direct shot.
"""
import sys,csv,copy,importlib,math,time
from collections import defaultdict,Counter
from hashlib import sha256
from contacts import *
from probe import Probe, save
from tankarena.protocol import Action

def run(mod,g,streams,penalties,e,observed,arena,until):
    sim=copy.deepcopy(g)
    me=e['seat']
    bot=mod.Strategy(arena)
    bot.opponents=copy.deepcopy(observed)
    due=sim.tick
    meter=Probe(bot)
    deaths=kills=suicide=shots=counter=spent=0
    wall=0
    elapsed=[]
    while sim.tick<until and not sim.reason:
        tick=sim.tick
        inputs=actions(streams,tick)
        if not deaths:
            if tick>=due:
                obs=sim.snapshot(me)
                start=time.perf_counter_ns()
                output=meter.decide(obs)
                elapsed.append((time.perf_counter_ns()-start)/1e6)
                a=Action(**output)
                due=tick+a.hold_ticks
            inputs[me]=a
        for event in sim.step(inputs,penalties.get(tick)):
            if event['kind']=='shot' and event['seat']==me and event['projectile']=='bullet':
                shots+=1
            if event['kind']=='eliminated':
                ours=any(h['owner_id']==me for h in event['hits'])
                if event['seat']==me:
                    deaths=1
                    suicide=int(ours)
                elif ours:
                    kills+=1
                    counter+=int(event['seat']==(e['victim_seat'] if e['side']=='kill' else e['killer_seat']))
    return dict(kills=kills,dead=deaths,self=suicide,shots=shots,counter=counter,ms=round(sum(elapsed),3),
                peak=round(max(elapsed,default=0),3),**meter.c,
                changes=' '.join(str(t) for t,*_ in meter.samples))

def report(records,names):
    for pool in ['loss','kill','all']:
        subset=[r for r in records if r['side']==pool or pool=='all']
        print(pool,len(subset),flush=True)
        for name in names:
            rows=[r[name] for r in subset]
            def count(k): return sum(x.get(k,0) for x in rows)
            def unique(k): return len({r['series_id'] for r in subset if r[name].get(k)})
            sums=[count(k) for k in ['kills','dead','self','counter']]
            changes=[unique(k) for k in ['decisions','trigger','reorder','changed']]
            print(name,sums,'unique',changes,'ms',round(count('ms')/max(1,count('decisions')),3),flush=True)
            if name!='base':
                print('changed group',[sum(r[mod].get(k,0) for r in subset if r[name].get('changed'))
                          for mod in ['base',name] for k in ['kills','dead']])
def main():
    names=['base']+sys.argv[1:]
    modules={'base':base,**{n:importlib.import_module('solo_'+n) for n in names[1:]}}
    path=root/('branch-'+'-'.join(names[1:])+'.jsonl')
    records=[]
    if path.exists():
        records=[json.loads(line) for line in path.read_text(encoding='utf8').splitlines()]
    done={row['key'] for row in records}
    shas={n:sha256(Path(m.__file__).read_bytes()).hexdigest()[:8] for n,m in modules.items()}
    if not all(r['sha']==shas for r in records):raise ValueError('candidate hash changed')
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as history,path.open('a',encoding='utf8') as f:
        with (root/'contacts.csv').open(encoding='utf8') as table:
            todo=list(csv.DictReader(table))
        for e in todo:
            for k in ('seat','fire','tick','case_no','victim_seat','killer_seat','alive','alive_at_fire'):
                e[k]=int(e[k])
            key=scene_key(e)
            if key in done or max(e['alive'],e['alive_at_fire'])<3:continue
            sid=e['series_id']
            g,streams,penalties=round_game(history,sid)
            me=e['seat']
            start=max(0,e['fire']-24)
            arena=init(g,me)
            warm=base.Strategy(arena).opponents
            while g.tick<start:
                if g.tick%2==0:
                    warm.observe(g.snapshot(me))
                g.step(actions(streams,g.tick),penalties.get(g.tick))
            if not tank(g.snapshot(me),me):
                raise ValueError('inactive seat on approach')
            row=dict(key=key,series_id=sid,batch=e['batch'],case_no=e['case_no'],side=e['side'],start=start,
                     impact=e['tick'],fire=e['fire'],sha=shas)
            end=min(e['tick']+43,max(map(len,streams)))
            for name,mod in modules.items():
                row[name]=run(mod,g,streams,penalties,e,warm,arena,end)
            print(json.dumps(row,separators=(',',':')),file=f,flush=True)
            records.append(row)
            if subject(e) or len(records)%25==0:
                print(len(records),key,[(name,row[name].get('kills'),row[name].get('dead'),row[name]['changes'][:36]) for name in names],flush=True)
    report(records,names)

if __name__=='__main__': main()
