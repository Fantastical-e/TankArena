"""Focused checks for Windows candidates. Run with PYTHONPATH set to project root."""
from math import pi

from unittest import TestCase, main
from unittest.mock import patch

from tankarena.match import plan_round
from tankarena.rules import Rules
from bots import bot_chatgpt as baseline
import solo_aim
import solo_cover
import solo_dry
import solo_spacing, solo_quick, solo_combo, solo_reserve

class Tests(TestCase):
    @classmethod
    def setUpClass(cls):
        arena=plan_round(4399,3,1,set()).arena.public()
        cls.init=dict(arena=arena,rules=Rules(powerups_enabled=True).public(),self_id=0)

    def route(self,mod,*,item=None,ammo=2,gap=120,heading=pi,regen=60,shot=99,
              enemy_item=None,uncertain=0,enemy_ammo=0,shield=0,active=False):
        s=mod.Strategy(self.init)
        origin=(200.,200.,pi)
        me=dict(item=item,ammo=ammo,shield_ticks=0)
        obs=dict(tick=100,boxes=[],projectiles=[],guided_projectile={} if active else None,burst_projectile=None)
        target=mod.Track((200.+gap,200.,heading),100,0,ammo=enemy_ammo,item=enemy_item,
                         regen_at=100+regen,last_shot=shot,shield=shield)
        if uncertain:
            target.uncertain_until=uncertain
        enemies=[mod.Enemy(1,target)]
        with patch.object(s.p.maze,'clear',return_value=True), patch.object(s.navigation,'sidestep',return_value=None), patch.object(s.navigation,'weapon_escape',return_value=None):
            route=s.navigation.plan(origin,me,enemies,obs)
        return s,route,target

    def test_dry_only_primary(self):
        s,route,t=self.route(solo_dry)
        self.assertTrue(t.dry_window)
        other=solo_dry.Track((220.,240.,pi),100,0)
        with patch.object(s.p,'muzzle',return_value=(220.,220.)),patch.object(s.p.maze,'sweep',return_value=None):
            lanes=s.driving.lanes((200.,200.,pi),[solo_dry.Enemy(1,t),solo_dry.Enemy(2,other)])
        self.assertEqual(len(lanes),1)
        self.assertEqual(lanes[0][-1],0.86*1.55)

    def test_guard(self):
        for args in [dict(ammo=0),dict(item='burst'),dict(uncertain=130),dict(enemy_ammo=1),
                     dict(enemy_item='laser'),dict(enemy_item='burst'),dict(active=True),
                     dict(shot=-68),dict(regen=18),dict(shield=20),dict(gap=301)]:
            with self.subTest(args=args):
                self.assertFalse(self.route(solo_dry,**args)[2].dry_window)

    def test_observation_gap(self):
        s=solo_dry.Strategy(self.init)
        obs=dict(projectiles=[],boxes=[],tanks=[dict(id=1,x=40.,y=40.,angle=0.,vx=0.,vy=0.,shield_ticks=0)])
        for tick in [1,4,9,10]:
            t=s.opponents.observe(dict(obs,tick=tick))[0].track
            self.assertEqual(t.uncertain_until,0 if tick<9 else 9+s.p.reload)

    def test_spacing(self):
        for item,heading,space in [('laser',pi,148),('burst',pi,112),('burst',0.,98)]:
            s=solo_spacing.Strategy(self.init)
            with patch.object(s.p.maze,'clear',return_value=True),patch.object(s.navigation,'sidestep',return_value=None):
                e=solo_spacing.Enemy(1,solo_spacing.Track((320.,200.,heading),100,0,last_shot=99))
                route=s.navigation.plan((200.,200.,0.),dict(ammo=2,item=item,shield_ticks=0),[e],
                    dict(tick=100,boxes=[],projectiles=[],guided_projectile=None,burst_projectile=None))
                self.assertAlmostEqual(320.-route.waypoint[0],space)

    def test_core(self):
        m=solo_cover.Strategy(self.init).p.maze
        for idx,active in enumerate(m.through):
            if active:
                self.assertGreaterEqual(sum(m.through[n] for n in m.links[idx]),2)

    def test_low_ammo(self):
        s=solo_combo.Strategy(self.init)
        baseline_bot=baseline.Strategy(self.init)
        rating=baseline.ShotRating(0.52,0,0,0.21)
        for ticks in (0,1,14,15,42):
            for ammo in (1,2,4):
                me=dict(ammo=ammo,regen_ticks=ticks,reload_ticks=150,active_projectiles=0)
                base=baseline_bot.shot_value(me,rating,0,100)
                actual=s.shot_value(me,rating,0,100)
                if 1<=ticks<=14 and ammo<=2:
                    self.assertGreater(actual,base)
                else:
                    self.assertEqual(actual,base)

    def test_unchanged_pilot(self):
        import inspect
        for m in [solo_aim,solo_spacing,solo_cover,solo_dry,solo_quick,solo_combo,solo_reserve]:
            for name in ['Pilot','Defense','Gunnery']:
                self.assertEqual(inspect.getsource(getattr(m,name)),inspect.getsource(getattr(baseline,name)))

if __name__=='__main__':
    main()
