import ctypes
import io
import msvcrt
import os
import sys

from contextlib import contextmanager
from ctypes import wintypes
from itertools import count

import orjson

from utils.reporter.base import Reporter, Task
from utils.version import __version__


def pipe_peek(fd: int) -> int | None:
    """Returns how many bytes are waiting on the pipe, or None if the other end hung up or fd is not
    a pipe, such as a console or a file."""
    handle = msvcrt.get_osfhandle(fd)
    available = wintypes.DWORD()
    ok = ctypes.windll.kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(available), None)
    return available.value if ok else None


def open_pipe(name: str) -> JsonReporter:
    """Connects to the named pipe the GUI uses for a key capture. The capture runs as an elevated
    process, which can't use the GUI's stdin and stdout. Only a bare pipe name is accepted, so that
    a caller can't make the admin process write to another path. Events and commands share one
    handle, and a read that waits for data blocks the writes on it. That's why the reporter peeks
    before it reads."""
    if not name or any(char in name for char in "\\/:"):
        raise ValueError(f"not a pipe name: {name!r}")
    pipe = open(rf"\\.\pipe\{name}", "r+b", buffering=0)  # noqa: SIM115
    out = io.TextIOWrapper(pipe, encoding="utf-8", newline="\n", write_through=True)
    return JsonReporter(out=out, stdin=pipe, hangup_cancels=True)


def parse_command(line: str | bytes) -> dict | None:
    try:
        cmd = orjson.loads(line)
    except orjson.JSONDecodeError:
        return None
    return cmd if isinstance(cmd, dict) else None


class JsonReporter(Reporter):
    """Writes NDJSON events to stdout and reads commands (answers, cancel and skip) from stdin
    on demand. Log lines go to stderr through the shared console in logger.py to keep stdout pure
    JSON, and ReporterHandler also sends the warnings and errors as events. A key capture started by
    the GUI uses the named pipe for both events and commands, and all of its log lines are sent as
    events."""

    def __init__(self, out=None, stdin=None, hangup_cancels=False):
        self.out = out if out is not None else sys.stdout
        self.stdin = stdin if stdin is not None else sys.stdin
        # Cancels the run when the pipe closes, so that a key capture stops together with the GUI.
        # Other runs are stopped by the GUI's Job Object, which an elevated capture isn't part of.
        self.hangup_cancels = hangup_cancels
        self.question_counter = count()
        self.cancelled = False
        self.current_file = None
        self.skip_file = None
        self.last_percent = {}
        # A pipe is read through its raw fd into stdin_buf. This skips Python's own buffer so that
        # cancel_requested() sees all waiting bytes when it peeks at the pipe. When stdin is a
        # console, a file or a test's StringIO, pipe_fd is None. ask() then uses readline(), and
        # cancel_requested() doesn't read stdin.
        self.stdin_buf = b""
        try:
            fd = self.stdin.fileno()
            self.pipe_fd = fd if pipe_peek(fd) is not None else None
        except AttributeError, OSError, ValueError:
            self.pipe_fd = None
        self.emit({"type": "session_start", "version": __version__})

    def emit(self, event):
        line = orjson.dumps(event).decode("utf-8")
        try:
            self.out.write(line + "\n")
            self.out.flush()
        except OSError, ValueError:
            pass

    def log(self, level, msg):
        self.emit({"type": "log", "level": level, "message": msg})

    @contextmanager
    def task(self, stage, total, unit):
        self.emit(
            {"type": "stage", "stage": stage, "status": "start", "total": total, "unit": unit}
        )
        try:
            yield Task(self, stage, total)
        finally:
            self.last_percent.pop(stage, None)
            self.emit({"type": "stage", "stage": stage, "status": "end"})

    def update_task(self, handle, current, total):
        # Sends an event when the whole percent changes. If the total is known, this includes the
        # update that reaches it, which is the first one at 100 percent.
        percent = int(current * 100 / total) if total else 0
        if percent != self.last_percent.get(handle, -1):
            self.last_percent[handle] = percent
            self.emit({"type": "progress", "stage": handle, "current": current, "total": total})

    def event(self, kind, **data):
        if kind == "job_start":
            self.current_file = data.get("file")
        self.emit({"type": kind, **data})

    def pop_line(self) -> bytes | None:
        if b"\n" not in self.stdin_buf:
            return None
        line, _, self.stdin_buf = self.stdin_buf.partition(b"\n")
        return line

    def next_line(self):
        if self.pipe_fd is None:
            # stdin is None if the engine was started without one.
            if self.stdin is None:
                return None
            return self.stdin.readline() or None
        while (raw_line := self.pop_line()) is None:
            chunk = os.read(self.pipe_fd, 4096)
            if not chunk:
                return None
            self.stdin_buf += chunk
        return raw_line.decode("utf-8", errors="replace")

    def ask(self, prompt, *, default=False):
        # Reads stdin on the main thread, since a background thread that reads stdin deadlocks the
        # VapourSynth worker's spawn on Windows. ask() isn't called during a spawn, so blocking the
        # main thread is fine here.
        if self.cancelled:
            return default
        question_id = f"q{next(self.question_counter)}"
        self.emit({"type": "question", "id": question_id, "prompt": prompt, "default": default})
        while True:
            line = self.next_line()
            if line is None:
                return default
            cmd = parse_command(line.strip())
            if cmd is None:
                continue
            self.take_command(cmd)
            if self.cancelled:
                return default
            if cmd.get("type") == "answer" and cmd.get("id") == question_id:
                return bool(cmd.get("value", default))

    def take_command(self, cmd: dict) -> None:
        match cmd.get("type"):
            case "cancel":
                self.cancelled = True
            case "skip":
                self.skip_file = cmd.get("file")

    def cancel_requested(self):
        self.drain_commands()
        return self.cancelled

    def skip_requested(self):
        self.drain_commands()
        if self.skip_file is None:
            return False
        wanted = self.skip_file == self.current_file
        self.skip_file = None
        return wanted

    def drain_commands(self):
        """Reads the commands that are already waiting on the stdin pipe without blocking, and does
        nothing when stdin is not a pipe. If the GUI closes its end, a key capture is cancelled and
        other runs just continue."""
        if self.cancelled or self.pipe_fd is None:
            return
        while True:
            waiting = pipe_peek(self.pipe_fd)
            if waiting is None:
                self.pipe_fd = None
                self.cancelled = self.hangup_cancels
                break
            if waiting == 0:
                break
            self.stdin_buf += os.read(self.pipe_fd, waiting)
        while (raw_line := self.pop_line()) is not None:
            cmd = parse_command(raw_line)
            if cmd is not None:
                self.take_command(cmd)
