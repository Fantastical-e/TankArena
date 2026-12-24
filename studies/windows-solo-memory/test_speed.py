"""Compare timing filters to the unmodified bot, using generated geometry and a public map."""
from math import cos,sin,pi
from random import Random
from unittest import TestCase,main
from types import SimpleNamespace
from records import base,subjects,read
import solo_swift as fast

class Tests(TestCase):
    def test_filter(self):
        rng=Random(170220)
        p=SimpleNamespace(speed={1:205/60})
        f=fast.Gunnery(p,0)
        b=base.Gunnery(p,0)
        for i in range(25000):
            theta=rng.uniform(-pi,pi)
            v=rng.choice((6,9.3,14,1))
            vx,vy=v*cos(theta),v*sin(theta)
            radius=rng.choice((14.,15.5,16.,18.))
            start=rng.randrange(30)+rng.choice((0.,rng.random(),1.-1e-10))
            end=start+rng.choice((1.,rng.random(),rng.uniform(.1,26.)))
            leg=base.Leg(start,end,380.,260.,vx,vy,i%4,bool(i%2))
            # Delayed, clipped, grazing and head-on intersections.
            mid=rng.uniform(0.,end-start)
            lateral=rng.choice((radius,radius-1e-7,radius+1e-7,rng.uniform(-35,35)))
            x=leg.x+mid*vx+lateral*sin(theta)
            y=leg.y+mid*vy-lateral*cos(theta)
            phi=rng.uniform(-pi,pi)
            rate=rng.choice((0,1.8,205/60))
            vx,vy=rate*cos(phi),rate*sin(phi)
            delay=rng.randrange(9)
            path=[(x+(j-delay-start-mid)*vx,y+(j-delay-start-mid)*vy,phi) for j in range(67)]
            self.assertEqual(b.hit_time(leg,path,radius,delay),f.hit_time(leg,path,radius,delay),i)

    def test_cache(self):
        init,frames,_=read(subjects('learn')[0])
        a,b=base.Strategy(init),fast.Strategy(init)
        poses=[]
        for obs in frames[::4]:
            for t in obs['tanks']:
                pose=(t['x'],t['y'],t['angle'])
                poses.append(pose)
                for ctrl in fast.CONTROLS:
                    self.assertEqual(b.p.step(pose,ctrl,b.p.radius),a.p.step(pose,ctrl,a.p.radius))
                for laser in (False,True):
                    path=lambda g:[(v.start,v.end,v.x,v.y,v.vx,v.vy,v.bounces,v.wall) for v in g.ray(pose,laser)]
                    self.assertEqual(path(a.gunnery),path(b.gunnery))
        for x,y in zip(poses,poses[1:]):
            for r in (0.,2.,14.):
                self.assertEqual(b.p.maze.clear(*x[:2],*y[:2],r),a.p.maze.clear(*x[:2],*y[:2],r))
        for wrapped,size in ((b.p.step,2048),(b.p.maze.clear,768),(b.gunnery.ray,128)):
            self.assertLessEqual(wrapped.cache_info().currsize,size)
        fresh=fast.Strategy(init)
        self.assertEqual(fresh.gunnery.ray.cache_info().currsize,0)
        self.assertEqual(fresh.p.step.cache_info().currsize,0)

if __name__=='__main__':main()
