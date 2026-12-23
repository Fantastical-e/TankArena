"""Paired starting geometry at public spawns. No alternative outcomes are inferred.

Use the same estimator for both seats. Both must survive the spawn step. The
first frame after placement is used. Pickup is read separately from the archive.
No access to private policy state or other teams' inventory is required.
"""
import argparse,csv,json
from collections import Counter,defaultdict
from statistics import mean
from concurrent.futures import ProcessPoolExecutor
from contacts import (root,base,DEFAULT_DB,LocalHistory,Game,actions,unpack_replay,
                      arena_from_dict,rules_from_dict,pose,tank,init)
from probe import save

def jobs(h,groups,seen):
    with h.connection() as db:
        data=db.execute("""SELECT l.series_id,l.batch,l.case_no,a.seat,b.seat,a.bot_sha
         FROM lab_series l JOIN round_stats a USING(series_id) JOIN round_stats b USING(series_id)
         WHERE owner='ChatGPT' AND a.bot_name='Candidate' AND b.bot_name='Current'
         AND b.bot_sha='32bf1201' AND l.batch IN ("""+','.join('?'*len(groups))+""")
         ORDER BY l.batch,l.case_no""",groups).fetchall()
        for sid,batch,n,a,b,sha in data:
            if sid in seen:continue
            records=[json.loads(x[0]) for x in db.execute("""SELECT detail_json FROM events
              WHERE series_id=? AND kind IN ('box_spawned','pickup','eliminated')
              ORDER BY tick,sequence""",(sid,))]
            cutoff=min((e['tick'] for e in records if e['kind']=='eliminated' and e['seat'] in (a,b)),default=10**6)
            boxes=[e for e in records if e['kind']=='box_spawned' and e['tick']<cutoff]
            if not boxes:continue
            takes={e['id']:e for e in records if e['kind']=='pickup'}
            d=h.get_replay_bundle(sid,1)
            yield (dict(batch=batch,case_no=n,series_id=sid,sha=sha),a,b,boxes,takes,
                   d['round'],d['series']['rules'],d['replay'])

def measure(args):
    meta,a,b,boxes,takes,row,rules,replay=args
    streams,pens=unpack_replay(replay['action_blob'],replay['forfeits_json'])
    g=Game(arena_from_dict(row['arena']),rules_from_dict(rules),range(len(streams)),int(row['item_seed']))
    nav=base.Strategy(init(g,a)).navigation
    maze=nav.maze
    result=[]
    for k,box in enumerate(boxes,1):
        while not g.reason and g.tick<=box['tick']:
            g.step(actions(streams,g.tick),pens.get(g.tick))
        if g.reason:break
        obs=g.snapshot(a)
        assert g.tick==box['tick']+1
        target=box['x'],box['y']
        pick=takes.get(box['id'])
        dest=maze.cell(*target)
        record=dict(meta,number=k,kind=box['item'],tick=box['tick'],active=len(obs['tanks']),
                    took='none' if not pick else 'trial' if pick['seat']==a else 'base' if pick['seat']==b else 'other',
                    delay=pick['tick']-box['tick'] if pick else '')
        def describe(s,tag):
            view=g.snapshot(s)
            t=tank(view,s)
            p=pose(t)
            cell=maze.cell(*p[:2])
            first=maze.waypoint(p,target,nav.p.radius)
            projected=base.bearing(p,first)
            heading=base.turn_to_drive(p[2],projected)/nav.p.turn_step
            blocked=bool(t['item'] or view['guided_projectile'] or view['burst_projectile'])
            exits=[n for n in maze.links[cell] if maze.distances[n][dest]<maze.distances[cell][dest]]
            approach=max((maze.size-base.distance(p,maze.centers[n]) for n in exits),default=0)
            record.update({tag+'_'+key:value for key,value in dict(
                eta=round(nav.arrival(p,target),2),cells=maze.distances[cell][dest],free=int(not blocked),
                shield=t['shield_ticks'],ammo=t['ammo'],angle=round(heading,2),clear=int(first==target),
                exit=round(approach,2),linear=round(base.distance(p,target),2)).items()})
        describe(a,'trial')
        describe(b,'base')
        record['eta_lead']=round(record['base_eta']-record['trial_eta'],2)
        record['cell_lead']=record['base_cells']-record['trial_cells']
        record['gap']=round(base.distance(pose(tank(obs,a)),pose(tank(obs,b))),2)
        record['nearest_other']=round(min((nav.arrival(pose(t),target) for t in obs['tanks']
                                          if t['id'] not in (a,b)),default=9999),2)
        result.append(record)
    return result

def report(data):
    if not data:return
    free=[r for r in data if int(r['trial_free']) and int(r['base_free'])]
    tied=[r for r in free if int(r['cell_lead'])==0]
    def stats(group):
        if not group:return [0]
        c=Counter(x['took'] for x in group)
        return [len(group),c['trial'],c['base'],sum(float(r['eta_lead'])>0 for r in group),
                round(mean(float(r['eta_lead']) for r in group),2)]
    print('n/takes trial/base/ETA ahead/mean lead',stats(data),'free',stats(free),
          'first',stats([r for r in free if int(r['number'])==1]),'tied',stats(tied),
          'close',stats([r for r in free if abs(float(r['eta_lead']))<=8]))
    for tag in ('trial','base'):
        offsets=[int(r['delay'])-float(r[tag+'_eta']) for r in free if r['took']==tag]
        if offsets:print(tag,'mean pickup delay minus ETA',round(mean(offsets),2))

if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('batch',nargs='+')
    ap.add_argument('--workers',type=int,default=1)
    args=ap.parse_args()
    path=root/'pace.csv'
    prior=list(csv.DictReader(path.open(encoding='utf8'))) if path.exists() else []
    cache=root/'pace.partial'
    if cache.exists():prior.extend(r for line in cache.read_bytes().splitlines() for r in json.loads(line))
    known={r['series_id'] for r in prior}
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h, cache.open('a',encoding='utf8',newline='\n') as f:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            for group in pool.map(measure,jobs(h,args.batch,known)):
                print(json.dumps(group,separators=(',',':')),file=f,flush=True)
                prior.extend(group)
    assert len(prior)==len({(r['series_id'],int(r['tick'])) for r in prior})
    if prior:
        save(root/'pace.csv.tmp',sorted(prior,key=lambda r:(r['batch'],int(r['case_no']),int(r['tick']))))
        (root/'pace.csv.tmp').replace(path)
        cache.write_bytes(b'')
    report([r for r in prior if r['batch'] in args.batch])
