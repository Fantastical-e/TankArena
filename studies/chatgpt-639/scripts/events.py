from arena import *
from tankarena.engine import Game
from tankarena.replay import unpack_replay,decode_action,compute_final_hash
from math import pi,atan2,hypot
def rows(tag):
    return sorted(load(tag),key=lambda r:r['i'])
def read(tag,r):
    rec=json.loads((D/tag/f"{r['i']:04}.json").read_text())
    re=rec['replay']
    bufs,ff=unpack_replay(base64.b64decode(re['action_blob']),re['forfeits_json'])
    plan=plan_round(r['seed'],len(r['names']),1,set())
    return Game(plan.arena, Rules(powerups_enabled=True), range(len(bufs)),plan.item_seed),bufs,ff,re,rec['events']
def frames(tag,r):
    g,bufs,ff,re,ev=read(tag,r)
    while not g.reason:
        t=g.tick
        actions={s:decode_action(b[t]) for s,b in enumerate(bufs) if t<len(b)}
        events=g.step(actions,ff.get(t))
        yield g,events,actions
    assert compute_final_hash(g)==re['final_hash']
def cell(g,x,y):return int(y//80)*14+int(x//80)
def gap(a,b):return hypot(a.x-b.x,a.y-b.y)
def report(tag,wanted):
    counts=defaultdict(Counter)
    for r in rows(tag):
        names=r['names'];i=r['i']
        if wanted!='all' and wanted not in names:continue
        init={};pick={};locked={};self_ks=[];spawns={}; travel={};active=5;detail=''
        for g,events,actions in frames(tag,r):
            for e in events:
                k=e['kind'];s=e.get('seat');t=g.tick-1
                if k=='box_spawned':
                    init[e['id']]=g.tick
                    o=cell(g,e['x'],e['y'])
                    travel[e['id']]={a.id:g.cell_dist[cell(g,a.x,a.y)][o] for a in g.alive()}
                    closest=min(travel[e['id']].values(),default=1000)
                    for seat,dist in travel[e['id']].items():
                        c=counts[names[seat]]
                        c['seen']+=1
                        c['near']+=dist==closest
                        c['near2']+=dist<=closest+1
                if k=='pickup':
                    pick[s]=t;vs=travel[e['id']];a=vs.get(s,0);b=min(vs.values(),default=100)
                    c=counts[names[s]];c['won']+=1;c['first']+=a==b;c['first2']+=a<=b+1
                if k=='eliminated':
                    active-=1
                    h=e['hits'][0];a=h['owner_id'];p=h['projectile']
                    v=g.tanks[s];enemy=g.tanks[a]
                    vt=cell(g,v.x,v.y);et=cell(g,enemy.x,enemy.y)
                    gd=g.cell_dist[vt][et]
                    direct=g.walls.clear(v.x,v.y,enemy.x,enemy.y,0)
                    dist=round(gap(v,enemy));c=counts[names[s]]
                    c['elim']+=1;c['empty']+=int(not e['ammo']);c['late']+=active<=1
                    c[f"d{p}"]+=1
                    c['first10']+=t<600
                    if p=='bullet':
                        c['direct']+=int(h['bounces']==0);c['bclose']+=int(dist<120)
                    if names[s]==wanted:
                        detail=f"{i:02} {t:4} {active+1} {p:6}b{h['bounces']} {names[a]:10} {gd:2} {dist:3}px {'vis' if direct else 'hid'} ammo{e['ammo']} {e['item'] or e['controlling'] or '-':6} dt{t-pick.get(a,-9999)}"
                    if names[a]==wanted:self_ks.append(p)
        if wanted!='all':print(detail or f"{i:02} WIN", *self_ks)
    for name,c in counts.items():
        print(name,' '.join(f'{k}={v}' for k,v in c.items() if v))
if __name__=='__main__':report(*sys.argv[1:])
