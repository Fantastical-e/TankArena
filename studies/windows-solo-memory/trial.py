"""Run pinned v0.17 lab fixtures through the public trusted-local runner.

Never inspect an opponent's source. Shard *cases* before calling the official
run_cases implementation. Each finished series is its own transaction. Stop
file prevents dispatch of the next fixture and leaves the rest resumable.
"""
from pathlib import Path
from tankarena.lab import LocalHistory, DEFAULT_DB, prepare, run_cases, bot, plan_round
from argparse import ArgumentParser
from hashlib import sha256
from concurrent.futures import ProcessPoolExecutor
from itertools import zip_longest
import sys, shlex, json, time, os
root=Path(__file__).resolve().parent
stop=root/"STOP"
def prepare_batch(key,entry,limit,lo=1):
    arg=ArgumentParser()
    for item in ('seed','batch','teams'):arg.add_argument('--'+item)
    arg.add_argument('--rounds',type=int)
    arg.add_argument('--bot',type=bot,action='append')
    arg.add_argument('--swap',type=bot)
    argv=shlex.split(entry["command"])
    args=arg.parse_args(argv[argv.index('--batch'):argv.index('--trusted-local')])
    assert args.batch==key and args.rounds==entry['rounds']
    frozen=[json.loads(l) for l in (root/'frozen'/(key+'.jsonl')).read_text(encoding='utf8').splitlines()]
    cases=list(prepare(args))
    assert len(cases)==len(frozen)
    for c,f in zip(cases,frozen):
        assert (c.number,c.arm,c.seed)==(f['n'],f['arm'],f['seed'])
        assert [[r['name'],r['sha256']] for r,_ in c.seats]==f['seats']
    return [(key,c) for c in cases if c.number>=lo and (not limit or c.number<=limit)]

def play(job):
    if stop.exists():return 0
    key,case=job
    global history
    if history is None:history=LocalHistory(DEFAULT_DB,lab=True,keep_open=True)
    if stop.exists():return 0
    result=run_cases(history,'ChatGPT',key,[case],trusted_local=True)
    if result["completed"]:
        with history.connection() as db:
            bad=db.execute("""SELECT e.forfeit,s.timeouts,s.powerup_json FROM entrants e JOIN round_stats s
                USING(series_id,round_number,seat) JOIN lab_series l USING(series_id)
                WHERE l.owner='ChatGPT' AND l.batch=? AND l.case_no=? AND l.arm=?""",
                (key,case.number,case.arm)).fetchall()
            if any(r[0] or r[1] or json.loads(r[2]).get('_metrics',{}).get('restarts') for r in bad):
                print('REVIEW',key,case.number,case.arm,flush=True)
    return result['completed']

history=None
if __name__=='__main__':
    cmd=ArgumentParser()
    cmd.add_argument('--workers',type=int,default=4)
    cmd.add_argument('--limit',type=int,default=0)
    cmd.add_argument('--start',type=int,default=1)
    cmd.add_argument('batches',nargs='+')
    args=cmd.parse_args()
    if stop.exists():raise SystemExit("STOP present")
    plan=json.loads((root/'plan.json').read_bytes())
    groups=[prepare_batch(b,plan[b],args.limit,args.start) for b in args.batches]
    started=time.monotonic()
    jobs=[j for row in zip_longest(*groups) for j in row if j is not None]
    print('pid',os.getpid(),'jobs',len(jobs),'workers',args.workers,flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        n=sum(pool.map(play,jobs))
    print("saved",n,"wall",round(time.monotonic()-started,2),flush=True)
