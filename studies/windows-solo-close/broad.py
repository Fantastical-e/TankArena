"""Unselected five-seat archive sample for measuring overlap and action coverage.

This screen uses the observed paths from the original game. It does not run
opponents or score a new game. Use the included clips/branches for mechanism
checks and fresh maps for matches. Never condition inclusion on a kill.
"""
import sys,csv,time,importlib,math
from contacts import *
from probe import Probe,save

def sample(h,batch,mod,limit):
    with h.connection() as db:
        rows=db.execute("""select l.series_id,s.seat,l.case_no,e.score
            from lab_series l join round_stats s using(series_id) join entrants e using(series_id,seat)
            where l.owner='ChatGPT' and l.batch=? and s.bot_sha='32bf1201' order by l.case_no""",(batch,)).fetchall()
    subset = limit == 20
    for sid,seat,num,score in rows:
        if num%5!=batches.index(batch)%5 and subset: continue
        if limit<=0: break
        limit-=1
        g,streams,penalties=round_game(h,sid)
        bot=mod.Strategy(init(g,seat))
        probe=Probe(bot)
        due=0
        latest=-100
        while not g.reason:
            t=g.tick
            obs=g.snapshot(seat)
            me=tank(obs,seat)
            if not me or len(obs['tanks'])<3: break
            if t>=due:
                here=pose(me)
                if (not me['shield_ticks'] and me['ammo'] and not me['item']
                        and not obs['guided_projectile'] and not obs['burst_projectile']
                        and any(e['id']!=seat and base.distance(pose(e),here)<165
                                and abs(base.angle_error(e['angle'],base.bearing(pose(e),here)))<1.11
                                for e in obs['tanks'])):
                    if latest<t-3:
                        bot.driving.escape=None
                    action=probe.decide(obs)
                    due=t+action['hold_ticks']
                    latest=t
                else:
                    bot.opponents.observe(obs)
            g.step(actions(streams,t),penalties.get(t))
        yield dict(batch=batch,case_no=num,series_id=sid,score=score,**probe.c,
                   ticks=' '.join(str(t) for t,*_ in probe.samples))

if __name__=='__main__':
    name=sys.argv[1]
    mod=importlib.import_module('solo_'+name)
    n=int(sys.argv[2]) if len(sys.argv)>2 else 20
    if n not in (20,100): raise ValueError('use 20 per group or all 100 per group')
    path=root/(f'broad-{name}-{n}.csv')
    rows=[]
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h:
        for b in batches:
            rows.extend(sample(h,b,mod,n))
            save(path,rows)
            print(b,len(rows),{k:sum(bool(r.get(k)) for r in rows) for k in ('decisions','eligible','trigger','reorder','changed')},flush=True)
