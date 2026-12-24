"""Identify simultaneous shot owners blocking constant escapes, conditioned on a fatal direct shot."""
from traffic import *
def compute(v,rec):
    init,frames,events=read(rec)
    seat=rec['seat']
    bot=base.Strategy(init)
    start=v['born']+1
    death=v['death']
    owner=v['opponent']
    key=next(e['id'] for e in events if e['kind']=='shot' and e['tick']==start-1 and e['seat']==owner)
    d=bot.defense
    p=bot.p
    trace=[]
    for diff in (-15,-9,-5,-2,-1,0):
        t=start+diff
        if t<0:continue
        obs=frames[t]
        m=tank(obs,seat)
        pose=m['x'],m['y'],m['angle']
        tracked={s['id']:s for s in obs['projectiles']}
        bins=d.forecast(obs,pose,[],inf).bins
        horizon=min(death-t+1,base.DODGE_TICKS)
        options=[]
        for ctrl in base.CONTROLS:
            path=p.path(pose,ctrl,horizon,p.radius)
            hits={}
            for j in range(1,horizon+1):
                for seg in bins[j]:
                    if seg.key in hits:continue
                    hit=base.sweep_circle(seg.x,seg.y,seg.dx,seg.dy,*path[j][:2],seg.radius)
                    if not base.before_wall(hit,seg.wall):continue
                    src=tracked.get(seg.key)
                    who='frag' if src is None else ('last' if src['id']==key else 'own' if src['owner_id']==seat
                                                   else 'volley' if src['owner_id']==owner else 'third')
                    hits[seg.key]=dict(step=j,owner=who)
            ranked=sorted(hits.values(),key=lambda x:x['step'])
            if ranked and ranked[0]['step']<=m['shield_ticks']:ranked.pop(0)
            options.append(set(h['owner'] for h in ranked))
        count=Counter()
        for blocked in options:
            if not blocked:count['free']+=1
            if 'last' in blocked:continue
            count['dodge']+=1
            for who in blocked:count[who]+=1
            for who in ['own','volley','third','frag']:
                if blocked=={who}:count['only_'+who]+=1
        trace.append(dict(diff=diff,shield=m['shield_ticks'],**count))
    return dict(batch=v['batch'],case=v['case'],part=v['part'],age=v['age'],reason=v['reason'],crowd=v['crowd'],trace=trace)

if __name__=='__main__':
    all_rec=json.loads((root/'escape-times.json').read_bytes())
    parts={p:{(v['batch'],v['case_no']):v for v in subjects(p)} for p in ('learn','check','duel')}
    records=[compute(r,parts[r['part']][r['batch'],r['case']]) for r in all_rec if r['reason'] in ('after','prior')]
    chosen=[v for v in records if v['reason']=='after' and not v['trace'][-1].get('free')]
    print('constrained',len(chosen))
    for who in ('own','volley','third','frag'):
        print(who,sum(bool(v['trace'][-1].get(who)) for v in chosen),
            'could dodge removing it',sum(bool(v['trace'][-1].get('only_'+who)) for v in chosen))
    for r in ('after','prior'):
        print(r,'ticks -15 -9 -5 -2 -1 0 with <=1 free choice',
              *[sum(v['trace'][i].get('free',0)<=1 for v in records if v['reason']==r and len(v['trace'])==6)
                for i in range(6)])
    (root/'traffic-owners.json').write_text(json.dumps(records,separators=(',',':'))+'\n',encoding='utf8',newline='\n')
