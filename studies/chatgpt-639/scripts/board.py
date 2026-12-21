from metrics import *
def board(tag,n,ref='chosen',size=50):
    rs=sorted(load(tag),key=lambda r:r['i'])
    if not rs:return
    m=agg(rs,group=ref=='old')
    def fmt(x):
        a=m[x];return f"{x} {a['W']}W {a['K']}K {a['D']}D {a['self']}S {a['total_ms']/a['n']:.2f}ms {a['err_timeout']}err"
    print(tag,len(rs),fmt(n),fmt(ref),'others',[(k,c['W']) for k,c in m.items() if k not in (n,ref) and c['W']])
    print(compare(rs,n,ref), 'ff',sum(bool(r['ff']) for r in rs),'all errors',sum(sum(v for k,v in c.items() if k.startswith('err_')) for c in m.values()))
    if len(rs)>size:
        blocks=[]
        for j in range(0,len(rs),size):
            s=agg(rs[j:j+size],group=ref=='old')
            blocks.append((s[n]['W'],s[ref]['W']))
        print(blocks)
if __name__=='__main__':board(*sys.argv[1:])
