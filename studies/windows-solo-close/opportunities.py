"""Count shared pickup opportunities and time of first contact from public events.

Read-only lab report. Separate seat rotations and modes. A box can be counted
twice across the two views (first vs any) but never twice within one view.
"""
import csv, json, sqlite3, sys
from pathlib import Path
from collections import Counter, defaultdict
root=Path(__file__).resolve().parent
db=sqlite3.connect('file:out/lab.sqlite3?mode=ro',uri=True)
db.row_factory=sqlite3.Row

def extract(batch):
    data=db.execute("""SELECT l.series_id,l.case_no,l.arm,s.seat,s.bot_name,s.bot_sha,s.elim_tick,s.boxes_picked,
              e.score, r.duration_ticks
              FROM lab_series l JOIN round_stats s USING(series_id) JOIN entrants e USING(series_id,seat)
              JOIN rounds r USING(series_id)
              WHERE l.owner='ChatGPT' AND l.batch=? ORDER BY l.case_no,l.arm,s.seat""",(batch,))
    games=defaultdict(list)
    for r in data:games[r['series_id']].append(r)
    totals=[]
    for sid,g in games.items():
        if len(g)!=5:continue
        byname={r['bot_name']:r for r in g}
        if not {'Candidate','Current'}.issubset(byname):continue
        a,b=byname['Candidate'],byname['Current']
        spawned={}
        takes={}
        for kind,detail in db.execute("""SELECT kind,detail_json FROM events WHERE series_id=? AND kind IN
                                      ('box_spawned','pickup') ORDER BY tick,sequence""",(sid,)):
            row=json.loads(detail)
            (takes if kind=='pickup' else spawned)[row['id']]=row
        assert all(key in spawned for key in takes)
        assert len(takes)==sum(x['boxes_picked'] for x in g)
        for i,(key,event) in enumerate(spawned.items(),1):
            t=event['tick']
            last=takes.get(key)
            def live(r,step=t):
                return r['elim_tick'] is None or r['elim_tick']>=step
            together=int(live(a,last['tick']) and live(b,last['tick'])) if last else None
            first='none' if not last else 'trial' if last['seat']==a['seat'] else 'base' if last['seat']==b['seat'] else 'other'
            totals.append(dict(batch=batch,case_no=a['case_no'],series_id=sid,number=i,tick=t,kind=event['item'],
                               active=sum(map(live,g)),trial_present=int(live(a)),base_present=int(live(b)),taker=first,
                               shared_at_pickup=together,delay=last['tick']-t if last else None,trial_win=a['score'],base_win=b['score']))
    return totals

def report(rows):
    batches=defaultdict(list)
    for x in rows:batches[x['batch']].append(x)
    for name,g in batches.items():
        shared=[r for r in g if r['trial_present'] and r['base_present']]
        def count(group):
            c=Counter(r['taker'] for r in group)
            return [len(group),c['trial'],c['base'],c['other'],c['none']]
        print(name,'all',count(g),'shared',count(shared),'shared first',count([r for r in shared if r['number']==1]),
              'two left',count([r for r in shared if r['active']==2]),
              'shared pickup',count([r for r in shared if r['shared_at_pickup']]))
if __name__=='__main__':
    plans=json.loads((root/'plan.json').read_bytes())
    samples=[r for k in plans if '-team-' not in k and '-paired-' not in k and '-screen-' not in k and '-duel-' not in k
             for r in extract(k)]
    if samples:
        with (root/'opportunities.csv').open('w',encoding='utf8',newline='') as f:
            w=csv.DictWriter(f,fieldnames=list(samples[0]),lineterminator='\n')
            w.writeheader()
            w.writerows(samples)
    report([r for r in samples if len(sys.argv)==1 or r['batch'] in sys.argv[1:]])
