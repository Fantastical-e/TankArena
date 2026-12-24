"""Replay the launch-tick team kill and check its replacement against the official engine."""
from copy import deepcopy
from dataclasses import asdict
from tankarena.lab import LocalHistory, DEFAULT_DB, _roster_teams
from tankarena.replay import Game, arena_from_dict, rules_from_dict, decode_action, unpack_replay
from tankarena.protocol import Action
import sys,importlib
bot=importlib.import_module("team_"+sys.argv[1]+("_safe" if len(sys.argv)>2 else "_guard"))

with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as history:
    with history.connection() as db:
        sid=db.execute("SELECT series_id FROM lab_series WHERE owner='ChatGPT' AND batch='win-quick-team-01' AND case_no=2").fetchone()[0]
    data=history.get_replay_bundle(sid,1)
r,s,b=data['round'],data['series'],data['replay']
teams=_roster_teams(s['roster'])
streams,penalties=unpack_replay(b['action_blob'],b['forfeits_json'])
game=Game(arena_from_dict(r['arena']),rules_from_dict(s['rules']),range(4),int(r['item_seed']),teams=teams)
def inputs(t):
    return {i:decode_action(buf[t]) for i,buf in enumerate(streams) if t<len(buf)}
while game.tick<883:
    game.step(inputs(game.tick),penalties.get(game.tick))
obs=game.snapshot(3)
me=next(t for t in obs['tanks'] if t['id']==3)
actions=inputs(883)
before=asdict(actions[3])
assert me['item']=='guided' and before['fire']
p=bot.Physics(game.arena.public(),game.rules.public())
after=bot.guard_launch(p,teams[3],obs,me,before)
assert not after['fire'] and after['hold_ticks']==1
without=dict(obs,tanks=[t for t in obs['tanks'] if t['id']!=1])
assert bot.guard_launch(p,teams[3],without,me,before)==before
original=deepcopy(game)
events=original.step(actions)
assert any(e['kind']=='eliminated' and e['seat']==1 for e in events)
actions[3]=Action(**after)
events=game.step(actions)
assert game.tanks[1].state=='alive' and game.tanks[3].item=='guided'
print('tick 883 reproduced. With guard, ally 1 alive and guided item retained. No ally: shot allowed.')
if len(sys.argv)>2:
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as history:
        with history.connection() as db:
            sid=db.execute("SELECT series_id FROM lab_series WHERE owner='ChatGPT' AND batch='win-mem-temper-team-01' AND case_no=1").fetchone()[0]
        data=history.get_replay_bundle(sid,1)
    r,s,b=data['round'],data['series'],data['replay']
    teams=_roster_teams(s['roster'])
    streams,penalties=unpack_replay(b['action_blob'],b['forfeits_json'])
    game=Game(arena_from_dict(r['arena']),rules_from_dict(s['rules']),range(4),int(r['item_seed']),teams=teams)
    def inputs(t):
        return {i:decode_action(buf[t]) for i,buf in enumerate(streams) if t<len(buf)}
    while game.tick<1151:
        game.step(inputs(game.tick),penalties.get(game.tick))
    obs=game.snapshot(0)
    me=next(t for t in obs['tanks'] if t['id']==0)
    actions=inputs(1151)
    before=asdict(actions[0])
    assert me['item'] is None and before['fire']
    p=bot.Physics(game.arena.public(),game.rules.public())
    after=bot.guard_launch(p,teams[0],obs,me,before)
    assert not after['fire'] and after['hold_ticks']==1
    without=dict(obs,tanks=[t for t in obs['tanks'] if t['id']!=1])
    assert bot.guard_launch(p,teams[0],without,me,before)==before
    original=deepcopy(game)
    events=original.step(actions)
    assert any(e['kind']=='eliminated' and e['seat']==1 for e in events)
    actions[0]=Action(**after)
    events=game.step(actions)
    assert game.tanks[1].state=='alive' and game.tanks[0].ammo==me['ammo']
    print('tick 1151 reproduced. With guard, ally 1 alive and bullet retained. No ally: shot allowed.')
