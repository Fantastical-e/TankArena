"""Aggregate the public shot table and cross-check with the independent contacts audit."""
from collections import Counter, defaultdict
from pathlib import Path
import json, csv
root=Path(__file__).resolve().parent
def run():
    rows=list(csv.DictReader((root/'shots.csv').open(encoding='utf8')))
    shots={(r['series_id'],int(r['tick']),int(r['rival'])):r for r in rows}
    assert len(rows)==len(shots)
    idx=[json.loads(line) for line in (root/'shots-index.jsonl').open(encoding='utf8')]
    assert len(set(r['series_id'] for r in idx))==len(idx)==600
    counts=Counter(r['series_id'] for r in rows)
    assert all(counts[r['series_id']]==r['samples'] for r in idx)
    print(len(rows),'selected of',sum(r['bullets'] for r in idx),'shots')
    counts=Counter()
    for event in csv.DictReader((root/'contacts.csv').open(encoding='utf8')):
        if event['side']!='kill':continue
        shot=shots.get((event['series_id'],int(event['fire']),int(event['victim_seat'])))
        if shot is None:
            counts['outside']+=1
            continue
        # hit_time uses continuous sweep fractions. A step can begin already
        # inside after tank movement, assigning the previous integer boundary.
        delta=int(event['flights'])-int(shot['time'])
        counts[delta]+=1
    print('official short kills, outside sample / sweep boundary delta',dict(counts))
    groups=defaultdict(Counter)
    for r in rows:
        assert len(r['control'])==7 and r['control'].count('0')==int(r['safe'])
        if int(r['unfinished']):continue
        source='held' if 'quick' in r['batch'] else 'dev'
        k=int(r['safe'])
        for split in ('all','below120' if float(r['gap'])<120 else 'from120'):
            for level in (str(k),'0-1' if k<=1 else '2-3' if k<=3 else '4-7'):
                item=groups[source,split,level]
                item.update(n=1,old=int(r['old']),intercept=int(int(r['time'])>0))
    with (root/'shot-bins.csv').open('w',encoding='utf8',newline='') as f:
        writer=csv.writer(f,lineterminator='\n')
        writer.writerow(['source','gap_px','escapes','samples','path_intercepts','rate_pct','old_weight_pct'])
        for (src,gap,k),c in sorted(groups.items()):
            n=c['n']
            data=[src,gap,k,n,c['intercept'],round(100*c['intercept']/n,2),round(c['old']/n,2)]
            writer.writerow(data)
            if gap=='all' and '-' in k: print(*data)
if __name__=='__main__': run()
