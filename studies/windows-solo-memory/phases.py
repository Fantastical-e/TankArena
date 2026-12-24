"""Separate opening and endgame losses on v0.17 prior full same-match trials."""
from pathlib import Path
from collections import Counter,defaultdict
import json,sqlite3,csv
root=Path(__file__).resolve().parent
def samples(db,active=False):
    # Choose only the two 100-round validation groups per prior Windows study.
    subset="l.batch LIKE 'win-mem-%'" if active else """(l.batch GLOB 'win-*-a-01'
        OR l.batch GLOB 'win-*-b-01') AND l.batch NOT LIKE 'win-mem-%'"""
    rows=db.execute("""SELECT l.series_id,l.batch,l.case_no, s.seat, s.bot_name, s.bot_sha, e.score,
        s.elim_tick, s.shots_fired,s.boxes_picked FROM lab_series l JOIN round_stats s USING(series_id)
        JOIN entrants e USING(series_id,seat) WHERE l.owner='ChatGPT' AND l.kind='melee'
          AND """+subset+"""
        ORDER BY l.batch,l.case_no, s.seat""")
    series=defaultdict(list)
    for row in rows:series[row['series_id']].append(dict(row))
    for sid,seat_info in series.items():
        names={p['bot_name']:p for p in seat_info}
        if 'Current' not in names or 'Candidate' not in names:continue
        a,b=names['Current'],names['Candidate']
        assert a['bot_sha']=='32bf1201' and len(seat_info)==5
        events=[json.loads(row[0]) for row in db.execute("""select detail_json from events where series_id=?
             and kind in ('box_spawned','pickup','used','eliminated') order by sequence""",(sid,))]
        kills={e['victim_seat']:dict(e) for e in db.execute("select * from eliminations where series_id=? order by tick,seq",(sid,))}
        yield sid,a,b,seat_info,events,kills

def describe(a,b,players,ev,kills):
    seat=a['seat']
    other=b['seat']
    k=kills.get(seat,{})
    t=a['elim_tick'] if a['elim_tick'] is not None else 10801
    opp=b['elim_tick'] if b['elim_tick'] is not None else 10801
    last=sorted(v['tick'] for v in kills.values())
    finale=last[2]+1 if len(last)>=3 and (len(last)==3 or last[2]!=last[3]) else None
    remaining=5-sum(t>v for v in last)
    fin=bool(finale and t>=finale)
    both=bool(fin and opp>=finale)
    picked=[e for e in ev if e['kind']=='pickup']
    boxes=[e for e in ev if e['kind']=='box_spawned']
    first=next((e for e in picked if e['id']==boxes[0]['id']),None) if boxes else None
    who=lambda e: ('me' if e['seat']==seat else 'other' if e['seat']==other else 'third') if e else ''
    duel=next((e for e in picked if both and e['tick']>=finale),None)
    last_used=next((e for e in ev[::-1] if e['kind']=='used' and e['seat']==k.get('killer_seat') and e['tick']<=t),None)
    duel_pick=next((e for e in picked[::-1] if both and e['tick']<finale and e['seat'] in (seat,other)),None)
    w=k.get('weapon','')
    d=k.get('shooter_dist')
    near=w=='bullet' and not k['bounces'] and d is not None and d<100
    return dict(batch=a['batch'],case=a['case_no'],agent=a['bot_name'],seat=seat,won=a['score'],
        peer_won=b['score'],t=t,other_t=opp,alive_before=remaining,duel=int(fin),both=int(both),
        duel_t=finale or 0,duel_box=who(duel),prior_box=who(duel_pick),early=int(t<600),both600=int(min(t,opp)>=600),
        first_t=first['tick'] if first else 0,first=who(first),kind=first['item'] if first else '',
        first_alive=int(bool(first and min(t,opp)>=first['tick'])),weapons=a['boxes_picked'],shots=a['shots_fired'],
        killer='self' if k.get('is_self_kill') else 'other' if k.get('killer_seat')==other else 'third' if w else '',
        weapon=w,bounces=k.get('bounces'),distance=d,near=int(near),speed=k.get('victim_speed'),ammo=k.get('victim_ammo'),
        held=k.get('victim_item'),piloting=k.get('victim_controlling'),
        recent_boost=last_used['item'] if last_used and t-last_used['tick']<180 else '',terrain=k.get('terrain_tag'))

def write_data():
    data=[]
    with sqlite3.connect('file:out/lab.sqlite3?mode=ro',uri=True) as db:
        db.row_factory=sqlite3.Row
        for sid,a,b,players,ev,kills in samples(db):
            data.extend([describe(a,b,players,ev,kills),describe(b,a,players,ev,kills)])
    with (root/'phases.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=data[0],lineterminator='\n')
        w.writeheader()
        w.writerows(data)
    return data

def report(data):
    a=[v for v in data if v['agent']=='Current']
    print('games',len(a),'won',sum(v['won'] for v in a))
    for name,keep in [('pre600',lambda r:r['early']),('multi600',lambda r:not r['early'] and not r['duel']),
                      ('finals',lambda r:r['duel']),('vs-peer',lambda r:r['both'])]:
        c=[v for v in a if keep(v) and v['weapon']]
        print(name,len(c),Counter(v['weapon'] for v in c).most_common(5),'straight-near',sum(v['near'] for v in c),'empty',sum(not v['ammo'] for v in c))
    for field,needed in [('first','first_alive'),('duel_box','both'),('prior_box','both')]:
        groups=defaultdict(Counter)
        for v in a:
            if v[needed]:groups[v[field]].update(n=1,own=v['won'],peer=v['peer_won'])
        print(field,[(k,*d.values()) for k,d in sorted(groups.items())])
if __name__=='__main__':report(write_data())
