"""Fast regression checks for the solo movement experiment; no opponent code."""
from unittest import TestCase, main
from unittest.mock import patch
from math import inf, pi
from time import perf_counter
from tankarena.match import plan_round
from tankarena.rules import Rules
from bots import bot_chatgpt as current
import solo_turnexit as candidate
import inspect

class CloseTests(TestCase):
    def setUp(self):
        arena=plan_round(4399,3,1,set()).arena.public()
        self.bot=candidate.Strategy(dict(arena=arena,rules=Rules(powerups_enabled=True).public(),self_id=0))
        self.drive=self.bot.driving
        self.gun=self.bot.gunnery
        self.pose=(200.,200.,pi/2)
        self.ray=candidate.Leg(0.,15.,161.,200.,6.,0.,0,False)
        self.best=self.plan((0,0),0,20)
        self.side=self.plan((1,0),3.416,19)

    def plan(self,control,dy,value):
        path=[(200.,200.+dy*i,pi/2) for i in range(candidate.DODGE_TICKS+1)]
        return candidate.Maneuver(control,path,candidate.Exposure([]),value)

    def test_direct_ray_only_when_there_is_time_to_get_out(self):
        # Standing still is hit just before step four. Moving at full speed
        # escapes this shot after an initial two-tick turn by the shooter.
        with patch.object(self.drive,'next_shots',return_value=[(self.ray,2)]):
            self.assertIs(self.drive.preempt([self.best,self.side],[],self.gun,inf),self.side)
            self.assertIs(self.drive.preempt([self.side,self.best],[],self.gun,inf),self.side)
            self.side.exposure.contacts=[(12,1)]
            self.assertIs(self.drive.preempt([self.best,self.side],[],self.gun,inf),self.best)
            self.side.exposure=candidate.Exposure([],margin=0.01)
            self.assertIs(self.drive.preempt([self.best,self.side],[],self.gun,inf),self.best)

    def test_wall_other_gun_and_deadline(self):
        close_wall=candidate.Leg(0.,1.,161.,200.,6.,0.,0,True)
        cross=candidate.Leg(0.,15.,200.,170.,0.,6.,0,False)
        for rays in ([],[(close_wall,0)],[(self.ray,2),(cross,0)]):
            with patch.object(self.drive,'next_shots',return_value=rays):
                self.assertIs(self.drive.preempt([self.best,self.side],[],self.gun,inf),self.best)
        with patch.object(self.drive,'next_shots',side_effect=AssertionError):
            self.assertIs(self.drive.preempt([self.best,self.side],[],self.gun,perf_counter()-1),self.best)

    def test_no_second_charge_or_more_than_two_distinct_alternatives(self):
        also=self.plan((0,0),3.4,19)
        second=self.plan((1,1),0,18)
        third=self.plan((-1,1),0,17)
        with patch.object(self.drive,'next_shots',return_value=[(self.ray,2)]):
            self.assertIs(self.drive.preempt([self.best,also,second,third,self.side],[],self.gun,inf),self.best)
            self.assertEqual(self.best.value,20)
            self.assertEqual(self.side.value,19)

    def test_preserve_gunnery_guidance_and_input(self):
        for name in ('Pilot','Gunnery','Defense','Burst','Navigation','Opponents','Physics'):
            self.assertEqual(inspect.getsource(getattr(candidate,name)),inspect.getsource(getattr(current,name)))
        for method in ('lanes','plan','remember'):
            self.assertEqual(inspect.getsource(getattr(candidate.Driving,method)),inspect.getsource(getattr(current.Driving,method)))

if __name__=='__main__':main()
