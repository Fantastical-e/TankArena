"""Pre-crate junction study. No future site, seed, or controls are passed to a bot.

The 600-tick snapshot approximates the public fair pool just before a first spawn.
Use this only for comparing positional opportunities, never as a live win rate.
"""
from contacts import *
from tankarena.protocol import Action
from statistics import mean
from importlib import import_module
from copy import deepcopy
from probe import save
from hashlib import sha256
from time import perf_counter

def pool(nav,obs):
    # Approximate the public neutral-site ranking with visible positions only.
    maze=nav.maze
    positions=[pose(t) for t in obs['tanks']]
    rows=[maze.distances[maze.cell(*p[:2])] for p in positions]
    ranks=[]
    for i,edges in enumerate(maze.links):
        point=maze.centers[i]
        if len(edges)<2 or any(base.distance(p,point)<maze.size for p in positions):
            continue
        ds=sorted(row[i] for row in rows)
        cost=3*(ds[1]-ds[0])+(2 if ds[0]<=1 else 0)+.45*(ds[-1]-ds[0])
        ranks.append((cost,i))
    ranks.sort()
    if not ranks: return []
    return [maze.centers[i] for j,(score,i) in enumerate(ranks)
            if j<max(4,len(ranks)//5) or score<=ranks[0][0]+1.5]

def test(g0,streams,penalties,seat,mod,init_data,tracks):
    g=deepcopy(g0)
    bot=mod.Strategy(init_data)
    bot.opponents=deepcopy(tracks)
    due=g.tick
    kills=dead=issued=0
    elapsed=0
    visits=[]
    if hasattr(bot.navigation,'station_route'):
        original=bot.navigation.station_route
        def note(*args):
            visits.append(g.tick)
            return original(*args)
        bot.navigation.station_route=note
    while g.tick<600 and not g.reason and not dead:
        tick=g.tick
        a=actions(streams,tick)
        if tick>=due:
            obs=g.snapshot(seat)
            start=perf_counter()
            cmd=Action(**bot.decide(obs))
            elapsed+=perf_counter()-start
            issued+=1
            due=tick+cmd.hold_ticks
        a[seat]=cmd
        for ev in g.step(a,penalties.get(tick)):
            if ev['kind']=='eliminated':
                if ev['seat']==seat:dead=1
                else:kills+=int(any(h['owner_id']==seat for h in ev['hits']))
    obs=g.snapshot(seat)
    result=dict(dead=dead,kills=kills,visits=len(visits),decisions=issued,ms=round(elapsed*1000,3))
    if dead or g.reason or len(obs['tanks'])<2:
        return result
    me=pose(tank(obs,seat))
    others=[pose(t) for t in obs['tanks'] if t['id']!=seat]
    values=[]
    for target in pool(bot.navigation,obs):
        rival=min(bot.navigation.arrival(p,target) for p in others)
        own=bot.navigation.arrival(me,target)
        values.append(rival-own)
    if values:
        result.update(pool=len(values),lead=round(mean(v>0 for v in values),4),
                      contested=round(mean(v>=-10 for v in values),4),delta=round(mean(values),2))
    return result

def report(records,names):
    valid=[r for r in records if all('lead' in r[m] for m in names)]
    print('scenes',len(records),'paired pools',len(valid))
    for name in names:
        group=[r[name] for r in records]
        print(name,'active',sum(bool(x['visits']) for x in group),'deaths',sum(x['dead'] for x in group),
              'kills',sum(x['kills'] for x in group),'mean ms',round(sum(x['ms'] for x in group)/sum(x['decisions'] for x in group),3),
              'share in lead/within 10/mean delta',*[round(mean(r[name][k] for r in valid),4)
                  for k in ('lead','contested','delta')])
        if name!='base':
            print('lead improved/decreased',sum(r[name]['lead']>r['base']['lead'] for r in valid),
                  sum(r[name]['lead']<r['base']['lead'] for r in valid))

if __name__=='__main__':
    limit=int(sys.argv[1])
    mods={'base':base,**{k:import_module('solo_'+k) for k in sys.argv[2:]}}
    shas={k:sha256(Path(m.__file__).read_bytes()).hexdigest()[:8] for k,m in mods.items()}
    path=root/('stage-'+'-'.join(sys.argv[2:])+'.jsonl')
    records=[json.loads(r) for r in path.read_bytes().splitlines()] if path.exists() else []
    assert all(r['sha']==shas for r in records)
    done={r['series_id'] for r in records}
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h,path.open('a',encoding='utf8') as out:
        with h.connection() as db:
            games=db.execute("""SELECT series_id,seat,batch,case_no FROM round_stats JOIN lab_series USING(series_id)
                WHERE bot_sha='32bf1201' AND survival_ticks>485 AND owner='ChatGPT'
                AND batch IN ("""+','.join('?'*len(batches))+""")
                ORDER BY case_no,batch""",batches).fetchall()
        for sid,seat,batch,num in games:
            if len(records)>=limit:break
            if sid in done:continue
            g,streams,penalties=round_game(h,sid)
            seed=init(g,seat)
            tracks=base.Strategy(seed).opponents
            while g.tick<485 and not g.reason:
                if g.tick%2==0:tracks.observe(g.snapshot(seat))
                g.step(actions(streams,g.tick),penalties.get(g.tick))
            obs=g.snapshot(seat)
            if g.reason or len(obs['tanks'])<3 or not tank(obs,seat): continue
            r=dict(series_id=sid,batch=batch,case_no=num,seat=seat,sha=shas)
            for k,m in mods.items():r[k]=test(g,streams,penalties,seat,m,seed,tracks)
            print(json.dumps(r,separators=(',',':')),file=out,flush=True)
            records.append(r)
            if len(records)%40==0:print(len(records),flush=True)
    report(records,list(mods))
