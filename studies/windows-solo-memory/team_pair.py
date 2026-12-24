"""Add a launch-tick check outside the shared team wrapper. No SDK files changed."""
from pathlib import Path
from hashlib import sha256

root=Path(__file__).resolve().parent
tail='''def build(init, rng):
    controller = Strategy(init)
    guarded = wrap_team_strategy(lambda _init, _rng: controller.decide)(init, rng)
    team = init.get("self_team")
    if not team:
        return guarded

    def decide(obs):
        action = guarded(obs)
        if (not action["fire"] or obs["guided_projectile"] or obs["burst_projectile"]):
            return action
        me = next(t for t in obs["tanks"] if t["id"] == controller.seat)
        if me["item"] != "guided":
            return action
        return guard_launch(controller.p, team, obs, me, action)

    return decide


def guard_launch(p, team, obs, me, action):
    """Check the first missile step before the in-flight team guard takes over."""
    pose = me["x"], me["y"], me["angle"]
    post = p.step(pose, (action["move"], action["turn"]), p.radius)
    start = p.muzzle(post, p.bullet_radius)
    if start is not None:
        angle = post[2] + action["missile_turn"] * p.missile_turn
        dx, dy = p.missile_step * cos(angle), p.missile_step * sin(angle)
        # An ally can change drive direction before the projectile is advanced.
        margin = p.radius + p.bullet_radius + max(p.speed[1], -p.speed[-1])
        for ally in obs["tanks"]:
            if ally["id"] == me["id"] or ally.get("team") != team:
                continue
            if unit_clearance(*start, dx, dy, ally["x"], ally["y"]) <= margin ** 2:
                break
        else:
            return action
    return dict(action, fire=False, missile_turn=0, hold_ticks=1)


if __name__ == "__main__":
    serve(build)
'''
import json, sys
overlap='--overlap' in sys.argv
if overlap:
    sys.argv.remove('--overlap')
    tail=(tail.replace('if me["item"] != "guided":','if me["item"] not in (None, "guided"):')
          .replace('Check the first missile step','Check the first projectile step')
          .replace('        angle = post[2] + action["missile_turn"] * p.missile_turn\n        dx, dy = p.missile_step * cos(angle), p.missile_step * sin(angle)',
                   '''        angle, step = post[2], p.bullet_step
        if me["item"] == "guided":
            angle += action["missile_turn"] * p.missile_turn
            step = p.missile_step
        dx, dy = step * cos(angle), step * sin(angle)'''))
plan_path=root/'plan.json'
plan=json.loads(plan_path.read_bytes())
for version in sys.argv[1:] :
    src=root/('team_'+version+'.py')
    raw=src.read_text(encoding='utf8')
    if not raw.endswith('    serve_team(build)\n') or raw.count('def build(init, rng):')!=1:
        raise ValueError(version)
    text=raw.split('def build(init, rng):')[0].replace('from _team_guard import serve_team',
            'from tankarena_sdk import serve\nfrom _team_guard import wrap_team_strategy')+tail
    dest=root/('team_'+version+('_safe.py' if overlap else '_guard.py'))
    compile(text,str(dest),'exec')
    if dest.exists() and dest.read_bytes()!=text.encode():raise ValueError('changed '+version)
    if not dest.exists():dest.write_bytes(text.encode())
    sha=sha256(dest.read_bytes()).hexdigest()
    print(dest.name,sha[:8])
    b='win-mem-'+version+('-team-02' if overlap else '-team-01')
    command=f'python -B -m tankarena.lab run --owner ChatGPT --batch {b} --seed {b} --rounds 2 --teams red,red,blue,blue'
    command+=''.join(' --bot '+color+'='+dest.relative_to(Path.cwd()).as_posix() for color in ('Red','Red','Blue','Blue'))+' --trusted-local --limit 2'
    entry=dict(hypothesis='2v2 smoke for '+version+(' with bullet and guided launch guard, mirror only.' if overlap else ' with guided launch guard, mirror only.'),sha=sha,rounds=2,arms=[''],command=command)
    if b in plan and plan[b]!=entry:raise ValueError(b)
    plan[b]=entry
plan_path.write_text(json.dumps(plan,indent=2,ensure_ascii=False)+'\n',encoding='utf8',newline='\n')
