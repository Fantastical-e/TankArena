"""Inspect chosen public action forks. No changes to the controller."""
import burst_react as br
import solo_fuseguard as check
from contacts import *
from math import hypot
from types import SimpleNamespace
from time import perf_counter

def explain(h,x):
    seat,mirror=x['seat'],x['mirror']
    d=h.get_replay_bundle(x['series_id'],1)
    replay=d['replay']
    t0=x['t']+1
    g,streams,pens=round_game(h,x['series_id'])
    mem={s:base.Strategy(init(g,s)).opponents for s in (seat,mirror)}
    mirror_alive=True
    while g.tick<t0:
        if g.tick%2==0:
            mem[seat].observe(g.snapshot(seat))
            if mirror_alive:mem[mirror].observe(g.snapshot(mirror))
        for ev in g.step(actions(streams,g.tick),pens.get(g.tick)):
            if ev['kind']=='eliminated' and ev['seat']==mirror:mirror_alive=False
    record=[]
    class Log(check.Strategy):
        def decide(self,obs):
            cmd=super().decide(obs)
            shot=obs['burst_projectile']
            me=tank(obs,seat)
            if shot or (me['item']=='burst' and cmd['fire']):
                xx,yy=(shot['x'],shot['y']) if shot else (me['x'],me['y'])
                gap=hypot(xx-me['x'],yy-me['y'])
                shortest=min([hypot(xx-t['x'],yy-t['y']) for t in obs['tanks'] if t['id']!=seat]+[990])
                record.append([obs['tick']-t0,shot['life_ticks'] if shot else -1,
                    round(gap),round(shortest),shot['bounces'] if shot else 0,int(cmd['fire'])])
            return cmd
    r,_=br.branch(g,mem,x,streams,pens,SimpleNamespace(Strategy=Log),min(t0+300,d['round']['duration_ticks']))
    print(x['batch'],x['case_no'],'end',r.get('time'),r.get('deadline'))
    print('tick/life/own/other/rebounds/fire',[z for i,z in enumerate(record) if z[-1] or i==len(record)-1 or i%10==0])

if __name__=='__main__':
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h:
        for stage in ('dev','holdout'):
            for r in map(json.loads,(root/('react-'+stage+'-300-cross-fuseguard.jsonl')).read_bytes().splitlines()):
                if r['fuseguard'].get('self'):explain(h,r)
