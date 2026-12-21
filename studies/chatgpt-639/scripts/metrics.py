from arena import *
import statistics,math
def agg(data,key='all',group=False):
    out=defaultdict(Counter)
    for r in data:
        for i,(n,x) in enumerate(zip(r['names'],r['stats'])):
            if group and n in ('base','chosen','live'): n='old'
            c=out[n]
            c.update(x);c['G']+=1;c['peak_ms']=max(c['peak_ms'],x['peak']);c['P'+str(i)]+=1
            c['Boxes']+=sum(v for k,v in x.items() if k.startswith('get_'))
            c['tech']+=int(bool(r['ff']))
    return out
def compare(rows,name,old):
    ss=[r for r in rows if name in r['names'] and (old in r['names'] if old!='old' else any(v in r['names'] for v in ['base','chosen','live']))]
    if not ss:return ''
    a=agg(ss,group=old=='old')
    u,v=a[name],a[old]
    x,y=u['W'],v['W']
    prob=sum(math.comb(x+y,k) for k in range(x,x+y+1))/2**(x+y)
    return f"{old} {len(ss)}r wins {x}/{y} (+{100*(x-y)/len(ss):.1f}pp), K {u['K']}/{v['K']} p={prob:.4f}"
def report(tag,name,block=0):
    rows=sorted(load(tag),key=lambda r:r['i'])
    if not rows:return
    print(tag,len(rows),'rounds, same-map repeats',len(rows)-len(set(r['mapseed'] for r in rows)), 'FF',sum(bool(r['ff']) for r in rows))
    assert len(rows)==len(set(r['i'] for r in rows))
    print('player games win W% K D Kpg latency p95* peak timeouts pickups Kbullet Kg Kfrag Klaser by_bul by_guided by_frag by_las self')
    for nm,c in sorted(agg(rows).items(), key=lambda v:-v[1]['W']/v[1]['G']):
        n=c['G']
        print(f"{nm:10} {n:3} {c['W']:3} {100*c['W']/n:5.1f} {c['K']:3} {c['D']:3} {c['K']/n:4.2f} {c['total_ms']/max(1,c['n']):5.2f} {c['p95']/n:5.2f} {c['peak_ms']:5.1f} {c['err_timeout']:3} {c['Boxes']:3}",*(c[k] for k in ('K_bullet','K_guided','K_frag','K_laser','by_bullet','by_guided','by_frag','by_laser','self')))
    for opp in ['old','base','live','chosen','gemini','deepseek']+sorted(set(n for r in rows for n in r['names'] if n.startswith('v') and n!=name)):
        q=compare(rows,name,opp)
        if q:print(q)
    if block:
        for start in range(0,max(r['i'] for r in rows)+1,block):
            s=[r for r in rows if start<=r['i']<start+block]
            print('block',start,len(s),[(k,c['W'],c['K']) for k,c in agg(s,group=True).items()])
if __name__=='__main__':report(sys.argv[1],sys.argv[2],int(sys.argv[3]) if len(sys.argv)>3 else 0)
