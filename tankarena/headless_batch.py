"""Headless multi-process batch runner for standard 5-tank TankArena AI matches on Windows."""

from __future__ import annotations

from argparse import ArgumentParser
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import multiprocessing as mp
import os
from pathlib import Path
from queue import Empty
from secrets import randbits, token_urlsafe
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter, sleep
import traceback

from . import __version__
from .local_history import LocalHistory
from .local_play import LocalRound, NAMES, PROJECT_ROOT
from .local_roster import discover, make_roster, strategy_path
from .match import plan_round
from .rules import RULESET, Rules

STANDARD_BOT_COUNT = 5
DEFAULT_DB = Path("out/tankarena.sqlite3")
DEFAULT_BOTS_DIR = PROJECT_ROOT / "bots"
DEFAULT_WORKERS = 3
DEFAULT_ROUNDS_PER_SERIES = 50
DEFAULT_MAX_CPU_PCT = 80.0
DEFAULT_MIN_FREE_RAM_MB = 1024
MAX_TASK_RETRIES = 1
MAX_CONSECUTIVE_FAILURES = 4
DB_RETRY_DELAYS = (0.25, 0.5, 1.0, 2.0)

# Windows API constants
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_NORMAL_PRIORITY_CLASS = 0x0020
_BELOW_NORMAL_PRIORITY_CLASS = 0x4000


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _noop_send(*_args, **_kwargs):
    return None


def enforce_python_312(allow_non_312: bool = False) -> None:
    if allow_non_312:
        return
    if sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 12):
        raise SystemExit(
            f"tankarena.headless_batch: requires CPython 3.12 (got "
            f"{sys.implementation.name} {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro} "
            f"at {sys.executable}). Use Python 3.12 or pass --allow-non-312."
        )


# ---------------------------------------------------------------------------
# Windows native hardware, priority, PID liveness, and Job Object helpers
# ---------------------------------------------------------------------------

if os.name == "nt":
    import ctypes
    from ctypes import wintypes as wt

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wt.DWORD),
            ("dwMemoryLoad", wt.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wt.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wt.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wt.DWORD),
            ("SchedulingClass", wt.DWORD),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _GROUP_AFFINITY(ctypes.Structure):
        _fields_ = [("Mask", ctypes.c_size_t), ("Group", wt.WORD), ("Reserved", wt.WORD * 3)]

    class _PROCESSOR_RELATIONSHIP(ctypes.Structure):
        _fields_ = [
            ("Flags", wt.BYTE),
            ("EfficiencyClass", wt.BYTE),
            ("Reserved", wt.BYTE * 20),
            ("GroupCount", wt.WORD),
            ("GroupMask", _GROUP_AFFINITY * 1),
        ]

    _kernel32.GetSystemTimes.argtypes = [
        ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME), ctypes.POINTER(_FILETIME)
    ]
    _kernel32.GetSystemTimes.restype = wt.BOOL

    _kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
    _kernel32.GlobalMemoryStatusEx.restype = wt.BOOL

    _kernel32.GetLogicalProcessorInformationEx.argtypes = [
        ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wt.DWORD)
    ]
    _kernel32.GetLogicalProcessorInformationEx.restype = wt.BOOL

    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wt.HANDLE

    _kernel32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
    _kernel32.SetInformationJobObject.restype = wt.BOOL

    _kernel32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wt.BOOL

    _kernel32.TerminateJobObject.argtypes = [wt.HANDLE, wt.UINT]
    _kernel32.TerminateJobObject.restype = wt.BOOL

    _kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _kernel32.OpenProcess.restype = wt.HANDLE

    _kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    _kernel32.GetExitCodeProcess.restype = wt.BOOL

    _kernel32.CloseHandle.argtypes = [wt.HANDLE]
    _kernel32.CloseHandle.restype = wt.BOOL

    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wt.HANDLE

    _kernel32.SetPriorityClass.argtypes = [wt.HANDLE, wt.DWORD]
    _kernel32.SetPriorityClass.restype = wt.BOOL

    _kernel32.SetConsoleCtrlHandler.argtypes = [ctypes.c_void_p, wt.BOOL]
    _kernel32.SetConsoleCtrlHandler.restype = wt.BOOL

    def _ft_int(ft: _FILETIME) -> int:
        return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def detect_cpu_topology() -> dict:
    logical = os.cpu_count() or 1
    info = {
        "physical_cores": logical,
        "logical_threads": logical,
        "p_cores": None,
        "p_threads": None,
        "e_cores": None,
        "e_threads": None,
        "hybrid": False,
    }
    if os.name != "nt":
        return info
    try:
        buf_len = wt.DWORD(0)
        _kernel32.GetLogicalProcessorInformationEx(0, None, ctypes.byref(buf_len))
        if buf_len.value <= 0:
            return info
        buf = (ctypes.c_byte * buf_len.value)()
        if not _kernel32.GetLogicalProcessorInformationEx(0, buf, ctypes.byref(buf_len)):
            return info
        cores = []
        off = 0
        while off < buf_len.value:
            rel, size = ctypes.cast(ctypes.byref(buf, off), ctypes.POINTER(wt.DWORD * 2)).contents
            if size <= 0:
                break
            if rel == 0:
                pr = ctypes.cast(ctypes.byref(buf, off + 8), ctypes.POINTER(_PROCESSOR_RELATIONSHIP)).contents
                mask = pr.GroupMask[0].Mask
                cores.append((int(pr.EfficiencyClass), int(mask).bit_count()))
            off += int(size)
        if cores:
            info["physical_cores"] = len(cores)
            info["logical_threads"] = sum(t for _, t in cores)
            classes = sorted({ec for ec, _ in cores}, reverse=True)
            if len(classes) >= 2:
                p_list = [t for ec, t in cores if ec == classes[0]]
                e_list = [t for ec, t in cores if ec < classes[0]]
                info.update(
                    p_cores=len(p_list),
                    p_threads=sum(p_list),
                    e_cores=len(e_list),
                    e_threads=sum(e_list),
                    hybrid=True,
                )
    except OSError:
        pass
    return info


def get_memory_status() -> dict:
    if os.name != "nt":
        return {"total_mb": None, "free_mb": None, "used_pct": None}
    mem = _MEMORYSTATUSEX()
    mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
    if not _kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
        return {"total_mb": None, "free_mb": None, "used_pct": None}
    return {
        "total_mb": mem.ullTotalPhys / (1024 * 1024),
        "free_mb": mem.ullAvailPhys / (1024 * 1024),
        "used_pct": float(mem.dwMemoryLoad),
    }


def set_process_priority(priority: str) -> None:
    if os.name != "nt":
        return
    cls = _BELOW_NORMAL_PRIORITY_CLASS if priority == "below-normal" else _NORMAL_PRIORITY_CLASS
    _kernel32.SetPriorityClass(_kernel32.GetCurrentProcess(), cls)


def ignore_console_ctrl() -> None:
    if os.name == "nt":
        _kernel32.SetConsoleCtrlHandler(None, True)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)


def is_pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        code = wt.DWORD(0)
        if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return int(code.value) == _STILL_ACTIVE
    finally:
        _kernel32.CloseHandle(handle)


def _taskkill_tree(pid: int) -> None:
    if os.name != "nt" or not pid or pid <= 0:
        return
    subprocess.run(
        ["taskkill", "/T", "/F", "/PID", str(int(pid))],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


class WindowsJobObject:
    """Bind one spawned worker process to a Job Object with KILL_ON_JOB_CLOSE."""

    def __init__(self, pid: int):
        self.pid = int(pid)
        self.handle = None
        if os.name != "nt":
            return
        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            return
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = _kernel32.SetInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            _kernel32.CloseHandle(job)
            return
        proc_handle = _kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, self.pid)
        if not proc_handle:
            _kernel32.CloseHandle(job)
            return
        try:
            assigned = _kernel32.AssignProcessToJobObject(job, proc_handle)
        finally:
            _kernel32.CloseHandle(proc_handle)
        if not assigned:
            _kernel32.CloseHandle(job)
            return
        self.handle = job

    def terminate(self) -> None:
        if os.name != "nt":
            return
        if self.handle:
            _kernel32.TerminateJobObject(self.handle, 1)
            self.close()
        else:
            _taskkill_tree(self.pid)

    def close(self) -> None:
        if os.name == "nt" and self.handle:
            _kernel32.CloseHandle(self.handle)
            self.handle = None


class SystemCpuSampler:
    """Delta total CPU utilization using Windows GetSystemTimes (no external deps)."""

    def __init__(self, min_interval_s: float = 0.35):
        self.min_interval_s = min_interval_s
        self._last = self._read()
        self._last_at = monotonic()
        self._last_pct: float | None = None

    @staticmethod
    def _read():
        if os.name != "nt":
            return None
        idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
        if not _kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return _ft_int(idle), _ft_int(kernel), _ft_int(user)

    def sample(self) -> float | None:
        if os.name != "nt":
            return None
        now_t = monotonic()
        if self._last_pct is not None and (now_t - self._last_at) < self.min_interval_s:
            return self._last_pct
        cur = self._read()
        if cur is None or self._last is None:
            self._last = cur
            self._last_at = now_t
            return self._last_pct
        d_idle = cur[0] - self._last[0]
        d_kernel = cur[1] - self._last[1]
        d_user = cur[2] - self._last[2]
        total = d_kernel + d_user
        if total <= 0:
            return self._last_pct
        # On Windows, kernel time includes idle time.
        busy = max(0, total - d_idle)
        pct = min(100.0, max(0.0, 100.0 * busy / total))
        self._last = cur
        self._last_at = now_t
        self._last_pct = pct
        return pct


# ---------------------------------------------------------------------------
# Roster loading, SHA-256 drift checking, manifest, and stale recovery
# ---------------------------------------------------------------------------

def load_standard_roster(bots_dir: Path):
    """Discover and validate the standard 5-tank AI lineup and return (roster, scripts, hashes)."""
    paths = discover(bots_dir)
    if len(paths) != STANDARD_BOT_COUNT:
        raise ValueError(
            f"标准 5 车批跑需要恰好 {STANDARD_BOT_COUNT} 份策略文件，当前在 {bots_dir} 找到 {len(paths)} 份。"
        )
    roster = make_roster(paths, NAMES, "ai", None)
    scripts = {seat: strategy_path(bots_dir, entry["source"]) for seat, entry in enumerate(roster)}
    hashes = {entry["source"]: entry["sha256"] for entry in roster}
    if len(hashes) != STANDARD_BOT_COUNT:
        raise ValueError("检测到重复的策略文件，请检查 bots/ 目录与 roster.json。")
    return roster, scripts, hashes


def current_script_hashes(bots_dir: Path, roster: list[dict] | None = None) -> tuple[dict[str, str], str | None]:
    """Return ({source: sha256}, error_message_if_changed_or_invalid)."""
    try:
        paths = discover(bots_dir)
        if len(paths) != STANDARD_BOT_COUNT:
            return {}, f"策略数量变为 {len(paths)}（预期 {STANDARD_BOT_COUNT}）"
        hashes = {}
        for path in paths:
            hashes[path.name] = sha256(path.read_bytes()).hexdigest()
        if roster is not None:
            expected = {entry["source"]: entry["sha256"] for entry in roster}
            if set(hashes) != set(expected):
                return hashes, f"策略文件集合变更: {sorted(expected)} -> {sorted(hashes)}"
            changed = [name for name, dig in expected.items() if hashes[name] != dig]
            if changed:
                return hashes, f"策略文件已更新: {', '.join(changed)}"
        return hashes, None
    except (OSError, ValueError) as exc:
        return {}, str(exc)


def append_manifest(manifest_path: Path | None, payload: dict) -> None:
    if manifest_path is None:
        return
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    with manifest_path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()


def read_manifest_events(manifest_path: Path) -> list[dict]:
    if not manifest_path.is_file():
        return []
    events = []
    for raw in manifest_path.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict):
            events.append(obj)
    return events


def finish_series(history: LocalHistory, series_id: str, rounds_saved: int,
                  manifest_path: Path | None, reason: str, extra: dict | None = None) -> str:
    if rounds_saved >= 1:
        history.settle(series_id)
        status = "settled"
    else:
        history.delete_series(series_id)
        status = "deleted"
    payload = {
        "event": "series_end",
        "series_id": series_id,
        "pid": os.getpid(),
        "ended_at": _utc_now(),
        "status": status,
        "rounds_saved": int(rounds_saved),
        "reason": reason,
    }
    if extra:
        payload.update(extra)
    append_manifest(manifest_path, payload)
    return status


def settle_stale_from_manifest(history: LocalHistory, manifest_path: Path,
                               pid_alive_fn=is_pid_alive) -> list[tuple[str, str, int]]:
    """Settle or delete unsettled series recorded in manifest whose owning PID is no longer alive."""
    events = read_manifest_events(manifest_path)
    started: dict[str, dict] = {}
    ended: set[str] = set()
    for ev in events:
        sid = ev.get("series_id")
        if not sid:
            continue
        if ev.get("event") == "series_start":
            started[sid] = ev
        elif ev.get("event") == "series_end":
            ended.add(sid)

    results = []
    for sid, meta in started.items():
        if sid in ended:
            continue
        owner_pid = meta.get("pid")
        if owner_pid != os.getpid() and pid_alive_fn(owner_pid):
            continue
        row = history.lookup(sid)
        if row is None or row.get("settled_at") is not None:
            continue
        with history.connection() as db:
            rounds_saved = int(
                db.execute("SELECT COUNT(*) FROM rounds WHERE series_id = ?", (sid,)).fetchone()[0]
            )
        status = finish_series(
            history, sid, rounds_saved, manifest_path,
            reason="stale_recovery", extra={"recovered_from_pid": owner_pid},
        )
        results.append((sid, status, rounds_saved))
    return results


def save_round_with_retry(history: LocalHistory, series_id: str, plan, payload: dict) -> None:
    last_err = None
    for attempt in range(len(DB_RETRY_DELAYS) + 1):
        try:
            history.save_round(
                series_id,
                plan,
                payload["record"],
                payload["events"],
                payload["kills"],
                payload["deaths"],
                eliminations=payload["eliminations"],
                round_stats=payload["round_stats"],
                replay=payload["record"].get("replay"),
            )
            return
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if ("locked" not in msg and "busy" not in msg) or attempt >= len(DB_RETRY_DELAYS):
                raise
            last_err = exc
            sleep(DB_RETRY_DELAYS[attempt])
    if last_err is not None:
        raise last_err


# ---------------------------------------------------------------------------
# Spawned worker process and pool lifecycle
# ---------------------------------------------------------------------------

def _worker_main(wid: int, task_queue, result_queue, ready_queue, priority: str) -> None:
    ignore_console_ctrl()
    set_process_priority(priority)
    ready_queue.put((wid, os.getpid()))

    while True:
        try:
            task = task_queue.get()
        except (EOFError, OSError):
            return
        if task is None:
            return
        series_id, plan, rules, roster, scripts = task
        t0 = perf_counter()
        captured: dict = {}

        def _capture(_live, record, events, kills, deaths, eliminations, stats):
            captured["record"] = record
            captured["events"] = events
            captured["kills"] = kills
            captured["deaths"] = deaths
            captured["eliminations"] = eliminations
            captured["round_stats"] = stats
            return None

        try:
            live = LocalRound(
                series_id, None, plan, rules=rules, roster=roster, scripts=scripts,
                throttle=False, emit_frames=False,
            )
            live.run(_noop_send, _capture)
            wall_s = perf_counter() - t0
            result_queue.put({
                "ok": True,
                "worker_id": wid,
                "series_id": series_id,
                "round_number": plan.number,
                "wall_s": wall_s,
                **captured,
            })
        except Exception:
            wall_s = perf_counter() - t0
            result_queue.put({
                "ok": False,
                "worker_id": wid,
                "series_id": series_id,
                "round_number": plan.number,
                "wall_s": wall_s,
                "error": traceback.format_exc(),
            })


@dataclass
class InflightTask:
    series_id: str
    plan: object
    dispatched_at: float
    retries: int = 0


@dataclass
class WorkerSlot:
    wid: int
    process: mp.Process
    task_queue: object
    pid: int
    job: WindowsJobObject
    inflight: InflightTask | None = None


class WorkerPool:
    """Explicit spawned worker pool with per-worker Job Objects and task queues."""

    def __init__(self, size: int, priority: str = "normal"):
        self.size = int(size)
        self.priority = priority
        self.ctx = mp.get_context("spawn")
        self.result_queue = self.ctx.Queue()
        self.ready_queue = self.ctx.Queue()
        self.slots: dict[int, WorkerSlot] = {}
        self._closed = False

    def start(self) -> None:
        for wid in range(self.size):
            self._spawn_slot(wid)

    def _spawn_slot(self, wid: int) -> WorkerSlot:
        task_queue = self.ctx.Queue(maxsize=1)
        proc = self.ctx.Process(
            target=_worker_main,
            args=(wid, task_queue, self.result_queue, self.ready_queue, self.priority),
            name=f"tankarena-worker-{wid}",
            daemon=False,
        )
        proc.start()
        try:
            ready_wid, pid = self.ready_queue.get(timeout=20.0)
            if ready_wid != wid:
                pid = proc.pid
        except Empty:
            pid = proc.pid
        # Assign Job Object BEFORE any round task is ever pushed to task_queue.
        job = WindowsJobObject(pid)
        slot = WorkerSlot(wid=wid, process=proc, task_queue=task_queue, pid=pid, job=job)
        self.slots[wid] = slot
        return slot

    def idle_slots(self) -> list[WorkerSlot]:
        return [s for s in self.slots.values() if s.inflight is None and s.process.is_alive()]

    def inflight_count(self) -> int:
        return sum(1 for s in self.slots.values() if s.inflight is not None)

    def dispatch(self, slot: WorkerSlot, series_id: str, plan, rules: Rules,
                 roster: list[dict], scripts: dict[int, Path], retries: int = 0) -> None:
        slot.inflight = InflightTask(
            series_id=series_id, plan=plan, dispatched_at=monotonic(), retries=retries
        )
        slot.task_queue.put((series_id, plan, rules, roster, scripts))

    def detect_dead_slots(self) -> list[tuple[WorkerSlot, InflightTask | None]]:
        dead = []
        for slot in list(self.slots.values()):
            if not slot.process.is_alive():
                lost = slot.inflight
                slot.inflight = None
                slot.job.terminate()
                slot.process.join(timeout=1.0)
                dead.append((slot, lost))
        return dead

    def respawn(self, wid: int) -> WorkerSlot:
        old = self.slots.pop(wid, None)
        if old is not None:
            old.job.terminate()
            if old.process.is_alive():
                old.process.terminate()
            old.process.join(timeout=1.0)
            try:
                old.task_queue.close()
            except OSError:
                pass
        return self._spawn_slot(wid)

    def poll_result(self, timeout: float = 0.4) -> dict | None:
        try:
            return self.result_queue.get(timeout=timeout)
        except Empty:
            return None

    def drain_ready_results(self) -> list[dict]:
        items = []
        if self._closed:
            return items
        while True:
            try:
                items.append(self.result_queue.get_nowait())
            except (Empty, ValueError, OSError):
                break
        return items

    def terminate_workers(self) -> None:
        """Terminate all worker Job Objects and processes while keeping result_queue readable."""
        for slot in self.slots.values():
            try:
                slot.job.terminate()
            except Exception:
                pass
            if slot.process.is_alive():
                try:
                    slot.process.terminate()
                except Exception:
                    pass
        for slot in self.slots.values():
            slot.process.join(timeout=2.0)

    def terminate_all(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.terminate_workers()
        for slot in self.slots.values():
            try:
                slot.task_queue.close()
            except OSError:
                pass
        self._close_queues()

    def stop_graceful_workers(self, timeout: float = 8.0) -> None:
        """Send exit sentinels and wait for workers while keeping result_queue readable."""
        for slot in self.slots.values():
            if slot.process.is_alive():
                try:
                    slot.task_queue.put_nowait(None)
                except Exception:
                    pass
        deadline = monotonic() + timeout
        for slot in self.slots.values():
            rem = max(0.0, deadline - monotonic())
            slot.process.join(timeout=rem)
            if slot.process.is_alive():
                slot.job.terminate()
                slot.process.join(timeout=1.5)
            else:
                slot.job.close()

    def shutdown_graceful(self, timeout: float = 8.0) -> None:
        if self._closed:
            return
        self._closed = True
        self.stop_graceful_workers(timeout=timeout)
        for slot in self.slots.values():
            try:
                slot.task_queue.close()
            except OSError:
                pass
        self._close_queues()

    def _close_queues(self) -> None:
        for q in (self.result_queue, self.ready_queue):
            try:
                q.close()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Telemetry aggregation and human-readable formatting
# ---------------------------------------------------------------------------

class LiveStats:
    def __init__(self, roster: list[dict], start_db_bytes: int):
        self.names = [e["name"] for e in roster]
        self.start_time = monotonic()
        self.start_db_bytes = start_db_bytes
        self.completed_rounds = 0
        self.recent_completions: deque[float] = deque(maxlen=40)
        self.wall_times: list[float] = []
        self.ticks: list[int] = []
        self.engine_durs: list[float] = []
        self.replay_bytes: list[int] = []
        self.per_bot = {
            name: {"decisions": 0, "timeouts": 0, "lat_weighted": 0.0, "p95_sum": 0.0, "p95_n": 0, "wins": 0}
            for name in self.names
        }
        self.cpu_samples: list[float] = []
        self.min_free_ram_mb: float | None = None

    def record_system(self, cpu_pct: float | None, free_ram_mb: float | None) -> None:
        if cpu_pct is not None:
            self.cpu_samples.append(cpu_pct)
        if free_ram_mb is not None:
            if self.min_free_ram_mb is None or free_ram_mb < self.min_free_ram_mb:
                self.min_free_ram_mb = free_ram_mb

    def record_round(self, payload: dict) -> None:
        self.completed_rounds += 1
        now_t = monotonic()
        self.recent_completions.append(now_t)
        self.wall_times.append(float(payload["wall_s"]))
        result = payload["record"]["result"]
        self.ticks.append(int(result["tick"]))
        replay = payload["record"].get("replay")
        if replay and replay.get("action_blob") is not None:
            self.replay_bytes.append(len(replay["action_blob"]))
        scores = result.get("scores", [])
        for seat, st in enumerate(payload["round_stats"]):
            name = st["bot_name"]
            bucket = self.per_bot.setdefault(
                name, {"decisions": 0, "timeouts": 0, "lat_weighted": 0.0, "p95_sum": 0.0, "p95_n": 0, "wins": 0}
            )
            dec = int(st.get("decisions", 0))
            to = int(st.get("timeouts", 0))
            bucket["decisions"] += dec
            bucket["timeouts"] += to
            if dec > 0 and st.get("latency_avg_ms") is not None:
                bucket["lat_weighted"] += float(st["latency_avg_ms"]) * dec
            if st.get("latency_p95_ms") is not None:
                bucket["p95_sum"] += float(st["latency_p95_ms"])
                bucket["p95_n"] += 1
            if seat < len(scores) and scores[seat][0] > 0:
                bucket["wins"] += 1
            if seat == 0:
                eng = (st.get("powerups") or {}).get("_metrics", {}).get("engine")
                if isinstance(eng, dict) and eng.get("duration") is not None:
                    self.engine_durs.append(float(eng["duration"]))

    def rolling_rph(self) -> float:
        elapsed = max(1e-6, monotonic() - self.start_time)
        if len(self.recent_completions) >= 4:
            span = self.recent_completions[-1] - self.recent_completions[0]
            if span >= 1.0:
                return (len(self.recent_completions) - 1) * 3600.0 / span
        return self.completed_rounds * 3600.0 / elapsed

    def overall_rph(self) -> float:
        elapsed = max(1e-6, monotonic() - self.start_time)
        return self.completed_rounds * 3600.0 / elapsed

    def summary(self, end_db_bytes: int) -> dict:
        avg_wall = sum(self.wall_times) / len(self.wall_times) if self.wall_times else 0.0
        avg_ticks = sum(self.ticks) / len(self.ticks) if self.ticks else 0.0
        avg_eng = sum(self.engine_durs) / len(self.engine_durs) if self.engine_durs else 0.0
        avg_replay = sum(self.replay_bytes) / len(self.replay_bytes) if self.replay_bytes else 0.0
        db_delta = max(0, end_db_bytes - self.start_db_bytes)
        bots = {}
        total_dec = 0
        total_to = 0
        for name, b in self.per_bot.items():
            dec = b["decisions"]
            to = b["timeouts"]
            total_dec += dec
            total_to += to
            bots[name] = {
                "decisions": dec,
                "timeouts": to,
                "timeout_pct": (100.0 * to / dec) if dec else 0.0,
                "avg_ms": (b["lat_weighted"] / dec) if dec else 0.0,
                "p95_ms": (b["p95_sum"] / b["p95_n"]) if b["p95_n"] else 0.0,
                "wins": b["wins"],
            }
        return {
            "rounds": self.completed_rounds,
            "elapsed_s": monotonic() - self.start_time,
            "rph": self.overall_rph(),
            "avg_wall_s": avg_wall,
            "avg_ticks": avg_ticks,
            "avg_engine_s": avg_eng,
            "avg_overhead_s": max(0.0, avg_wall - avg_eng) if self.engine_durs else 0.0,
            "avg_replay_bytes": avg_replay,
            "db_delta_bytes": db_delta,
            "db_bytes_per_round": (db_delta / self.completed_rounds) if self.completed_rounds else 0.0,
            "avg_cpu_pct": (sum(self.cpu_samples) / len(self.cpu_samples)) if self.cpu_samples else None,
            "max_cpu_pct": max(self.cpu_samples) if self.cpu_samples else None,
            "min_free_ram_mb": self.min_free_ram_mb,
            "total_decisions": total_dec,
            "total_timeouts": total_to,
            "timeout_pct": (100.0 * total_to / total_dec) if total_dec else 0.0,
            "bots": bots,
        }

    def timeout_short_line(self) -> str:
        parts = []
        for name in self.names:
            b = self.per_bot[name]
            pct = (100.0 * b["timeouts"] / b["decisions"]) if b["decisions"] else 0.0
            label = name[:2] if name in ("ChatGPT",) else name[0]
            parts.append(f"{label}={pct:.2f}%")
        return " ".join(parts)


# ---------------------------------------------------------------------------
# Main batch execution loop
# ---------------------------------------------------------------------------

@dataclass
class BatchConfig:
    db_path: Path = DEFAULT_DB
    bots_dir: Path = DEFAULT_BOTS_DIR
    workers: int = DEFAULT_WORKERS
    rounds_per_series: int = DEFAULT_ROUNDS_PER_SERIES
    total_rounds: int | None = None
    max_minutes: float | None = None
    continuous: bool = False
    seed: int | None = None
    drain_on_stop: bool = False
    manifest_path: Path | None = None
    max_cpu_pct: float = DEFAULT_MAX_CPU_PCT
    min_free_ram_mb: int = DEFAULT_MIN_FREE_RAM_MB
    priority: str = "normal"
    rules: Rules = field(default_factory=lambda: Rules(powerups_enabled=True))
    quiet: bool = False


def run_batch(config: BatchConfig) -> tuple[int, dict]:
    if config.workers < 1:
        raise ValueError("--workers 必须 >= 1。")
    if config.rounds_per_series < 1:
        raise ValueError("--rounds-per-series 必须 >= 1。")
    if config.total_rounds is not None and config.total_rounds < 1:
        raise ValueError("--total-rounds 必须 >= 1。")
    if config.max_minutes is not None and config.max_minutes <= 0:
        raise ValueError("--max-minutes 必须 > 0。")
    if config.continuous and config.total_rounds is not None:
        raise ValueError("--continuous 不能与 --total-rounds 同时使用。")
    if not config.continuous and config.total_rounds is None and config.max_minutes is None:
        raise ValueError("请指定 --continuous、--total-rounds 或 --max-minutes 之一。")

    roster, scripts, roster_hashes = load_standard_roster(config.bots_dir)
    manifest_path = config.manifest_path
    if manifest_path is None:
        manifest_path = config.db_path.parent / "headless_manifest.jsonl"

    cpu_sampler = SystemCpuSampler()
    history = LocalHistory(config.db_path, keep_open=True)
    pool = WorkerPool(config.workers, priority=config.priority)
    stats = LiveStats(roster, history._disk_bytes())

    state = {
        "drain": False,
        "abort": False,
        "signals": 0,
    }
    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigbreak = signal.getsignal(signal.SIGBREAK) if hasattr(signal, "SIGBREAK") else None

    def _handle_signal(signum, _frame):
        state["signals"] += 1
        if config.drain_on_stop and state["signals"] == 1:
            state["drain"] = True
            print(
                "\n[stop] 收到中断信号：停止派发新局，等待在途对局完成并落盘（再按一次 Ctrl+C 强制立即清理）...",
                flush=True,
            )
        else:
            state["abort"] = True
            print(
                "\n[stop] 收到中断信号：正在立即停止未完成工作进程树并安全结算当前场次...",
                flush=True,
            )

    signal.signal(signal.SIGINT, _handle_signal)
    if prev_sigbreak is not None:
        signal.signal(signal.SIGBREAK, _handle_signal)

    created_series: list[tuple[str, str, int]] = []
    series_index = 0
    series_id: str | None = None
    series_seed = 0
    series_next_num = 1
    series_used_walls: set = set()
    series_saved = 0
    series_dispatched = 0
    series_completed_slots = 0
    sha_roll_pending = False
    retry_queue: deque = deque()
    consecutive_failures = 0
    last_pause_log = 0.0
    exit_code = 0
    deadline = (monotonic() + config.max_minutes * 60.0) if config.max_minutes is not None else None
    time_limit_logged = False
    first_seed = config.seed

    def _open_new_series():
        nonlocal series_index, series_id, series_seed, series_next_num
        nonlocal series_used_walls, series_saved, series_dispatched, series_completed_slots
        nonlocal sha_roll_pending, first_seed, roster, scripts, roster_hashes
        roster, scripts, roster_hashes = load_standard_roster(config.bots_dir)
        series_index += 1
        series_seed = first_seed if first_seed is not None else randbits(53)
        first_seed = None
        series_id = token_urlsafe(18)
        series_next_num = 1
        series_used_walls = set()
        series_saved = 0
        series_dispatched = 0
        series_completed_slots = 0
        sha_roll_pending = False
        history.create(series_id, "ai", series_seed, __version__, RULESET, config.rules.public(), roster)
        append_manifest(manifest_path, {
            "event": "series_start",
            "series_id": series_id,
            "pid": os.getpid(),
            "started_at": _utc_now(),
            "mode": "ai",
            "seed": str(series_seed),
            "workers": config.workers,
            "rounds_per_series": config.rounds_per_series,
            "priority": config.priority,
            "max_cpu_pct": config.max_cpu_pct,
            "min_free_ram_mb": config.min_free_ram_mb,
            "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "roster_sha8": {e["name"]: e["sha8"] for e in roster},
            "argv": sys.argv,
        })
        if not config.quiet:
            shas = " ".join(f"{e['name']}={e['sha8']}" for e in roster)
            print(f"[series #{series_index}] created {series_id} seed={series_seed} | {shas}", flush=True)

    def _close_current_series(reason: str):
        nonlocal series_id
        if series_id is None:
            return
        sid = series_id
        status = finish_series(history, sid, series_saved, manifest_path, reason=reason)
        created_series.append((sid, status, series_saved))
        if not config.quiet:
            print(f"[series #{series_index}] {status} {sid} rounds={series_saved} ({reason})", flush=True)
        series_id = None

    def _handle_result(payload: dict):
        nonlocal series_saved, series_completed_slots, consecutive_failures
        wid = payload["worker_id"]
        slot = pool.slots.get(wid)
        inflight = slot.inflight if slot is not None else None
        if slot is not None:
            slot.inflight = None
        if inflight is None or inflight.series_id != payload["series_id"]:
            return
        if not payload["ok"]:
            consecutive_failures += 1
            print(
                f"[error] round {payload['round_number']} in {payload['series_id']} failed "
                f"(attempt {inflight.retries + 1}):\n{payload['error']}",
                file=sys.stderr,
                flush=True,
            )
            if inflight.retries < MAX_TASK_RETRIES and not state["abort"] and not state["drain"]:
                retry_queue.append((inflight.series_id, inflight.plan, inflight.retries + 1))
            else:
                series_completed_slots += 1
            return

        save_round_with_retry(history, inflight.series_id, inflight.plan, payload)
        consecutive_failures = 0
        series_saved += 1
        series_completed_slots += 1
        stats.record_round(payload)
        if not config.quiet:
            cpu_pct = cpu_sampler.sample()
            mem = get_memory_status()
            stats.record_system(cpu_pct, mem["free_mb"])
            delta_mb = max(0, history._disk_bytes() - stats.start_db_bytes) / (1024 * 1024)
            cpu_str = f"{cpu_pct:.0f}%" if cpu_pct is not None else "n/a"
            ram_str = f"{mem['free_mb']:.0f}M" if mem["free_mb"] is not None else "n/a"
            rem_str = ""
            if deadline is not None:
                rem_s = max(0.0, deadline - monotonic())
                rem_str = f" left={rem_s/60.0:.1f}m"
            total_target = f"/{config.total_rounds}" if config.total_rounds is not None else ""
            print(
                f"[S{series_index} {series_saved}/{config.rounds_per_series} | "
                f"total {stats.completed_rounds}{total_target}] "
                f"r={payload['round_number']} ticks={payload['record']['result']['tick']} "
                f"wall={payload['wall_s']:.1f}s | {stats.rolling_rph():.1f} r/h{rem_str} | "
                f"cpu={cpu_str} free={ram_str} db=+{delta_mb:.2f}M | "
                f"TO: {stats.timeout_short_line()}",
                flush=True,
            )

    def _admission_ok(in_flight: int) -> tuple[bool, str]:
        cpu_pct = cpu_sampler.sample()
        mem = get_memory_status()
        stats.record_system(cpu_pct, mem["free_mb"])
        if in_flight == 0:
            # Never deadlock forever when idle; still pause if RAM is critically low.
            if config.min_free_ram_mb > 0 and mem["free_mb"] is not None and mem["free_mb"] < min(512, config.min_free_ram_mb):
                return False, f"free RAM {mem['free_mb']:.0f} MB < 512 MB"
            return True, ""
        if config.max_cpu_pct > 0 and cpu_pct is not None and cpu_pct > config.max_cpu_pct:
            return False, f"CPU {cpu_pct:.0f}% > {config.max_cpu_pct:.0f}%"
        if config.min_free_ram_mb > 0 and mem["free_mb"] is not None and mem["free_mb"] < config.min_free_ram_mb:
            return False, f"free RAM {mem['free_mb']:.0f} MB < {config.min_free_ram_mb} MB"
        return True, ""

    try:
        pool.start()
        if not config.quiet:
            topo = detect_cpu_topology()
            mem = get_memory_status()
            ram_s = f"{mem['free_mb']/1024:.2f}/{mem['total_mb']/1024:.2f} GB" if mem["total_mb"] else "n/a"
            mode_s = (
                f"continuous" if config.continuous and deadline is None
                else f"max_minutes={config.max_minutes}" if config.total_rounds is None
                else f"total_rounds={config.total_rounds}"
            )
            print(
                f"[start] Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro} | "
                f"workers={config.workers} rps={config.rounds_per_series} priority={config.priority} | "
                f"{mode_s} | guards: cpu<={config.max_cpu_pct:.0f}% free_ram>={config.min_free_ram_mb}MB | "
                f"cores={topo['physical_cores']}C/{topo['logical_threads']}T | ram_free={ram_s}",
                flush=True,
            )

        while True:
            if state["abort"]:
                exit_code = 130
                break

            if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                print(f"[abort] 连续失败 {consecutive_failures} 次，安全退出。", file=sys.stderr, flush=True)
                exit_code = 1
                break

            if deadline is not None and monotonic() >= deadline and not state["drain"]:
                state["drain"] = True
                time_limit_logged = True
                if not config.quiet:
                    print(
                        f"[timer] 已达 {config.max_minutes} 分钟上限：停止派发新局，等待在途对局落盘...",
                        flush=True,
                    )

            total_quota_reached = (
                config.total_rounds is not None
                and (stats.completed_rounds + pool.inflight_count() + len(retry_queue)) >= config.total_rounds
            )

            # Check dead workers before dispatching.
            for slot, lost in pool.detect_dead_slots():
                if lost is not None and not state["abort"]:
                    consecutive_failures += 1
                    print(
                        f"[warn] worker-{slot.wid} (pid={slot.pid}) 意外退出，丢失局号={lost.plan.number}",
                        file=sys.stderr,
                        flush=True,
                    )
                    if lost.retries < MAX_TASK_RETRIES and not state["drain"]:
                        retry_queue.append((lost.series_id, lost.plan, lost.retries + 1))
                    else:
                        series_completed_slots += 1
                if not state["abort"] and not state["drain"]:
                    pool.respawn(slot.wid)

            # Drop stale retries when draining or rolling due to a strategy SHA change.
            if (state["drain"] or sha_roll_pending) and retry_queue:
                if not config.quiet:
                    print(f"[warn] 丢弃 {len(retry_queue)} 个待重试任务（原因: {'drain' if state['drain'] else 'sha_changed'}）。", flush=True)
                retry_queue.clear()

            # Roll or close series when current series is completely drained.
            if series_id is not None and pool.inflight_count() == 0 and not retry_queue:
                if sha_roll_pending:
                    _close_current_series("sha_changed")
                elif series_completed_slots >= config.rounds_per_series:
                    _close_current_series("completed")
                elif total_quota_reached and stats.completed_rounds >= config.total_rounds:
                    _close_current_series("total_rounds_reached")
                    break
                elif state["drain"]:
                    _close_current_series("time_limit" if time_limit_logged else "drain_stop")
                    break

            if state["drain"] and pool.inflight_count() == 0 and not retry_queue:
                break
            if config.total_rounds is not None and stats.completed_rounds >= config.total_rounds and pool.inflight_count() == 0:
                break

            # Open next series if allowed to dispatch.
            can_open_more = (
                not state["drain"]
                and not state["abort"]
                and (config.total_rounds is None or stats.completed_rounds < config.total_rounds)
            )
            if series_id is None and can_open_more:
                _open_new_series()

            # Dispatch idle workers subject to SHA check, series boundary, quota, and resource guard.
            if series_id is not None and not state["drain"] and not state["abort"] and not sha_roll_pending:
                idle = pool.idle_slots()
                for slot in idle:
                    if state["abort"] or state["drain"]:
                        break
                    total_quota_reached = (
                        config.total_rounds is not None
                        and (stats.completed_rounds + pool.inflight_count() + len(retry_queue)) >= config.total_rounds
                    )
                    if not retry_queue:
                        if total_quota_reached or series_dispatched >= config.rounds_per_series:
                            break
                    ok, why = _admission_ok(pool.inflight_count())
                    if not ok:
                        now_t = monotonic()
                        if not config.quiet and (now_t - last_pause_log) >= 15.0:
                            print(f"[guard] 暂停派发新局：{why}（在途 {pool.inflight_count()} 局继续运行）", flush=True)
                            last_pause_log = now_t
                        break
                    _, sha_err = current_script_hashes(config.bots_dir, roster)
                    if sha_err is not None:
                        sha_roll_pending = True
                        print(f"[warn] 检测到策略变更，暂停向当前场次 {series_id} 派发新局：{sha_err}", flush=True)
                        break

                    if retry_queue:
                        r_sid, r_plan, r_tries = retry_queue.popleft()
                        if r_sid == series_id:
                            pool.dispatch(slot, r_sid, r_plan, config.rules, roster, scripts, retries=r_tries)
                        else:
                            series_completed_slots += 1
                    else:
                        plan = plan_round(series_seed, len(roster), series_next_num, series_used_walls)
                        series_next_num += 1
                        series_dispatched += 1
                        pool.dispatch(slot, series_id, plan, config.rules, roster, scripts, retries=0)

            # Wait for next finished round result (or poll timeout for signals/timer/dead workers).
            payload = pool.poll_result(timeout=0.4)
            if payload is not None:
                _handle_result(payload)
                for extra_payload in pool.drain_ready_results():
                    _handle_result(extra_payload)

        # Stop workers first, then drain any completed results before closing queues.
        if state["abort"]:
            pool.terminate_workers()
            for extra_payload in pool.drain_ready_results():
                _handle_result(extra_payload)
            pool.terminate_all()
            if series_id is not None:
                _close_current_series("ctrl_c_abort")
        else:
            pool.stop_graceful_workers()
            for extra_payload in pool.drain_ready_results():
                _handle_result(extra_payload)
            pool.shutdown_graceful()
            if series_id is not None:
                reason = "time_limit" if time_limit_logged else ("drain_stop" if state["drain"] else "completed")
                _close_current_series(reason)
    finally:
        pool.terminate_all()
        end_db_bytes = history._disk_bytes()
        history.close()
        signal.signal(signal.SIGINT, prev_sigint)
        if prev_sigbreak is not None:
            signal.signal(signal.SIGBREAK, prev_sigbreak)

    summary = stats.summary(end_db_bytes)
    summary["series"] = created_series
    summary["exit_code"] = exit_code
    if not config.quiet:
        _print_run_summary(summary)
    return exit_code, summary


def _print_run_summary(summary: dict) -> None:
    print("\n=== Batch Summary ===", flush=True)
    print(
        f"rounds={summary['rounds']} | elapsed={summary['elapsed_s']:.1f}s | "
        f"throughput={summary['rph']:.1f} r/h | avg_wall={summary['avg_wall_s']:.2f}s | "
        f"avg_ticks={summary['avg_ticks']:.1f} | db_delta=+{summary['db_delta_bytes']/1024:.1f} KB "
        f"({summary['db_bytes_per_round']/1024:.1f} KB/round) | avg_replay={summary['avg_replay_bytes']:.0f} B",
        flush=True,
    )
    if summary["avg_cpu_pct"] is not None:
        ram_s = f"{summary['min_free_ram_mb']:.0f} MB" if summary["min_free_ram_mb"] is not None else "n/a"
        print(
            f"system: avg_cpu={summary['avg_cpu_pct']:.1f}% max_cpu={summary['max_cpu_pct']:.1f}% "
            f"min_free_ram={ram_s}",
            flush=True,
        )
    print("series:", ", ".join(f"{sid}({st},{n}r)" for sid, st, n in summary["series"]) or "none", flush=True)
    for name, b in sorted(summary["bots"].items(), key=lambda kv: -kv[1]["avg_ms"]):
        print(
            f"  {name:9s} avg={b['avg_ms']:5.2f}ms p95={b['p95_ms']:5.2f}ms "
            f"timeouts={b['timeouts']}/{b['decisions']} ({b['timeout_pct']:.3f}%) wins={b['wins']}",
            flush=True,
        )


# ---------------------------------------------------------------------------
# Calibration benchmark (always uses isolated temp DB)
# ---------------------------------------------------------------------------

def _evaluate_tier_distortion(base: dict, cand: dict) -> list[str]:
    reasons = []
    base_to = base["timeout_pct"] / 100.0
    cand_to = cand["timeout_pct"] / 100.0
    to_limit = max(0.002, base_to * 3.0)
    if cand_to > to_limit and cand["total_timeouts"] >= 3:
        reasons.append(f"total timeout rate {cand['timeout_pct']:.3f}% > {to_limit*100:.3f}%")
    for name, b_bot in base["bots"].items():
        c_bot = cand["bots"].get(name)
        if not c_bot or b_bot["decisions"] == 0 or c_bot["decisions"] == 0:
            continue
        avg_diff = c_bot["avg_ms"] - b_bot["avg_ms"]
        if avg_diff > 4.0 and c_bot["avg_ms"] > b_bot["avg_ms"] * 1.35:
            reasons.append(f"{name} avg {b_bot['avg_ms']:.1f}->{c_bot['avg_ms']:.1f}ms")
        p95_diff = c_bot["p95_ms"] - b_bot["p95_ms"]
        if p95_diff > 6.0 and c_bot["p95_ms"] > b_bot["p95_ms"] * 1.35:
            reasons.append(f"{name} p95 {b_bot['p95_ms']:.1f}->{c_bot['p95_ms']:.1f}ms")
    return reasons


def run_benchmark(
    bots_dir: Path,
    bench_workers: list[int],
    rounds_per_worker: int,
    max_cpu_pct: float,
    min_free_ram_mb: int,
    priority: str,
) -> dict:
    topo = detect_cpu_topology()
    mem = get_memory_status()
    print("=== TankArena Windows Calibration ===", flush=True)
    print(f"Python: {sys.executable} ({sys.version.split()[0]})", flush=True)
    print(
        f"CPU: {topo['physical_cores']} physical cores / {topo['logical_threads']} logical threads"
        + (f" (hybrid: {topo['p_cores']}P/{topo['p_threads']}T + {topo['e_cores']}E/{topo['e_threads']}T)"
           if topo["hybrid"] else ""),
        flush=True,
    )
    if mem["total_mb"]:
        print(f"RAM: {mem['free_mb']/1024:.2f} GB free / {mem['total_mb']/1024:.2f} GB total", flush=True)
    print(
        f"Tiers: {bench_workers} | priority={priority} | guards: cpu<={max_cpu_pct:.0f}% free_ram>={min_free_ram_mb}MB",
        flush=True,
    )
    print("Note: Defender real-time scanning may add subprocess spawn overhead (never modified automatically).\n", flush=True)

    rows = []
    baseline = None
    recommended = bench_workers[0]
    best_rph = -1.0

    with TemporaryDirectory(prefix="tankarena-bench-") as tmp:
        tmp_root = Path(tmp)
        for w in bench_workers:
            n_rounds = max(3, rounds_per_worker) if w == 1 else max(2, w * rounds_per_worker)
            db_path = tmp_root / f"bench_w{w}.sqlite3"
            manifest_path = tmp_root / f"bench_w{w}.jsonl"
            print(f"--- Testing workers={w} ({n_rounds} rounds in temp DB) ---", flush=True)
            cfg = BatchConfig(
                db_path=db_path,
                bots_dir=bots_dir,
                workers=w,
                rounds_per_series=n_rounds,
                total_rounds=n_rounds,
                manifest_path=manifest_path,
                max_cpu_pct=0.0,  # Measure raw tier utilization honestly; stop ascending if over limit.
                min_free_ram_mb=0,
                priority=priority,
                quiet=False,
            )
            code, summary = run_batch(cfg)
            if code != 0 or summary["rounds"] == 0:
                print(f"[bench] workers={w} aborted (code={code}), stopping ascent.", flush=True)
                break
            issues = []
            if baseline is None:
                baseline = summary
            else:
                issues.extend(_evaluate_tier_distortion(baseline, summary))
            if max_cpu_pct > 0 and summary["avg_cpu_pct"] is not None and summary["avg_cpu_pct"] > max_cpu_pct:
                issues.append(f"avg CPU {summary['avg_cpu_pct']:.1f}% > {max_cpu_pct:.0f}%")
            if min_free_ram_mb > 0 and summary["min_free_ram_mb"] is not None and summary["min_free_ram_mb"] < min_free_ram_mb:
                issues.append(f"min free RAM {summary['min_free_ram_mb']:.0f} MB < {min_free_ram_mb} MB")
            row = {"workers": w, "summary": summary, "issues": issues, "ok": not issues}
            rows.append(row)
            if row["ok"] and summary["rph"] > best_rph:
                best_rph = summary["rph"]
                recommended = w
            if issues:
                print(f"[bench] STOP ascending at workers={w}: {'; '.join(issues)}", flush=True)
                break

    print("\n=== Calibration Comparison Table ===", flush=True)
    header = "workers | rounds |   r/h  | wall_s | ticks | overhead_s | avg_cpu | min_ram |  TO%  | status"
    print(header, flush=True)
    print("-" * len(header), flush=True)
    for row in rows:
        s = row["summary"]
        cpu_s = f"{s['avg_cpu_pct']:5.1f}%" if s["avg_cpu_pct"] is not None else "  n/a "
        ram_s = f"{s['min_free_ram_mb']:5.0f}M" if s["min_free_ram_mb"] is not None else "  n/a "
        status = "OK" if row["ok"] else "WARN: " + "; ".join(row["issues"])
        print(
            f"{row['workers']:7d} | {s['rounds']:6d} | {s['rph']:6.1f} | {s['avg_wall_s']:6.2f} | "
            f"{s['avg_ticks']:5.0f} | {s['avg_overhead_s']:10.2f} | {cpu_s:>7s} | {ram_s:>7s} | "
            f"{s['timeout_pct']:5.3f} | {status}",
            flush=True,
        )

    rec_row = next((r for r in rows if r["workers"] == recommended), rows[0] if rows else None)
    rec_summary = rec_row["summary"] if rec_row else None
    rps = 50 if (rec_summary and rec_summary["rph"] >= 200.0) else 30
    print("\n=== Recommendation ===", flush=True)
    if rec_summary:
        eta_100_min = (100.0 / rec_summary["rph"] * 60.0) if rec_summary["rph"] > 0 else 0.0
        est_30m = rec_summary["rph"] * 0.5
        est_8h = rec_summary["rph"] * 8.0
        print(f"recommended workers          : {recommended}", flush=True)
        print(f"recommended rounds_per_series: {rps}", flush=True)
        print(f"estimated rounds in 30 min   : {est_30m:.0f}", flush=True)
        print(f"estimated ETA for 100 rounds : {eta_100_min:.1f} min", flush=True)
        print(f"estimated rounds in 8 hours  : {est_8h:.0f}", flush=True)
        print(
            f"avg replay / DB per round    : {rec_summary['avg_replay_bytes']:.0f} B / "
            f"{rec_summary['db_bytes_per_round']/1024:.1f} KB",
            flush=True,
        )
    return {"rows": rows, "recommended_workers": recommended, "recommended_rps": rps}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_workers_list(raw: str) -> list[int]:
    values = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        v = int(part)
        if v < 1:
            raise ValueError("bench-workers 必须全部 >= 1。")
        if v not in values:
            values.append(v)
    if not values:
        raise ValueError("bench-workers 不能为空。")
    return values


def build_parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog="python -B -m tankarena.headless_batch",
        description="Windows headless multi-process batch runner for standard 5-tank TankArena AI matches.",
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite database path (default: out/tankarena.sqlite3)")
    parser.add_argument("--bots-dir", type=Path, default=DEFAULT_BOTS_DIR, help="Strategy directory (default: bots/)")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help=f"Concurrent matches (default: {DEFAULT_WORKERS})")
    parser.add_argument("--rounds-per-series", type=int, default=DEFAULT_ROUNDS_PER_SERIES,
                        help=f"Rounds per logical series before rolling (default: {DEFAULT_ROUNDS_PER_SERIES})")
    parser.add_argument("--total-rounds", type=int, default=None, help="Stop after saving this many rounds")
    parser.add_argument("--max-minutes", type=float, default=None,
                        help="Stop dispatching new rounds after this many minutes, drain in-flight, and settle")
    parser.add_argument("--continuous", action="store_true", help="Roll new series indefinitely until Ctrl+C")
    parser.add_argument("--seed", type=int, default=None, help="Optional seed for the first series")
    parser.add_argument("--drain-on-stop", action="store_true",
                        help="On first Ctrl+C, finish and commit in-flight rounds before exiting")
    parser.add_argument("--settle-stale", action="store_true",
                        help="Recover/settle unsettled manifest series whose owning PID has exited")
    parser.add_argument("--manifest", type=Path, default=None,
                        help="JSONL manifest path (default: <db_dir>/headless_manifest.jsonl)")
    parser.add_argument("--max-cpu-pct", type=float, default=DEFAULT_MAX_CPU_PCT,
                        help=f"Pause launching new rounds above this total CPU%% (0 disables; default: {DEFAULT_MAX_CPU_PCT})")
    parser.add_argument("--min-free-ram-mb", type=int, default=DEFAULT_MIN_FREE_RAM_MB,
                        help=f"Pause launching new rounds below this free RAM in MB (0 disables; default: {DEFAULT_MIN_FREE_RAM_MB})")
    parser.add_argument("--priority", choices=("normal", "below-normal"), default="normal",
                        help="Worker process priority class on Windows (default: normal)")
    parser.add_argument("--benchmark", action="store_true",
                        help="Run isolated temp-DB concurrency calibration instead of writing to --db")
    parser.add_argument("--bench-workers", default="1,2,3,4,5",
                        help="Comma-separated worker counts to test (default: 1,2,3,4,5)")
    parser.add_argument("--bench-rounds-per-worker", type=int, default=2,
                        help="Rounds per worker slot during calibration (w=1 runs at least 3; default: 2)")
    parser.add_argument("--allow-non-312", action="store_true", help="Bypass the CPython 3.12 runtime guard")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    enforce_python_312(allow_non_312=args.allow_non_312)

    if args.benchmark:
        bench_workers = _parse_workers_list(args.bench_workers)
        run_benchmark(
            bots_dir=args.bots_dir,
            bench_workers=bench_workers,
            rounds_per_worker=args.bench_rounds_per_worker,
            max_cpu_pct=args.max_cpu_pct,
            min_free_ram_mb=args.min_free_ram_mb,
            priority=args.priority,
        )
        return 0

    manifest_path = args.manifest or (args.db.parent / "headless_manifest.jsonl")
    if args.settle_stale:
        with LocalHistory(args.db, keep_open=True) as history:
            recovered = settle_stale_from_manifest(history, manifest_path)
        for sid, status, n_rounds in recovered:
            print(f"[stale] {status} {sid} rounds={n_rounds}", flush=True)
        if not recovered:
            print("[stale] 无需要收尾的陈旧未结算场次。", flush=True)
        if not args.continuous and args.total_rounds is None and args.max_minutes is None:
            return 0

    try:
        cfg = BatchConfig(
            db_path=args.db,
            bots_dir=args.bots_dir,
            workers=args.workers,
            rounds_per_series=args.rounds_per_series,
            total_rounds=args.total_rounds,
            max_minutes=args.max_minutes,
            continuous=args.continuous,
            seed=args.seed,
            drain_on_stop=args.drain_on_stop,
            manifest_path=manifest_path,
            max_cpu_pct=args.max_cpu_pct,
            min_free_ram_mb=args.min_free_ram_mb,
            priority=args.priority,
        )
        code, _summary = run_batch(cfg)
        return code
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"tankarena.headless_batch: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    mp.freeze_support()
    raise SystemExit(main())
