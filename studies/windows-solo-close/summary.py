"""Build reproducible, public aggregate tables from lab records. No bot logs or source."""
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median
import csv
import json
import sqlite3
import sys

root = Path(__file__).resolve().parent

def screening(mode):
    rows = [json.loads(line) for line in (root/(mode+'.jsonl')).read_text().splitlines()]
    for name in rows[0]['arms']:
        values = [r['arms'][name] for r in rows]
        delays = [v['delay'] for v in values if 'delay' in v]
        stats = Counter()
        for v in values:
            stats.update(v)
        print(mode,name,len(values),*[stats[k] for k in ('kills','frags','dead','suicide','dry')],
              len(delays),median(delays) if delays else '-',round(stats['ms']/stats['decisions'],3))

def aggregate(db,batch,clean=False):
    rows = db.execute("""SELECT l.*,s.*,e.score,e.kills,e.deaths,e.forfeit,g.started_at,g.settled_at,
        g.seed,r.map_seed,r.item_seed,r.duration_ticks FROM lab_series l JOIN round_stats s USING(series_id)
        JOIN entrants e USING(series_id,seat) JOIN series g ON g.id=l.series_id JOIN rounds r USING(series_id)
        WHERE l.owner='ChatGPT' AND l.batch=? AND (l.batch!='old10c' OR case_no>=20)
        ORDER BY case_no,arm,s.seat""",(batch,)).fetchall()
    if not rows:
        return []
    dirty = {r['case_no'] for r in rows if r['timeouts'] or r['forfeit'] or
             json.loads(r['powerup_json']).get('_metrics',{}).get('restarts',0)}
    groups = defaultdict(Counter)
    wins = defaultdict(set)
    times = {}
    cases = defaultdict(dict)
    names = {}
    for r in rows:
        n,a,sid = r['case_no'],r['arm'],r['series_id']
        if clean and n in dirty:
            continue
        times[sid] = (datetime.fromisoformat(r['settled_at'])-datetime.fromisoformat(r['started_at'])).total_seconds()
        name = r['bot_name']
        names[sid,r['seat']] = (a,name,r['bot_sha'])
        v = groups[names[sid,r['seat']]]
        v['games'] += 1
        if r['score']:
            wins[a,name].add(n)
        if name in ('Current','Candidate'):
            cases[n][a] = (r['seat'],r['map_seed'],r['item_seed'],r['score'])
        for k in ('score','kills','deaths','shots_fired','self_kills','friendly_kills','boxes_picked',
                  'decisions','timeouts','zero_ammo_ticks','survival_ticks'):
            v[k] += r[k] or 0
        v['forfeits'] += int(bool(r['forfeit']))
        v['ms'] += (r['latency_avg_ms'] or 0)*r['decisions']
        v['p95_max'] = max(v['p95_max'],r['latency_p95_ms'] or 0)
        v['peak'] = max(v['peak'],r['latency_max_ms'] or 0)
        meta = json.loads(r['powerup_json'])
        v['restarts'] += meta.get('_metrics',{}).get('restarts',0)
        v['p99_max'] = max(v['p99_max'],meta.get('_metrics',{}).get('p99') or 0)
        for weapon in ('burst','laser','guided','shield'):
            for k in ('p','u','k','b'):
                v[weapon+'_'+k] += meta.get(weapon,{}).get(k,0)
    for s in db.execute("""SELECT e.* FROM eliminations e JOIN lab_series l USING(series_id)
                           WHERE l.owner='ChatGPT' AND l.batch=?""",(batch,)):
        sid = s['series_id']
        if sid not in times:
            continue
        if s['killer_seat'] is not None and not s['is_self_kill'] and not s['is_friendly_fire']:
            v = groups[names[sid,s['killer_seat']]]
            v['kill_'+s['weapon']] += 1
            if s['victim_name'] in ('Candidate','Current') or s['victim_name'].startswith('ChatGPT-'):
                v['vs_control'] += 1
        v = groups[names[sid,s['victim_seat']]]
        v['death_'+s['weapon']] += 1
        v['empty_death'] += int(s['victim_ammo']==0)
    only = Counter()
    for c in cases.values():
        if 'A' in c and 'B' in c:
            assert c['A'][:3] == c['B'][:3]
            only[c['A'][3],c['B'][3]] += 1
    print(batch,'clean' if clean else 'all',len(times),'games',round(sum(times.values()),1),'s',
          'abnormal cases',sorted(dirty),'paired W(A,B)',dict(only))
    results = []
    for (arm,name,sha),v in sorted(groups.items()):
        v['mean'] = round(v['ms']/max(1,v['decisions']),3)
        v['ms'] = round(v['ms'],2)
        row = dict(batch=batch,clean=int(clean),arm=arm,name=name,sha=sha,**v)
        results.append(row)
        if name.startswith('ChatGPT') or name in ('Current','Candidate'):
            print(name,sha,*[v[k] for k in ('games','score','kills','vs_control','self_kills','mean','p95_max','peak',
                  'timeouts','restarts','forfeits','burst_p','burst_u','burst_k','empty_death')])
    return results

if __name__=='__main__':
    db = sqlite3.connect('file:out/lab.sqlite3?mode=ro',uri=True)
    db.row_factory = sqlite3.Row
    data = []
    for batch in sys.argv[1:]:
        if batch in ('burst','dry','cover','ammo'):
            screening(batch)
        else:
            data.extend(aggregate(db,batch))
            data.extend(aggregate(db,batch,True))
    if data:
        fields = list(dict.fromkeys(k for r in data for k in r))
        with (root/'summary.csv').open('w',encoding='utf8',newline='') as f:
            writer = csv.DictWriter(f,fields,restval=0)
            writer.writeheader()
            writer.writerows(data)
