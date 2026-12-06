from contextlib import contextmanager
from dataclasses import dataclass, field
from io import BufferedReader
from pathlib import Path, PurePosixPath
from queue import Empty, Full, Queue
from re import fullmatch
from shutil import copyfileobj
from subprocess import DEVNULL, PIPE, Popen, run
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from uuid import uuid4
from zipfile import ZipFile
import json
import os
import stat
import sys

from .protocol import MAX_ACTION_BYTES

SDK = Path(__file__).resolve().parent.parent / "tankarena_sdk.py"
SDK_GEOMETRY = SDK.with_name("tankarena_geometry.py")
SAFE_SUFFIXES = {".py", ".json", ".txt", ".csv"}
MAX_STRATEGY_BYTES = 8 * 1024 * 1024
LAUNCH = "import runpy, sys; sys.path[:0] = sys.argv[1:3]; runpy.run_path(sys.argv[3], run_name='__main__')"


class SandboxError(ValueError):
    """The host failed to start or inspect a sandbox."""


@dataclass(frozen=True)
class Entry:
    name: str
    directory: Path
    commit: str | None = None


@dataclass
class Request:
    payload: bytes
    sent: Event = field(default_factory=Event)
    started: float | None = None
    at: float | None = None


class BotProcess:
    def __init__(self, command, *, container=None):
        self.container = container
        self.process = Popen(command, stdin=PIPE, stdout=PIPE, stderr=DEVNULL, bufsize=0)
        self.inbox = Queue(maxsize=1)
        self.outbox = Queue(maxsize=12)
        self.broken = Event()
        self.reader = Thread(target=self.read_output, daemon=True)
        self.writer = Thread(target=self.write_input, daemon=True)
        self.reader.start()
        self.writer.start()

    def read_output(self):
        try:
            with BufferedReader(self.process.stdout) as stdout:
                while not self.broken.is_set():
                    line = stdout.readline(MAX_ACTION_BYTES + 1)
                    if not line or len(line) > MAX_ACTION_BYTES or not line.endswith(b"\n"):
                        return
                    self.outbox.put_nowait((monotonic(), line))
        except (OSError, Full, ValueError):
            return
        finally:
            self.broken.set()

    def write_input(self):
        try:
            with self.process.stdin:
                while not self.broken.is_set():
                    request = self.inbox.get()
                    if request is None:
                        return
                    try:
                        request.started = monotonic()
                        remaining = memoryview(request.payload)
                        while remaining:
                            written = self.process.stdin.write(remaining)
                            if not written:
                                raise BrokenPipeError("strategy stdin closed")
                            remaining = remaining[written:]
                        request.at = monotonic()
                    finally:
                        request.sent.set()
        except (OSError, ValueError):
            self.broken.set()

    def send(self, message):
        if self.broken.is_set():
            return None
        payload = json.dumps(message, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
        request = Request(payload)
        try:
            self.inbox.put_nowait(request)
        except Full:
            return None
        return request

    @property
    def disconnected(self):
        return self.broken.is_set()

    def receive(self, request, timeout, tick=None):
        if request is None:
            return None, self.failure()
        if not request.sent.wait(timeout) or request.at is None:
            return None, self.failure()
        deadline = request.at + timeout
        while True:
            try:
                at, line = self.outbox.get(timeout=max(0.0, deadline - monotonic()))
            except Empty:
                return None, self.failure()
            if at > deadline:
                return None, "timeout"
            try:
                message = json.loads(line, object_pairs_hook=unique_fields)
                if not isinstance(message, dict):
                    raise ValueError("expected an object")
            except (ValueError, RecursionError):
                return None, "invalid_action"
            if (tick is not None and at < request.started and message.get("type") == "action"
                    and type(message.get("tick")) is int and message["tick"] == tick):
                return None, "invalid_action"
            if tick is not None and type(message.get("tick")) is int and message["tick"] < tick:
                continue
            return message, None

    def failure(self):
        if not self.broken.is_set():
            return "timeout"
        if self.container:
            status = run(["docker", "inspect", "--format", "{{json .State}}", self.container],
                         capture_output=True, text=True, check=False, timeout=5)
            if status.returncode:
                raise SandboxError("cannot inspect the failed strategy sandbox")
            state = json.loads(status.stdout)
            if state["Error"] or state["StartedAt"].startswith("0001-"):
                raise SandboxError("strategy sandbox failed to start on the referee host")
        return "process_exit"

    def close(self):
        self.broken.set()
        try:
            self.inbox.put_nowait(None)
        except Full:
            pass
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        if self.container:
            run(["docker", "rm", "-f", self.container], stdout=DEVNULL, stderr=DEVNULL, check=False)
        self.writer.join(timeout=0.5)
        self.reader.join(timeout=0.5)


def unique_fields(pairs):
    output = dict(pairs)
    if len(output) != len(pairs):
        raise ValueError("duplicate object key")
    return output


def trusted_bot(directory):
    entry = directory / "bot.py"
    if not entry.is_file():
        raise ValueError(f"missing bot entry point: {entry}")
    return BotProcess([sys.executable, "-I", "-B", "-u", "-c", LAUNCH,
                       str(SDK.parent), str(directory), str(entry)])


def require_isolation(image):
    if not image or not fullmatch(r"[^\s]+@sha256:[0-9a-f]{64}", image):
        raise ValueError("formal matches require --image NAME@sha256:DIGEST")
    if os.name != "posix" or not sys.platform.startswith("linux"):
        raise ValueError("formal runner requires Linux, Docker and the gVisor runsc runtime")
    runtimes = run(["docker", "info", "--format", "{{json .Runtimes}}"],
                   capture_output=True, text=True, check=False)
    if runtimes.returncode or "runsc" not in (json.loads(runtimes.stdout) or {}):
        raise ValueError("formal runner requires Docker with the gVisor runsc runtime")
    inspect = run(["docker", "image", "inspect", image], stdout=DEVNULL, stderr=DEVNULL, check=False)
    if inspect.returncode:
        raise ValueError("the pinned image must be preloaded on the referee host")


@contextmanager
def stage_strategy(entry):
    """Export only the pinned Git tree into a fresh per-match directory."""
    if not entry.commit or not fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", entry.commit):
        raise ValueError(f"formal entry for {entry.name} requires a full Git commit SHA")
    with TemporaryDirectory(prefix="tankarena-strategy-") as tmp:
        root = Path(tmp)
        archive = root / "strategy.zip"
        source = root / "strategy"
        source.mkdir()
        with archive.open("wb") as output:
            result = run(["git", "-C", str(entry.directory), "archive", "--format=zip", entry.commit],
                         stdout=output, stderr=PIPE, check=False)
        if result.returncode:
            raise ValueError(f"cannot export pinned strategy for {entry.name}")
        with ZipFile(archive) as zipped:
            total = 0
            seen = set()
            for member in zipped.infolist():
                name = PurePosixPath(member.filename)
                if (not name.parts or name.is_absolute() or len(name.parts) > 8
                        or any(not fullmatch(r"[A-Za-z0-9_.-]+", part)
                               or part in (".", "..") for part in name.parts)
                        or stat.S_ISLNK(member.external_attr >> 16)):
                    raise ValueError(f"unsupported path in strategy for {entry.name}")
                if member.is_dir():
                    continue
                if name.suffix not in SAFE_SUFFIXES or name.name.startswith("."):
                    continue
                normalized = name.as_posix()
                if normalized.casefold() in seen:
                    raise ValueError(f"duplicate path in strategy for {entry.name}")
                seen.add(normalized.casefold())
                total += member.file_size
                if total > MAX_STRATEGY_BYTES:
                    raise ValueError(f"strategy for {entry.name} exceeds {MAX_STRATEGY_BYTES} bytes")
                target = source.joinpath(*name.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with zipped.open(member) as src, target.open("xb") as dst:
                    copyfileobj(src, dst)
        if not (source / "bot.py").is_file():
            raise ValueError(f"missing bot.py in the pinned strategy for {entry.name}")
        yield source


def isolated_bot(directory, image):
    sources = (str(directory), str(SDK), str(SDK_GEOMETRY))
    if any("," in source for source in sources):
        raise ValueError("sandbox input paths cannot contain commas")
    container = f"tankarena-{uuid4().hex}"
    command = [
        "docker", "run", "-i", "--name", container, "--runtime", "runsc", "--pull", "never",
        "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", "65534:65534", "--memory", "128m", "--memory-swap", "128m",
        "--pids-limit", "96", "--ulimit", "nproc=16:16", "--cpus", "1",
        "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=8m",
        "--mount", f"type=bind,src={sources[0]},dst=/strategy,readonly",
        "--mount", f"type=bind,src={sources[1]},dst=/tankarena_sdk.py,readonly",
        "--mount", f"type=bind,src={sources[2]},dst=/tankarena_geometry.py,readonly",
        image, "python", "-I", "-B", "-u", "-c", LAUNCH, "/", "/strategy", "/strategy/bot.py",
    ]
    return BotProcess(command, container=container)
