"""Score all eligible first-box sites, without using the item seed to predict a drop.

Replay is used only to reconstruct the public board. Geometry and ranking use
only the published map, public tank poses and rules. Predicted time to arrive
ignores hazards, reaction and mid-race changes. Keep actual and predicted results apart.
"""
from records import *
from collections import Counter
from math import exp
from pathlib import Path

def pool(maze,poses,clearance):
    paths=[maze.distances[maze.cell(*o[:2])] for o in poses.values()]
    candidates=[]
    for i,point in enumerate(maze.centers):
        if len(maze.links[i])<2 or any(base.distance(pt,point)<clearance for pt in poses.values()):continue
        ds=sorted(row[i] for row in paths)
        score=(ds[1]-ds[0])*3.0 + 2*(ds[0]<=1) + (ds[-1]-ds[0])*.45
        candidates.append((score,point))
    candidates.sort(key=lambda pair:pair[0])
    return [point for rank,(score,point) in enumerate(candidates)
            if rank<max(4,len(candidates)//5) or score<=candidates[0][0]+1.5]

def metrics(nav,poses,sites,a,b,actual):
    stats=Counter(n_sites=len(sites))
    for s in sites:
        arrival={i:nav.arrival(pt,s) for i,pt in poses.items()}
        best=min(arrival.values())
        # Smooth the estimate to avoid making a sharp call on a one-tick gap.
        weights={i:exp((best-x)/10.) for i,x in arrival.items()}
        den=sum(weights.values())
        for i,label in ((a,'a'),(b,'b')):
            wait=arrival[i]-best
            share=weights[i]/den
            stats['p_'+label]+=share/len(sites)
            stats['near_'+label]+=int(wait<=8)/len(sites)
            if s==actual:
                stats['time_'+label]=arrival[i]
                stats['gap_'+label]=wait
                stats['chance_'+label]=share
        if s==actual:
            stats['fav']=min(arrival,key=arrival.get)
    return {k:round(v,6) for k,v in stats.items()}

def records(groups):
    with connect() as db:
        rows=db.execute("""SELECT l.series_id,l.batch,l.case_no,
            max(case when rs.bot_name='Current' then rs.seat end) a,
            max(case when rs.bot_name='Candidate' then rs.seat end) b
            FROM lab_series l join round_stats rs using(series_id) WHERE l.owner='ChatGPT'
            and l.kind='melee' and l.batch like 'win-%' group by l.series_id order by l.batch,l.case_no""")
        for row in rows:
            name=row['batch'].split('-')[-3]
            if name in groups and None not in (row['a'],row['b']):yield dict(row)

def evaluate(r):
    sid,a,b=r['series_id'],r['a'],r['b']
    g,streams,pens,info=game_info(sid)
    tick=g.rules.public()['powerups']['box_interval_ticks']
    while not g.reason and g.tick<=tick:
        events=g.step(controls(streams,g.tick),pens.get(g.tick))
    if g.tick<=tick:return 'short'
    if any(e['kind']=='eliminated' for e in events):return 'same_step_elimination'
    poses={v['id']:(v['x'],v['y'],v['angle']) for v in g.snapshot(a)['tanks']}
    if a not in poses or b not in poses:return 'one_out'
    drop=next((e for e in events if e['kind']=='box_spawned'),None)
    if not drop:return 'no_box'
    actual=drop['x'],drop['y']
    nav=base.Navigation(base.Physics(g.arena.public(),g.rules.public()))
    sites=pool(nav.maze,poses,80)
    if actual not in sites:return 'pool_mismatch'
    with connect() as db:
        pickups=[json.loads(v[0]) for v in db.execute("select detail_json from events where series_id=? and kind='pickup'",(sid,))]
    hit=next((e for e in pickups if e['id']==drop['id']),None)
    result=metrics(nav,poses,sites,a,b,actual)
    return dict(batch=r['batch'],case=r['case_no'],a=a,b=b,kind=drop['item'],
                winner=hit['seat'] if hit else -1,pick_time=hit['tick']-tick if hit else -1,**result)

def show(data):
    def stage(v):
        _,name,kind,n=v['batch'].rsplit('-',3)
        return name+('-validation' if kind in ('a','b') else '-pilot')+'-'+n
    for group,g in itertools.groupby(sorted([v for v in data if 'reason' not in v],key=stage),key=stage):
        v=list(g)
        def counts(k):return round(sum(float(x[k]) for x in v),1)
        def picked(k):return sum(x[k]==x['winner'] for x in v)
        print(group,len(v),'total B/A model all',counts('p_b'),counts('p_a'),'drop',counts('chance_b'),counts('chance_a'),
              'picked',picked('b'),picked('a'),'fav hits',picked('fav'))
    print('exclusions',Counter(r['reason'] for r in data if 'reason' in r))

if __name__=='__main__':
    dst=root/'supply-pool.jsonl'
    items=[json.loads(v) for v in dst.read_text(encoding='utf8').splitlines()] if dst.exists() else []
    done={(v['batch'],v['case']) for v in items}
    for rec in records(sys.argv[1:]):
        if (rec['batch'],rec['case_no']) in done:continue
        value=evaluate(rec)
        if type(value)==str:value=dict(batch=rec['batch'],case=rec['case_no'],reason=value)
        with dst.open('a',encoding='utf8',newline='\n') as out:out.write(json.dumps(value)+'\n')
        items.append(value)
        if len(items)%100==0:print('processed',len(items),flush=True)
    show(items)
