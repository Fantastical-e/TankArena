"""Timing, causal update and degenerate-path tests for forecast memory."""
import unittest
from types import SimpleNamespace
from solo_trace import ForecastMemory, Hypothesis

def track(t,x=0.,turn=0):
    return SimpleNamespace(tick=t,drive=1,turn=turn,pose=(x,0.,0.))

def samples(xs=(0,10,-10,20,35)):
    return [Hypothesis(.2,[(x,0.,0.)]*30) for x in xs]

class Tests(unittest.TestCase):
    def test_due_and_grade(self):
        mem=ForecastMemory()
        old=samples()
        mem.apply(track(0),old,14)
        mem.settle(track(13,35))
        self.assertFalse(mem.scores)
        mem.settle(track(14,35))
        self.assertEqual([b.weight for b in old],[.2]*5)
        self.assertFalse(mem.pending)
        updated=samples()
        mem.apply(track(15),updated,14)
        self.assertAlmostEqual(sum(b.weight for b in updated),1)
        self.assertEqual(updated[0].path[0][0],35)
        self.assertGreater(updated[0].weight,.2)
        for observer,turn in ((ForecastMemory(),0),(mem,1)):
            blank=samples()
            observer.apply(track(16,turn=turn),blank,12)
            self.assertEqual([b.weight for b in blank],[.2]*5)

    def test_silent(self):
        for xs,x,t in [([1]*5,1,14),([1,2,3,4,5],1,14),(range(0,50,10),100,14),
                       (range(0,50,10),10,19),(range(0,40,10),20,14)]:
            mem=ForecastMemory()
            mem.apply(track(0),samples(xs),14)
            mem.settle(track(t,x))
            self.assertFalse(mem.scores)

    def test_window(self):
        mem=ForecastMemory()
        for t in range(0,10800):
            me=track(t,10)
            mem.settle(me)
            paths=samples()
            mem.apply(me,paths,18)
            self.assertAlmostEqual(sum(b.weight for b in paths),1)
            self.assertLessEqual(len(mem.pending),4)
            self.assertTrue(all(q.weight>0 for q in paths))
        self.assertLessEqual(sum(mem.scores[True,False]),20.01)
        self.assertEqual(paths[0].path[0][0],10)
if __name__=='__main__':unittest.main()
