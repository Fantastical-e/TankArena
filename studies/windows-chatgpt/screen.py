"""Paired historical screening only. Opponents replay fixed public actions and cannot react.
Start one branch per game after the first matching observation. No hidden state goes to a bot.
Usage: python -B screen.py burst 100 (or dry 100). Run build.py first.
"""
import copy
import json
import sys
import time
from pathlib import Path
from math import dist
from tankarena.lab import DEFAULT_DB, LocalHistory
from tankarena.replay import Game, arena_from_dict, rules_from_dict, unpack_replay, decode_action
from tankarena.protocol import Action
from bots import bot_chatgpt as current
import solo_spacing, solo_aim, solo_dry, solo_cover, solo_reserve, solo_quick

def original(streams, tick):
    return {s:decode_action(buf[tick]) for s,buf in enumerate(streams) if tick < len(buf)}

def trial(game, init, warm, streams, stop, module, mode):
    g = copy.deepcopy(game)
    bot = module.Strategy(init)
    bot.opponents = copy.deepcopy(warm)
    seat = init['self_id']
    due = start = g.tick
    r = dict(kills=0,frags=0,dead=0,suicide=0,shots=0,decisions=0,dry=0,ms=0)
    while not g.reason and g.tick < stop:
        t = g.tick
        actions = original(streams,t)
        if g.tanks[seat].state == 'alive':
            if t == due:
                obs = g.snapshot(seat)
                begin = time.perf_counter()
                action = Action(**bot.decide(obs))
                r['ms'] += (time.perf_counter()-begin)*1000
                r['decisions'] += 1
                if mode=='ammo':
                    me = next(a for a in obs['tanks'] if a['id']==seat)
                    r['empty'] = r.get('empty',0) + int(me['ammo']==0)
                due = t + action.hold_ticks
                r['dry'] += int(any(getattr(tr,'dry_window',False) for tr in bot.opponents.tracks.values()))
                r['shots'] += int(action.fire)
            actions[seat] = action
        for ev in g.step(actions):
            if ev.get('seat') == seat and ev['kind']=='used' and ev['item']=='burst':
                r.setdefault('delay',t-start)
            if ev['kind']=='eliminated':
                ours = [h for h in ev['hits'] if h['owner_id']==seat]
                if ev['seat']==seat:
                    r['dead'] = 1
                    r['suicide'] = int(bool(ours))
                elif ours:
                    r['kills'] += 1
                    r['frags'] += int(any(h['projectile']=='frag' for h in ours))
    r['ms'] = round(r['ms'],3)
    return r

def screen(history,sid,seat,mode):
    data = history.get_replay_bundle(sid,1)
    row,series,replay = data['round'],data['series'],data['replay']
    streams,penalties = unpack_replay(replay['action_blob'],replay['forfeits_json'])
    if penalties:
        return
    g = Game(arena_from_dict(row['arena']),rules_from_dict(series['rules']),range(len(streams)),int(row['item_seed']))
    init = dict(arena=g.arena.public(),rules=g.rules.public(),self_id=seat)
    warm = solo_dry.Strategy(init).opponents
    while not g.reason and g.tanks[seat].state=='alive' and g.tick < replay['ticks']-30:
        obs = g.snapshot(seat)
        me = next(a for a in obs['tanks'] if a['id']==seat)
        if mode=='burst':
            go = me['item']=='burst'
            variants = [current,solo_spacing,solo_aim]
            length = 360
        elif mode=='ammo':
            go = 0<me['ammo']<=3 and not me['item'] and not obs['guided_projectile'] and not obs['burst_projectile'] and any(
                a['id']!=seat and dist((a['x'],a['y']),(me['x'],me['y']))<185 for a in obs['tanks'])
            variants = [current,solo_reserve,solo_quick]
            length = 150
        elif mode=='cover':
            go = any(a['kind']=='guided' and a['owner_id']!=seat and
                     dist((a['x'],a['y']),(me['x'],me['y']))<360 for a in obs['projectiles'])
            variants = [current,solo_cover]
            length = 165
        else:
            go = me['ammo'] and not me['item'] and any(
                not tr.ammo and not tr.item and tr.regen_at-g.tick>18
                and dist(tr.pose[:2],(me['x'],me['y']))<210 for tr in warm.tracks.values())
            variants = [current,solo_dry]
            length = 135
        if go:
            stop = min(g.tick+length,replay['ticks'])
            return dict(series=sid,seat=seat,tick=g.tick,horizon=stop-g.tick,
                        arms={m.__name__:trial(g,init,warm,streams,stop,m,mode) for m in variants})
        if g.tick % 2 == 0:
            warm.observe(obs)
        g.step(original(streams,g.tick))

if __name__=='__main__':
    mode,limit = sys.argv[1:]
    assert mode in ('burst','dry','cover','ammo')
    output = Path(__file__).with_name(mode+'.jsonl')
    done = {json.loads(line)['series'] for line in output.read_text().splitlines()} if output.exists() else set()
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as history:
        with history.connection() as db:
            rows = db.execute("""SELECT series_id,seat FROM round_stats WHERE bot_sha='32bf1201'
                AND series_id LIKE 'chatgpt-%' AND (?!='burst' OR json_extract(powerup_json,'$.burst.p')>0)
                ORDER BY substr(series_id,-2),series_id""",(mode,)).fetchall()
        with output.open('a',encoding='utf8') as f:
            for sid,seat in rows:
                if len(done)>=int(limit):
                    break
                if sid in done:
                    continue
                result = screen(history,sid,seat,mode)
                if result:
                    print(json.dumps(result),file=f,flush=True)
                    done.add(sid)
                    if len(done)%10==0:
                        print(mode,len(done),flush=True)
