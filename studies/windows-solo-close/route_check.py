"""Check unopposed drive times on additional archived box starts, without recording new games."""
from pathlib import Path
from statistics import mean,median
import json,sys
from importlib import import_module
from contacts import root,batches,LocalHistory,DEFAULT_DB,base
from routes import recover,course
def run(limit,mods):
    p=root/'courses.jsonl'
    fixtures=[json.loads(l) for l in p.read_bytes().splitlines()] if p.exists() else []
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h:
        if len(fixtures)<limit:
            with h.connection() as db:
                rows=db.execute("""SELECT series_id,seat FROM round_stats JOIN lab_series USING(series_id)
                    WHERE bot_sha='32bf1201' AND survival_ticks>610 AND owner='ChatGPT'
                    AND batch IN ("""+','.join('?'*len(batches))+""")
                    ORDER BY case_no,batch""",batches).fetchall()
            done={r['series'] for r in fixtures}
            with p.open('a',encoding='utf8') as f:
                for sid,seat in rows:
                    if len(fixtures)>=limit:break
                    if sid in done:continue
                    scene=recover(h,sid,seat)
                    if scene:
                        fixtures.append(scene)
                        print(json.dumps(scene,separators=(',',':')),file=f,flush=True)
                        if len(fixtures)%100==0:print('start points',len(fixtures),flush=True)
        for name in ['main']+mods:
            mod=base if name=='main' else import_module('solo_'+name)
            out=root/f'courses-{name}.jsonl'
            have={s['series']:s for s in map(json.loads,out.read_bytes().splitlines())} if out.exists() else {}
            with out.open('a',encoding='utf8') as f:
                for scene in fixtures[:limit]:
                    sid=scene['series']
                    if sid in have: continue
                    data=h.get_replay_bundle(sid,1)
                    init=dict(arena=data['round']['arena'],rules=data['series']['rules'],self_id=scene['seat'])
                    ticks,decisions,ms=course(mod,init,scene)
                    have[sid]=dict(series=sid,ticks=ticks,decisions=decisions,ms=ms)
                    print(json.dumps(have[sid]),file=f,flush=True)
            values=[have[s['series']]['ticks'] for s in fixtures[:limit]]
            if name=='main': reference=values
            delta=[a-b for a,b in zip(values,reference)]
            print(name,len(values),'mean',round(mean(values),2),'p50',median(values),'capped',values.count(420),
                'faster/slower',sum(d<0 for d in delta),sum(d>0 for d in delta),'best/worst',min(delta),max(delta),
                'total gain',-sum(delta),flush=True)
if __name__=='__main__':run(int(sys.argv[1]),sys.argv[2:])
