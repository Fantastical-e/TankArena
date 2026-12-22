"""Public 3-to-2 transition audit on frozen v0.17 action streams.

Only the observer seat is queried for its own equipment. Opposing equipment is
inferred from visible pickups and projectiles with our unmodified tracker. In
particular a shield, launched burst or missile is counted only if still active.
"""
from contacts import (root, LocalHistory, DEFAULT_DB, Game, arena_from_dict, rules_from_dict, unpack_replay,
                      actions, tank, pose, init, base, batches)
from collections import defaultdict,Counter
from concurrent.futures import ProcessPoolExecutor
import math,csv,json,sys,time

names=batches+[f'win-{v}-{k}-01' for v in ('edge','hub') for k in 'ab']
out=root/'finals.jsonl'

def iter_jobs(h,skip,limit):
    rows=defaultdict(list)
    with h.connection() as db:
        for b,n,sid,seat,name,sha,elim,score in db.execute("""SELECT l.batch,l.case_no,l.series_id,s.seat,s.bot_name,s.bot_sha,s.elim_tick,e.score
            FROM lab_series l JOIN round_stats s USING(series_id) JOIN entrants e USING(series_id,seat)
            WHERE l.owner='ChatGPT' AND l.batch IN ("""+','.join('?'*len(names))+""") ORDER BY l.batch,l.case_no,s.seat""",names):
            rows[sid].append(dict(batch=b,case_no=n,series_id=sid,seat=seat,role=name,sha=sha,elim=elim,win=score))
        assert len(rows)==len(names)*100
    for sid,players in list(rows.items())[:limit]:
        if sid in skip:continue
        assert len(players)==5
        times=sorted(r['elim']+1 if r['elim'] is not None else 20000 for r in players)
        tick=times[2]
        if tick>=times[3] or tick>=20000:continue
        remaining=[r for r in players if r['elim'] is None or r['elim']>=tick]
        assert len(remaining)==2
        targets=[r for r in remaining if r['role'] in ('Current','Candidate')]
        if not targets:continue
        for r in targets:
            other=next(o for o in remaining if o['seat']!=r['seat'])
            r.update(foe=other['role'],t=tick,other=other['seat'])
        d=h.get_replay_bundle(sid,1)
        yield targets,d['round'],d['series']['rules'],d['replay']

def extract(args):
    targets,row,rules,replay=args
    streams,pens=unpack_replay(replay['action_blob'],replay['forfeits_json'])
    g=Game(arena_from_dict(row['arena']),rules_from_dict(rules),range(len(streams)),int(row['item_seed']))
    bots={r['seat']:base.Strategy(init(g,r['seat'])) for r in targets}
    end=targets[0]['t']
    while not g.reason and g.tick<end:
        if g.tick%2==0:
            for s,bot in bots.items():bot.opponents.observe(g.snapshot(s))
        g.step(actions(streams,g.tick),pens.get(g.tick))
    assert g.tick==end
    for r in targets:
        seat=r['seat']
        obs=g.snapshot(seat)
        assert len(obs['tanks'])==2
        me,them=tank(obs,seat),tank(obs,r['other'])
        bot=bots[seat]
        enemy,=bot.opponents.observe(obs)
        a,b=pose(me),pose(them)
        p=bot.p
        gap=base.distance(a,b)
        hazards=bot.defense.forecast(obs,a,[enemy],time.perf_counter()+5)
        present=[];attr=[]
        for c in base.CONTROLS:
            path=p.path(a,c,base.DODGE_TICKS,p.radius,(base.REACTION,(c[0],0)) if c[1] else None)
            risk=bot.defense.evaluate(path,hazards)
            present.append(int(bool(risk.outcome(me['shield_ticks'])[0])))
            attr.append(int(bool(risk.contacts)))
        foreign=[s for s in obs['projectiles'] if s['owner_id']!=seat]
        def equip(s,held):
            shield=s['shield_ticks']>=20 or held=='shield'
            if shield:return 'shield'
            for kind in ('guided','burst','laser'):
                if held==kind or any(x['kind']==kind and x['owner_id']==s['id'] for x in obs['projectiles']):
                    return kind
            return ''
        eta=bot.navigation.arrival
        box=obs['boxes'][0] if obs['boxes'] else None
        lead=None
        if box:
            loc=box['x'],box['y']
            lead=round(eta(b,loc)-eta(a,loc),1)
        r.update(ammo=me['ammo'],foe_est=enemy.track.ammo,regen=me['regen_ticks'],reload=me['reload_ticks'],
            shield=me['shield_ticks'],foe_shield=them['shield_ticks'],item=me['item'] or '',opp_guess=enemy.track.item or '',
            own=equip(me,me['item']),rival=equip(them,enemy.track.item),in_flight=len(obs['projectiles']),foe_shots=len(foreign),
            gap=round(gap,1),clear=int(p.maze.clear(*a[:2],*b[:2],p.bullet_radius)),
            turns=round(abs(base.angle_error(a[2],base.bearing(a,b)))/p.turn_step,1),
            foe_turns=round(abs(base.angle_error(b[2],base.bearing(b,a)))/p.turn_step,1),
            route=round(p.maze.route_length(a,b),1),exits=len(p.maze.links[p.maze.cell(*a[:2])]),
            box=box['kind'] if box else '',lead=lead,
            risks=sum(present),contacts=sum(attr),after=None if r['elim'] is None else r['elim']-end)
    return targets

def report(data):
    for label in ('older','edge','hub'):
        for role in ('Current','Candidate'):
            pool=[r for r in data if r['role']==role and (label=='older' and r['batch'] in batches or r['batch'].startswith('win-'+label+'-'))]
            def ratio(p):
                v=[r for r in pool if p(r)]
                return str(sum(x['win'] for x in v))+'/'+str(len(v))
            print(label,role,'all, our gear only, rival only, both, bare, ammo<3, nearby clear, at risk in 5+ paths, lost by 90 ticks',
                  ratio(lambda r:True),ratio(lambda r:r['own'] and not r['rival']),ratio(lambda r:not r['own'] and r['rival']),
                  ratio(lambda r:r['own'] and r['rival']),ratio(lambda r:not r['own'] and not r['rival']),
                  ratio(lambda r:r['ammo']<3),ratio(lambda r:r['clear'] and r['gap']<160),ratio(lambda r:r['risks']>=5),
                  sum(r['after'] is not None and r['after']<90 for r in pool),flush=True)

if __name__=='__main__':
    limit=int(sys.argv[1]) if len(sys.argv)>1 else 1000
    workers=int(sys.argv[2]) if len(sys.argv)>2 else 2
    data=[]
    if out.exists():data=list(map(json.loads,out.read_bytes().splitlines()))
    done={r['series_id'] for r in data}
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h, out.open('a',encoding='utf8',newline='\n') as f:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for group in pool.map(extract,iter_jobs(h,done,limit)):
                f.write(''.join(json.dumps(r,separators=(',',':'))+'\n' for r in group))
                f.flush()
                data+=group
                done.add(group[0]['series_id'])
                if len(done)%200==0:print('done',len(done),flush=True)
    report(data)
