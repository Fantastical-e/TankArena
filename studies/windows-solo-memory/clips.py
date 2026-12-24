"""Short perturbations. Other seats keep the original recorded inputs.
These are diagnostic clips, never new official matches. No future frames are
provided to the bot. Reconstruct all opponent observations from tick zero.
"""
from records import *
from tankarena.protocol import Action
from importlib import import_module
from forecast import write_csv
from collections import Counter
from copy import deepcopy
import time

def select(rec):
    sid,seat=rec['series_id'],rec['seat']
    with connect() as db:
        return [dict(x) for x in db.execute("""SELECT victim_seat,killer_seat,shooter_dist,tick,weapon
          FROM eliminations WHERE series_id=? AND (victim_seat=? OR killer_seat=?)
          AND weapon='bullet' AND bounces=0 AND shooter_dist<150 AND is_self_kill=0 ORDER BY tick""",(sid,seat,seat))]

def evaluate(mod,rec,src,streams,pen,init,frames,event):
    g=deepcopy(src)
    seat=rec['seat']
    bot=mod.Strategy(init)
    t0=g.tick
    for t in range(0,t0,2):bot.opponents.observe(frames[t])
    prev=controls(streams,t0-1).get(seat) if t0 else None
    if prev:bot.driving.last=(prev.move,prev.turn)
    due=t0
    m=Counter()
    actions=[]
    live=True
    trigger=[False]
    old=bot.driving.lanes
    def mark(pose,enemies):
        lanes=old(pose,enemies)
        ref=base.Driving.lanes(bot.driving,pose,enemies)
        if ref!=lanes:trigger[0]=True
        return lanes
    if hasattr(bot.driving,'followup'):
        follow=bot.driving.followup
        def track(*args):
            shots=follow(*args)
            if shots:trigger[0]=True
            return shots
        bot.driving.followup=track
    else:
        bot.driving.lanes=mark
    while not g.reason and g.tick<event['tick']+10:
        t=g.tick
        a=controls(streams,t)
        if live:
            if t>=due:
                obs=g.snapshot(seat)
                start=time.perf_counter_ns()
                ctrl=bot.decide(obs)
                ms=(time.perf_counter_ns()-start)/1e6
                m['ms']+=ms
                m['calls']+=1
                m['slow']+=int(ms>=30)
                m['peak']=max(m['peak'],ms)
                own=Action(**ctrl)
                due=t+own.hold_ticks
            a[seat]=own
            actions.append((own.move,own.turn,own.fire,own.missile_turn))
        for ev in g.step(a,pen.get(t)):
            if ev['kind']=='eliminated':
                ours=any(h['owner_id']==seat for h in ev['hits'])
                if ev['seat']==seat:
                    live=False
                    m['dead']+=1
                    m['self']+=int(ours)
                elif ours:
                    m['kills']+=1
                    m['direct']+=int(ev['seat'] in (event['killer_seat'],event['victim_seat']))
            if ev['kind']=='pickup' and ev['seat']==seat:m['boxes']+=1
    return {k:round(m[k],3) for k in ('ms','calls','slow','peak','dead','self','kills','direct','boxes')}|dict(active=int(trigger[0])),actions

def trial(args):
    rec,versions=args
    events=select(rec)
    if not events:return []
    g,streams,pens,_=game_info(rec['series_id'])
    init,frames,_=read(rec)
    out=[]
    for e in events:
        t0=max(0,e['tick']-32)
        if t0>=len(frames):continue
        while g.tick<t0 and not g.reason:g.step(controls(streams,g.tick),pens.get(g.tick))
        if g.reason:break
        for name in versions:
            mod=base if name=='main' else import_module('solo_'+name)
            scores,acts=evaluate(mod,rec,g,streams,pens,init,frames,e)
            if name=='main':ref=acts
            first=next((i for i,(a,b) in enumerate(zip(acts,ref)) if a!=b),None)
            side='loss' if rec['seat']==e['victim_seat'] else 'kill'
            out.append(dict(**rec,side=side,tick=e['tick'],version=name,first=t0+first if first is not None else '',
                            changed=int(first is not None),**scores))
    return out

def report(rows,versions):
    for name in versions:
        for side in ['loss','kill']:
            selected=[r for r in rows if r['side']==side and r['version']==name]
            print(name,side,len(selected),*(k+'='+str(sum(r[k] for r in selected))
                  for k in ('active','changed','dead','kills','self','slow')),flush=True)

if __name__=='__main__':
    part=sys.argv[1]
    versions=['main']+sys.argv[2:]
    out=[]
    for i,rows in enumerate(maps(trial,((rec,versions) for rec in subjects(part)),n=1),1):
        out.extend(rows)
        if i%20==0:print(part,i,flush=True)
    write_csv('clips-'+part+'-'+versions[-1],out)
    report(out,versions)
