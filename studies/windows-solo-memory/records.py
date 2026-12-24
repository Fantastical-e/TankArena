from pathlib import Path
import sqlite3, json, zlib, collections, sys, itertools, math
from concurrent.futures import ProcessPoolExecutor
from tankarena.replay import Game, arena_from_dict, rules_from_dict, unpack_replay, decode_action, compute_final_hash
from bots import bot_chatgpt as base

root = Path(__file__).resolve().parent
cache = root / "observations"

def connect():
    db=sqlite3.connect("file:out/lab.sqlite3?mode=ro",uri=True,timeout=10)
    db.row_factory=sqlite3.Row
    return db

def subjects(part):
    with connect() as db:
        rooms={'learn':['front-a','salvo-b','front-paired','salvo-paired'],
               'check':['salvo-a','front-b','edge-paired','parry-paired'],
               'duel':['front-duel','salvo-duel','parry-duel','edge-duel']}
        out=[]
        for group in rooms[part]:
            rows=db.execute("""SELECT l.batch,l.case_no,l.series_id,rs.seat
                FROM lab_series l JOIN round_stats rs USING(series_id)
                WHERE owner='ChatGPT' AND batch=? AND rs.bot_name='Current' AND
                substr(rs.bot_sha,1,8)='32bf1201' AND (l.case_no-1)%5=0 ORDER BY case_no""",
                ('win-'+group+'-01',)).fetchall()
            assert len(rows)==20,group
            out.extend(dict(r) for r in rows)
        return out

def tank(obs,seat):
    return next((v for v in obs['tanks'] if v['id']==seat),None)

def dist(a,b):
    return math.hypot(a['x']-b['x'],a['y']-b['y'])

def game_info(sid):
    with connect() as db:
        row=db.execute("""SELECT s.rules_json,r.arena_json,r.item_seed,r.duration_ticks,r.reason,
            p.action_blob,p.forfeits_json,p.final_hash FROM series s JOIN rounds r ON s.id=r.series_id
            JOIN replays p USING(series_id) WHERE s.id=?""",(sid,)).fetchone()
    streams,penalties=unpack_replay(row["action_blob"],row["forfeits_json"])
    game=Game(arena_from_dict(json.loads(row["arena_json"])),rules_from_dict(json.loads(row["rules_json"])),
              range(len(streams)),int(row["item_seed"]))
    return game,streams,penalties,row

def controls(streams,t):
    return {i:decode_action(buf[t]) for i,buf in enumerate(streams) if t<len(buf)}

def path(rec):
    return cache/(rec['series_id']+'-'+str(rec['seat'])+'.z')

def collect(rec):
    target=path(rec)
    if target.is_file():return 0
    seat=rec["seat"]
    g,streams,pens,row=game_info(rec["series_id"])
    init=dict(self_id=seat,rules=g.rules.public(),arena=g.arena.public())
    frames=[]
    events=[]
    alive=True
    while not g.reason:
        t=g.tick
        if alive:
            obs=g.snapshot(seat)
            if not tank(obs,seat):alive=False
            else:frames.append(obs)
        evs=g.step(controls(streams,t),pens.get(t))
        events.extend(ev for ev in evs if ev['kind'] in ('shot','eliminated','pickup','used','box_spawned'))
    assert g.tick==row['duration_ticks'] and row['reason']==g.reason and compute_final_hash(g)==row['final_hash'],rec
    # Only the selected seat's own public observations, plus events for offline scoring.
    payload=json.dumps([init,frames,events],ensure_ascii=False,separators=(',',':')).encode()
    tmp=target.with_suffix('.partial')
    tmp.write_bytes(zlib.compress(payload,1))
    tmp.replace(target)
    return len(frames)

def read(rec):
    return json.loads(zlib.decompress(path(rec).read_bytes()))

def maps(func,work,n=4):
    if n==1:yield from map(func,work)
    else:
        with ProcessPoolExecutor(max_workers=n) as pool:yield from pool.map(func,work)

if __name__=='__main__':
    cache.mkdir(exist_ok=True)
    for part in sys.argv[1:]:
        rows=subjects(part)
        total=0
        for i,n in enumerate(maps(collect,rows),1):
            total+=n
            if i%20==0: print(part,i,total,flush=True)
