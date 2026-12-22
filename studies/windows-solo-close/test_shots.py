"""Regression checks for the direct-shot screens. Only our two policies are loaded."""
import inspect
from math import pi
from time import perf_counter
from unittest import TestCase,main
from unittest.mock import patch
from tankarena.match import plan_round
from tankarena.rules import Rules
from bots import bot_chatgpt as base
import solo_trap
import solo_pin

def create(mod):
    arena=plan_round(4399,3,1,set()).arena.public()
    return mod.Strategy(dict(arena=arena,rules=Rules(powerups_enabled=True).public(),self_id=0))

class ShotTests(TestCase):
    def test_reuse_only_within_decision(self):
        for mod in (solo_pin,solo_trap):
            bot=create(mod)
            gun,p=bot.gunnery,bot.p
            victim=mod.Enemy(1,mod.Track((270.,200.,pi/2),10,1))
            memo={}
            with patch.object(p.maze,'sweep',return_value=None),patch.object(p.maze,'clear',return_value=True):
                count,gap=gun.replies((200.,200.,0.),[victim],memo,perf_counter()+1)
                self.assertEqual(gap,70)
                self.assertTrue(0<=count<=7)
                self.assertEqual(len(memo[1]),7)
                self.assertEqual(len(set(path[1] for path in memo[1])),1)
                self.assertEqual(len(set(path[2] for path in memo[1])),7)
                old=memo[1]
                gun.replies((199.,200.,0.),[victim],memo,perf_counter()+1)
                self.assertIs(old,memo[1])
                self.assertIsNone(gun.replies((200.,200.,pi),[victim],memo,perf_counter()+1))
                self.assertIsNone(gun.replies((20.,200.,0.),[victim],memo,perf_counter()+1))
    def test_deadline_and_wall(self):
        for mod in (solo_pin,solo_trap):
            bot=create(mod)
            e=mod.Enemy(2,mod.Track((266.,200.,0.),10,-1))
            paths={}
            self.assertIsNone(bot.gunnery.replies((200.,200.,0.),[e],paths,0))
            with patch.object(bot.p.maze,'clear',return_value=False):
                self.assertIsNone(bot.gunnery.replies((200.,200.,0.),[e],paths,perf_counter()+1))
            with patch.object(bot.p.maze,'clear',return_value=True),patch.object(bot.gunnery,'ray',return_value=()):
                self.assertIsNone(bot.gunnery.replies((200.,200.,0.),[e],paths,perf_counter()+1))
            self.assertFalse(paths)
    def test_close_guarantee_and_distance(self):
        for mod in (solo_pin,solo_trap):
            bot=create(mod)
            with patch.object(bot.p.maze,'sweep',return_value=None),patch.object(bot.p.maze,'clear',return_value=True):
                def escapes(x):
                    e=mod.Enemy(1,mod.Track((x,200.,pi/2),21,0))
                    return bot.gunnery.replies((200.,200.,0.),[e],{},perf_counter()+1)[0]
                self.assertEqual(escapes(236.),0)
                self.assertGreater(escapes(350.),1)
    def test_engine_independent_choices(self):
        for mod in (solo_pin,solo_trap):
            for key in ('Driving','Pilot','Burst','Defense','Navigation','Opponents'):
                self.assertEqual(inspect.getsource(getattr(mod,key)),inspect.getsource(getattr(base,key)))
            self.assertEqual(inspect.getsource(mod.Strategy.decide),inspect.getsource(base.Strategy.decide))
            self.assertEqual(inspect.getsource(mod.Gunnery.score),inspect.getsource(base.Gunnery.score))

if __name__=='__main__':main()
