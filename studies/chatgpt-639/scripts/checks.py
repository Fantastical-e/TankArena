import ast,importlib
from arena import *
from tankarena.engine import Game
from tankarena.protocol import Action
def check(name):
    mod=importlib.import_module(name)
    def pilot(src):
        return next(ast.dump(n) for n in ast.parse(src).body if isinstance(n,ast.ClassDef) and n.name=='Pilot')
    assert pilot(file(name).read_text())==pilot(file('chosen').read_text())
    plan=plan_round(4399,2,1,set())
    g=Game(plan.arena,Rules(powerups_enabled=True),range(2),plan.item_seed)
    for kind in ['guided','burst']:
        st=mod.Strategy(dict(self_id=0,arena=plan.arena.public(),rules=g.rules.public()))
        m=st.p.maze;nav=st.navigation
        # Sample a clear 3-cell corridor, a screened angle and a distant enemy.
        u,v=next((i,j) for i,ls in enumerate(m.links) for j,s in enumerate(m.distances[i])
                 if s==3 and m.clear(*m.centers[i],*m.centers[j],st.p.burst_radius))
        a,b=m.centers[u],m.centers[v]
        pose=(*a,mod.bearing(a,b))
        obs=g.snapshot(0);me,foe=obs['tanks']
        me.update(x=a[0],y=a[1],angle=pose[2]);foe.update(x=b[0],y=b[1],angle=mod.bearing(b,a))
        box=dict(id=16,kind=kind,x=b[0],y=b[1],life_ticks=500)
        obs.update(tick=820,boxes=[box])
        enemies=st.opponents.observe(obs)
        assert nav.plan(pose,me,enemies,obs).purpose=='cover'
        assert getattr(nav.box(pose,enemies,box,True),'purpose',None)!='cover'
        assert nav.box(pose,enemies,dict(box,x=a[0],y=a[1])).purpose=='box'
        obs.update(tick=821,boxes=[])
        enemies=st.opponents.observe(obs)
        assert enemies[0].track.item==kind
        assert nav.plan(pose,me,enemies,obs).purpose=='cover'
        assert nav.plan(pose,dict(me,shield_ticks=130),enemies,obs).purpose!='cover'
        assert nav.plan(pose,dict(me,item='laser'),enemies,obs).purpose!='cover'
        assert nav.weapon_escape(pose,enemies,dict(obs,tick=979)) is None
        if kind=='burst':
            hidden=next(pt for j,pt in enumerate(m.centers) if m.distances[u][j]<=4 and not m.clear(*a,*pt,4))
            assert nav.cover(pose,hidden,enemies,kind) is None
            foe['angle']+=math.pi
            facing_away=st.opponents.observe(dict(obs,tick=822))
            assert nav.weapon_escape(pose,facing_away,obs) is None
        obs.update(tick=823,projectiles=[dict(id=29,owner_id=1,kind='frag' if kind=='burst' else kind,x=b[0],y=b[1],vx=a[0]-b[0],vy=a[1]-b[1],life_ticks=100)])
        enemies=st.opponents.observe(obs)
        assert not enemies[0].track.item
        shot=obs['projectiles'][0];shot['kind']=kind
        assert nav.weapon_escape(pose,enemies,obs).purpose=='evade'
        shot['owner_id']=0
        assert nav.weapon_escape(pose,enemies,obs) is None
        shot.update(owner_id=1,vx=b[0]-a[0],vy=b[1]-a[1])
        assert nav.weapon_escape(pose,enemies,obs) is None
    for enabled in [True,False]:
        for n in [2,5]:
            p=plan_round(17017,n,1,set());rules=Rules(powerups_enabled=enabled)
            game=Game(p.arena,rules,range(n),p.item_seed)
            for s in range(n):
                st=mod.Strategy(dict(self_id=s,arena=p.arena.public(),rules=rules.public()))
                for tick in [0,599,601,4000,10799]:
                    game.tick=tick
                    o=game.snapshot(s)
                    before=json.dumps(o)
                    action=st.decide(o)
                    assert action['hold_ticks']<=o['time_left_ticks'] and before==json.dumps(o)
                    Action(**action)
    print(name,'OK',hashlib.sha256(file(name).read_bytes()).hexdigest()[:8],flush=True)
for arg in sys.argv[1:]:check(arg)
