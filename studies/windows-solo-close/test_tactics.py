"""Focused invariants for the public single-file controllers, no rival policy imports."""
import inspect, unittest, random
from math import pi
from time import perf_counter
from unittest.mock import patch
from tankarena.match import plan_round
from tankarena.rules import Rules
from bots import bot_chatgpt as original
import solo_edge as edge
import solo_hub as hub
import solo_window as window
import solo_cross as cross
import solo_fuseguard as guard

def bot(mod):
    setup=plan_round(4399,3,1,set()).arena.public()
    return mod.Strategy(dict(arena=setup,rules=Rules(powerups_enabled=True).public(),self_id=0))

class Tactics(unittest.TestCase):
    def test_pilot_and_safety(self):
        for m in (edge,hub,window,cross):
            for x in ('Pilot','Defense','Physics','Driving','Opponents'):
                self.assertEqual(inspect.getsource(getattr(m,x)),inspect.getsource(getattr(original,x)))
            self.assertEqual(inspect.getsource(m.Burst.detonate),inspect.getsource(original.Burst.detonate))
    def test_duel_and_buffer(self):
        for m in (edge,hub):
            b=bot(m)
            pos=(*b.p.maze.centers[0],0)
            e=m.Enemy(1,m.Track((*b.p.maze.centers[-1],0),0,1))
            e.track.anchor=e.pose[:2]
            me=dict(shield_ticks=0,item=None,ammo=8)
            ob=dict(tick=80,boxes=[],projectiles=[],time_left_ticks=8000,burst_projectile=None,guided_projectile=None)
            with patch.object(b.navigation,'screen' if m is edge else 'junction',return_value=None) as call:
                b.navigation.plan(pos,me,[e],ob)
                call.assert_not_called()
                e2=m.Enemy(2,m.Track((*b.p.maze.centers[-3],0),0,0))
                b.navigation.plan(pos,me,[e,e2],dict(ob,time_left_ticks=900))
                call.assert_not_called()
                b.navigation.plan(pos,me,[e,e2],ob)
                call.assert_called_once()
    def test_no_withdrawal_from_short_range(self):
        for m in (edge,hub):
            b=bot(m)
            p=(*b.p.maze.centers[0],0)
            t=m.Enemy(1,m.Track((p[0]+40,p[1],pi),0,1))
            u=m.Enemy(2,m.Track((*b.p.maze.centers[-1],0),0,1))
            if m is edge:self.assertIsNone(b.navigation.screen(p,[t,u]))
            else:self.assertIsNone(b.navigation.junction(p,[t,u],10))
    def test_burst_returns_to_original_after_wait(self):
        for m in (window,cross):
            rng=random.Random(4399)
            b=bot(m)
            p=b.p
            count=0
            for i in range(80):
                origin=(*rng.choice(p.maze.centers),rng.random()*2*pi)
                target=(*rng.choice(p.maze.centers),rng.random()*2*pi)
                enemy=m.Enemy(1,m.Track(target,i,1))
                b.opponents.predict([enemy],1,perf_counter()+1)
                plans=[]
                for action in m.CONTROLS:
                    path=p.path(origin,action,m.DODGE_TICKS,p.radius)
                    plans.append(m.Maneuver(action,path,m.Exposure([]),0))
                b.burst.age=120
                with patch.object(original,'perf_counter',return_value=0),patch.object(m,'perf_counter',return_value=0):
                    ref=original.Burst(p,b.gunnery).launch(plans,[enemy],0,1)
                    r=b.burst.launch(plans,[enemy],0,1)
                    self.assertEqual((ref[0].control,ref[1]),(r[0].control,r[1]))
                count+=int(r[1])
            self.assertGreater(count,0)

    def test_unsafe_fragment_exit_never_bypasses_trajectory_check(self):
        b=bot(guard)
        p=b.p
        start=(*p.maze.centers[0],0)
        near=(start[0]+20,start[1],0.)
        distant=(start[0]+280,start[1],0.)
        en=guard.Enemy(1,guard.Track(distant,10,0))
        en.branches=[guard.Hypothesis(1.0,[distant]*75)]
        plan=guard.Maneuver((0,0),[start]*35,guard.Exposure([]),0)
        for own,hit,expected in ((105,1,False),(105,float('inf'),True),(40,float('inf'),False)):
            shot=dict(x=start[0]-own,y=start[1],vx=-200,vy=0,life_ticks=30)
            with patch.object(b.gunnery,'first_hit',return_value=hit):
                self.assertEqual(b.burst.detonate(shot,[plan],[en],0,perf_counter()+1)[1],expected)
    def test_block_early_explosion_but_allow_shielded_shot(self):
        b=bot(guard)
        p=b.p
        start=(180.,180.,0.)
        point=(218.,180.,0.)
        en=guard.Enemy(1,guard.Track(point,10,0))
        en.branches=[guard.Hypothesis(1.,[point]*75)]
        path=[(180.-i*2.,180.,0.) for i in range(35)]
        plan=guard.Maneuver((-1,0),path,guard.Exposure([]),0)
        b.burst.age=120
        # A second potential pass along a later segment is not a safe launch
        # when the first segment is an immediate body collision.
        early=guard.Leg(0.,10.,203.,180.,3.,0.,0,False)
        late=guard.Leg(26.,32.,234.,180.,-3.,0.,1,False)
        def leg_list(*args):
            return (early,) if args[2]==12 else (early,late)
        with patch.object(p,'legs',side_effect=leg_list),patch.object(p.maze,'clear',return_value=True):
            self.assertFalse(b.burst.launch([plan],[en],0,perf_counter()+1)[1])
            self.assertTrue(b.burst.launch([plan],[en],35,perf_counter()+1)[1])
            with patch.object(b.gunnery,'hit_time',return_value=float('inf')):
                self.assertTrue(b.burst.launch([plan],[en],0,perf_counter()+1)[1])

if __name__=='__main__':unittest.main()
