"""Local tests for visible-launch history and second-shot scoring."""
import unittest
from math import pi
import solo_wake as fixed
import solo_pulse as learned

class Open:
    @staticmethod
    def clear(*args):return True
    @staticmethod
    def sweep(*args):return None

class Physics:
    magazine=8
    reload=180
    regen=60
    turn_step=0.103
    radius=14
    bullet_radius=2
    bullet_step=6
    speed={-1:-3.4,0:0,1:3.4}
    maze=Open()

    def movement(self,*args):return 0
    def muzzle(self,pose,radius):return (81.,100.)

def view(t,shots):
    tanks=[dict(id=i,x=100.,y=100.,angle=pi,vx=0,vy=0,shield_ticks=0) for i in (1,2)]
    return dict(tanks=tanks,boxes=[],tick=t,projectiles=[dict(id=k,owner_id=j,kind='bullet') for k,j in shots])

class Tests(unittest.TestCase):
    def test_sample_clock(self):
        p=learned.Opponents(Physics(),0)
        p.observe(view(0,[]))
        for t in range(1,10):
            p.observe(view(t,[(i,1) for i in range(1,t+1,2)]+[(50,2)]))
        a,b=p.tracks[1],p.tracks[2]
        self.assertEqual((a.repeats,b.repeats),(4,0))
        self.assertLess(a.cadence,2.5)
        self.assertEqual(b.cadence,5.0)
        self.assertEqual(a.ammo,3)
        p.observe(view(15,[(52,1)]))
        self.assertEqual(p.tracks[1].repeats,4)
        self.assertEqual(p.tracks[1].cadence,a.cadence)
        self.assertFalse(learned.Opponents(Physics(),0).tracks)

    def test_no_false_windows(self):
        p=learned.Opponents(Physics(),0)
        p.observe(view(1,[(0,1)]))
        p.observe(view(2,[(0,1)]))
        p.observe(view(3,[(0,1)]))
        self.assertEqual(p.tracks[1].ammo,7)
        self.assertEqual(p.tracks[1].repeats,0)

    def test_timing(self):
        tr=learned.Track((100.,100.,pi),10,0,last_shot=9,ammo=4,repeats=2,cadence=2.0)
        e=learned.Enemy(1,tr)
        e.branches=[learned.Hypothesis(1.,[tr.pose]*40)]
        p=Physics()
        def release(mod,shield=0):
            lines=mod.Driving(p,None).followup((9.,100.,0.),[e],shield)
            return lines[0][0] if lines else None
        self.assertLess(release(learned),release(fixed))
        tr.repeats=0
        self.assertEqual(release(learned),release(fixed))
        self.assertIsNone(release(learned,32))
        tr.ammo=0
        self.assertIsNone(release(learned))
        tr.ammo=1
        tr.guiding=True
        self.assertIsNone(release(learned))
        tr.guiding=False
        tr.last_shot=-20
        self.assertIsNone(release(learned))
if __name__=='__main__':unittest.main()
