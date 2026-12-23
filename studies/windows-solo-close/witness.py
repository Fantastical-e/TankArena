"""Reconstruct activation and action differences from sealed public action streams.

For each candidate seat, feed a warm reconstruction and its one-step ablation
the exact same public snapshot. The ablation disables only the new calculation.
An action witness requires agreement with the four recorded physical controls.
It does not recover the original decision schedule or establish causal impact.
This diagnostic runs only after a match. No diagnostics go into the bot.
"""
from argparse import ArgumentParser
from collections import Counter,defaultdict
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
from hashlib import sha256
from importlib import import_module
from types import MethodType
from contacts import (root, LocalHistory, DEFAULT_DB, Game, arena_from_dict, rules_from_dict,
                      unpack_replay,actions,tank,pose,init,base)
import json,math

def eligible(kind,obs,seat,latest,drop):
    t=obs['tick']
    me=tank(obs,seat)
    if not me or me['item'] or obs['guided_projectile'] or obs['burst_projectile']:return False
    dist=min((base.distance(pose(me),pose(o)) for o in obs['tanks'] if o['id']!=seat),default=1e9)
    if kind=='salvo':
        return me['ammo'] and me['active_projectiles'] and dist<=150 and 0<t-latest<=20
    return 170<=dist<1e9 and not obs['boxes'] and me['shield_ticks']<=16 and 485<=t-drop<=840

def compare(kind,bot,obs):
    active=[]
    ref=deepcopy(bot,{id(bot.p):bot.p})
    if kind=='salvo':
        orig=bot.gunnery.surviving_paths
        def watch(*a):
            result=orig(*a)
            if result:active.append(len(result))
            return result
        ref.gunnery.surviving_paths=lambda *args:None
        bot.gunnery.surviving_paths=watch
    else:
        orig=bot.navigation.station_route
        def watch(*a):
            active.append(1)
            return orig(*a)
        ref.navigation.plan=MethodType(base.Navigation.plan,ref.navigation)
        bot.navigation.station_route=watch
    ranks=[]
    def marked(controller):
        plan=controller.driving.plan
        def callback(*args):
            choices=plan(*args)
            ranks.append(choices[0].control)
            return choices
        controller.driving.plan=callback
    marked(bot)
    a=bot.decide(obs)
    del bot.driving.plan
    if kind=='salvo':del bot.gunnery.surviving_paths
    else:del bot.navigation.station_route
    if not active:return a,None,False
    marked(ref)
    b=ref.decide(obs)
    return a,b,ranks[0]!=ranks[1]

def command(a):
    return (a['move'],a['turn'],a['fire'],a['missile_turn'])

def work(args):
    record,kind,row,rules,replay=args
    mod=import_module('solo_'+kind)
    kind=record.get('mechanism',kind)
    seat=record['seat']
    streams,pens=unpack_replay(replay['action_blob'],replay['forfeits_json'])
    g=Game(arena_from_dict(row['arena']),rules_from_dict(rules),range(len(streams)),int(row['item_seed']))
    bot=mod.Strategy(init(g,seat))
    latest=-1000
    angle=0.
    drop=0
    due=0
    stats=Counter()
    while not g.reason:
        t=g.tick
        a=actions(streams,t)
        possible=(0<t-latest<=20) if kind=='salvo' else 485<=t-drop<=840
        observe=t%2==0
        if possible or observe:
            obs=g.snapshot(seat)
            me=tank(obs,seat)
            if not me:break
            if possible and t>=due and eligible(kind,obs,seat,latest,drop):
                bot.last_fire=latest
                bot.last_angle=angle
                if hasattr(bot.navigation,'last_drop'):bot.navigation.last_drop=drop
                answer,shadow,changed=compare(kind,bot,obs)
                stats['checks']+=1
                due=t+answer['hold_ticks']
                if shadow is not None:
                    stats['active']+=1
                    stats['reranked']+=int(changed)
                    c=command(answer)
                    b=command(shadow)
                    action=a[seat]
                    played=(action.move,action.turn,action.fire,action.missile_turn)
                    stats['different']+=int(c!=b)
                    stats['hold_only']+=int(c==b and answer['hold_ticks']!=shadow['hold_ticks'])
                    stats['seen']+=int(c==played and c!=b)
                    if c!=b and c==played and 'first' not in record:
                        record['first']=[t,list(b),list(c)]
                if (stats['reranked'] and stats['seen']) or stats['active']>=36 or stats['checks']>=140:break
            elif observe:bot.opponents.observe(obs)
        dead=False
        for ev in g.step(a,pens.get(t)):
            if ev['kind']=='eliminated' and ev['seat']==seat:dead=True
            if ev['kind']=='shot' and ev['seat']==seat and ev['projectile']=='bullet':
                latest=t
                angle=g.tanks[seat].angle
            if ev['kind']=='box_spawned':drop=t
        if dead:break
    return dict(record,**stats)

def jobs(h,kind,skip,sha,mechanism):
    with h.connection() as db:
        games=db.execute("""SELECT l.series_id,l.batch,l.case_no,s.seat,s.bot_sha FROM lab_series l
              JOIN round_stats s USING(series_id) JOIN series g ON l.series_id=g.id
              WHERE l.owner='ChatGPT' AND l.batch IN (?,?,?,?) AND s.bot_name='Candidate'
              AND g.settled_at IS NOT NULL ORDER BY l.batch,l.case_no""",
              [f'win-{kind}-{k}-01'for k in ('a','b','scout','trial')]).fetchall()
    for sid,batch,n,seat,finger in games:
        if sid in skip:continue
        if sha!=finger:raise ValueError(batch)
        data=h.get_replay_bundle(sid,1)
        yield dict(series_id=sid,batch=batch,case_no=n,seat=seat,sha=sha,mechanism=mechanism),kind,data['round'],data['series']['rules'],data['replay']

def report(items):
    group=defaultdict(list)
    for r in items:group[r['batch']].append(r)
    for k,values in group.items():
        print(k,len(values),{f:sum(x.get(f,0)>0 for x in values) for f in ('active','reranked','different','seen','hold_only')},flush=True)

if __name__=='__main__':
    a=ArgumentParser()
    a.add_argument('names',nargs='+',choices=['front','salvo','crowd','relay','bridge'])
    a.add_argument('--workers',type=int,default=2)
    args=a.parse_args()
    probes={'front':['front'],'salvo':['salvo'],'crowd':['salvo'],
            'relay':['front','salvo'],'bridge':['front','salvo']}
    for kind,mechanism in ((k,m) for k in args.names for m in probes[k]):
        key=kind if len(probes[kind])==1 else kind+'-'+mechanism
        print('witness',key)
        path=root/('witness-'+key+'.jsonl')
        stamp=sha256((root/('solo_'+kind+'.py')).read_bytes()).hexdigest()[:8]
        records=list(map(json.loads,path.read_bytes().splitlines())) if path.exists() else []
        assert all(x['sha']==stamp for x in records)
        seen={x['series_id'] for x in records}
        with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h,path.open('a',encoding='utf8',newline='\n') as out:
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                for r in pool.map(work,jobs(h,kind,seen,stamp,mechanism)):
                    print(json.dumps(r,separators=(',',':')),file=out,flush=True)
                    records.append(r)
        report(records)
