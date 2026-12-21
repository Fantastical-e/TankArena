from metrics import *
def danger(taglist,players):
    out=defaultdict(Counter)
    for tag,rs in taglist:
        for r in rs:
            ns=r['names'];active=set(ns);picks={}
            events=json.loads((D/tag/f"{r['i']:04}.json").read_text())['events']
            for e in events:
                t=e['tick'];k=e['kind']
                if k not in ('pickup','eliminated'):continue
                name=ns[e['seat']]
                if k=='pickup':
                    key=e['item'];picks[name,key]=t
                    for p in players:
                        if p in active and name!=p:out[p]['exposed_'+key]+=1
                    continue
                active.remove(name)
                if name not in players:continue
                c=out[name]
                owners={h['owner_id'] for h in e['hits'] if h['owner_id'] is not None}
                if len(owners)!=1:continue
                foe=ns[next(iter(owners))]
                key=e['hits'][0]['projectile']
                if key=='frag':key='burst'
                if foe==name:
                    c['self_'+key]+=1
                    continue
                c['lost_'+key]+=1
                if key=='bullet':
                    c['line']+=int(not e['hits'][0]['bounces'])
                    continue
                if (foe,key) in picks:
                    c['paired_'+key]+=1
                    c['fast_'+key]+=int(0<=t-picks[foe,key]<=180)
    return out
def section(datasets,new,ref='chosen'):
    risk=danger(datasets,(new,ref))
    lines=['### 敌方拿到道具后的前三秒\n',
           '| 坦克 | 敌人拿手控弹时存活 | 3 秒内遭其手控弹击杀 | 敌人拿爆裂弹时存活 | 3 秒内遭其爆裂弹击杀 | 普通弹零反弹直击死 |',
           '|---|---:|---:|---:|---:|---:|']
    for name,label in [(new,'新版'),(ref,'主分支')]:
        a=risk[name]
        lines.append(f"| {label} | {a['exposed_guided']} | {a['fast_guided']} | {a['exposed_burst']} | {a['fast_burst']} | {a['line']} |")
    lines.append('\n统计敌方拾取时该车仍存活的事件，按拾取者、武器和 180 步时间窗匹配其后的阵亡，不含自杀和多人同时致死。每局可多次遇到拾取事件。\n')
    return lines
if __name__=='__main__':
    seq=[(t,load(t)) for t in sys.argv[2:]]
    print(*section(seq,sys.argv[1]),sep='\n')
    for n,c in danger(seq,(sys.argv[1],'chosen')).items():print(n,dict(c))
