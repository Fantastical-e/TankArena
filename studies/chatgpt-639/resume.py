"""Run from the TankArena project root. Default is offline preflight only."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

ROOT = Path.cwd()
HERE = Path(__file__).resolve().parent
WORK = ROOT / "out/lab-work/chatgpt-639"
MATCH = WORK / "match-v017"
sys.path.insert(0, str(ROOT))

from tankarena.lab import Case, DEFAULT_DB, LocalHistory, run_cases, seat
from tankarena.match import plan_round
from tankarena.record_sync import read_series
from tankarena.rules import RULESET


def write_once(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != content:
            raise ValueError(f"{path} 与快照不同，已保留本地文件。请先另存。")
    else:
        path.write_bytes(content)


def restore(history):
    """Materialize original JSON, keeping a single durable copy of the action stream in Git."""
    hashes = json.loads((HERE / "archive/original-sha256.json").read_bytes())
    if len(hashes) != 639:
        raise ValueError("原始清单不完整")
    for src in (HERE / "scripts").glob("*.py"):
        write_once(MATCH / src.name, src.read_bytes())
    for src in (HERE / "archive").glob("*/*"):
        write_once(MATCH / src.relative_to(HERE / "archive"), src.read_bytes())
    with history.connection() as db:
        for key, digest in hashes.items():
            data = read_series(db, "chatgpt-" + key)
            if len(data["replays"]) != 1:
                raise ValueError(f"{key} 缺少回放，请先拉取实验库")
            replay = {k: v for k, v in data["replays"][0].items() if k not in ("series_id", "round_number")}
            events = [json.loads(r["detail_json"]) for r in data["events"]
                      if r["kind"] in ("box_spawned", "pickup", "used", "eliminated", "forfeit")]
            raw = json.dumps(dict(replay=replay, events=events), separators=(",", ":")).encode()
            if sha256(raw).hexdigest() != digest:
                raise ValueError(f"{key} 原始回放摘要不符")
            tag, index = key.rsplit("-", 1)
            write_once(MATCH / tag / (index + ".json"), raw)
    print(f"原始回放逐字节核对通过 · {len(hashes)} 局 · {MATCH}")


def prepare(manifest, include_all):
    paths = {}
    for name, rev in manifest["source_commits"].items():
        if not include_all and name not in ("live", "v10"):
            continue
        content = subprocess.check_output(["git", "show", rev + ":bots/bot_chatgpt.py"])
        if sha256(content).hexdigest() != manifest["roster"][name]["sha256"]:
            raise ValueError(f"{name} 历史策略与清单不符")
        paths[name] = (MATCH if name == "v10" else WORK / "previous") / (name + ".py")
        write_once(paths[name], content)
    return paths


def schedule(manifest, paths):
    remaining = json.loads((HERE / "pending-81.json").read_bytes())
    if [r["i"] for r in remaining] != list(range(19, 100)):
        raise ValueError("缺局编号不连续")
    first = [json.loads(line) for line in (HERE / "archive/old10c/results.jsonl").read_bytes().splitlines()]
    first.sort(key=lambda r: r["i"])
    if [r["i"] for r in first] != list(range(19)):
        raise ValueError("原 19 局清单不完整")
    players = {}
    for row in first + remaining:
        plan = plan_round(row["seed"], len(row["names"]), 1, set())
        if (plan.map_seed != row["mapseed"] or plan.item_seed != row.get("itemseed", plan.item_seed)
                or row.get("tag", "old10c") != "old10c"):
            raise ValueError(f"第 {row['i'] + 1} 局种子不符")
        for name in row["names"]:
            if name not in players:
                info = manifest["roster"][name]
                entry = seat(info["name"], paths.get(name, ROOT / "bots" / info["source"]))
                if entry[0] != info:
                    raise ValueError(f"{name} 的策略指纹不符。检查版本与换行符，不能混入旧批次。")
                players[name] = entry
        yield Case(row["i"] + 1, row["seed"], tuple(players[k] for k in row["names"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--restore", action="store_true", help="恢复原始测试脚本和 639 份回放")
    parser.add_argument("--trusted-local", action="store_true", help="运行受信任的本机策略，默认仅预检")
    parser.add_argument("--limit", type=int, default=5, help="本次最多新增局数，默认 5")
    args = parser.parse_args()
    manifest = json.loads((HERE / "manifest.json").read_bytes())
    if RULESET != manifest["rules"] or not args.db.is_file():
        parser.error("需要 v0.17 和本地实验库。请在项目根目录执行 python -B -m tankarena.lab pull")
    with LocalHistory(args.db, lab=True, keep_open=True) as history:
        if args.restore:
            restore(history)
        paths = prepare(manifest, args.restore)
        cases = list(schedule(manifest, paths))
        identity = history, "ChatGPT", "old10c"
        if run_cases(*identity, cases[:19])["skipped"] != 19:
            parser.error("缺少原 19 局，请先拉取共享实验库")
        # Check all existing assignments before executing even one trial.
        todo = run_cases(*identity, cases[19:])
        print(f"旧批次前 19 局已核对，后 81 局中已补 {todo['skipped']} 局，待补 {todo['remaining']} 局")
        if args.trusted_local:
            print(run_cases(*identity, cases[19:], note="与 372ce414 同场，补测",
                            limit=args.limit, trusted_local=True))
        else:
            print("预检结束，未运行任何对局。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc)) from exc
