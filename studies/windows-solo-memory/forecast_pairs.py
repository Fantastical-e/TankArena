"""Paired uncertainty by historical round, preserving within-round correlations."""
import csv,json,random
from pathlib import Path
from collections import defaultdict
root=Path(__file__).resolve().parent
def metrics(part,files):
    raw=defaultdict(dict)
    for suffix in files:
        with (root/f'positions-{part}-{suffix}.csv').open(encoding='utf8') as fh:
            for r in csv.DictReader(fh):
                group=(r['batch'],int(r['case']))
                row={k:float(r.get(k) or 0) for k in ("lead16","energy16","n16","brier","rays","steps")}
                if group in raw[r['version']]:assert raw[r['version']][group]==row
                raw[r['version']][group]=row
    assert all(sorted(raw[a])==sorted(raw['main']) for a in raw)
    return raw
def pairs(data,x,y,field,denom):
    entries=[]
    for k,r in data[x].items():
        base=data[y][k]
        assert base[denom]==r[denom]
        if r[denom]:entries.append((r[field]-base[field],r[denom]))
    def delta(v):return sum(d for d,n in v)/sum(n for d,n in v)
    rng=random.Random(170483)
    vals=sorted(delta(rng.choices(entries,k=len(entries))) for i in range(4000))
    return dict(rounds=len(entries),lower=sum(a < -1e-9 for a,b in entries),higher=sum(a>1e-9 for a,b in entries),
                diff=round(delta(entries),6),ci=[round(vals[i],6) for i in (99,3899)])
if __name__=='__main__':
    out={}
    for part in ('learn','check','duel'):
        data=metrics(part,['pointer','trace'])
        out[part]={}
        for x,y in [('echo','prior'),('pointer','main'),('ledger','main'),('trace','main'),('trace','prior'),('trace','echo')]:
            comp=out[part][x+'-'+y]={k:pairs(data,x,y,k,d) for k,d in [('lead16','n16'),('energy16','n16'),('brier','rays')]}
            if part!='learn' and x=='trace':print(part,x,y,comp['brier'])
    (root/'forecast_pairs.json').write_text(json.dumps(out,indent=1)+'\n',encoding='utf8',newline='\n')
