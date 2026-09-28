# -*- coding: utf-8 -*-
"""macOS FSEvents watcher for protected files and directory trees.

This module deliberately uses the native FSEvents API instead of periodically
walking protected directory trees.  Events are accumulated for the lifetime of
the watcher; :meth:`RedlineWatcher.changed_paths` performs a synchronous native
flush before returning them.
"""

from __future__ import annotations

import ctypes
import os
import platform
import threading
import time
import unicodedata
from pathlib import Path
from typing import Sequence


_CORE_SERVICES = "/System/Library/Frameworks/CoreServices.framework/CoreServices"
_CORE_FOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"

_K_CF_STRING_ENCODING_UTF8 = 0x08000100
_CREATE_FLAG_NO_DEFER = 0x00000002
_CREATE_FLAG_WATCH_ROOT = 0x00000004
_CREATE_FLAG_FILE_EVENTS = 0x00000010

_EVENT_FLAG_MUST_SCAN_SUBDIRS = 0x00000001
_EVENT_FLAG_USER_DROPPED = 0x00000002
_EVENT_FLAG_KERNEL_DROPPED = 0x00000004
_EVENT_FLAG_EVENT_IDS_WRAPPED = 0x00000008

_LOSS_FLAGS = (
    _EVENT_FLAG_MUST_SCAN_SUBDIRS
    | _EVENT_FLAG_USER_DROPPED
    | _EVENT_FLAG_KERNEL_DROPPED
    | _EVENT_FLAG_EVENT_IDS_WRAPPED
)

_IGNORED_COMPONENTS = {
    ".DS_Store",
    "__pycache__",
    ".accelerate",
    ".workbuddy",
}


class _FSEventStreamContext(ctypes.Structure):
    _fields_ = [
        ("version", ctypes.c_long),
        ("info", ctypes.c_void_p),
        ("retain", ctypes.c_void_p),
        ("release", ctypes.c_void_p),
        ("copy_description", ctypes.c_void_p),
    ]


_FSEventCallback = ctypes.CFUNCTYPE(
    None,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_uint32),
    ctypes.POINTER(ctypes.c_uint64),
)


class _Bindings:
    def __init__(self) -> None:
        self.fs = ctypes.CDLL(_CORE_SERVICES)
        self.cf = ctypes.CDLL(_CORE_FOUNDATION)

        self.fs.FSEventStreamCreate.argtypes = [
            ctypes.c_void_p,
            _FSEventCallback,
            ctypes.POINTER(_FSEventStreamContext),
            ctypes.c_void_p,
            ctypes.c_uint64,
            ctypes.c_double,
            ctypes.c_uint32,
        ]
        self.fs.FSEventStreamCreate.restype = ctypes.c_void_p
        self.fs.FSEventStreamScheduleWithRunLoop.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        self.fs.FSEventStreamScheduleWithRunLoop.restype = None
        self.fs.FSEventStreamStart.argtypes = [ctypes.c_void_p]
        self.fs.FSEventStreamStart.restype = ctypes.c_bool
        self.fs.FSEventStreamFlushSync.argtypes = [ctypes.c_void_p]
        self.fs.FSEventStreamFlushSync.restype = None
        self.fs.FSEventStreamStop.argtypes = [ctypes.c_void_p]
        self.fs.FSEventStreamStop.restype = None
        self.fs.FSEventStreamInvalidate.argtypes = [ctypes.c_void_p]
        self.fs.FSEventStreamInvalidate.restype = None
        self.fs.FSEventStreamRelease.argtypes = [ctypes.c_void_p]
        self.fs.FSEventStreamRelease.restype = None
        self.fs.FSEventsGetCurrentEventId.argtypes = []
        self.fs.FSEventsGetCurrentEventId.restype = ctypes.c_uint64

        self.cf.CFStringCreateWithCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_uint32,
        ]
        self.cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        self.cf.CFArrayCreate.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_long,
            ctypes.c_void_p,
        ]
        self.cf.CFArrayCreate.restype = ctypes.c_void_p
        self.cf.CFRelease.argtypes = [ctypes.c_void_p]
        self.cf.CFRelease.restype = None
        self.cf.CFRunLoopGetCurrent.argtypes = []
        self.cf.CFRunLoopGetCurrent.restype = ctypes.c_void_p
        self.cf.CFRunLoopRun.argtypes = []
        self.cf.CFRunLoopRun.restype = None
        self.cf.CFRunLoopStop.argtypes = [ctypes.c_void_p]
        self.cf.CFRunLoopStop.restype = None
        self.cf.CFRunLoopWakeUp.argtypes = [ctypes.c_void_p]
        self.cf.CFRunLoopWakeUp.restype = None

        self.default_run_loop_mode = ctypes.c_void_p.in_dll(
            self.cf, "kCFRunLoopDefaultMode"
        ).value
        if not self.default_run_loop_mode:
            raise RuntimeError("kCFRunLoopDefaultMode is unavailable")


_BINDINGS: _Bindings | None = None
_BINDINGS_ERROR: BaseException | None = None
_BINDINGS_LOCK = threading.Lock()


def _load_bindings() -> _Bindings:
    global _BINDINGS, _BINDINGS_ERROR
    if platform.system() != "Darwin":
        raise RuntimeError("FSEvents redline watcher is supported only on macOS")
    with _BINDINGS_LOCK:
        if _BINDINGS is not None:
            return _BINDINGS
        if _BINDINGS_ERROR is not None:
            raise RuntimeError("native FSEvents bindings are unavailable") from _BINDINGS_ERROR
        try:
            _BINDINGS = _Bindings()
        except BaseException as exc:
            _BINDINGS_ERROR = exc
            raise RuntimeError("native FSEvents bindings are unavailable") from exc
        return _BINDINGS


def watcher_supported() -> bool:
    """Return whether the required native macOS FSEvents API can be loaded."""

    try:
        _load_bindings()
    except (OSError, RuntimeError):
        return False
    return True


def current_event_id() -> int:
    """Return the current host FSEvents id for a race-free watch boundary."""

    return int(_load_bindings().fs.FSEventsGetCurrentEventId())


def _normalise_path(value: os.PathLike[str] | str, base_dir: Path | None = None) -> str:
    raw = os.fspath(value)
    if base_dir is not None and not os.path.isabs(raw):
        raw = os.path.join(os.fspath(base_dir), raw)
    # Resolve mount aliases in the parent path, but preserve the final
    # component.  Resolving the final component would turn a catalogue
    # symlink event into its raw-PDF target and evade the catalogue redline.
    normalised = os.path.normpath(os.path.abspath(raw))
    parent, name = os.path.split(normalised)
    canonical_parent = os.path.realpath(parent)
    return unicodedata.normalize("NFC", os.path.join(canonical_parent, name))


def _is_relative_to(path: str, parent: str) -> bool:
    try:
        return os.path.commonpath((path, parent)) == parent
    except ValueError:
        return False


def _is_ignored(path: str) -> bool:
    for component in Path(path).parts:
        if component.startswith("._") or component in _IGNORED_COMPONENTS:
            return True
    return False


class RedlineWatcher:
    """Watch protected files/directories using a native FSEvents stream.

    ``targets`` may be absolute or relative to ``base_dir``.  Existing
    directories are treated as recursive trees; existing files are exact
    targets.  A missing target is watched fail-safe as both an exact path and a
    possible future directory tree.
    """

    _LATENCY_SECONDS = 0.02
    _START_TIMEOUT_SECONDS = 5.0
    _CLOSE_TIMEOUT_SECONDS = 5.0

    def __init__(
        self,
        targets: list[str],
        base_dir: Path,
        since_event_id: int | None = None,
    ) -> None:
        self._bindings = _load_bindings()
        self._base_dir = Path(_normalise_path(base_dir))
        if not self._base_dir.is_dir():
            raise ValueError(f"base_dir is not an existing directory: {self._base_dir}")
        if not targets:
            raise ValueError("at least one redline target is required")

        normalised_targets = sorted(
            {_normalise_path(target, self._base_dir) for target in targets}
        )
        self._targets: tuple[str, ...] = tuple(normalised_targets)
        self._tree_targets = frozenset(
            target for target in self._targets if os.path.isdir(target) or not os.path.exists(target)
        )
        self._watch_roots: tuple[str, ...] = tuple(self._derive_watch_roots())
        last_seen_event_id = current_event_id() if since_event_id is None else int(since_event_id)
        self._since_event_id = last_seen_event_id + 1

        self._lock = threading.RLock()
        self._ready = threading.Event()
        self._changed: set[str] = set()
        self._last_event_id = 0
        self._error: BaseException | None = None
        self._startup_error: BaseException | None = None
        self._stream: int | None = None
        self._run_loop: int | None = None
        self._thread: threading.Thread | None = None
        self._started = False
        self._closing = False
        self._closed = False
        self._callback = _FSEventCallback(self._on_events)

    def _derive_watch_roots(self) -> Sequence[str]:
        roots: list[str] = []
        for target in self._targets:
            if os.path.isdir(target):
                candidate = target
            elif os.path.exists(target):
                # FSEvents accepts file roots. Watching the exact file avoids
                # subscribing to a noisy parent (the whole workspace root).
                candidate = target
            else:
                candidate = os.path.dirname(target)
                while not os.path.isdir(candidate):
                    parent = os.path.dirname(candidate)
                    if parent == candidate:
                        raise ValueError(f"no existing parent directory for target: {target}")
                    candidate = parent
            if any(_is_relative_to(candidate, root) for root in roots):
                continue
            roots = [root for root in roots if not _is_relative_to(root, candidate)]
            roots.append(candidate)
        return sorted(roots)

    def start(self) -> "RedlineWatcher":
        """Start the native stream and wait until it is accepting events."""

        with self._lock:
            if self._closed:
                raise RuntimeError("redline watcher is closed")
            if self._started:
                return self
            self._started = True
            self._thread = threading.Thread(
                target=self._run,
                name="redline-fsevents",
                daemon=True,
            )
            self._thread.start()

        if not self._ready.wait(self._START_TIMEOUT_SECONDS):
            try:
                self.close()
            finally:
                raise RuntimeError("timed out while starting FSEvents redline watcher")
        with self._lock:
            if self._startup_error is not None:
                error = self._startup_error
                self.close()
                raise RuntimeError("failed to start FSEvents redline watcher") from error
            if self._stream is None or self._run_loop is None:
                self.close()
                raise RuntimeError("FSEvents redline watcher did not initialize")
        return self

    def _make_path_array(self) -> tuple[int, list[int]]:
        cf_strings: list[int] = []
        for root in self._watch_roots:
            value = self._bindings.cf.CFStringCreateWithCString(
                None,
                os.fsencode(root),
                _K_CF_STRING_ENCODING_UTF8,
            )
            if not value:
                for created in cf_strings:
                    self._bindings.cf.CFRelease(created)
                raise RuntimeError(f"could not create CFString for watch root: {root}")
            cf_strings.append(value)
        values = (ctypes.c_void_p * len(cf_strings))(*cf_strings)
        array = self._bindings.cf.CFArrayCreate(
            None,
            values,
            len(cf_strings),
            None,
        )
        if not array:
            for created in cf_strings:
                self._bindings.cf.CFRelease(created)
            raise RuntimeError("could not create FSEvents path array")
        return array, cf_strings

    def _run(self) -> None:
        stream: int | None = None
        path_array: int | None = None
        cf_strings: list[int] = []
        stream_started = False
        normal_exit = False
        try:
            path_array, cf_strings = self._make_path_array()
            context = _FSEventStreamContext(0, None, None, None, None)
            stream = self._bindings.fs.FSEventStreamCreate(
                None,
                self._callback,
                ctypes.byref(context),
                path_array,
                self._since_event_id,
                self._LATENCY_SECONDS,
                _CREATE_FLAG_NO_DEFER | _CREATE_FLAG_WATCH_ROOT | _CREATE_FLAG_FILE_EVENTS,
            )
            if not stream:
                raise RuntimeError("FSEventStreamCreate returned NULL")
            run_loop = self._bindings.cf.CFRunLoopGetCurrent()
            if not run_loop:
                raise RuntimeError("CFRunLoopGetCurrent returned NULL")
            self._bindings.fs.FSEventStreamScheduleWithRunLoop(
                stream,
                run_loop,
                self._bindings.default_run_loop_mode,
            )
            if not self._bindings.fs.FSEventStreamStart(stream):
                raise RuntimeError("FSEventStreamStart failed")
            stream_started = True
            with self._lock:
                self._stream = stream
                self._run_loop = run_loop
            self._ready.set()
            self._bindings.cf.CFRunLoopRun()
            with self._lock:
                normal_exit = self._closing
        except BaseException as exc:
            with self._lock:
                if not self._ready.is_set():
                    self._startup_error = exc
                else:
                    self._error = exc
        finally:
            self._ready.set()
            if stream is not None:
                if stream_started:
                    self._bindings.fs.FSEventStreamStop(stream)
                self._bindings.fs.FSEventStreamInvalidate(stream)
                self._bindings.fs.FSEventStreamRelease(stream)
            if path_array is not None:
                self._bindings.cf.CFRelease(path_array)
            for value in cf_strings:
                self._bindings.cf.CFRelease(value)
            with self._lock:
                self._stream = None
                self._run_loop = None
                if not normal_exit and self._startup_error is None and self._error is None:
                    self._error = RuntimeError("FSEvents run loop stopped unexpectedly")

    def _on_events(
        self,
        _stream_ref: int,
        _client_info: int,
        event_count: int,
        event_paths: int,
        event_flags: ctypes.POINTER(ctypes.c_uint32),
        event_ids: ctypes.POINTER(ctypes.c_uint64),
    ) -> None:
        try:
            paths = ctypes.cast(event_paths, ctypes.POINTER(ctypes.c_char_p))
            events: list[str] = []
            for index in range(event_count):
                event_id = int(event_ids[index])
                with self._lock:
                    self._last_event_id = max(self._last_event_id, event_id)
                flags = int(event_flags[index])
                if flags & _LOSS_FLAGS:
                    raise RuntimeError(
                        f"FSEvents reported incomplete history (flags=0x{flags:x})"
                    )
                raw = paths[index]
                if raw is None:
                    raise RuntimeError("FSEvents returned a NULL event path")
                events.append(_normalise_path(os.fsdecode(raw)))

            ignored_events = [path for path in events if _is_ignored(path)]
            nonignored_events = [path for path in events if not _is_ignored(path)]
            matched: set[str] = set()
            for event_path in nonignored_events:
                if not self._matches_target(event_path):
                    continue
                ignored_descendant = any(
                    ignored != event_path and _is_relative_to(ignored, event_path)
                    for ignored in ignored_events
                )
                nonignored_descendant = any(
                    other != event_path and _is_relative_to(other, event_path)
                    for other in nonignored_events
                )
                if ignored_descendant and not nonignored_descendant:
                    continue
                matched.add(event_path)
            if matched:
                with self._lock:
                    self._changed.update(matched)
        except BaseException as exc:
            with self._lock:
                self._error = exc

    def _matches_target(self, event_path: str) -> bool:
        for target in self._targets:
            if event_path == target:
                return True
            if target in self._tree_targets and _is_relative_to(event_path, target):
                return True
        return False

    def changed_paths(self) -> list[str]:
        """Return cumulative protected changes without blocking on native flush."""

        with self._lock:
            if not self._started:
                raise RuntimeError("redline watcher has not been started")
            if self._closed or self._closing:
                raise RuntimeError("redline watcher is closed")
            stream = self._stream
            error = self._error
        if error is not None:
            raise RuntimeError("FSEvents redline watcher failed") from error
        if stream is None:
            raise RuntimeError("FSEvents stream is not running")

        with self._lock:
            if self._error is not None:
                raise RuntimeError("FSEvents redline watcher failed") from self._error
            return sorted(self._changed)

    def reset(self) -> None:
        """Flush and establish the current filesystem state as a new baseline."""

        self.settled_paths()
        with self._lock:
            self._changed.clear()

    def settled_paths(self) -> list[str]:
        """Wait one coalescing window, flush, and return cumulative changes."""

        self.changed_paths()
        time.sleep(self._LATENCY_SECONDS * 3)
        return self.changed_paths()

    def settled_snapshot(self) -> tuple[list[str], int]:
        """Return cumulative changes and the last callback-observed event id."""

        self.settled_paths()
        with self._lock:
            return sorted(self._changed), self._last_event_id

    def close(self) -> None:
        """Stop the native stream and release its Core Foundation objects."""

        with self._lock:
            if self._closed:
                return
            self._closing = True
            stream = self._stream
            run_loop = self._run_loop
            thread = self._thread
        if stream is not None:
            self._bindings.fs.FSEventStreamStop(stream)
        if run_loop is not None:
            self._bindings.cf.CFRunLoopStop(run_loop)
            self._bindings.cf.CFRunLoopWakeUp(run_loop)
        if thread is not None and thread is not threading.current_thread():
            thread.join(self._CLOSE_TIMEOUT_SECONDS)
            if thread.is_alive():
                raise RuntimeError("timed out while stopping FSEvents redline watcher")
        with self._lock:
            self._closed = True

    def __enter__(self) -> "RedlineWatcher":
        return self.start()

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self.close()
        return False


__all__ = ["RedlineWatcher", "current_event_id", "watcher_supported"]
