"""Record the small 2v2 regression set separately from the solo evaluation."""
from pathlib import Path
import sqlite3,json
root=Path(__file__).resolve().parent
db=sqlite3.connect('file:out/lab.sqlite3?mode=ro',uri=True)
db.row_factory=sqlite3.Row
data={}
for batch,entry in json.loads((root/'plan.json').read_bytes()).items():
    if '-team-' not in batch:continue
    recs=[]
    for item in db.execute("""SELECT l.series_id,l.case_no, r.duration_ticks FROM lab_series l JOIN rounds r USING(series_id)
                                WHERE l.owner='ChatGPT' and l.batch=? order by l.case_no""",(batch,)):
        sid=item['series_id']
        rec=dict(item)
        players=db.execute("""select s.bot_sha,e.forfeit,s.timeouts,s.powerup_json,s.latency_max_ms from
            entrants e join round_stats s using(series_id,seat) where e.series_id=?""",(sid,)).fetchall()
        assert len(players)==4 and all(p['bot_sha']==entry['sha'][:8] for p in players)
        rec['friendly']=db.execute("select count(*) from eliminations where series_id=? and is_friendly_fire=1",(sid,)).fetchone()[0]
        rec.update(forfeits=sum(p['forfeit'] is not None for p in players),timeouts=sum(p['timeouts'] or 0 for p in players),
            restarts=sum((json.loads(p['powerup_json'] or '{}').get('_metrics',{}).get('restarts') or 0) for p in players),
            peak=max(p['latency_max_ms'] or 0 for p in players))
        recs.append(rec)
    data[batch]=dict(version=entry['sha'][:8],rounds=recs)
    print(batch,len(recs),*(sum(r[k] for r in recs) for k in ('friendly','forfeits','timeouts','restarts')))
(root/'teams.json').write_text(json.dumps(data,indent=1)+'\n',encoding='utf8',newline='\n')
