"""Deterministic checks for single-round motion updates and the fixed control."""
import unittest
from types import SimpleNamespace
from itertools import product
from math import pi
import solo_echo as model
import solo_prior as fixed
import solo_pointer as aiming

P = SimpleNamespace(speed={-1:-2.5,0:0.,1:3.})
def track(t=0, d=1, turn=0, end=(0.,0.), angle=0.):
    return SimpleNamespace(pose=(*end,angle),drive=d,turn=turn,tick=t,turn_bias=0)

def observe(book,d,turn,offset,age=14,angle=0.,close=True):
    book.update(track(0,d,turn,angle=angle),P,close)
    book.update(track(age,d,turn,offset,angle),P,close)
    return book.bins.get((d,bool(turn),close))

class MotionTests(unittest.TestCase):
    def test_drive(self):
        for d,turn,offset,label in [
            (1,0,(40,0),0), (-1,0,(-28,0),0),(1,0,(5,0),1),(-1,0,(11,0),2),
            (1,1,(28,16),3),(1,-1,(28,-16),3),(-1,-1,(-28,16),3),
            (1,1,(28,-16),4),(1,-1,(28,16),4),(0,0,(0,0),0),(0,0,(26,0),2),
            (0,0,(-27,0),1),(0,1,(16,14),4),(0,-1,(-16,14),3)
        ]:
            with self.subTest(d=d,t=turn,p=offset):
                for module in (model,aiming):
                    values=observe(module.MotionBook(),d,turn,offset)
                    self.assertEqual(values,[float(i==label) for i in range(5)])
        self.assertEqual(observe(model.MotionBook(),1,1,(-16,28),angle=pi/2)[3],1)

    def test_incomplete(self):
        for age in (13,19,200):
            self.assertIsNone(observe(model.MotionBook(),1,0,(37,0),age))
        self.assertEqual(observe(model.MotionBook(),1,0,(37,0),18)[0],1)
        b=model.MotionBook()
        b.update(track(),P,False)
        b.update(track(16,end=(39.,0)),P,True)
        self.assertIn((1,False,False),b.bins)
        self.assertNotIn((1,False,True),b.bins)

    def test_limits_and_history(self):
        b=model.MotionBook()
        base=b.alternatives(track(),True)
        for t in range(10801):
            b.update(track(t),P,True)
            self.assertLessEqual(len(b.pending),5)
        self.assertLessEqual(len(b.bins),12)
        self.assertLess(sum(b.bins[1,False,True]),16.67)
        self.assertEqual(b.alternatives(track(),True)[0][-1],(0,0))
        self.assertEqual(b.alternatives(track(),False),base)
        self.assertEqual(model.MotionBook().alternatives(track(),True),base)
        ctrl=fixed.MotionBook()
        ctrl.bins=b.bins
        self.assertEqual(ctrl.alternatives(track(),True),base)
        self.assertNotEqual(ctrl.alternatives(track(),True),b.alternatives(track(),True))

    def test_all_contexts(self):
        b=model.MotionBook()
        for d,t,near in product((-1,0,1),(-1,0,1),(False,True)):
            tr=track(d=d,turn=t)
            alts=b.alternatives(tr,near)
            self.assertEqual(len(alts),5)
            self.assertAlmostEqual(sum(a[0] for a in alts),8)
            self.assertGreater(min(a[0] for a in alts),0)
            self.assertEqual([a[0] for a in alts],sorted([a[0] for a in alts],reverse=True))
if __name__=='__main__':unittest.main()
