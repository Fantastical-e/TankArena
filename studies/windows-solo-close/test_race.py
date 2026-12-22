"""Check pickup prediction boundaries and make sure no deployed branch imports research tools."""
import inspect
from math import inf,pi
from unittest import TestCase,main
from unittest.mock import patch
from tankarena.match import plan_round
from tankarena.rules import Rules
from bots import bot_chatgpt as base
import solo_prelaser as laser
import solo_gate as gate
import solo_station as station

class PickupTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.arena=plan_round(4399,3,1,set()).arena.public()
        cls.init=dict(arena=cls.arena,rules=Rules(powerups_enabled=True).public(),self_id=0)

    def setUp(self):
        self.s=laser.Strategy(self.init)
        self.box=dict(kind='laser',x=240.,y=200.,life_ticks=300)
        self.enemy=laser.Enemy(1,laser.Track((210.,200.,0.),200,1))
        self.me=(440.,210.,pi)

    def lines(self,until=inf):
        with patch.object(self.s.p.maze,'sweep',return_value=None), patch.object(
                self.s.defense,'laser_lines',return_value=[(1,4,5,6,7)]):
            return self.s.defense.pickup_lines(self.box,self.me,[self.enemy],until)

    def test_predict_three_ticks_to_pickup_then_trigger(self):
        self.assertEqual(self.lines(),[(4,4,5,6,7)])
        self.assertEqual(self.lines(0),[])
        self.box['life_ticks']=2
        self.assertEqual(self.lines(),[])

    def test_nearer_self_guiding_and_moving_away(self):
        self.enemy.track.guiding=True
        self.assertEqual(self.lines(),[])
        self.enemy.track.guiding=False
        self.enemy.track.drive=-1
        self.assertEqual(self.lines(),[])
        self.enemy.track.drive=1
        self.me=(263.,200.,pi)
        self.assertEqual(self.lines(),[])

    def test_other_boxes_do_not_trigger(self):
        for k in ('shield','guided','burst'):
            self.box['kind']=k
            with patch.object(self.s.defense,'pickup_lines',side_effect=AssertionError):
                self.s.defense.forecast({'projectiles':[],'boxes':[self.box]},self.me,[self.enemy],inf)

    def test_unchanged_pilot_and_ballistics(self):
        for mod in [gate,laser,station]:
            for name in ('Pilot','Gunnery','Burst','Opponents'):
                self.assertEqual(inspect.getsource(getattr(mod,name)),inspect.getsource(getattr(base,name)))
            self.assertEqual(inspect.getsource(mod.Strategy),inspect.getsource(base.Strategy))

    def test_ordinary_route_unaffected_when_no_boxes(self):
        for mod in (laser,gate):
            bot=mod.Strategy(self.init)
            orig=base.Strategy(self.init)
            pose=(*bot.p.maze.centers[0],pi/2)
            for point in bot.p.maze.centers:
                self.assertEqual(bot.navigation.waypoint(pose,point,[]),orig.navigation.waypoint(pose,point,[]))

if __name__=='__main__':main()
