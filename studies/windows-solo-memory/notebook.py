"""A small, reproducible development notebook. Not imported by any strategy.

Rebuild from the public lab DB. Keep every trial and a paired cleanliness mask.
An incomplete trial cannot pass its gate. The notebook never modifies a bot.
"""
from collections import Counter,defaultdict
from pathlib import Path
import sqlite3,sys,json,math,csv
from datetime import datetime

root=Path(__file__).resolve().parent
METRICS=('wins','kills','direct','self','shots','boxes','died_empty','lost_close','lost_crowd','made_duel',
         'bullet','guided','frag','laser','multi','multi_deaths','bullet_deaths','guided_deaths','frag_deaths','laser_deaths',
         'decisions','ms','dry_ticks','survival','timeouts','forfeits','restarts')
INDEX=('batch','case_no','arm','seat','series_id','side','version','dirty','seconds','p95','p99','peak')+METRICS

def records(db,batch):
    players=defaultdict(list)
    events=defaultdict(list)
    dirty=set()
    faults=Counter()
    for row in db.execute("""SELECT l.batch,l.case_no,l.arm,l.series_id,x.started_at,x.settled_at,st.*,
        e.score,e.kills,e.forfeit,e.state,r.map_seed,r.item_seed FROM lab_series l JOIN series x ON l.series_id=x.id
        JOIN round_stats st USING(series_id) JOIN entrants e USING(series_id,seat)
        JOIN rounds r USING(series_id) WHERE l.owner='ChatGPT' AND l.batch=? AND x.settled_at IS NOT NULL
        ORDER BY l.case_no,l.arm,st.seat""",(batch,)):
        r=dict(row)
        info=json.loads(r['powerup_json'] or '{}').get('_metrics',{})
        r['restarts']=int(info.get('restarts') or 0)
        r['p99']=info.get('p99') or 0
        faults['timeouts']+=r['timeouts'] or 0
        faults['forfeits']+=int(r['forfeit'] is not None)
        faults['restarts']+=r['restarts']
        if r['restarts'] or r['timeouts'] or r['forfeit'] is not None:dirty.add(r['case_no'])
        players[r['series_id']].append(r)
    for row in db.execute("""SELECT e.* FROM eliminations e JOIN lab_series l USING(series_id)
      WHERE l.owner='ChatGPT' AND l.batch=? ORDER BY e.series_id,e.tick,e.seq""",(batch,)):
        events[row['series_id']].append(row)
    out=[]
    for sid,roster in players.items():
        falls=events[sid]
        for r in roster:
            if r['bot_name'] not in ('Candidate','Current'):continue
            a=r['seat']
            key='B' if r['bot_name']=='Candidate' else 'A'
            if r['arm']:assert r['arm']==key
            n=r['case_no']
            start=datetime.fromisoformat(r['started_at'])
            end=datetime.fromisoformat(r['settled_at'])
            item=Counter({k:0 for k in METRICS})
            item.update(wins=r['score'],kills=r['kills'],self=r['self_kills'],shots=r['shots_fired'],
                        boxes=r['boxes_picked'],decisions=r['decisions'],ms=round((r['latency_avg_ms'] or 0)*r['decisions'],4),
                        survival=r['survival_ticks'],dry_ticks=r['zero_ammo_ticks'],timeouts=r['timeouts'] or 0,
                        forfeits=int(r['forfeit'] is not None),restarts=r['restarts'])
            alive=len(roster)
            if alive==2:item['made_duel']=1
            for e in falls:
                if e['victim_seat']==a:
                    before=len(roster)-sum(v['tick']<e['tick'] for v in falls)
                    item['lost_crowd']+=int(before>=3)
                    item['lost_close']+=int(before>=3 and e['weapon']=='bullet' and not e['bounces']
                                            and e['shooter_dist'] is not None and e['shooter_dist']<100)
                    item['died_empty']+=int(not e['victim_ammo'])
                    item[e['weapon']+'_deaths']+=1
                if e['killer_seat']==a and e['victim_seat']!=a and not e['is_friendly_fire']:
                    item[e['weapon']]+=1
                    item['direct']+=int(e['victim_name'] in ('Current','Candidate'))
            for tick in sorted({e['tick'] for e in falls}):
                if r['elim_tick'] is not None and tick>=r['elim_tick']:break
                alive-=sum(e['tick']==tick for e in falls)
                if alive==2:item['made_duel']=1
            out.append(dict(batch=batch,case_no=n,arm=r['arm'],seat=a,side=key,series_id=sid,version=r['bot_sha'][:8],
                            dirty=int(n in dirty),seconds=(end-start).total_seconds(),p95=r['latency_p95_ms'] or 0,
                            p99=r['p99'],peak=r['latency_max_ms'] or 0,**{k:item[k] for k in METRICS}))
    return out,dict(faults),len(players)

def total(rows):
    ret={k:sum(r[k] for r in rows) for k in METRICS}
    ret.update(games=len(rows),ms=round(ret['ms'],3),mean_ms=round(ret['ms']/max(ret['decisions'],1),3),
               dry_pct=round(100*ret['dry_ticks']/max(ret['survival'],1),3))
    for key in ('p95','p99','peak'):
        ret[key]=max((r[key] for r in rows),default=0)
    return ret

def exact(n1,n2):
    n=n1+n2
    return min(1,2*sum(math.comb(n,i) for i in range(min(n1,n2)+1))/2**n)

def compare(rows,paired):
    by=defaultdict(dict)
    for r in rows: by[r['case_no']][r['side']]=r
    eligible=[g for g in by.values() if 'A' in g and 'B' in g]
    if paired:assert all(g['A']['seat']==g['B']['seat'] for g in eligible)
    cells=Counter((g['A']['wins'],g['B']['wins']) for g in eligible)
    a,b=cells[1,0],cells[0,1]
    return dict(n=len(eligible),only_a=a,only_b=b,both=cells[1,1],neither=cells[0,0],
                exact_p=round(exact(a,b),6),**{k:total([g[k] for g in eligible]) for k in ('A','B')})

def collect(db,plan):
    book={}
    all_rows=[]
    for batch,entry in plan.items():
        if entry.get('cancelled') or '-team-' in batch:continue
        rows,faults,settled=records(db,batch)
        for row in rows:
            if row['version']!=('32bf1201' if row['side']=='A' else entry['sha'][:8]):raise ValueError((batch,row['version']))
        all_rows.extend(rows)
        paired=len(entry['arms'])==2
        full=compare(rows,paired)
        clean=compare([r for r in rows if not r['dirty']],paired)
        seconds=sum({r['series_id']:r['seconds'] for r in rows}.values())
        book[batch]=dict(version=entry['sha'][:8],hypothesis=entry['hypothesis'],planned=entry['rounds'],settled=settled,
                         complete=full['n']==entry['rounds'],paired=paired,seconds=seconds,faults=faults,
                         all=full,clean=clean)
    return book,all_rows

def build():
    plan=json.loads((root/'plan.json').read_bytes())
    with sqlite3.connect('file:out/lab.sqlite3?mode=ro',uri=True) as db:
        db.row_factory=sqlite3.Row
        book,rows=collect(db,plan)
    with (root/'results.csv').open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=INDEX,lineterminator='\n')
        w.writeheader();w.writerows(rows)
    (root/'trials.json').write_text(json.dumps(book,ensure_ascii=False,indent=1)+'\n',encoding='utf8',newline='\n')
    for k,r in book.items():
        f=r['all'];a,b=f['A'],f['B']
        if len(sys.argv)>1 and not any(v in k for v in sys.argv[1:]):continue
        print(k,r['settled'],f['n'],b['wins'],a['wins'],'kills',b['kills'],a['kills'],'duel',b['made_duel'],a['made_duel'],
              'near',b['lost_close'],a['lost_close'],'dirty',f['n']-r['clean']['n'])
    return book
if __name__=='__main__':build()
