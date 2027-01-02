"""FIFO bridge transport: share Cortex Control's live HID session instead of
seizing the device, so the app and the MCP can run at the same time.

Requires the instrumented Cortex Control (interceptor/) to be running — its
injected dylib exposes these FIFOs:
  QC_INJECT (/tmp/qc_inject) : 129-byte HID reports (legacy)
  QC_INJECT.v2 : a local source byte followed by the same 129-byte report
  QC_OUT    (/tmp/qc_in)     : every device->host report, [uint16 LE len][report]

Drop-in for iohid.IOHIDTransport (same open/close/set_report/read_reports API), so
transport.QuadCortex can use it. No handshake/heartbeat needed here — Cortex Control
already maintains the session.

Reliability (so the MCP can start/stop repeatedly and survive Cortex Control
restarts across multiple sessions):
- The out FIFO is opened O_RDWR: we hold a writer end ourselves so the reader
  NEVER sees EOF when Cortex Control's forwarder momentarily closes or restarts.
  A plain O_RDONLY reader gets a sticky EOF and silently stops delivering data —
  that was the "read-back worked, then stopped" bug.
- The reader thread self-heals: any transient select/read error reopens the FIFO
  instead of killing the thread. It only exits on close().
- read_reports() restarts the reader thread if it ever died.
- set_report() reopens the inject FIFO and retries if the write end went stale
  (e.g. Cortex Control was relaunched).
"""
from __future__ import annotations
import errno
import os
import stat
import threading
import time

try:
    import fcntl
    import select
except ImportError as exc:      # no POSIX FIFOs: see backend.BRIDGE_PLATFORMS
    raise ImportError("qc_mcp.bridge needs POSIX FIFOs — bridge mode is macOS-only "
                      "(it rides the DYLD interposer). Use direct mode.") from exc

INJECT_PATH = os.environ.get("QC_INJECT", "/tmp/qc_inject")
OUT_PATH = os.environ.get("QC_OUT", "/tmp/qc_in")

from .backend import BridgeError, list_devices
from .hidbuffer import HIDReportBuffer


class FifoBridge:
    BENIGN_WRITE_CODES = frozenset({0})   # set_report raises on a failed write

    def __init__(self, inject_path=INJECT_PATH, out_path=OUT_PATH):
        self.inject_path = inject_path
        self.out_path = out_path
        self._inject_fd = -1
        self._tagged = False
        self._out_fd = -1
        self._reader_lock = -1
        self._rx = HIDReportBuffer()
        self._fd_lock = threading.Lock()   # guards (re)opening fds
        self._stop = None
        self._thread = None
        self.bridge_device_id = None

    def _check_device(self):
        devices = list_devices()
        if len(devices) > 1:
            raise BridgeError("Cortex Control bridge requires a single connected Quad Cortex")
        current = devices[0]["device_id"] if devices else None
        if self.bridge_device_id is not None and current != self.bridge_device_id:
            raise BridgeError("Cortex Control's USB device changed. Disconnect and reconnect in Patchbay.")
        self.bridge_device_id = current

    def cached_version(self, timeout=2.5):
        """Sanitized Version observed during Cortex Control's own handshake.

        A Version READ rotates comms_version: sending another behind the app's
        back breaks its encrypted cloud channel. Identity comes from the local
        interposer cache instead. Never fall back to a device Version request.
        """
        deadline = time.monotonic() + timeout
        path = os.fspath(self.out_path) + ".identity"
        while True:
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
                with os.fdopen(fd, "rb") as cache:
                    info = os.fstat(cache.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                        raise ValueError("identity cache is not owner-private")
                    data = cache.read(8193)
                header, payload = data.split(b"\n", 1)
                magic, pid_text = header.split()
                pid = int(pid_text)
                if magic != b"QC_IDENTITY_V1" or pid <= 0 or not payload or len(data) > 8192:
                    raise ValueError("invalid identity cache")
                os.kill(pid, 0)  # reject stale metadata left after the app exits
                return payload
            except (OSError, ValueError):
                if time.monotonic() >= deadline:
                    raise BridgeError("bridge identity unavailable; rebuild the interposer and wait "
                                      "for Cortex Control to finish connecting") from None
                time.sleep(min(0.05, max(0, deadline - time.monotonic())))

    # -- fd (re)open helpers ------------------------------------------------
    def _open_out(self):
        """(Re)open the device->host FIFO for reading. O_RDWR so we also hold a
        writer end: the read side then never hits EOF when Cortex Control's
        forwarder closes/reopens, so it keeps delivering across app restarts."""
        with self._fd_lock:
            if self._out_fd >= 0:
                try:
                    os.close(self._out_fd)
                except OSError:
                    pass
                self._out_fd = -1
            try:
                self._out_fd = os.open(self.out_path, os.O_RDWR | os.O_NONBLOCK)
                return True
            except OSError:
                self._out_fd = -1
                return False

    def _open_inject(self):
        """(Re)open the host->device inject FIFO for writing. Returns False if the
        interposer isn't reading yet (ENXIO) — caller retries."""
        with self._fd_lock:
            if self._inject_fd >= 0:
                try:
                    os.close(self._inject_fd)
                except OSError:
                    pass
                self._inject_fd = -1
            # A separate endpoint keeps source bytes out of legacy bridges.
            self._tagged = False
            try:
                fd = os.open(os.fspath(self.inject_path) + ".v2", os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                info = os.fstat(fd)
                if not stat.S_ISFIFO(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                    os.close(fd)
                    raise OSError("invalid tagged injection FIFO")
                self._tagged = True
            except OSError:
                try:
                    fd = os.open(self.inject_path, os.O_WRONLY | os.O_NONBLOCK)
                except OSError:
                    return False
            flags = fcntl.fcntl(fd, fcntl.F_GETFL)      # clear non-block for reliable writes
            fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~os.O_NONBLOCK)
            self._inject_fd = fd
            return True

    # -- lifecycle ----------------------------------------------------------
    def open(self, connect_timeout=5.0):
        self._check_device()
        if not (os.path.exists(self.inject_path) and os.path.exists(self.out_path)):
            raise BridgeError(
                "bridge FIFOs not found — launch the instrumented Cortex Control "
                "first (interceptor/run-bridge.sh).")
        try:
            if self._reader_lock < 0:
                self._claim_reader()
            return self._connect(connect_timeout)
        except BaseException:
            self.close()
            raise

    def _claim_reader(self):
        # Keep a stable lock across FIFO reopens. The probe also catches older clients.
        busy = ("Cortex Control bridge already has a reader. Attach to the "
                "running qc-mcp daemon or disconnect the other bridge client.")
        try:
            self._reader_lock = os.open(os.fspath(self.out_path) + ".lock",
                                        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            fcntl.flock(self._reader_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BridgeError(busy) from exc
        except OSError as exc:
            raise BridgeError(f"cannot lock bridge reader: {exc}") from exc
        try:
            probe = os.open(self.out_path, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        except OSError as exc:
            if exc.errno != errno.ENXIO:
                raise BridgeError(f"cannot check bridge reader: {exc}") from exc
        else:
            os.close(probe)
            raise BridgeError(busy)

    def _connect(self, connect_timeout):
        # inject (writer): retry until the interposer is reading (ENXIO = no reader yet).
        deadline = time.time() + connect_timeout
        while time.time() < deadline and not self._open_inject():
            time.sleep(0.1)
        if self._inject_fd < 0:
            raise BridgeError("could not open inject FIFO (is Cortex Control running?)")
        # out (reader): O_RDWR never blocks and always succeeds if the path exists.
        if not self._open_out():
            raise BridgeError("could not open out FIFO (is Cortex Control running?)")
        self._start_reader()
        return self

    def _start_reader(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def _ensure_alive(self):
        """Restart the reader thread / reopen the out fd if either died."""
        if self._stop is None or self._stop.is_set():
            return
        if self._out_fd < 0:
            self._open_out()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._reader, daemon=True)
            self._thread.start()

    def _reader(self):
        buf = b""
        while self._stop is not None and not self._stop.is_set():
            fd = self._out_fd
            if fd < 0:
                if not self._open_out():
                    self._stop.wait(0.1)
                    continue
                buf = b""
                fd = self._out_fd
            try:
                r, _, _ = select.select([fd], [], [], 0.2)
            except (OSError, ValueError):
                self._open_out()          # fd went bad — reopen, don't die
                buf = b""
                continue
            if not r:
                continue
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                continue                  # O_RDWR: no data right now
            except OSError:
                self._open_out()
                buf = b""
                continue
            if not chunk:                 # shouldn't happen with O_RDWR, but be safe
                self._stop.wait(0.02)
                continue
            buf += chunk
            # parse [uint16 LE len][report] frames
            while len(buf) >= 2:
                ln = buf[0] | (buf[1] << 8)
                if len(buf) < 2 + ln:
                    break
                report = buf[2:2 + ln]
                buf = buf[2 + ln:]
                report_id = report[0] if report else 0
                self._rx.append(report_id, report)

    def set_report(self, report_id, data, include_id=False):
        return self.set_tagged_report(report_id, data, include_id, source="mcp")

    def set_tagged_report(self, report_id, data, include_id, *, source):
        buf = bytes(data)
        if include_id:
            buf = bytes([report_id]) + buf
        if len(buf) < 129:
            buf = buf + b"\x00" * (129 - len(buf))
        buf = buf[:129]
        # Defense in depth for old/attached clients bypassing cached read_state.
        length = buf[1]
        if buf[2] == 0xc0 and 8 <= length <= 126:
            command = int.from_bytes(buf[3 + length - 8:3 + length - 6], "little")
            if command == 10:
                raise BridgeError("Version requests rekey Cortex Control's cloud session; "
                                  "use cached_version() in bridge mode")
        self._check_device()
        tag = b"P" if source == "patchbay" else b"M" if source == "mcp" else b"?"
        for attempt in (0, 1):            # reopen + retry once if the pipe went stale
            if self._inject_fd < 0 and not self._reopen_inject_briefly():
                continue
            try:
                os.write(self._inject_fd, tag + buf if self._tagged else buf)
                return 0
            except OSError as e:
                if attempt == 0:
                    self._reopen_inject_briefly()
                    continue
                raise BridgeError(f"inject write failed ({e}); Cortex Control gone?")
        raise BridgeError("inject FIFO unavailable; is Cortex Control running?")

    def _reopen_inject_briefly(self, timeout=1.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._open_inject():
                return True
            time.sleep(0.05)
        return False

    def read_reports(self, timeout=0.1):
        self._ensure_alive()              # revive a dead reader before waiting
        return self._rx.read_reports(timeout)

    def reopen(self):
        """Force a fresh reader connection (both fds + reader thread). Cheap health
        recovery the transport can call without a full close/open."""
        if self._reader_lock < 0:
            raise BridgeError("bridge is closed")
        self._open_out()
        self._reopen_inject_briefly()
        self._ensure_alive()

    def close(self):
        if self._stop:
            self._stop.set()
        if self._thread:
            self._thread.join(timeout=0.5)   # let the reader exit its select first
            self._thread = None
        with self._fd_lock:
            for fd in (self._inject_fd, self._out_fd, self._reader_lock):
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            self._inject_fd = self._out_fd = self._reader_lock = -1
