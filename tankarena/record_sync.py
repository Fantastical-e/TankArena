"""Synchronize each history with its own data branch, never the source checkout."""

import base64
import gzip
import hashlib
import json
import os
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from .local_history import now, NOISE_EVENT_KINDS

REPO = "https://github.com/Fantastical-e/TankArena.git"
TABLES = ("series", "rounds", "entrants", "events", "eliminations", "round_stats", "replays")
SERIES_TABLES = ("series", "lab_series")


def record_tables(db):
    lab = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lab_series'").fetchone()
    return TABLES + (("lab_series",) if lab else ())


def columns(db, table):
    return [r[1] for r in db.execute(f"PRAGMA table_info({table})")]


def read_series(db, sid, number=None):
    data = {}
    for table in record_tables(db):
        key = "id" if table == "series" else "series_id"
        order = [r[1] for r in sorted(db.execute(f"PRAGMA table_info({table})"), key=lambda r: r[5]) if r[5]]
        where, params = f"{key}=?", [sid]
        if number is not None and table not in SERIES_TABLES:
            where += " AND number=?" if table == "rounds" else " AND round_number=?"
            params.append(number)
        data[table] = [dict(r) for r in db.execute(
            f"SELECT * FROM {table} WHERE {where} ORDER BY {','.join(order)}", params)]
    for row in data["replays"]:
        row["action_blob"] = base64.b64encode(row["action_blob"]).decode("ascii")
    return data


def series_key(sid):
    return hashlib.sha256(sid.encode()).hexdigest()


def merge_series(db, remote, key_hash):
    meta, = remote["series"]
    sid = meta["id"]
    tables = record_tables(db)
    if series_key(sid) != key_hash or set(remote) != set(tables):
        raise ValueError("不支持的战绩文件")
    if "lab_series" in remote:
        experiment, = remote["lab_series"]
        if experiment["series_id"] != sid or not meta["settled_at"]:
            raise ValueError("实验记录的批次编号不一致或尚未结算。")
    rounds = remote["rounds"]
    local = read_series(db, sid, rounds[0]["number"] if len(rounds) == 1 else None)
    common = {r["number"] for r in rounds} & {r["number"] for r in local["rounds"]}
    if local["series"]:
        own = local["series"][0]
        if {**own, "settled_at": None} != {**meta, "settled_at": None}:
            raise ValueError(f"比赛 {sid} 的配置冲突，已停止同步")
        dates = [d for d in (own["settled_at"], meta["settled_at"]) if d]
        if dates and own["settled_at"] != min(dates):
            db.execute("UPDATE series SET settled_at=? WHERE id=?", (min(dates), sid))
    for table in tables:
        cols = columns(db, table)
        key = "number" if table == "rounds" else "round_number"
        if table in SERIES_TABLES and local["series"]:
            if table == "lab_series" and local[table] != remote[table]:
                raise ValueError(f"实验 {sid} 的批次信息冲突，已停止同步")
            continue
        incoming = []
        if table not in SERIES_TABLES:
            # Never overwrite a different result when two machines continued one series.
            here = [r for r in local[table] if r[key] in common]
            there = [r for r in remote[table] if r[key] in common]
            if table == "events":
                here = [r for r in here if r["kind"] not in NOISE_EVENT_KINDS]
                there = [r for r in there if r["kind"] not in NOISE_EVENT_KINDS]
            if here != there:
                raise ValueError(f"比赛 {sid} 的同局数据冲突（{table}），未覆盖任何记录")
        for row in remote[table]:
            if set(row) != set(cols) or (table != "series" and row["series_id"] != sid):
                raise ValueError("战绩格式不一致，请先更新两台电脑的程序")
            if table not in SERIES_TABLES and row[key] in common:
                continue
            if table == "replays":
                row = {**row, "action_blob": base64.b64decode(row["action_blob"], validate=True)}
            incoming.append([row[c] for c in cols])
        db.executemany(f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", incoming)
    return len(remote["rounds"]) - len(common)


# Existing v1 bundles stay immutable. New rounds are independent blobs so extending
# a series never uploads earlier replays, even when settling that series later.
PATH = re.compile(r"(?:records-v1/([0-9a-f]{64})\.json\.gz|records-v2/([0-9a-f]{64})/(?:[1-9][0-9]*\.json\.gz|settled|deleted))")


class Archive:
    """Persistent Git objects, disposable index contents and changed files only."""

    def __init__(self, cache, work, *, lab=False):
        self.cache = cache.resolve()
        self.work = work
        self.ref = "refs/heads/lab-records" if lab else "refs/heads/records"
        self.changed = set()
        if not (cache / "HEAD").exists():
            self.git("init", "--bare", "--quiet")
        first = not (cache / "FETCH_HEAD").exists()
        depth = ["--depth=1"] if first else []
        self.git("fetch", "--quiet", "--no-tags", *depth, REPO, f"{self.ref}:{self.ref}")
        self.head = self.git("rev-parse", self.ref)

    def git(self, *args, paths=None):
        cmd = ["git", "-c", "core.autocrlf=false", "--git-dir", str(self.cache)]
        if args[0] != "init":
            cmd += ["--work-tree", str(self.work)]
        data = "".join(p + "\n" for p in paths).encode() if paths is not None else None
        try:
            proc = subprocess.run(cmd + list(args), cwd=self.work, input=data, capture_output=True,
                                  env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
                                  timeout=120)
        except FileNotFoundError:
            raise RuntimeError("请安装 Git 并登录 GitHub") from None
        except subprocess.TimeoutExpired:
            raise RuntimeError("GitHub 连接超时，请重试。") from None
        if proc.returncode:
            raise RuntimeError(f"Git {args[0]} 失败，请检查网络和项目权限。若两机同时推送，请重新同步。")
        return proc.stdout.decode().strip()

    def inventory(self):
        groups = defaultdict(dict)
        for line in self.git("ls-tree", "-r", self.head, "--", "records-v1", "records-v2").splitlines():
            mode, kind, oid, path = line.split(maxsplit=3)
            match = PATH.fullmatch(path)
            if mode != "100644" or kind != "blob" or not match:
                raise ValueError("战绩格式不支持，请更新程序。")
            groups[match[1] or match[2]][path] = oid
        return groups

    def checkout(self, files):
        self.git("read-tree", self.head)
        if files:
            self.git("checkout-index", "--stdin", paths=files)

    def write(self, name, data):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.changed.add(name)

    def publish(self, count):
        if not self.changed:
            return
        self.git("update-index", "--add", "--remove", "--stdin", paths=sorted(self.changed))
        tree = self.git("write-tree")
        staged = self.git("diff-tree", "--no-renames", "-r", "--name-only", self.head, tree)
        if set(staged.splitlines()) != self.changed:
            raise ValueError("待提交文件与本次增量不一致，已停止推送。")
        commit = self.git("-c", "user.name=TankArena", "-c", "user.email=tankarena@localhost",
                          "commit-tree", tree, "-p", self.head, "-m", f"Sync {count} completed rounds")
        self.git("push", "--quiet", REPO, f"{commit}:{self.ref}")
        self.git("update-ref", self.ref, commit, self.head)
        self.head = commit


def fingerprint(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def merge_group(db, archive, key, files, sid, *, pull_only=False):
    prefix = f"records-v2/{key}/"
    seen = set()
    downloaded = uploaded = 0
    settled = []
    for name in sorted(files):
        path = archive.work / name
        if name == prefix + "settled":
            settled.append(path.read_text(encoding="utf-8"))
            continue
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = json.load(f)
        meta, = data["series"]
        sid = meta["id"]
        numbers = {r["number"] for r in data["rounds"]}
        if not numbers or (name.startswith(prefix) and numbers != {int(path.name.split(".")[0])}):
            raise ValueError("战绩文件局号不一致")
        if meta["settled_at"]:
            settled.append(meta["settled_at"])
        downloaded += merge_series(db, data, key)
        seen.update(numbers)
    meta = dict(db.execute("SELECT * FROM series WHERE id=?", (sid,)).fetchone())
    if settled and (not meta["settled_at"] or min(settled) < meta["settled_at"]):
        meta["settled_at"] = min(settled)
        db.execute("UPDATE series SET settled_at=? WHERE id=?", (meta["settled_at"], sid))
    numbers = {row[0] for row in db.execute("SELECT number FROM rounds WHERE series_id=?", (sid,))}
    if pull_only:
        return sid, 0, downloaded
    for number in sorted(numbers - seen):
        item = read_series(db, sid, number)
        raw = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        archive.write(prefix + f"{number}.json.gz", gzip.compress(raw, compresslevel=6, mtime=0))
        uploaded += 1
    if not uploaded and meta["settled_at"] and (not settled or meta["settled_at"] < min(settled)):
        archive.write(prefix + "settled", meta["settled_at"].encode())
    return sid, uploaded, downloaded


def sync_records(history, *, pull_only=False):
    if pull_only and not history.lab:
        raise ValueError("仅实验库支持只拉取。")
    branch = "lab-records" if history.lab else "records"
    cache = history.path.with_name(history.path.name + f".{branch}.git")
    with TemporaryDirectory(prefix="tankarena-sync-", dir=history.path.parent) as temp, history.connection() as db:
        # Serialize cache updates and local edits, and roll back imports on push failure.
        db.execute("BEGIN IMMEDIATE")
        archive = Archive(cache, Path(temp), lab=history.lab)
        groups = archive.inventory()
        local_sql = "SELECT DISTINCT series_id FROM rounds"
        if history.lab:
            local_sql += " WHERE series_id IN (SELECT id FROM series WHERE settled_at IS NOT NULL)"
        local = {series_key(sid): sid for sid, in db.execute(local_sql)}
        pending = {series_key(sid) for sid, in db.execute("SELECT sid FROM sync_deleted")}
        if history.lab and (pending or any(p.endswith("/deleted") for files in groups.values() for p in files)):
            raise ValueError("实验库不传播删除。")
        known = dict(db.execute("SELECT sid, fingerprint FROM sync_known"))
        changed = set(pending)
        for key in (groups.keys() if pull_only else local.keys() | groups.keys()):
            files = groups.get(key, {})
            if key not in local and files.keys() == {f"records-v2/{key}/deleted"}:
                continue
            if known.get(local.get(key)) != fingerprint(files):
                changed.add(key)
        uploaded = downloaded = removed = published = 0
        if changed:
            archive.checkout([p for k in changed for p in groups[k]])
            for key in sorted(changed):
                marker = f"records-v2/{key}/deleted"
                files = groups.get(key, {})
                if key in pending or marker in files:
                    if key in local:
                        history.remove_series(db, local.pop(key))
                        removed += 1
                    for name in files.keys() - {marker}:
                        (archive.work / name).unlink()
                        archive.changed.add(name)
                    if marker not in files:
                        archive.write(marker, b"deleted\n")
                        published += 1
                    continue
                sid, up, down = merge_group(db, archive, key, files, local.get(key), pull_only=pull_only)
                local[key] = sid
                uploaded += up
                downloaded += down
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("战绩关联校验失败")
        count = db.execute("SELECT COUNT(*) FROM rounds").fetchone()[0]
        if not pull_only:
            archive.publish(count)
        if archive.changed:
            groups = archive.inventory()
        active = {k for k in groups if f"records-v2/{k}/deleted" not in groups[k]}
        if (not pull_only and active != local.keys()) or not active.issubset(local):
            raise ValueError("两端比赛清单不一致，请重新同步。")
        # A pull may leave local, not-yet-published rounds in the same series.
        # Do not mark such a series fully synchronized.
        cacheable = changed & active
        if pull_only:
            cacheable = {k for k in cacheable if
                         db.execute("SELECT COUNT(*) FROM rounds WHERE series_id=?", (local[k],)).fetchone()[0]
                         == sum(p.endswith(".json.gz") for p in groups[k])}
        db.executemany("INSERT OR REPLACE INTO sync_known VALUES (?,?)",
                       [(local[k], fingerprint(groups[k])) for k in cacheable])
        db.execute("DELETE FROM sync_deleted")
        stamp = now()
        db.execute("INSERT OR REPLACE INTO sync_status VALUES (1,?,?)", (stamp, archive.head))
        return dict(uploaded=uploaded, downloaded=downloaded, rounds=count, removed=removed,
                    published=published, synced_at=stamp, commit=archive.head, unchanged=not changed)
