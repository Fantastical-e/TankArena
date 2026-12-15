"""Merge completed rounds with the project’s records branch, never the source checkout."""

import base64
import gzip
import hashlib
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

TABLES = ("series", "rounds", "entrants", "events", "eliminations", "round_stats", "replays")


def columns(db, table):
    return [r[1] for r in db.execute(f"PRAGMA table_info({table})")]


def read_series(db, sid):
    data = {}
    for table in TABLES:
        key = "id" if table == "series" else "series_id"
        order = [r[1] for r in sorted(db.execute(f"PRAGMA table_info({table})"), key=lambda r: r[5]) if r[5]]
        data[table] = [dict(r) for r in db.execute(
            f"SELECT * FROM {table} WHERE {key}=? ORDER BY {','.join(order)}", (sid,))]
    for row in data["replays"]:
        row["action_blob"] = base64.b64encode(row["action_blob"]).decode("ascii")
    return data


def filename(sid):
    return hashlib.sha256(sid.encode()).hexdigest() + ".json.gz"


def merge_series(db, remote, path):
    meta, = remote["series"]
    sid = meta["id"]
    if filename(sid) != path.name or set(remote) != set(TABLES):
        raise ValueError("不支持的战绩文件")
    local = read_series(db, sid)
    existing = {r["number"] for r in local["rounds"]}
    if local["series"]:
        own = local["series"][0]
        if {**own, "settled_at": None} != {**meta, "settled_at": None}:
            raise ValueError(f"比赛 {sid} 的配置冲突，已停止同步")
        dates = [d for d in (own["settled_at"], meta["settled_at"]) if d]
        if dates and own["settled_at"] != min(dates):
            db.execute("UPDATE series SET settled_at=? WHERE id=?", (min(dates), sid))
    for table in TABLES:
        cols = columns(db, table)
        key = "number" if table == "rounds" else "round_number"
        if table == "series" and local["series"]:
            continue
        incoming = []
        common = {r["number"] for r in remote["rounds"]} & existing
        if table != "series":
            # Never overwrite a different result when two machines continued one series.
            here = [r for r in local[table] if r[key] in common]
            there = [r for r in remote[table] if r[key] in common]
            if here != there:
                raise ValueError(f"比赛 {sid} 的同局数据冲突（{table}），未覆盖任何记录")
        for row in remote[table]:
            if set(row) != set(cols) or (table != "series" and row["series_id"] != sid):
                raise ValueError("战绩格式不一致，请先更新两台电脑的程序")
            if table != "series" and row[key] in existing:
                continue
            if table == "replays":
                row = {**row, "action_blob": base64.b64decode(row["action_blob"], validate=True)}
            incoming.append([row[c] for c in cols])
        db.executemany(f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", incoming)
    return len(remote["rounds"]) - len(common)


def merge_archive(history, root):
    folder = root / "records-v1"
    if folder.is_symlink():
        raise ValueError("战绩目录不能是链接")
    folder.mkdir(exist_ok=True)
    backup_dir = history.path.parent / "sync-backups"
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ.sqlite3")
    downloaded = uploaded = 0
    with closing(sqlite3.connect(history.path, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        with closing(sqlite3.connect(history.path)) as source, closing(sqlite3.connect(backup)) as copy:
            source.backup(copy)
        old = {}
        for path in sorted(folder.glob("*.json.gz")):
            if path.is_symlink():
                raise ValueError("战绩文件不能是链接")
            with gzip.open(path, "rt", encoding="utf-8") as f:
                remote = json.load(f)
            downloaded += merge_series(db, remote, path)
            old[path.name] = len(remote["rounds"])
        for sid, in db.execute("SELECT DISTINCT series_id FROM rounds ORDER BY series_id"):
            data = read_series(db, sid)
            path = folder / filename(sid)
            uploaded += len(data["rounds"]) - old.get(path.name, 0)
            raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            if path.name in old and gzip.decompress(path.read_bytes()) == raw:
                continue
            path.write_bytes(gzip.compress(raw, compresslevel=6, mtime=0))
        total = db.execute("SELECT COUNT(*) FROM rounds").fetchone()[0]
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("战绩关联校验失败")
    return {"downloaded": downloaded, "uploaded": uploaded, "rounds": total, "backup": backup.name}


def sync_records(history):
    with TemporaryDirectory(prefix="tankarena-sync-") as temp:
        root = Path(temp) / "archive"

        def run(*args):
            try:
                proc = subprocess.run(args, cwd=root if root.exists() else temp,
                                      env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
                                      capture_output=True, timeout=120)
            except FileNotFoundError:
                raise RuntimeError("请安装 Git 并登录 GitHub") from None
            except subprocess.TimeoutExpired:
                raise RuntimeError("GitHub 连接超时，请稍后重试") from None
            if proc.returncode:
                raise RuntimeError(f"{args[0]} 操作失败，请检查网络和 GitHub 项目写入权限。若两机同时推送，请再次同步。")
            return proc.stdout.decode("utf-8").strip()

        repo = "Fantastical-e/TankArena"
        run("git", "clone", "-q", "--depth", "1", "--branch", "records",
            f"https://github.com/{repo}.git", str(root))
        result = merge_archive(history, root)
        run("git", "add", "--", "records-v1")
        if run("git", "diff", "--cached", "--name-only"):
            run("git", "-c", "user.name=TankArena", "-c", "user.email=tankarena@localhost",
                "commit", "-qm", f"Sync {result['rounds']} completed rounds")
            run("git", "push", "origin", "HEAD:records")
        return dict(result, repo=repo, commit=run("git", "rev-parse", "HEAD"))
