from collections import Counter,defaultdict
from concurrent.futures import ThreadPoolExecutor,as_completed
from contextlib import ExitStack
from pathlib import Path
import sys,random,json,time,hashlib,os,base64,math
from tankarena.match import plan_round,play_round
from tankarena.runner import trusted_bot
from tankarena.rules import Rules
from tankarena.local_history import add_kills
from tankarena.replay import encode_action,pack_replay
D=Path(__file__).resolve().parent
B=Path.cwd()/'bots'
OLD=D.parent/'previous'
std=['gemini','deepseek','claude','minimax']
def file(name):
    if name in std:return B/f'bot_{name}.py'
    if name in ('base','live','chosen'):return OLD/(name+'.py')
    if name=='solo':return B/'bot_chatgpt.py'
    if name=='team':return B/'team/bot_chatgpt.py'
    return D/(name+'.py')
def lineup(new,mode,block):
    if mode=='mix':
        return [new,['chosen','base','live'][block%3],'gemini','deepseek',['claude','minimax'][block%2]]
    if mode=='standard':return [new,*std]
    if mode=='triple':return [new,'base','chosen','gemini','deepseek']
    if mode.startswith('pair-'):return [new,mode[5:]]
    if mode.startswith('with-'):return [new,mode[5:],'gemini','deepseek',['claude','minimax'][block%2]]
    return [new]+mode.split(',')
def fixtures(new,mode,series,n):
    size=len(lineup(new,mode,0))
    for i in range(n):
        block,rot=divmod(i,size)
        names=lineup(new,mode,block)
        random.Random(f'{series}-order-{block}').shuffle(names)
        names=names[rot:]+names[:rot]
        seed=random.Random(f'{series}-map-{i}').randrange(1,2**52)
        yield i,seed,names
def stats(f):
    st=f.stat()
    return (st.st_size,st.st_mtime_ns)
def run(job,folder,fp,fingerprints):
    i,seed,names=job
    start=time.monotonic()
    if any(stats(file(k))!=fp[k] for k in names):raise ValueError('file changed')
    n=len(names); counters=[Counter() for _ in names]
    latency=[[] for _ in names]; kills=[0]*n
    actions=[bytearray() for _ in names];ff={};evs=[]; final=None
    def rec(seat,tick,ms,error):
        counters[seat]['requests']+=1
        if error:counters[seat]['err_'+error]+=1
        if ms is not None:latency[seat].append(ms)
    def tick(g,held,forfeits):
        for s,buf in enumerate(actions):buf.append(encode_action(held.get(s)))
        if forfeits:ff[g.tick]=dict(forfeits)
    def observe(g):
        nonlocal final
        if g.reason:final=g
        if not g.events:return
        add_kills(kills,g.events)
        for e in g.events:
            k=e['kind']; s=e.get('seat')
            if k in ('box_spawned','pickup','used','eliminated','forfeit'):
                evs.append(e)
            if k=='pickup':counters[s]['get_'+e['item']]+=1
            if k=='used':counters[s]['use_'+e['item']]+=1
            if k=='shot' and e['projectile']=='bullet':counters[s]['bullets']+=1
            if k=='eliminated':
                c=counters[s]; c['survival']=g.tick
                h=e['hits'][0]
                c['D']=1;c['by_'+h['projectile']]+=1
                owners={x['owner_id'] for x in e['hits']}
                if owners=={s}:c['self']=1
                elif len(owners)==1:counters[h['owner_id']]['K_'+h['projectile']]+=1
    plan=plan_round(seed,n,1,set())
    with ExitStack() as stack:
        bots=[]
        for name in names:
            b=trusted_bot(file(name))
            stack.callback(b.close)
            bots.append(b)
        r=play_round(plan,Rules(powerups_enabled=True),bots,observe=observe,on_decision=rec,on_step=tick)
    if any(stats(file(k))!=fp[k] for k in names):raise ValueError('file changed mid-match')
    replay=pack_replay(actions,ff,final)
    replay['action_blob']=base64.b64encode(replay['action_blob']).decode()
    (folder/f'{i:04}.json').write_text(json.dumps(dict(replay=replay,events=evs),separators=(',',':')))
    for s,l in enumerate(latency):
        c=counters[s];l.sort()
        c.update({'n':len(l),'K':kills[s],'W':int(r['result']['scores'][s][0]>0),'total_ms':round(sum(l),4),'p95':round(l[int(.95*len(l))],3) if l else 0,'peak':round(max(l,default=0),3)})
        c.setdefault('survival',r['result']['tick'])
        if final.restart_attempts.get(s):c['restarts']=final.restart_attempts[s]
    return dict(i=i,seed=seed,names=names,stats=counters,versions=[fingerprints[k] for k in names],mapseed=plan.map_seed,result=r['result'],ff=r['forfeits'],time=round(time.monotonic()-start,3))
def load(tag):
    f=D/tag/'results.jsonl'
    return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []
def summarize(rows):
    if not rows:return
    agg=defaultdict(Counter)
    print('games',len(rows),'maps',len({r['mapseed'] for r in rows}),'forfeits',sum(bool(r['ff']) for r in rows),'avg time',round(sum(r['time'] for r in rows)/len(rows),2))
    print('name / games win pct K D Kpg avgms errors peak self')
    for row in rows:
        for name,s in zip(row['names'],row['stats']):
            c=agg[name];c.update(s);c['games']+=1;c['max']=max(c['max'],s['peak'])
    for name,c in sorted(agg.items()):
        g=c['games']
        print(f"{name:12} {g:4} {c['W']:3} {100*c['W']/g:5.1f} {c['K']:4} {c['D']:4} {c['K']/g:5.2f} {c['total_ms']/max(1,c['n']):5.2f} {sum(v for k,v in c.items() if k.startswith('err_') or k=='restarts'):3} {c['max']:5.1f} {c['self']:3}")
        if 'DETAIL' in os.environ:print({k:v for k,v in sorted(c.items()) if k.startswith(('get_','use_','K_','by_','err_')) or k in ['bullets','restarts']})
def main():
    if sys.argv[1]=='show':
        for tag in sys.argv[2:]:
            print(tag);summarize(load(tag))
        return
    tag,new,mode,series,count,workers=sys.argv[1:]
    folder=D/tag;folder.mkdir(exist_ok=True); out=folder/'results.jsonl'
    jobs=list(fixtures(new,mode,series,int(count)))
    names=set(k for _,_,roster in jobs for k in roster)
    fp={k:stats(file(k)) for k in names}
    hashes={k:hashlib.sha256(file(k).read_bytes()).hexdigest()[:8] if k not in std else str(fp[k][1]) for k in names}
    done=load(tag)
    for r in done:
        assert (r['i'],r['seed'],r['names'])==jobs[r['i']] and r['versions']==[hashes[k] for k in r['names']]
    have={r['i'] for r in done}; jobs=[j for j in jobs if j[0] not in have]
    def process(job):return run(job,folder,fp,hashes)
    started=time.monotonic()
    with ThreadPoolExecutor(int(workers)) as pool:
        remaining=iter(jobs);active={pool.submit(process,j) for j in [next(remaining,None) for _ in range(int(workers))] if j}
        try:
            while active:
                f=next(as_completed(active));active.remove(f)
                row=f.result()
                with out.open('a') as w:w.write(json.dumps(row,separators=(',',':'))+'\n')
                done.append(row)
                print(row['i'],row['result']['tick'],row['time'],*(f"{k} {s['W']}/{s['K']}/{s.get('err_timeout',0)}" for k,s in zip(row['names'],row['stats'])),flush=True)
                if row['ff'] or any(s.get('restarts') or s.get('err_invalid_action') for s in row['stats']): raise RuntimeError('check failed strategy')
                if not (folder/'STOP').exists():
                    task=next(remaining,None)
                    if task:active.add(pool.submit(process,task))
        finally:print('wall',round(time.monotonic()-started,2),flush=True)
    summarize(done)
if __name__=='__main__':main()
