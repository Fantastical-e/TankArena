"""Structural and public-observation regressions for phase-limited targeting."""
import inspect
import unittest
from unittest.mock import patch
from tankarena.match import plan_round
from tankarena.replay import Game
from tankarena.rules import Rules
from test_tactics import original
import solo_bend as bend
import solo_slip as slip
import solo_relay as relay
import solo_crowd as crowd
import solo_front as front
import solo_salvo as salvo

def start(mod,n):
    row=plan_round(4399,n,1,set())
    g=Game(row.arena,Rules(powerups_enabled=True),range(n),int(row.item_seed))
    return mod.Strategy(dict(arena=g.arena.public(),rules=g.rules.public(),self_id=0)),g.snapshot(0)

class Checks(unittest.TestCase):
    def test_pilot_and_attack(self):
        for mod in (slip,bend,crowd,relay):
            for x in ('Pilot','Burst','Strategy.attack','Driving'):
                def src(m):
                    f=m
                    for field in x.split('.'):f=getattr(f,field)
                    return inspect.getsource(f)
                self.assertEqual(src(original),src(mod))
        self.assertEqual(inspect.getsource(crowd.Navigation),inspect.getsource(original.Navigation))
        self.assertEqual(inspect.getsource(relay.Navigation),inspect.getsource(front.Navigation))
        for mod in (relay,crowd):
            self.assertEqual(inspect.getsource(mod.Gunnery),inspect.getsource(salvo.Gunnery))

    def test_restriction(self):
        for mod in (crowd,relay):
            for n in (2,3,5):
                for since in (1,20,21):
                    b,o=start(mod,n)
                    me=next(q for q in o['tanks'] if q['id']==0)
                    me['active_projectiles']=1
                    b.last_fire=o['tick']-since
                    with patch.object(b.gunnery,'surviving_paths',return_value=None) as branch:
                        b.decide(o)
                        self.assertEqual(branch.call_count,int(n>2 and since<=20))
    def test_approach(self):
        for mod in (slip,bend):
            b,o=start(mod,2)
            x,y=b.p.maze.centers[0]
            path=[(x,y,0)]*(mod.DODGE_TICKS+1)
            for i in range(3):
                shot=dict(id=i,owner_id=1,kind='guided',angle=0,life_ticks=12,x=x-19+10*i,y=y)
                hz=mod.Hazards([[] for _ in path],[],[shot],[],False,True)
                risk=b.defense.evaluate(path,hz)
                self.assertEqual(risk.first_likely,1)
                self.assertGreater(risk.soft,0)
                self.assertEqual(risk.contacts,[])
    def test_no_incoming(self):
        for mod in (slip,bend):
            b,o=start(mod,2)
            ref,_=start(original,2)
            self.assertEqual(ref.decide(o),b.decide(o))

if __name__=='__main__':unittest.main()
