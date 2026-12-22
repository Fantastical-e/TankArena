"""Timing, endgame entry and divergence audit of paired lab trials. Read-only."""
import csv, json, sqlite3, sys
from pathlib import Path
from collections import Counter,defaultdict
from tankarena.replay import unpack_replay
from tankarena.lab import DEFAULT_DB
from probe import save
root=Path(__file__).resolve().parent

def report(db, batch):
    sql="""SELECT l.series_id,l.case_no,l.arm,l.kind,s.seat,s.bot_name,s.bot_sha,s.powerup_json,
                  s.timeouts,s.decisions,s.latency_avg_ms,s.latency_max_ms,s.latency_p95_ms,
                  s.self_kills,s.boxes_picked,s.shots_fired,s.zero_ammo_ticks,s.survival_ticks,
                  e.score,e.kills,e.deaths,e.forfeit,r.map_seed,r.item_seed
           FROM lab_series l JOIN round_stats s USING(series_id) JOIN entrants e USING(series_id, seat)
           JOIN rounds r USING(series_id)
           WHERE owner='ChatGPT' AND batch=? ORDER BY case_no,arm,s.seat"""
    games=defaultdict(list)
    dirty=set()
    for row in db.execute(sql,(batch,)):
        seat=dict(row)
        meta=json.loads(seat.pop('powerup_json'))
        metrics=meta.get('_metrics',{})
        seat['p99']=metrics.get('p99')
        seat['restarts']=metrics.get('restarts',0)
        for item in ('guided','burst','shield','laser'):
            seat[item]=meta.get(item,{}).get('p',0)
        if seat['timeouts'] or seat['restarts'] or seat['forfeit']:
            dirty.add(seat['case_no'])
        games[seat['series_id']].append(seat)
    details=[]
    pairs=defaultdict(dict)
    for sid,seats in games.items():
        deaths=[dict(r) for r in db.execute('SELECT * FROM eliminations WHERE series_id=? ORDER BY tick,seq',(sid,))]
        for s in seats:
            if s['bot_name'] not in ('Current','Candidate'):continue
            me=s['seat']
            death=next((e for e in deaths if e['victim_seat']==me),None)
            phase=len(seats)-sum(e['tick']<death['tick'] for e in deaths) if death else None
            near=lambda e:e['weapon']=='bullet' and not e['bounces'] and e['shooter_dist'] is not None and e['shooter_dist']<=80
            clean=s['case_no'] not in dirty
            near_kills=sum(e['killer_seat']==me and not e['is_self_kill'] and near(e) for e in deaths)
            direct=sum(e['killer_seat']==me and e['victim_name'] in ('Candidate','Current')
                       and not e['is_self_kill'] for e in deaths) if s['kind']=='melee' else 0
            details.append(dict(batch=batch,**s,clean=int(clean),phase=phase,final2=int(phase is None or phase<=2),
                        death_cause=death['weapon'] if death else '',near_loss=int(bool(death and near(death))),
                        near_kills=near_kills,direct_kills=direct,dead3=int(phase==3),dead45=int(phase in (4,5))))
            if s['kind']=='paired':
                pairs[s['case_no']][s['arm']]=s
    change=[]
    for n,x in pairs.items():
        if len(x)!=2: continue
        a,b=x['A'],x['B']
        if any(a[k]!=b[k] for k in ('map_seed','item_seed','seat')):raise ValueError((batch,n,'pair mismatch'))
        streams=[]
        for r in [a,b]:
            blob,pens=db.execute('SELECT action_blob,forfeits_json FROM replays WHERE series_id=?',(r['series_id'],)).fetchone()
            streams.append(unpack_replay(blob,pens)[0])
        # The public action stream stores physical controls, not decision cadence.
        # An unmatched suffix might simply be the post-victory buffer.
        firsts=[next((t for t,(aa,bb) in enumerate(zip(*controls)) if aa!=bb),10**6) for controls in zip(*streams)]
        t=min(firsts)
        origin='equal_prefix' if t==10**6 else 'self' if firsts[a['seat']]==t else 'other'
        if origin=='self' and firsts.count(t)>1:origin='both'
        laser=db.execute("""SELECT min(tick) FROM events WHERE series_id=? AND kind='box_spawned'
                              AND json_extract(detail_json,'$.item')='laser'""",(a['series_id'],)).fetchone()[0]
        change.append(dict(batch=batch,case_no=n,seat=a['seat'],current_win=a['score'],candidate_win=b['score'],
                        clean=int(n not in dirty),first=t if t!=10**6 else None,origin=origin,first_laser=laser))
    return details,change

if __name__=='__main__':
    plan=json.loads((root/'plan.json').read_bytes())
    datasets=[];divs=[]
    with sqlite3.connect(DEFAULT_DB.resolve().as_uri()+'?mode=ro',uri=True) as db:
        db.row_factory=sqlite3.Row
        for batch in plan:
            details,changes=report(db,batch)
            if not details: continue
            datasets.extend(details)
            divs.extend(changes)
            if sys.argv[1:] and batch not in sys.argv[1:]: continue
            print(batch,'first difference',dict(Counter(r['origin'] for r in changes)))
            for name in ('Current','Candidate'):
                group=[r for r in details if r['bot_name']==name]
                if not group: continue
                print(name,len(group),'score,final2,dead3,dead4+,close K/D,laser,shield,guided,burst',
                    [sum(r[k] for r in group) for k in ('score','final2','dead3','dead45','near_kills','near_loss',
                                                     'laser','shield','guided','burst')],'p99_max',max(r['p99'] or 0 for r in group))
    if datasets:save(root/'stages.csv',datasets)
    if divs:save(root/'paired-prefix.csv',divs)
