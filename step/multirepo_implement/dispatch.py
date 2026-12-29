"""Observed agent dispatch: live output, permission denials, progress and timeout.

The core runs a member's agent with ``subprocess.run``: streamed dispatches
have no timeout, and nothing looks at the output before the process ends.
While :func:`observed_dispatch` is active, the ``subprocess.run`` calls of the
current thread go through :func:`run_observed`, which pipes the output to a
:class:`DispatchMonitor` as it arrives.
"""

from __future__ import annotations

import locale
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import IO, Any

from .tasks import parse_tasks
from .verification import kill_process_tree

#: Integration key -> (start of the stderr line its CLI prints when it denies a
#: tool call for lack of permission, extra arguments that grant it).
PERMISSION_DENIALS = {
    "devin": ("warning: rejected a tool call that requires confirmation", "--permission-mode dangerous"),
}

POLL_SECONDS = 0.2
TASKS_CHECK_SECONDS = 2.0
HEARTBEAT_SECONDS = 30.0
#: How long to keep reading after the agent exits: a background process it
#: left behind may hold the pipes open forever.
DRAIN_SECONDS = 2.0

_IGNORED_DIRS = {".git", "node_modules", ".venv"}
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


class DispatchMonitor:
    """Watches one dispatch: logs its output and reports what it is doing.

    ``emit(event, **fields)`` receives ``blocked`` or ``permission_denied``
    (once), ``task_done``, ``heartbeat`` and ``idle``.
    """

    def __init__(
        self,
        *,
        integration: str,
        abort_on_denial: bool,
        log_path: Path,
        tasks_path: Path,
        member_path: Path,
        idle_warning: int,
        emit: Callable[..., None],
    ) -> None:
        self._denial_prefix, grant = PERMISSION_DENIALS.get(integration, ("", ""))
        self.remedy = f'SPECKIT_INTEGRATION_{integration.upper().replace("-", "_")}_EXTRA_ARGS="{grant}"'
        self._abort_on_denial = abort_on_denial
        self._tasks_path = tasks_path
        self._member_path = member_path
        self._idle_warning = idle_warning
        self._emit = emit
        self.denied = False
        #: Set when the agent must be killed.
        self.abort = threading.Event()
        #: True once output of a spawned process was received (and logged).
        self.observed = False
        self._lock = threading.Lock()
        self._log: IO[bytes] | None = log_path.open("ab")
        self._stderr_line = b""
        self._done = self._done_tasks()
        self._snapshot = _tree_snapshot(member_path)
        self._started = self._last_activity = time.monotonic()
        self._next_tasks_check = self._started + TASKS_CHECK_SECONDS
        self._next_heartbeat = self._started + HEARTBEAT_SECONDS
        self._idle_reported = False

    def write(self, stream: str, chunk: bytes) -> None:
        """Log *chunk* and look for a permission denial (called by the readers)."""
        with self._lock:
            if self._log is None:
                return
            self.observed = True
            self._active()
            with suppress(OSError):
                self._log.write(chunk)
                self._log.flush()
            if stream == "stderr":
                *lines, self._stderr_line = (self._stderr_line + chunk).split(b"\n")
                for line in lines:
                    self._inspect(line)

    def tick(self) -> None:
        """Report progress; called periodically while the agent runs."""
        now = time.monotonic()
        if now >= self._next_tasks_check:
            self._next_tasks_check = now + TASKS_CHECK_SECONDS
            self._report_tasks()
        if now < self._next_heartbeat:
            return
        self._next_heartbeat = now + HEARTBEAT_SECONDS
        snapshot = _tree_snapshot(self._member_path)
        if snapshot != self._snapshot:
            self._snapshot = snapshot
            self._active()
        idle = now - self._last_activity
        self._emit("heartbeat", elapsed=int(now - self._started), idle=int(idle))
        if idle >= self._idle_warning and not self._idle_reported:
            self._idle_reported = True
            self._emit("idle", idle=int(idle))

    def close(self) -> None:
        """Inspect what is left and report the tasks done since the last tick."""
        with self._lock:
            if self._log is None:
                return
            self._inspect(self._stderr_line)
            with suppress(OSError):
                self._log.close()
            self._log = None
        self._report_tasks()

    def _active(self) -> None:
        self._last_activity = time.monotonic()
        self._idle_reported = False

    def _inspect(self, line: bytes) -> None:
        if self.denied or not self._denial_prefix:
            return
        if not _ANSI_RE.sub("", line.decode("utf-8", errors="replace")).startswith(self._denial_prefix):
            return
        self.denied = True
        if self._abort_on_denial:
            self.abort.set()
        self._emit("blocked" if self._abort_on_denial else "permission_denied", reason="permission")

    def _done_tasks(self) -> set[str]:
        try:
            text = self._tasks_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return set()
        return {task.id for task in parse_tasks(text) if task.done}

    def _report_tasks(self) -> None:
        new = self._done_tasks() - self._done
        if new:
            self._done |= new
            self._active()
        for task_id in sorted(new):
            self._emit("task_done", task=task_id)


def _tree_snapshot(root: Path) -> tuple[int, int]:
    """Latest modification time and number of files under *root*."""
    latest = count = 0
    for directory, subdirectories, files in os.walk(root):
        subdirectories[:] = [name for name in subdirectories if name not in _IGNORED_DIRS]
        for name in files:
            with suppress(OSError):
                latest = max(latest, os.lstat(os.path.join(directory, name)).st_mtime_ns)
                count += 1
    return latest, count


_context = threading.local()
_patch_lock = threading.Lock()
_patches = 0
_original_run = subprocess.run


def _run(*popenargs: Any, **kwargs: Any) -> Any:
    dispatch = getattr(_context, "dispatch", None)
    if dispatch is None:
        return _original_run(*popenargs, **kwargs)
    monitor, timeout = dispatch
    kwargs["timeout"] = kwargs.get("timeout") or timeout
    return run_observed(*popenargs, monitor=monitor, **kwargs)


@contextmanager
def observed_dispatch(monitor: DispatchMonitor, timeout: float) -> Iterator[None]:
    """Observe the agent processes the current thread starts with ``subprocess.run``.

    Calls from other threads are left untouched, so members of a parallel
    wave are each observed by their own monitor. The agent stays in the
    orchestrator's process group (terminal, Ctrl+C, Ctrl+Z and hang-up behave
    as usual).
    """
    global _original_run, _patches
    with _patch_lock:
        if not _patches:
            _original_run = subprocess.run
            subprocess.run = _run
        _patches += 1
    previous = getattr(_context, "dispatch", None)
    _context.dispatch = (monitor, timeout)
    try:
        yield
    finally:
        _context.dispatch = previous
        with _patch_lock:
            _patches -= 1
            if not _patches:
                subprocess.run = _original_run


def run_observed(
    *popenargs: Any, monitor: DispatchMonitor, timeout: float, **kwargs: Any
) -> subprocess.CompletedProcess:
    """``subprocess.run`` equivalent that reports output to *monitor* as it arrives.

    Streams the caller did not redirect are still shown live. The agent's
    whole process tree is killed on timeout (``subprocess.TimeoutExpired``),
    on an interrupt, or when the monitor asks to abort, so a build or test
    process it spawned does not keep writing to the member repository.
    """
    stdin_data = kwargs.pop("input", None)
    check = kwargs.pop("check", False)
    capture = kwargs.pop("capture_output", False)
    encoding = kwargs.pop("encoding", None)
    errors = kwargs.pop("errors", None)
    text_flags = [kwargs.pop("text", None), kwargs.pop("universal_newlines", None), encoding, errors]
    text = any(text_flags)
    requested = {name: subprocess.PIPE if capture else kwargs.get(name) for name in ("stdout", "stderr")}
    for name, target in requested.items():
        if target is None or target == subprocess.PIPE:
            kwargs[name] = subprocess.PIPE
    if stdin_data is not None:
        kwargs["stdin"] = subprocess.PIPE
    kwargs["bufsize"] = 0

    proc = subprocess.Popen(*popenargs, **kwargs)
    captured: dict[str, list[bytes]] = {}
    stop = threading.Event()
    nonblocking = os.name == "posix" or (os.name == "nt" and sys.version_info >= (3, 12))
    readers: list[tuple[threading.Thread, threading.Lock]] = []
    for fd, name in enumerate(("stdout", "stderr"), start=1):
        pipe = getattr(proc, name)
        if pipe is None:
            continue
        if nonblocking:
            os.set_blocking(pipe.fileno(), False)
        chunks = None if requested[name] is None else captured.setdefault(name, [])
        lock = threading.Lock()
        reader = threading.Thread(target=_pump, args=(pipe, name, monitor, fd, chunks, stop, lock), daemon=True)
        reader.start()
        readers.append((reader, lock))
    if stdin_data is not None:
        data = stdin_data.encode(encoding or "utf-8") if isinstance(stdin_data, str) else stdin_data
        threading.Thread(target=_feed, args=(proc.stdin, data), daemon=True).start()

    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        while True:
            try:
                proc.wait(POLL_SECONDS)
                break
            except subprocess.TimeoutExpired:
                pass
            timed_out = time.monotonic() >= deadline
            if timed_out or monitor.abort.is_set():
                _kill(proc)
                break
            monitor.tick()

        drain_deadline = time.monotonic() + DRAIN_SECONDS
        for reader, _ in readers:
            reader.join(max(0.0, drain_deadline - time.monotonic()))
    except BaseException:
        _kill(proc)
        raise
    finally:
        stop.set()
        for reader, lock in readers:
            if nonblocking:
                reader.join()
            else:
                # A raw read may still be pending; synchronize with forwarding,
                # not the read. The reader closes its pipe when the read ends.
                with lock:
                    pass

    output: dict[str, Any] = {}
    for name, chunks in captured.items():
        data = b"".join(chunks)
        if text:
            decoded = data.decode(encoding or locale.getpreferredencoding(False), errors or "replace")
            output[name] = decoded.replace("\r\n", "\n").replace("\r", "\n")
        else:
            output[name] = data
    stdout, stderr = output.get("stdout"), output.get("stderr")
    if timed_out:
        raise subprocess.TimeoutExpired(proc.args, timeout, output=stdout, stderr=stderr)
    if check and proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, proc.args, stdout, stderr)
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def _kill(proc: subprocess.Popen) -> None:
    # ``kill_process_tree`` may run ``ps``: keep that out of the observation.
    dispatch, _context.dispatch = getattr(_context, "dispatch", None), None
    try:
        kill_process_tree(proc)
        proc.wait()
    finally:
        _context.dispatch = dispatch


def _pump(
    pipe: IO[bytes], name: str, monitor: DispatchMonitor, fd: int, chunks: list[bytes] | None,
    stop: threading.Event, lock: threading.Lock,
) -> None:
    """Forward one pipe: to the monitor, and to *fd* or the captured *chunks*."""
    with suppress(OSError, ValueError), pipe:
        while not stop.is_set():
            chunk = pipe.read(65536)
            if chunk is None:
                stop.wait(POLL_SECONDS)
                continue
            with lock:
                if stop.is_set() or not chunk:
                    return
                monitor.write(name, chunk)
                if chunks is not None:
                    chunks.append(chunk)
                    continue
                view = memoryview(chunk)
                with suppress(OSError):
                    while view and not stop.is_set():
                        view = view[os.write(fd, view) :]


def _feed(pipe: IO[bytes], data: bytes) -> None:
    with suppress(OSError, ValueError), pipe:
        view = memoryview(data)
        while view:
            view = view[pipe.write(view) :]
