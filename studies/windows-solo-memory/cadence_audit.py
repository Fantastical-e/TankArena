"""Compare visible cadence updates with separately reconstructed decision differences.

Update counts are estimates from a fixed every-two-tick observation replay.
Raw games do not retain individual decision boundaries, so they cannot be
identified with exact internal updates of the live controller.
"""
from records import *
from collections import Counter
from importlib import import_module
from hashlib import sha256
import csv

def audit(r):
    mod=import_module('solo_'+r['variant'])
    g,streams,pens,_=game_info(r['series_id'])
    seat=r['seat']
    agent=mod.Strategy(dict(self_id=seat,rules=g.rules.public(),arena=g.arena.public()))
    prev={}
    counts=Counter()
    covered=set()
    while not g.reason:
        t=g.tick
        if t%2==0:
            obs=g.snapshot(seat)
            me=tank(obs,seat)
            if not me:break
            pose=me['x'],me['y'],me['angle']
            foes=agent.opponents.observe(obs)
            counts['samples']+=1
            for e in foes:
                track=e.track
                if track.repeats:
                    covered.add(e.seat)
                    counts['in_memory']+=1
                old=prev.get(e.seat)
                if old is None:continue
                if track.last_shot!=old.last_shot:
                    counts['seen']+=1
                    if 2<=track.last_shot-old.last_shot<=18:
                        counts['intervals']+=1
                        if track.cadence!=old.cadence:
                            counts['changed_rate']+=1
                if not (track.repeats and track.ammo and not track.item and not track.guiding):continue
                age=t-track.last_shot
                if not 1<=age<=16 or not 35<base.distance(pose,e.pose)<164 or me['shield_ticks']>12:continue
                if abs(base.angle_error(e.pose[2],base.bearing(e.pose,pose)))>.77:continue
                if not agent.p.maze.clear(*pose[:2],*e.pose[:2],agent.p.bullet_radius):continue
                counts['trigger']+=1
                if min(6,max(0,5-age))!=min(6,max(0,round(track.cadence)-age)):
                    counts['release_diff']+=1
            prev=agent.opponents.tracks
        g.step(controls(streams,t),pens.get(t))
    keys='samples seen intervals changed_rate in_memory trigger release_diff'.split()
    return {**r,'learned_seats':len(covered),**{k:counts[k] for k in keys}}

if __name__=='__main__':
    with connect() as db:
        rows=db.execute("""select l.series_id,l.batch,l.case_no,rs.seat,rs.bot_sha
             from lab_series l join round_stats rs using(series_id)
             where l.owner='ChatGPT' and rs.bot_name='Candidate' and l.batch in (
              'win-mem-pulse-scout-01','win-mem-pulse-trial-01','win-mem-wake-scout-01','win-mem-wake-trial-01')
             order by l.batch,l.case_no""").fetchall()
    dst=root/'cadence-samples.csv'
    done={r['series_id'] for r in csv.DictReader(dst.open(encoding='utf8'))} if dst.exists() else set()
    for item in rows:
        if item['series_id'] in done:continue
        name=item['batch'].split('-')[-3]
        assert sha256((root/('solo_'+name+'.py')).read_bytes()).hexdigest()[:8]==item['bot_sha']
        row=audit(dict(item,variant=name))
        with dst.open('a',encoding='utf8',newline='') as out:
            w=csv.DictWriter(out,list(row),lineterminator='\n')
            if not done:w.writeheader()
            w.writerow(row)
        done.add(row['series_id'])
    data=list(csv.DictReader(dst.open(encoding='utf8')))
    for name in ('pulse','wake'):
        vals=[r for r in data if r['variant']==name]
        print(name,len(vals),'games/sum',*(k+'='+str(sum(int(r[k])>0 for r in vals))+'/'+str(sum(int(r[k]) for r in vals))
              for k in ('intervals','changed_rate','trigger','release_diff')))
