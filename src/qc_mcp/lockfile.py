"""Who holds the Quad Cortex, and how.

Everything used to infer this, and the inferences disagreed. `pgrep` for the
app, the existence of two FIFOs for the bridge, a socket connect for the daemon,
a saved preference for the mode — four guesses, none of which says who owns the
device or what they actually opened. So Patchbay adopted daemons it could not
identify, `stop()` fell back to `pkill -f`, and the interface described a
session nobody had.

This is the one answer. Whoever opens the device writes it; everyone else reads
it. It is advisory rather than an OS lock, deliberately: the point is to say
what is true, and to make taking over a decision somebody makes on purpose.

    {"pid": 4711, "owner": "daemon", "mode": "bridge", "socket": "…/daemon.sock",
     "started_at": 1757320000.0, "firmware": "4.1.0",
     "launched_by": "patchbay", "app_pid": 349}

`pid` is the liveness test — a record whose process is gone is stale and may be
taken without ceremony. Windows reuses pids, so there `started_at` backs it up: a
process created after the record was written cannot be the one that wrote it. Nothing here is secret, and nothing here is trusted
beyond what a stat can confirm.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time

__all__ = ["path", "read", "acquire", "release", "alive", "Lock", "Held"]

OWNERS = ("daemon", "mcp", "bench")
MODES = ("bridge", "shared", "direct")

# An owner is created before it writes its record. The slack absorbs a clock
# correction landing between the two; app/src/main/lock.ts uses the same number.
REUSE_SLACK_S = 60


class Held(Exception):
    """Somebody else has the device, and they are still running."""

    def __init__(self, lock):
        self.lock = lock
        who = lock.get("owner", "something")
        mode = lock.get("mode", "?")
        pid = lock.get("pid", "?")
        by = lock.get("launched_by")
        super().__init__(
            "the Quad Cortex is already held by %s (pid %s) in %s mode%s"
            % (who, pid, mode, ", started by %s" % by if by else ""))


def path(socket_path=None, *, device_id=None):
    """Keep the legacy record by the socket and device records in one home."""
    if socket_path and device_id is None:
        return os.path.join(os.path.dirname(socket_path), "session.json")
    from .server import default_socket
    if device_id is not None:
        # All clients selecting this physical device share one record,
        # regardless of which socket directory a daemon uses.
        key = hashlib.sha256(device_id.encode()).hexdigest()
        return os.path.join(os.path.dirname(default_socket()), f"session-{key}.json")
    return os.path.join(os.path.dirname(default_socket()), "session.json")


def alive(pid):
    """Is that process still there?

    NOT `os.kill(pid, 0)` on Windows. There, os.kill does not send a signal at
    all: anything other than CTRL_C_EVENT/CTRL_BREAK_EVENT calls TerminateProcess
    with the signal as the exit code, so the POSIX idiom for "does this process
    exist" would KILL the very owner it was asking about — every read() of the
    lock quietly executing whoever holds the device.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return _alive_win32(pid)
    try:
        os.kill(pid, 0)          # POSIX: signal 0 checks, it does not deliver
    except ProcessLookupError:
        return False
    except PermissionError:
        return True              # someone else's process, but it exists
    except OSError:
        return False
    return True


def _alive_win32(pid):
    """Open the process and ask whether it has finished waiting.

    WaitForSingleObject rather than GetExitCodeProcess: the latter reports
    STILL_ACTIVE as 259, which is also a perfectly legal exit code, and a
    process that exited with 259 would read as alive for ever.
    """
    import ctypes
    from ctypes import wintypes

    SYNCHRONIZE = 0x00100000
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    WAIT_TIMEOUT = 0x00000102
    ERROR_ACCESS_DENIED = 5

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)

    handle = k32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION,
                             False, pid)
    if not handle:
        # Access denied means it exists and belongs to somebody else; anything
        # else (ERROR_INVALID_PARAMETER, mostly) means there is no such process.
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        return k32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
    finally:
        k32.CloseHandle(handle)


def created(pid):
    """When that process was created, in epoch seconds, or None if unknown.

    Windows only; None elsewhere, which leaves the pid as the whole test.
    """
    return _created_win32(int(pid)) if sys.platform == "win32" else None


def _created_win32(pid):
    """From the system process table, not GetProcessTimes: that needs a handle,
    and OpenProcess is denied for services. A service is exactly what a stale
    pid tends to land on after a reboot.
    """
    import ctypes
    from ctypes import wintypes

    class ProcessInfo(ctypes.Structure):    # head of SYSTEM_PROCESS_INFORMATION
        _fields_ = [
            ("next_offset", wintypes.ULONG),
            ("threads", wintypes.ULONG),
            ("private_working_set", ctypes.c_int64),
            ("hard_faults", wintypes.ULONG),
            ("threads_high", wintypes.ULONG),
            ("cycles", ctypes.c_uint64),
            ("create_time", ctypes.c_int64),
            ("user_time", ctypes.c_int64),
            ("kernel_time", ctypes.c_int64),
            ("name_length", wintypes.USHORT),
            ("name_capacity", wintypes.USHORT),
            ("name", ctypes.c_void_p),
            ("base_priority", wintypes.LONG),
            ("pid", ctypes.c_void_p),
        ]

    SYSTEM_PROCESS_INFORMATION = 5
    STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
    query = ctypes.WinDLL("ntdll").NtQuerySystemInformation
    query.restype = wintypes.ULONG
    query.argtypes = (wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG,
                      ctypes.POINTER(wintypes.ULONG))

    size = wintypes.ULONG(1 << 20)
    for _ in range(5):
        buf = ctypes.create_string_buffer(size.value)
        status = query(SYSTEM_PROCESS_INFORMATION, buf, len(buf), ctypes.byref(size))
        if status != STATUS_INFO_LENGTH_MISMATCH:
            break
        size.value += 1 << 16       # processes can start between the two calls
    if status:
        return None

    offset = 0
    while True:
        info = ProcessInfo.from_buffer(buf, offset)
        if info.pid == pid:
            # FILETIME: 100 ns ticks since 1601
            return info.create_time / 1e7 - 11644473600 if info.create_time else None
        if not info.next_offset:
            return None
        offset += info.next_offset


def _reused(record):
    """Has the pid in this record gone to a process that did not write it?
    False whenever that cannot be told."""
    started = record.get("started_at")
    if not isinstance(started, (int, float)):
        return False
    born = created(record["pid"])
    return born is not None and born > started + REUSE_SLACK_S


def read(socket_path=None, *, device_id=None):
    """The current record, or None. A record whose process is gone, or whose pid
    now belongs to a different process, is None too: a stale file is not an
    owner, and every caller means the live question."""
    p = path(socket_path, device_id=device_id)
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (FileNotFoundError, ValueError, OSError):
        return None
    if not isinstance(data, dict) or not alive(data.get("pid")) or _reused(data):
        return None
    return data


def read_raw(socket_path=None, *, device_id=None):
    """The record as written, dead or alive — for diagnostics that want to say
    'a stale lock from pid N is being cleaned up' rather than nothing at all."""
    try:
        with open(path(socket_path, device_id=device_id), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (FileNotFoundError, ValueError, OSError):
        return None


def acquire(owner, mode, socket_path=None, takeover=False, *, device_id=None, **extra):
    """Claim the device, or raise Held.

    `takeover=True` writes over a LIVE owner. It does not stop them — stopping
    somebody is the caller's business, and doing it here would hide it. It is
    for the caller that has already ended the other session and wants the record
    to say so.
    """
    if owner not in OWNERS:
        raise ValueError("owner must be one of %s" % (OWNERS,))
    if mode not in MODES:
        raise ValueError("mode must be one of %s" % (MODES,))
    p = path(socket_path, device_id=device_id)
    current = read(socket_path, device_id=device_id)
    if current and not takeover and current.get("pid") != os.getpid():
        raise Held(current)
    record = {
        "pid": os.getpid(),
        "owner": owner,
        "mode": mode,
        "socket": socket_path or "",
        "started_at": time.time(),
        "platform": sys.platform,
    }
    record.update({k: v for k, v in extra.items() if v is not None})
    if device_id is not None:
        record["device_id"] = device_id
    _write(p, record)
    # Two processes can both read "nobody" and both write. The window is small
    # and the device itself refuses the second in direct mode, but bridge and
    # shared modes have no such backstop — so read back and see whose name is on
    # it. Not a substitute for an OS lock; enough that the loser knows.
    settled = read_raw(socket_path, device_id=device_id)
    if settled and settled.get("pid") != os.getpid() and not takeover:
        raise Held(settled)
    return record


def update(socket_path=None, *, device_id=None, **fields):
    """Fill in what was not known at acquire time — the firmware, mostly, which
    the device only reports once the session is open."""
    current = read_raw(socket_path, device_id=device_id)
    if not current or current.get("pid") != os.getpid():
        return None
    current.update({k: v for k, v in fields.items() if v is not None})
    _write(path(socket_path, device_id=device_id), current)
    return current


def release(socket_path=None, *, device_id=None):
    """Give it up — but only our own record. Deleting somebody else's is how the
    old code lost track of adopted daemons."""
    current = read_raw(socket_path, device_id=device_id)
    if current and current.get("pid") not in (None, os.getpid()):
        return False
    try:
        os.unlink(path(socket_path, device_id=device_id))
    except (FileNotFoundError, OSError):
        return False
    return True


def _write(p, record):
    """Atomic: write beside it and rename, so a reader never sees half a file."""
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = "%s.%d.tmp" % (p, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=1, sort_keys=True)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, p)


class Lock:
    """`with Lock('daemon', 'bridge', socket): …` — released however you leave."""

    def __init__(self, owner, mode, socket_path=None, takeover=False, *, device_id=None, **extra):
        self.owner, self.mode = owner, mode
        self.socket_path, self.takeover, self.extra = socket_path, takeover, extra
        self.device_id = device_id
        self.record = None

    def __enter__(self):
        self.record = acquire(self.owner, self.mode, self.socket_path,
                              takeover=self.takeover, device_id=self.device_id, **self.extra)
        return self

    def update(self, **fields):
        self.record = update(self.socket_path, device_id=self.device_id, **fields) or self.record
        return self.record

    def __exit__(self, *_exc):
        release(self.socket_path, device_id=self.device_id)
        return False
