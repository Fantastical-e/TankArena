"""Verify disjoint validation maps and pin the public lab fixture order before play."""
import argparse
import json
import shlex
import sqlite3
from pathlib import Path
from tankarena.lab import bot, prepare, plan_round

root=Path(__file__).resolve().parent
plan=json.loads((root/'plan.json').read_text(encoding='utf8'))
parser=argparse.ArgumentParser()
parser.add_argument('--bot',type=bot,action='append')
parser.add_argument('--swap',type=bot)
parser.add_argument('--rounds',type=int)
parser.add_argument('--seed')
parser.add_argument('--batch')
parser.add_argument('--teams')
db=sqlite3.connect('file:out/lab.sqlite3?mode=ro',uri=True)
all_maps={str(seed) for seed,owner,batch in db.execute("""select map_seed,owner,batch from rounds join lab_series using(series_id)""")
          if owner!='ChatGPT' or batch not in plan}
for batch,entry in plan.items():
    if 'command' not in entry:
        continue
    argv=shlex.split(entry['command'])
    args=parser.parse_args(argv[argv.index('--batch'):argv.index('--trusted-local')])
    if args.batch!=batch or args.rounds!=entry['rounds']:
        raise ValueError(batch)
    records=[]
    for case in prepare(args):
        p=plan_round(case.seed,len(case.seats),1,set())
        key=str(p.map_seed)
        if case.arm!='B':
            if key in all_maps:
                raise ValueError(('map overlap',batch,key))
            all_maps.add(key)
        elif key!=records[-1]['map_seed']:
            raise ValueError('arm mismatch')
        records.append(dict(n=case.number,arm=case.arm,seed=case.seed,map_seed=key,item_seed=str(p.item_seed),
                         seats=[[s['name'],s['sha256']] for s,_ in case.seats]))
    path=root/'frozen'/(batch+'.jsonl')
    path.parent.mkdir(exist_ok=True)
    content=''.join(json.dumps(r,ensure_ascii=False,separators=(',',':'))+'\n' for r in records)
    if path.exists() and path.read_text(encoding='utf8')!=content:
        raise ValueError('version drift: '+batch)
    if not path.exists():
        path.write_bytes(content.encode())
    complete=0
    for row in db.execute("""select case_no,arm,seed,map_seed,item_seed,roster_json from lab_series
        join series on series.id=lab_series.series_id join rounds using(series_id) where batch=? and owner='ChatGPT'""",(batch,)):
        n,a,seed,m,i,roster=row
        expected=next(r for r in records if r['n']==n and r['arm']==a)
        if [str(seed),str(m),str(i),[[s['name'],s['sha256']] for s in json.loads(roster)]] != [
            str(expected['seed']),expected['map_seed'],expected['item_seed'],expected['seats']]:
            raise ValueError(('stored mismatch',batch,n,a))
        complete+=1
    print(batch,complete,'/',len(records))
