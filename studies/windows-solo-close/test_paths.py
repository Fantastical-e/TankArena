"""Reproducible conservative checks for the positioning and follow-up shot trials."""
import inspect,unittest
from unittest.mock import patch
from math import pi
from time import perf_counter
import solo_salvo as salvo
import solo_spread as spread
import solo_front as front
import solo_sight as sight
import solo_lock as lock
from test_tactics import bot,original

class PathTests(unittest.TestCase):
    def test_first_shot_and_pilot(self):
        for mod in (salvo,spread,front,sight,lock):
            self.assertEqual(inspect.getsource(mod.Pilot),inspect.getsource(original.Pilot))
            self.assertEqual(inspect.getsource(mod.Defense),inspect.getsource(original.Defense))
            self.assertEqual(inspect.getsource(mod.Burst),inspect.getsource(original.Burst))
        self.assertEqual(inspect.getsource(salvo.Strategy.attack),inspect.getsource(original.Strategy.attack))

    def test_coverage_filter(self):
        for mod in (salvo,spread):
            b=bot(mod)
            en=mod.Enemy(1,mod.Track((288.,200.,pi),90,1))
            b.opponents.predict([en],1,perf_counter()+2)
            old=[x.weight for x in en.branches]
            gun=b.gunnery
            with patch.object(b.p.maze,'clear',return_value=True),patch.object(gun,'existing_coverage') as coverage:
                def run():
                    return gun.surviving_paths({},(200.,200.,0.),en,perf_counter()+2)
                coverage.return_value={}
                self.assertIsNone(run())
                coverage.return_value={(1,k):k+6 for k in range(7)}
                self.assertIsNone(run())
                coverage.return_value={(1,0):8,(1,3):35,(1,4):17}
                result=run()
                self.assertEqual(len(result),len(old)+5)
                self.assertAlmostEqual(sum(x.weight for x in result),1.)
                self.assertEqual([x.weight for x in en.branches],old)
                en.track.shield=8
                self.assertIsNone(run())
                en.track.shield=0
                self.assertIsNone(gun.surviving_paths({},(200.,200.,0.),en,0))

    def test_no_future_data_and_inside_map(self):
        b=bot(front)
        maze=b.p.maze
        pos=(*maze.centers[0],0.)
        end=(*maze.centers[-1],pi)
        enemy=front.Enemy(1,front.Track(end,485,1))
        nav=b.navigation
        path=nav.station_route(pos,[enemy],485)
        target=nav.station
        self.assertEqual(path.purpose,'stage')
        self.assertIsNotNone(target)
        self.assertLessEqual(maze.distances[0][maze.cell(*target)],3)
        self.assertTrue(maze.clear(*maze.centers[maze.cell(*target)],*target,b.p.radius))
        nav.station_route(pos,[enemy],490)
        self.assertEqual(nav.station,target)
    def test_fixed_threshold(self):
        for mod in (sight,lock):
            b=bot(mod)
            pose=(*b.p.maze.centers[0],0)
            en=mod.Enemy(1,mod.Track((*b.p.maze.centers[-1],pi),9,1))
            best=mod.Maneuver((0,0),[pose]*35,mod.Exposure([]),0)
            self.assertIs(best,b.sight([best],dict(shield_ticks=0),en,0))
if __name__=='__main__':unittest.main()
