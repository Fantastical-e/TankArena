"""Replay public frames to stress-test simple escape directions against concurrent traffic."""
from escape_times import example, base, tank, subjects, read, Counter, root, json
from records import game_info, controls
from math import inf

def survive(bot,pose,haz,shield,deadline,prefix=None):
    p=bot.p
    hard,late,clear,early=0,0,0,0
    for ctrl in base.CONTROLS:
        path=[pose]
        if prefix is not None:p.extend(path,prefix,1,p.radius)
        p.extend(path,ctrl,base.DODGE_TICKS-len(path)+1,p.radius)
        z=bot.defense.evaluate(path,haz)
        step,spent=z.outcome(shield)
        early+=int(not step or step>deadline)
        late+=int(not step or step>deadline+8)
        if not step:
            hard+=1
            clear+=int(not z.first_likely)
    return dict(stop=early,near=late,long=hard,quiet=clear)

def review(record,rec):
    init,frames,events=read(rec)
    seat=rec['seat']
    bot=base.Strategy(init)
    _,streams,_,_=game_info(rec['series_id'])
    t0=record['born']+1
    t1=record['death']
    for i in range(0,t0,2):bot.opponents.observe(frames[i])
    history=[]
    for t in range(t0,t1+1):
        obs=frames[t]
        me=tank(obs,seat)
        pose=me['x'],me['y'],me['angle']
        enemies=bot.opponents.observe(obs)
        hazards=bot.defense.forecast(obs,pose,enemies,inf)
        action=controls(streams,t)[seat]
        actual=action.move,action.turn
        freedom=survive(bot,pose,hazards,me['shield_ticks'],t1-t+1)
        forced=survive(bot,pose,hazards,me['shield_ticks'],t1-t+1,actual)
        history.append(dict(t=t,move=actual,fire=action.fire,live=len(obs['projectiles']),
             alternate=freedom,recorded_first=forced))
    return {**record,'progress':history}

def show(records):
    for typ in ('after','prior'):
        items=[v for v in records if v['reason']==typ]
        print(typ,len(items),'initial and if retaining the recorded first action')
        for side in ('alternate','recorded_first'):
            print(side,*(sum(bool(v['progress'][0][side][k]) for v in items) for k in ('stop','near','long','quiet')))
        print('initial pressure',Counter(r['progress'][0]['live'] for r in items).most_common(6))
        print('fired later',sum(any(s['fire'] for s in v['progress']) for v in items))

if __name__=='__main__':
    all_rec=json.loads((root/'escape-times.json').read_bytes())
    parts={p:{(v['batch'],v['case_no']):v for v in subjects(p)} for p in ('learn','check','duel')}
    records=[review(r,parts[r['part']][r['batch'],r['case']]) for r in all_rec if r['reason'] in ('after','prior')]
    show(records)
    (root/'traffic.json').write_text(json.dumps(records,separators=(',',':'))+'\n',encoding='utf8',newline='\n')
