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
for version in ('quick','combo','spacing','base'):
    src = root/f'team_{version}.py' if version!='base' else Path('bots/team/bot_chatgpt.py')
    raw = src.read_text(encoding='utf8')
    assert raw.endswith('    serve_team(build)\n') and raw.count('def build(init, rng):')==1
    text = raw.split('def build(init, rng):')[0].replace('from _team_guard import serve_team',
            'from tankarena_sdk import serve\nfrom _team_guard import wrap_team_strategy')+tail
    dest=root/f'team_{version}guard.py'
    compile(text,str(dest),'exec')
    dest.write_bytes(text.encode())
    print(dest.name,sha256(dest.read_bytes()).hexdigest()[:8])
