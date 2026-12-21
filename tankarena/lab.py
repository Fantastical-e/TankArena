"""Shared laboratory. Only an explicit trusted run may start strategy processes."""

import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import random
import sqlite3

from . import __version__
from .local_history import LocalHistory, now
from .local_play import LocalRound, _roster_teams
from .local_roster import TEAM_COLORS, entrant
from .match import plan_round
from .record_sync import sync_records
from .replay import reconstruct_round
from .rules import Rules, RULESET

DEFAULT_DB = Path("out/lab.sqlite3")


def verify(history):
    """Replay actions offline. No subprocesses and no strategy files required."""
    with history.connection() as db:
        if db.execute("PRAGMA foreign_key_check").fetchone() or db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("实验库一致性检查失败")
        rounds = db.execute("SELECT series_id,number FROM rounds ORDER BY series_id,number").fetchall()
    for i, (sid, number) in enumerate(rounds, 1):
        data = history.get_replay_bundle(sid, number)
        if data is None:
            raise ValueError(f"{sid}/{number} 缺少回放")
        row, series = data["round"], data["series"]
        result = reconstruct_round(row["arena"], series["rules"], row["item_seed"], data["replay"],
                                   teams=_roster_teams(series["roster"]), sample_every=row["duration_ticks"] + 1)
        with history.connection() as db:
            scores = db.execute("SELECT kills,deaths FROM entrants WHERE series_id=? AND round_number=? ORDER BY seat",
                                (sid, number)).fetchall()
        last = result["frames"][-1]
        if (not result["verified"] or result["verification_scope"] != "outcomes"
                or result["ticks"] != row["duration_ticks"] or result["reason"] != row["reason"]
                or last["kills"] != [s[0] for s in scores] or last["deaths"] != [s[1] for s in scores]):
            raise ValueError(f"{sid}/{number} 回放与记录不一致")
        if i % 100 == 0:
            print(f"{i}/{len(rounds)}", flush=True)
    return {"verified": len(rounds)}


@dataclass(frozen=True)
class Case:
    number: int
    seed: int
    # Each seat carries a stable public descriptor and its local, never published path.
    seats: tuple
    arm: str = ""

    @property
    def kind(self):
        if self.arm:
            return "paired"
        if self.seats[0][0].get("team"):
            return "team"
        return "duel" if len(self.seats) == 2 else "melee"


def seat(name, path):
    path = Path(path).resolve(strict=True)
    info = entrant(path)
    info.pop("updated_at")
    info["name"] = name
    return info, path


def fixtures(seed, count, seats, swap=None):
    """Rotate every seat once per block, holding all random inputs fixed across A/B."""
    size = len(seats)
    for index in range(count):
        block, rotation = divmod(index, size)
        order = list(range(size))
        random.Random(f"{seed}-order-{block}").shuffle(order)
        order = order[rotation:] + order[:rotation]
        master = random.Random(f"{seed}-map-{index}").randrange(1, 2**52)
        yield Case(index + 1, master, tuple(seats[i] for i in order), "A" if swap else "")
        if swap:
            yield Case(index + 1, master, tuple(swap if i == 0 else seats[i] for i in order), "B")


def _check_files(case):
    for info, path in case.seats:
        if entrant(path)["sha256"] != info["sha256"]:
            raise ValueError(f'{info["name"]} 的策略版本变化，请另建批次。')


def run_cases(history, owner, batch, cases, *, note="", trusted_local=False, limit=None):
    """Commit each finished trial in one transaction, without holding a lock during play."""
    if not history.lab or not owner.strip() or not batch.strip() or (limit is not None and limit < 1):
        raise ValueError("请使用实验库，提供提交者、批次名及有效的局数。")
    rules = Rules(powerups_enabled=True)
    pending = done = played = 0
    for case in cases:
        roster = [r for r, _ in case.seats]
        identity = (owner, batch, case.arm, case.number)
        sid = "lab-" + sha256(json.dumps(identity).encode()).hexdigest()
        with history.connection() as db:
            old = db.execute("""SELECT series_id FROM lab_series
                                 WHERE owner=? AND batch=? AND arm=? AND case_no=?""", identity).fetchone()
        if old:
            saved = history.lookup(old[0])
            if (not saved["settled_at"] or saved["seed"] != str(case.seed) or saved["roster"] != roster
                    or saved["ruleset"] != RULESET or saved["engine"] != __version__
                    or saved["rules"] != json.loads(json.dumps(rules.public()))):
                raise ValueError(f"{batch}/{case.number}{case.arm} 已有不同配置，请换批次。")
            done += 1
            continue
        pending += 1
        if not trusted_local or (limit is not None and played >= limit):
            continue
        _check_files(case)
        plan = plan_round(case.seed, len(roster), 1, set())
        scripts = {i: path for i, (_, path) in enumerate(case.seats)}
        live = LocalRound(sid, None, plan, rules=rules, roster=roster, scripts=scripts,
                          throttle=False, emit_frames=False)
        info = dict(owner=owner, batch=batch, arm=case.arm, case_no=case.number, kind=case.kind, note=note)
        started = now()

        def save(live, record, events, kills, deaths, eliminations, stats):
            _check_files(case)
            if not record.get("replay"):
                raise ValueError("缺少回放，未保存本局。")
            with history.connection() as db:
                history.create(sid, "team" if case.kind == "team" else "ai", case.seed,
                               __version__, RULESET, rules.public(), roster, experiment=info,
                               _db=db, started_at=started)
                history.save_round(sid, plan, record, events, kills, deaths, eliminations, stats, _db=db)
                db.execute("UPDATE series SET settled_at=? WHERE id=?", (now(), sid))

        live.run(None, save)
        played += 1
        print(f"{owner}/{batch} · {case.number}{case.arm} · {sid}", flush=True)
    return {"skipped": done, "completed": played, "remaining": pending - played}


def bot(value):
    name, _, path = value.partition("=")
    if not name.strip() or not path:
        raise argparse.ArgumentTypeError("请使用 名称=策略文件.py")
    return name.strip(), Path(path)


def prepare(args):
    names = [name for name, _ in args.bot]
    if args.rounds < 1 or not 2 <= len(names) <= (6 if args.teams else 5):
        raise ValueError("局数须为正，单人赛 2–5 席，阵营赛 2–6 席。")
    seats = [seat(name, path) for name, path in args.bot]
    if args.teams:
        teams = args.teams.split(",")
        if args.swap or len(teams) != len(names) or set(teams) != {"red", "blue"}:
            raise ValueError("请为每席指定 red 或 blue，双方均须参赛。阵营赛不支持 --swap。")
        for i, ((info, _), team) in enumerate(zip(seats, teams)):
            number = teams[:i].count(team) + 1
            info.update(team=team, team_index=number, model=names[i], color=TEAM_COLORS[team],
                        name=f"{names[i]}-{number}号")
    if args.swap:
        names.append(args.swap[0])
    if not args.teams and len(set(names)) != len(names):
        raise ValueError("请给不同席位或版本使用不同名称。")
    return fixtures(args.seed, args.rounds, seats, seat(*args.swap) if args.swap else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pull", help="只拉取共享实验")
    commands.add_parser("sync", help="拉取并发布本地已结算的实验")
    commands.add_parser("status", help="列出本地实验批次")
    commands.add_parser("verify", help="离线校验终局、判定和击杀阵亡")
    run = commands.add_parser("run", help="默认只预览，指定 --trusted-local 才运行")
    for key in ("owner", "batch", "seed"):
        run.add_argument("--" + key, required=True)
    run.add_argument("--rounds", type=int, required=True, help="计划地图数")
    run.add_argument("--limit", type=int, help="本次最多新增多少局")
    run.add_argument("--bot", type=bot, action="append", required=True, metavar="NAME=PATH")
    run.add_argument("--swap", type=bot, help="在相同地图和席位替换首个 --bot，生成 A/B 两局")
    run.add_argument("--teams", help="按 --bot 顺序指定阵营，例如 red,red,blue,blue")
    run.add_argument("--note", default="")
    run.add_argument("--trusted-local", action="store_true")
    args = parser.parse_args()
    try:
        with LocalHistory(args.db, lab=True, keep_open=True) as history:
            if args.command == "run":
                result = run_cases(history, args.owner, args.batch, prepare(args), note=args.note,
                                   trusted_local=args.trusted_local, limit=args.limit)
            elif args.command == "verify":
                result = verify(history)
            elif args.command == "status":
                result = history.experiments()
            else:
                result = sync_records(history, pull_only=args.command == "pull")
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
