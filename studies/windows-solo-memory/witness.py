"""Look for action differences on the same public observations after a real match.

This is an ablation, not a reconstructed log of past invocations. Replays
preserve physical inputs but not the exact cadence of agent decisions. Disable
the wall clock inside the offline test process only to rule out timing noise.
"""
from records import *
from forecast import write_csv
from copy import deepcopy
from hashlib import sha256
from types import MethodType
from importlib import import_module
from collections import Counter

def setup(module,bot,compare_to):
    if compare_to=='base':
        bot.opponents.predict=MethodType(base.Opponents.predict,bot.opponents)
    elif compare_to=='prior':
        book_type=import_module('solo_prior').MotionBook
        for book in bot.opponents.books.values():
            book.alternatives=MethodType(book_type.alternatives,book)
    elif compare_to=='no_lead':
        bot.gunnery.lead=MethodType(base.Gunnery.lead,bot.gunnery)
    elif compare_to=='uncalibrated':
        for memory in bot.opponents.memory.values():
            memory.apply=lambda *_: None
    elif compare_to=='no_followup':
        bot.driving.followup=lambda *_: []
    elif compare_to=='fixed_interval':
        bot.driving.followup=MethodType(import_module("solo_wake").Driving.followup,bot.driving)
    elif compare_to=='lanes':
        bot.driving.lanes=MethodType(base.Driving.lanes,bot.driving)
    else:raise KeyError(compare_to)

def sample(bot,obs):
    trace={}
    def predict(*args):
        fn(*args)
        enemy=args[0][0]
        if hasattr(enemy,'sight'):
            trace['sight']=enemy.sight
        trace['branches']=[(q.weight,q.path[8],q.path[16]) for q in enemy.branches]
    fn=bot.opponents.predict
    plan=bot.driving.plan
    gun=bot.gunnery.lead
    lane=bot.driving.lanes
    def aim(*args):
        pt=gun(*args)
        trace['lead']=pt
        return pt
    def drive(*args):
        result=plan(*args)
        trace['rank']=result[0].control
        return result
    def lines(*args):
        result=lane(*args)
        trace['lines']=result
        return result
    bot.opponents.predict=predict
    bot.driving.plan=drive
    if hasattr(bot.driving,'followup'):
        previous=bot.driving.followup
        def mark(*args):
            tracers=previous(*args)
            trace['followup']=tracers
            return tracers
        bot.driving.followup=mark
    bot.driving.lanes=lines
    bot.gunnery.lead=aim
    a=bot.decide(obs)
    del bot.opponents.predict,bot.driving.plan,bot.driving.lanes,bot.gunnery.lead
    if 'followup' in bot.driving.__dict__:
        del bot.driving.followup
    return (a['move'],a['turn'],a['fire'],a['missile_turn']),trace,a['hold_ticks']

def work(args):
    rec,name,ablation=args
    mod=import_module('solo_'+name)
    base.perf_counter=mod.perf_counter=lambda:0.
    seat=rec['seat']
    g,streams,pens,_=game_info(rec['series_id'])
    bot=mod.Strategy(dict(self_id=seat,rules=g.rules.public(),arena=g.arena.public()))
    stats=Counter()
    due=latest=-1000
    prev=None
    last_angle=0.
    while not g.reason:
        t=g.tick
        actions=controls(streams,t)
        if seat not in actions:break
        own=actions[seat]
        cmd=own.move,own.turn,own.fire,own.missile_turn
        if t%2==0 or prev!=cmd:
            obs=g.snapshot(seat)
            me=tank(obs,seat)
            if me is None:break
            close=min((dist(me,v) for v in obs['tanks'] if v['id']!=seat),default=9999)
            if (t>=due and 20<close<215 and not me['item'] and not obs['guided_projectile']
                    and not obs['burst_projectile'] and (t%6==0 or cmd!=prev)):
                bot.last_fire,bot.last_angle=latest,last_angle
                if prev:bot.driving.last=prev[:2]
                other=deepcopy(bot,{id(bot.p):bot.p,id(bot.p.maze):bot.p.maze})
                setup(mod,other,ablation)
                a,trace,hold=sample(bot,obs)
                b,plain,_=sample(other,obs)
                due=t+hold
                stats['checks']+=1
                field={'no_lead':'lead','lanes':'lines','fixed_interval':'followup','no_followup':'followup'}.get(ablation,'branches')
                if trace.get(field)!=plain.get(field):
                    stats['active']+=1
                    if 'first' not in stats:stats['first']=t
                    if trace.get('rank')!=plain.get('rank'):stats['reorder']+=1
                    if a!=b:
                        stats['changed']+=1
                        if a==cmd:
                            stats['confirmed']+=1
                            stats['at']=t
                            stats['change']=''.join(map(str,a))+' / '+''.join(map(str,b))
                            break
                if stats['checks']>=160:break
            else:
                bot.opponents.observe(obs)
        prev=cmd
        events=g.step(actions,pens.get(t))
        if any(ev['kind']=='eliminated' and ev['seat']==seat for ev in events):break
        if any(ev['kind']=='shot' and ev['seat']==seat and ev['projectile']=='bullet' for ev in events):
            latest=t
            v=tank(g.snapshot(seat),seat)
            if v:last_angle=v['angle']
    return dict(**rec,name=name,ablation=ablation,**stats)

def jobs(name,ablation,groups):
    fp=sha256((root/('solo_'+name+'.py')).read_bytes()).hexdigest()
    with connect() as db:
        rows=db.execute("""SELECT l.series_id,l.batch,l.case_no,l.arm,s.seat,s.bot_sha FROM lab_series l JOIN round_stats s USING(series_id)
        JOIN series g ON l.series_id=g.id WHERE l.owner='ChatGPT' AND s.bot_name='Candidate' AND l.batch LIKE ?
        AND g.settled_at IS NOT NULL ORDER BY l.batch,l.case_no""",('win-mem-'+name+'-%',)).fetchall()
    for row in rows:
        if groups and not any(('-'+v+'-') in row['batch'] for v in groups):continue
        assert row['bot_sha']==fp[:8]
        yield dict(row),name,ablation

if __name__=='__main__':
    name,mode,*groups=sys.argv[1:]
    target=root/('witness-'+name+'-'+mode+'.jsonl')
    items=[json.loads(s) for s in target.read_text(encoding='utf8').splitlines()] if target.exists() else []
    done={r['series_id'] for r in items}
    todo=[x for x in jobs(name,mode,groups) if x[0]['series_id'] not in done]
    for item in maps(work,todo,n=1):
        items.append(item)
        with target.open('a',encoding='utf8',newline='\n') as f:f.write(json.dumps(item)+'\n')
        if len(items)%20==0:print(name,mode,len(items),flush=True)
    print(name,mode,len(items),*(sum(bool(r.get(k)) for r in items) for k in ('active','reorder','changed','confirmed')))
