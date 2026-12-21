from metrics import *
from tankarena.replay import reconstruct_round
from tankarena import __version__
from tankarena.rules import RULESET
import csv
def verify(tag,rows):
    verifyfolder=D/tag
    verified=0
    layout=set()
    for r in rows:
        plan=plan_round(r['seed'],len(r['names']),1,set())
        assert plan.map_seed==r['mapseed'] and plan.arena.walls not in layout
        layout.add(plan.arena.walls)
        replay=json.loads((verifyfolder/f"{r['i']:04}.json").read_text())['replay']
        replay['action_blob']=base64.b64decode(replay['action_blob'])
        playback=reconstruct_round(dict(plan.arena.public(),spawns=plan.arena.spawns),Rules(powerups_enabled=True).public(),plan.item_seed,replay,sample_every=3600)
        q=playback['frames'][-1]
        assert playback['verified'] and playback['verification_scope']=='outcomes',(tag,r['i'],'hash')
        assert playback['reason']==r['result']['reason'] and playback['ticks']==r['result']['tick']
        assert q['kills']==[s['K'] for s in r['stats']] and q['deaths']==[s.get('D',0) for s in r['stats']]
        assert [int(num>0) for num,den in r['result']['scores']]==[s['W'] for s in r['stats']]
        assert all(x['requests']>=x['n']>0 for x in r['stats'])
        verified+=1
    assert sorted(r['i'] for r in rows)==list(range(len(rows)))
    print(tag,verified,'verified',flush=True)
    (verifyfolder/'verified.json').write_text(json.dumps(dict(version=__version__,rules=RULESET,games=verified,sha256=hashlib.sha256((verifyfolder/'results.jsonl').read_bytes()).hexdigest())))
def export(tag,rows):
    with (D/tag/'stats.csv').open('w',encoding='utf-8-sig',newline='') as w:
        out=csv.writer(w)
        out.writerow('场次,编号,种子,地图种子,座位,坦克,我方指纹,胜,击杀,阵亡,自杀,响应次数,计时样本,累计毫秒,平均毫秒,P95毫秒,超时,重启,判负,普通弹杀,激光杀,手控弹杀,母弹杀,碎片杀,普通弹阵亡,激光阵亡,手控弹阵亡,母弹阵亡,碎片阵亡,普通弹发射,获得激光,获得手控弹,获得爆裂弹,获得护盾,存活步数,对局步数'.split(','))
        for r in sorted(rows,key=lambda r:r['i']):
            for idx,(who,ss,v) in enumerate(zip(r['names'],r['stats'],r['versions'])):
                c=Counter(ss)
                out.writerow([tag,r['i'],str(r['seed']),str(r['mapseed']),idx,who,v if who not in std else '',c['W'],c['K'],c['D'],c['self'],c['requests'],c['n'],c['total_ms'],round(c['total_ms']/max(1,c['n']),5),c['p95'],c['err_timeout'],c['restarts'],r['ff'].get(str(idx),''),*[c[p+k] for p in ['K_','by_'] for k in ['bullet','laser','guided','burst','frag']],c['bullets'],*[c['get_'+k] for k in ['laser','guided','burst','shield']],c['survival'],r['result']['tick']])
if __name__=='__main__':
 for tag in sys.argv[1:]:
    rows=load(tag)
    if not rows:raise ValueError(tag)
    verify(tag,rows)
    export(tag,rows)
