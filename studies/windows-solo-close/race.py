"""Paired pickup races on archived public starts. Others cannot respond in these probes."""
from collections import defaultdict
from hashlib import sha256
from concurrent.futures import ProcessPoolExecutor
from argparse import ArgumentParser
import json
from contacts import root,batches,LocalHistory,DEFAULT_DB
from pickups import job,simulate,report

def races(h,count):
    rows=defaultdict(list)
    spawned={}
    with h.connection() as db:
        for sid,seat,batch,num,detail in db.execute("""select s.series_id,s.seat,l.batch,l.case_no,e.detail_json
                from lab_series l join round_stats s using(series_id) join events e using(series_id)
                where l.owner='ChatGPT' and s.bot_sha='32bf1201' and e.kind in ('box_spawned','pickup')
                and e.tick<s.survival_ticks and l.batch in ("""+','.join('?'*len(batches))+""")
                order by l.case_no,l.batch,e.tick,e.sequence""",batches):
            ev=json.loads(detail)
            if ev['kind']=='box_spawned':
                spawned[sid,ev['id']]=ev['tick']
                continue
            if sid in rows: continue
            # Start from a visible box. Only one trial per game, never filter by winner.
            if ev['tick']-spawned[sid,ev['id']]<=75:continue
            rows[sid].append(dict(series_id=sid,batch=batch,case_no=num,seat=seat,tick=ev['tick'],id=ev['id'],
                                  collector=ev['seat'],item=ev['item'],own=int(seat==ev['seat'])))
            if len(rows)==count:break
    return rows

if __name__=='__main__':
    parser=ArgumentParser()
    parser.add_argument('names',nargs='+')
    parser.add_argument('--count',type=int,default=200)
    parser.add_argument('--workers',type=int,default=1)
    args=parser.parse_args()
    path=root/('chase-'+'-'.join(args.names)+'.jsonl')
    shas={n:sha256((root/f'solo_{n}.py').read_bytes()).hexdigest()[:8] for n in args.names}
    records=[]
    if path.exists():records=[json.loads(s) for s in path.read_text(encoding='utf8').splitlines()]
    if not all(r['sha']==shas for r in records):raise ValueError('changed source')
    done={r['series_id'] for r in records}
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h, path.open('a',encoding='utf8') as out:
        groups=races(h,args.count)
        jobs=job(h,{s:x for s,x in groups.items() if s not in done},args.names,75,20)
        print('selected',len(groups),'previous',len(done),flush=True)
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            for group in pool.map(simulate,jobs,chunksize=1):
                for r in group:
                    r['sha']=shas
                    print(json.dumps(r,separators=(',',':')),file=out,flush=True)
                    records.append(r)
                    if len(records)%40==0:print('done',len(records),flush=True)
    report(records,args.names)
    for name in args.names:
        print(name,'won/lost',sum(r[name].get('won_box',0)>r['base'].get('won_box',0) for r in records),
             sum(r[name].get('won_box',0)<r['base'].get('won_box',0) for r in records))
