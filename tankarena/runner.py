from contextlib import contextmanager
from dataclasses import dataclass, field
from io import BufferedReader
from pathlib import Path
from queue import Empty, Full, Queue
from re import fullmatch
from subprocess import DEVNULL, PIPE, Popen, run
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from uuid import uuid4
import json
import os
import sys

from .protocol import MAX_ACTION_BYTES

SDK = Path(__file__).resolve().parent.parent / "tankarena_sdk.py"
SDK_GEOMETRY = SDK.with_name("tankarena_geometry.py")
LAUNCH = "import runpy, sys; sys.path[:0] = sys.argv[1:3]; runpy.run_path(sys.argv[3], run_name='__main__')"
CHECK_PYTHON = "import sys; sys.exit(not (sys.implementation.name == 'cpython' and sys.version_info[:2] == (3, 12)))"


class SandboxError(ValueError):
    """The host failed to start or inspect a sandbox."""


@dataclass(frozen=True)
class Entry:
    name: str
    script: Path
    commit: str | None = None

    def __post_init__(self):
        if not fullmatch(r"bot_[^\W_][\w.-]*\.py", self.script.name):
            raise ValueError("strategy filename must be bot_<model_name>.py")


@dataclass
class Request:
    payload: bytes
    sent: Event = field(default_factory=Event)
    started: float | None = None
    at: float | None = None


class BotProcess:
    def __init__(self, command, *, container=None, relaunch=None):
        self.relaunch = relaunch
        self.closed = False
        self.container = container
        self.process = Popen(command, stdin=PIPE, stdout=PIPE, stderr=DEVNULL, bufsize=0)
        self.inbox = Queue(maxsize=1)
        self.outbox = Queue(maxsize=12)
        self.broken = Event()
        self.output_seen = Event()
        self.last_latency_ms = None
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
                    self.output_seen.set()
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
        self.output_seen.clear()
        try:
            self.inbox.put_nowait(request)
        except Full:
            return None
        return request

    @property
    def disconnected(self):
        return self.broken.is_set()

    def receive(self, request, timeout, tick=None):
        self.last_latency_ms = None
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
            self.last_latency_ms = max(0.0, (at - request.at) * 1000.0)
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
        if self.closed:
            return
        self.closed = True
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


def trusted_bot(script):
    if not script.is_file():
        raise ValueError(f"missing strategy file: {script}")
    return BotProcess([sys.executable, "-I", "-B", "-u", "-c", LAUNCH,
                       str(SDK.parent), str(script.parent), str(script)],
                      relaunch=lambda: trusted_bot(script))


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
    python = run(["docker", "run", "--rm", "--runtime", "runsc", "--pull", "never",
                  "--network", "none", "--read-only", "--cap-drop", "ALL",
                  "--security-opt", "no-new-privileges", "--user", "65534:65534",
                  "--entrypoint", "python", image, "-I", "-B", "-c", CHECK_PYTHON],
                 stdout=DEVNULL, stderr=DEVNULL, check=False, timeout=30)
    if python.returncode:
        raise ValueError("cannot verify CPython 3.12 in the pinned referee image")


@contextmanager
def stage_strategy(entry):
    """Copy the registered regular file from the pinned commit."""
    if not entry.commit or not fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", entry.commit):
        raise ValueError(f"formal entry for {entry.name} requires a full Git commit SHA")
    git = ["git", "--no-replace-objects", "-C", str(entry.script.parent)]
    kind = run([*git, "cat-file", "-t", entry.commit], capture_output=True, check=False)
    if kind.returncode or kind.stdout.strip() != b"commit":
        raise ValueError(f"cannot find the pinned commit for {entry.name}")
    listing = run([*git, "--literal-pathspecs", "ls-tree", "-z", entry.commit, "--", entry.script.name],
                  capture_output=True, check=False)
    metadata, separator, filename = listing.stdout.partition(b"\t")
    mode, _, object_id = metadata.partition(b" blob ")
    if (listing.returncode or not separator or filename != os.fsencode(entry.script.name) + b"\0"
            or mode not in (b"100644", b"100755")):
        raise ValueError(f"{entry.script.name} is not a regular file in the pinned commit for {entry.name}")
    with TemporaryDirectory(prefix="tankarena-strategy-") as tmp:
        script = Path(tmp) / entry.script.name
        with script.open("xb") as output:
            result = run([*git, "cat-file", "blob", object_id.decode("ascii")],
                         stdout=output, stderr=PIPE, check=False)
        if result.returncode:
            raise ValueError(f"cannot export the pinned strategy file for {entry.name}")
        # The container runs under a different UID and only this directory is mounted.
        script.parent.chmod(0o755)
        script.chmod(0o644)
        yield script


def isolated_bot(script, image):
    sources = (str(script.parent), str(SDK), str(SDK_GEOMETRY))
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
        "--entrypoint", "python", image,
        "-I", "-B", "-u", "-c", LAUNCH, "/", "/strategy", f"/strategy/{script.name}",
    ]
    return BotProcess(command, container=container, relaunch=lambda: isolated_bot(script, image))
