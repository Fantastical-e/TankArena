from arena import *
from concurrent.futures import ThreadPoolExecutor
from itertools import chain

def paired(pair,new,ref,mode,series,n):
    profiles={pair+'A':new,pair+'B':ref}
    games={tag:list(fixtures(name,mode,series,n)) for tag,name in profiles.items()}
    for a,b in zip(*games.values()):
        assert a[:2]==b[:2] and a[2]==[new if x==ref else x for x in b[2]]
    names=set(chain.from_iterable(r[2] for ls in games.values() for r in ls))
    fp={k:stats(file(k)) for k in names}
    hashes={k:hashlib.sha256(file(k).read_bytes()).hexdigest()[:8] if k not in std else str(fp[k][1]) for k in names}
    have={}
    for tag in profiles:
        (D/tag).mkdir(exist_ok=True)
        done=load(tag)
        for r in done:
            assert (r['i'],r['seed'],r['names'])==games[tag][r['i']] and r['versions']==[hashes[k] for k in r['names']]
        have[tag]={r['i'] for r in done}
    order=[(i,k) for i in range(n) for k in list(profiles)[::1 if i%2==0 else -1] if i not in have[k]]
    def play(j):
        i,k=j
        return k,run(games[k][i],D/k,fp,hashes)
    started=time.monotonic()
    with ThreadPoolExecutor(2) as pool:
        rest=iter(order); active={pool.submit(play,j) for j in [next(rest,None),next(rest,None)] if j}
        while active:
            f=next(as_completed(active));active.remove(f)
            tag,r=f.result()
            with (D/tag/'results.jsonl').open('a') as out:out.write(json.dumps(r,separators=(',',':'))+'\n')
            print(tag,r['i'],r['result']['tick'],r['time'],*(f"{k} {s['W']}/{s['K']}/{s.get('err_timeout',0)}" for k,s in zip(r['names'],r['stats'])),flush=True)
            if r['ff'] or any(s.get('restarts') or s.get('err_invalid_action') for s in r['stats']):raise RuntimeError('check strategies')
            if not (D/(pair+'.stop')).exists():
                j=next(rest,None)
                if j:active.add(pool.submit(play,j))
    print('wall',round(time.monotonic()-started,2),flush=True)
    for tag in profiles:print(tag);summarize(load(tag))
if __name__=='__main__':paired(*sys.argv[1:-1],int(sys.argv[-1]))
