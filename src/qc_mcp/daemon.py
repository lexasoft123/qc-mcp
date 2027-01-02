"""The long-lived qc-mcp daemon: one process owns the device, many clients use it.

Why this exists
---------------
`qc-mcp` on its own is a stdio MCP server, and every client spawns its own copy.
That is fine for one client and impossible for two: on macOS IOKit hands the HID
device to a single owner, and even where a second handle is allowed the two
copies would each run their own handshake and heartbeat.

So the daemon holds exactly one `QuadCortex` — with its handshake, its heartbeat
and its session — and speaks a tiny transport-level protocol to any number of
attached clients. The split is deliberately as low as it can go: the daemon moves
*HID reports*. It uses the first/last flags to write each message atomically
against other clients and the heartbeat. Only the final report's reply confirms
the whole write. Encoding and decoding still run inside each client.

Wire protocol — newline-delimited JSON, both directions.

    -> {"id": 1, "op": "hello"}
    <- {"id": 1, "ok": true, "client": 0, "firmware": "4.1.0", "mode": "direct"}
    -> {"id": 2, "op": "write", "report_id": 0, "data": "<hex>", "include_id": false}
    <- {"id": 2, "ok": true}
    -> {"id": 3, "op": "read"}
    <- {"id": 3, "ok": true, "reports": [[0, "<hex>"], ...]}
    -> {"id": 4, "op": "status"}
    <- {"id": 4, "ok": true, "clients": 2, "reports": 91043, ...}

There are no unsolicited frames: every message from the daemon answers a request
id. Device->host reports are fanned out into a per-client queue, exactly as the
interposer's FIFO does, and a client collects its own with `read` — so a client
that stops polling cannot stall the others. Each client rejects the traffic that
is not its own by matching `request_id`, and the ranges handed out at hello are
disjoint so two of them can never collide.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time

from . import protocol as P
from .backend import BridgeError

_ENC = "utf-8"
#: Each attached client gets its own slice of the request_id space.
REQ_STRIDE = 0x10000
#: Keep at most this many broadcast reports per client if one stops reading.
QUEUE_CAP = 20000


# ─────────────────────────────────────────────────────── endpoint helpers ────

def _is_posix() -> bool:
    return os.name != "nt" and hasattr(socket, "AF_UNIX")


def _listener(path: str):
    """A listening socket at `path`.

    POSIX gets a unix socket. Windows has no AF_UNIX in every Python build and no
    named pipes without pywin32, so it gets a loopback socket instead and the
    chosen port is written to `<path>.port` — the endpoint file is still the one
    thing both sides agree on.
    """
    if endpoint_alive(path):
        raise BridgeError(f"a qc-mcp daemon is already listening at {path}; choose another socket")
    if _is_posix():
        try:
            os.unlink(path)
        except OSError:
            pass
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
    else:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path + ".port", "w", encoding=_ENC) as fh:
            fh.write(str(srv.getsockname()[1]))
        # a placeholder so "does the endpoint exist" is one check on both platforms
        with open(path, "w", encoding=_ENC) as fh:
            fh.write("loopback\n")
    srv.listen(8)
    return srv


def _connect(path: str, timeout: float = 5.0):
    if _is_posix():
        family, address = socket.AF_UNIX, path
    else:
        with open(path + ".port", encoding=_ENC) as fh:
            port = int(fh.read().strip())
        family, address = socket.AF_INET, ("127.0.0.1", port)
    sk = socket.socket(family, socket.SOCK_STREAM)
    try:
        sk.settimeout(timeout)
        sk.connect(address)
    except BaseException:
        sk.close()
        raise
    return sk


def endpoint_alive(path: str) -> bool:
    """Is a daemon actually listening? A stale socket file is not enough."""
    try:
        sk = _connect(path, timeout=1.0)
    except Exception:
        return False
    sk.close()
    return True


class _Lines:
    """Newline-delimited JSON over a stream socket."""

    def __init__(self, sock):
        self.sock = sock
        self._buf = b""

    def send(self, obj) -> None:
        self.sock.sendall((json.dumps(obj) + "\n").encode(_ENC))

    #: sentinel distinguishing "nothing arrived in time" from "peer went away"
    TIMEOUT = object()

    def recv(self, timeout=None):
        """Next message, `TIMEOUT` if none arrived in time, or None on close."""
        self.sock.settimeout(timeout)
        while b"\n" not in self._buf:
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                return self.TIMEOUT
            if not chunk:
                return None
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        if not line.strip():
            return {}
        return json.loads(line.decode(_ENC))


# ────────────────────────────────────────────────────────────── the server ────

class Daemon:
    """Owns the device; serves attached clients."""

    def __init__(self, qc, socket_path: str, mode: str = "auto"):
        self.qc = qc
        self.path = socket_path
        self.mode = mode
        self._srv = None
        self._clients = {}            # id -> (_Lines, list queue, threading.Lock)
        self._next_client = 0
        self._lock = threading.Lock()       # the client registry
        self._stop = threading.Event()
        self._reports = 0
        self._started = time.time()

    # -- broadcast ---------------------------------------------------------

    def _pump(self) -> None:
        """One reader on the real device; every report goes to every client.

        This mirrors what the interposer already does on the FIFO: the device
        answers whoever asked by echoing their request_id, so fan-out plus
        per-client filtering is both correct and much simpler than routing.
        """
        while not self._stop.is_set():
            try:
                reports = self.qc.io.read_reports(timeout=0.05)
            except Exception:
                if self._stop.is_set():
                    return
                time.sleep(0.1)
                continue
            if not reports:
                continue
            self._reports += len(reports)
            with self._lock:
                targets = list(self._clients.values())
            for _, queue, qlock in targets:
                with qlock:
                    queue.extend(reports)
                    if len(queue) > QUEUE_CAP:
                        del queue[: len(queue) - QUEUE_CAP]

    # -- one client --------------------------------------------------------

    def _serve_client(self, sock) -> None:
        link = _Lines(sock)
        pending = []  # Unfinished writes die with this connection.
        with self._lock:
            cid = self._next_client
            self._next_client += 1
            queue: list = []
            self._clients[cid] = (link, queue, threading.Lock())
        try:
            while not self._stop.is_set():
                msg = link.recv(timeout=0.5)
                if msg is None:
                    break                       # peer closed
                if msg is _Lines.TIMEOUT:
                    if self._drained(sock):
                        break
                    continue
                self._handle(link, cid, queue, pending, msg)
        except (OSError, ValueError):
            pass
        finally:
            with self._lock:
                self._clients.pop(cid, None)
            try:
                sock.close()
            except OSError:
                pass

    @staticmethod
    def _drained(sock) -> bool:
        """A recv timeout is normal; a closed peer is not. Tell them apart."""
        try:
            sock.settimeout(0)
            peek = sock.recv(1, socket.MSG_PEEK)
            return peek == b""
        except (BlockingIOError, socket.timeout):
            return False
        except OSError:
            return True

    def _write(self, pending, msg) -> None:
        report_id = msg.get("report_id", 0)
        data = bytes.fromhex(msg["data"])
        include_id = msg.get("include_id", False)
        flags = P.FLAG_SINGLE
        if report_id == P.REPORT_HOST_TO_QC and include_id:
            if not 2 <= len(data) <= P.REPORT_SIZE or data[0] > len(data) - 2:
                raise BridgeError("invalid HID report length")
            flags = data[1]
        if flags & P.FLAG_FIRST:
            pending.clear()
        elif not pending:
            raise BridgeError("HID continuation without a first report")
        if len(pending) >= QUEUE_CAP:
            raise BridgeError("too many reports in a single HID message")
        pending.append((report_id, data, include_id))
        if not flags & P.FLAG_LAST:
            return

        benign = getattr(self.qc.io, "BENIGN_WRITE_CODES", {0})
        # Only the macOS FIFO bridge supports local source metadata.
        tagged = getattr(self.qc.io, "set_tagged_report", None)
        # QuadCortex.send() takes this same lock for KeepAlive.
        with self.qc._send_lock:
            for i, (rid, payload, include) in enumerate(pending, 1):
                if tagged:
                    rc = tagged(rid, payload, include, source=msg.get("source"))
                else:
                    rc = self.qc.io.set_report(rid, payload, include_id=include)
                if rc is not None and rc not in benign:
                    raise BridgeError(f"HID write failed (status {rc:#x}, report {i} of "
                                      f"{len(pending)}). Inspect the device before retrying.")
        pending.clear()

    def _handle(self, link, cid, queue, pending, msg) -> None:
        op = msg.get("op")
        rid = msg.get("id")
        try:
            if op == "hello":
                link.send({
                    "id": rid, "ok": True,
                    "client": cid,
                    "req_base": REQ_STRIDE * cid,
                    "firmware": self.qc.firmware,
                    "device_type": self.qc.device_type,
                    "device_id": getattr(self.qc, "device_id", None),
                    "mode": self.mode,
                    "identity": (getattr(self.qc, "_version_info", b"") or b"").hex(),
                })
            elif op == "write":
                self._write(pending, msg)
                link.send({"id": rid, "ok": True})
            elif op == "read":
                with self._clients[cid][2]:
                    batch, queue[:] = list(queue), []
                link.send({"id": rid, "ok": True,
                           "reports": [[r[0], bytes(r[1]).hex()] for r in batch]})
            elif op == "status":
                link.send({"id": rid, "ok": True, **self.status()})
            elif op == "bye":
                link.send({"id": rid, "ok": True})
                raise OSError("client said goodbye")
            else:
                link.send({"id": rid, "ok": False, "error": f"unknown op {op!r}"})
        except OSError:
            raise
        except Exception as exc:                       # never kill the daemon
            if op == "write":
                pending.clear()
            try:
                link.send({"id": rid, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
            except OSError:
                raise

    def status(self) -> dict:
        return {
            "clients": len(self._clients),
            "reports": self._reports,
            "uptime": round(time.time() - self._started, 1),
            "mode": self.mode,
            "firmware": self.qc.firmware,
            # Patchbay polls this ID to retire a stale bridge after a fast USB replug.
            # Keep hello unchanged: attached clients must not pin a bridge as a direct device.
            "device_id": getattr(self.qc, "device_id", None) or getattr(self.qc.io, "bridge_device_id", None),
            "socket": self.path,
            "pid": os.getpid(),
        }

    # -- lifecycle ---------------------------------------------------------

    def serve_forever(self) -> None:
        self._srv = _listener(self.path)
        pump = threading.Thread(target=self._pump, daemon=True)
        pump.start()
        print(f"qc-mcp daemon listening on {self.path} (mode={self.mode}, "
              f"firmware={self.qc.firmware})", flush=True)
        self._srv.settimeout(0.5)
        try:
            while not self._stop.is_set():
                try:
                    sock, _ = self._srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    # close() shuts the listener down under us; that is the
                    # normal way this loop ends, not a failure
                    if self._stop.is_set():
                        break
                    raise
                threading.Thread(target=self._serve_client, args=(sock,), daemon=True).start()
        finally:
            self.close()

    def close(self) -> None:
        with self._lock:
            if self._stop.is_set():
                return
            self._stop.set()
        if self._srv is not None:
            try:
                self._srv.close()
            except OSError:
                pass
            for path in (self.path, self.path + ".port"):
                try:
                    os.unlink(path)
                except OSError:
                    pass
        try:
            self.qc.close()
        except Exception:
            pass


# ─────────────────────────────────────────────────────── the client side ────

class SocketTransport:
    """A `QuadCortex` transport that rides the daemon's session.

    Same three methods the FIFO bridge and the raw HID backend expose, so
    everything above it is unaware there is a socket in the way.
    """

    BENIGN_WRITE_CODES = frozenset({0})

    def __init__(self, socket_path: str, *, device_id: str | None = None, source="mcp"):
        self.path = socket_path
        self.source = source
        self.expected_device_id = device_id
        self.device_id = None
        self.link = None
        self.client_id = None
        self.req_base = 0
        self.firmware = None
        self._identity = b""
        self._id = 0
        self._lock = threading.Lock()

    def peer_closed(self) -> bool:
        """Check between calls without sending or consuming a report."""
        with self._lock:
            if self.link is None:
                return True
            sock = self.link.sock
            timeout = sock.gettimeout()
            if Daemon._drained(sock):
                return True
            sock.settimeout(timeout)
            return False

    def _rpc(self, obj, timeout=10.0):
        with self._lock:
            self._id += 1
            obj["id"] = self._id
            self.link.send(obj)
            while True:
                reply = self.link.recv(timeout=timeout)
                if reply is _Lines.TIMEOUT:
                    raise BridgeError(
                        f"the qc-mcp daemon did not answer {obj['op']!r} within "
                        f"{timeout:g}s (it is running but busy)")
                if reply is None:
                    raise BridgeError("the qc-mcp daemon closed the connection")
                if reply.get("id") == obj["id"]:
                    if not reply.get("ok"):
                        raise BridgeError(reply.get("error", "daemon refused the request"))
                    return reply

    def open(self):
        # Idempotent: QuadCortex.open() calls io.open() too, and a second
        # connect would leave the first socket registered as a client whose
        # queue nobody ever drains.
        if self.link is not None:
            return self
        try:
            sock = _connect(self.path)
        except Exception as exc:
            raise BridgeError(
                f"no qc-mcp daemon at {self.path}; start it with "
                f"`qc-mcp --daemon --socket {self.path}`") from exc
        sock.settimeout(None)
        self.link = _Lines(sock)
        try:
            hello = self._rpc({"op": "hello"})
            self.device_id = hello.get("device_id")
            if self.expected_device_id is not None and self.device_id != self.expected_device_id:
                if self.device_id is None:
                    raise BridgeError(f"the daemon at {self.path} did not identify its device; "
                                      "restart it with --device")
                raise BridgeError(f"the daemon at {self.path} serves {self.device_id!r}, "
                                  f"expected {self.expected_device_id!r}")
            self.client_id = hello.get("client")
            self.req_base = hello.get("req_base", 0)
            self.firmware = hello.get("firmware")
            self._identity = bytes.fromhex(hello.get("identity", ""))
        except Exception:
            sock.close()
            self.link = None
            raise
        return self

    def cached_version(self, timeout=2.5):
        """Use daemon-owned identity; attached clients never renegotiate USB."""
        if self._identity:
            return self._identity
        # Older daemons advertise firmware in hello. This safely preserves
        # schema negotiation without issuing a potentially destructive READ.
        if self.firmware:
            return P.message_class("Version")(zenos_git_hash=self.firmware).SerializeToString()
        raise BridgeError("daemon identity unavailable; reconnect after the device is ready")

    def set_report(self, report_id, data, include_id=False):
        self._rpc({"op": "write", "report_id": report_id, "source": self.source,
                   "data": bytes(data).hex(), "include_id": bool(include_id)})

    def read_reports(self, timeout=0.1):
        reply = self._rpc({"op": "read"}, timeout=max(1.0, timeout + 1.0))
        out = [(int(rid), bytes.fromhex(hexdata)) for rid, hexdata in reply["reports"]]
        if not out and timeout:
            # nothing buffered: wait a beat rather than spinning the socket
            time.sleep(min(timeout, 0.05))
        return out

    def status(self) -> dict:
        return self._rpc({"op": "status"})

    def close(self):
        try:
            if self.link:
                self._rpc({"op": "bye"}, timeout=1.0)
        except Exception:
            pass
        try:
            if self.link:
                self.link.sock.close()
        except OSError:
            pass
        self.link = None


def attach(socket_path: str, *, device_id: str | None = None, source="mcp"):
    """A `QuadCortex` that shares the daemon's session. Raises if none is running."""
    from .backend import list_devices
    from .transport import QuadCortex
    io = SocketTransport(socket_path, device_id=device_id, source=source).open()
    if io.device_id is None and len(list_devices()) > 1:
        io.close()
        raise BridgeError("The daemon has no device ID and multiple Quad Cortex units are connected. "
                          "Use a daemon started with --device.")
    qc = QuadCortex(io=io)
    # disjoint request_id ranges, so two attached clients cannot mistake each
    # other's replies for their own
    qc._req_id += io.req_base
    return qc.open(handshake=False)


def serve(socket_path: str, mode: str = "auto", takeover: bool = False,
          launched_by: str = None, *, device_id: str | None = None) -> int:
    """Open the device the way `mode` asks, then serve clients until killed."""
    from .transport import QuadCortex
    from .backend import bridge_supported, list_devices
    from . import lockfile

    from .server import _bridge_running, _cortex_running, _wait_shared_handle

    if endpoint_alive(socket_path):
        raise BridgeError(f"a qc-mcp daemon is already listening at {socket_path}; "
                          "choose another socket")
    if device_id is not None:
        if mode == "bridge":
            raise BridgeError("--device requires direct mode; choose --mode direct or auto")
        mode = "direct"
    elif mode in ("auto", "bridge") and len(list_devices()) > 1:
        raise BridgeError("multiple Quad Cortex devices are connected; use --list-devices "
                          "and start each daemon with --device and its own --socket")

    # Whoever is already holding the device says so in the lock, and says how.
    # Refusing here — before touching the USB endpoint — is the difference
    # between a clear sentence and two processes fighting over one interface.
    other = lockfile.read(socket_path, device_id=device_id)
    if other and not takeover:
        raise lockfile.Held(other)

    bridge = share = False
    if mode in ("auto", "bridge"):
        if sys.platform == "win32":
            # Windows has no interposer: sharing is just a SECOND, NON-EXCLUSIVE
            # handle, and taking one costs nothing while Cortex Control is shut -
            # our own reads and writes are identical either way. Seizing instead
            # locks the app out for the WHOLE session, because a handle already
            # held exclusively cannot be shared after the fact: start the daemon
            # first and Cortex Control never sees the device again. So share
            # unconditionally here and leave `direct` as the explicit way to ask
            # for exclusivity. (This used to require the app to be running
            # ALREADY, which is a macOS-shaped precondition - there the app owns
            # a session we can only ride, so it must exist first.)
            share = True
        # _bridge_running(), not just "do the FIFOs exist" — they are plain
        # filesystem objects that outlive the app, so existence alone lies.
        elif bridge_supported() and _bridge_running():
            bridge = True
        elif mode == "bridge":
            raise BridgeError(
                "bridge mode needs the instrumented Cortex Control running "
                "(interceptor/run-bridge.sh)")

    if not bridge and not share and _cortex_running() and sys.platform != "win32":
        # `auto` used to stop here and tell the user to go and launch the bridge
        # themselves — a dead end asking a human to do the one thing the code was
        # about to refuse to do. If the instrumented build is there, start it.
        if mode == "auto" and bridge_supported():
            from .server import _launch_bridge
            err = _launch_bridge()
            if err:
                raise BridgeError(
                    "Cortex Control is holding the device and the bridge could not "
                    "be started: %s. Quit Cortex Control to use direct mode." % err)
            bridge = True
        else:
            raise BridgeError(
                "Cortex Control is holding the device, so it cannot be seized. Quit "
                "it, or launch the instrumented build and start the daemon in bridge "
                "mode.")

    resolved = "bridge" if bridge else "shared" if share else "direct"
    app_owns_session = share and _cortex_running()
    if app_owns_session:
        err = _wait_shared_handle(time.time() + 30)
        if err:
            raise BridgeError(err)
    qc = QuadCortex(bridge=bridge, share=share, require_riding=app_owns_session,
                    device_id=device_id).open(handshake=True)
    daemon = Daemon(qc, socket_path, mode=resolved)

    # The record goes in AFTER the device is open, so it never claims a session
    # that failed to start, and carries the firmware once the handshake knows it.
    try:
        lockfile.acquire("daemon", resolved, socket_path, takeover=takeover,
                         launched_by=launched_by, firmware=qc.firmware, device_id=device_id,
                         app_pid=_cortex_pid() if resolved in ("bridge", "shared") else None)
    except BaseException:
        daemon.close()
        raise

    import signal

    def _bye(*_):
        sys.exit(0)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _bye)
        except (ValueError, OSError):
            pass

    try:
        daemon.serve_forever()
    finally:
        daemon.close()
        lockfile.release(socket_path, device_id=device_id)
    return 0


def _cortex_pid():
    """The Cortex Control this session rides, so a reader can tell whether the
    app going away has taken the session with it."""
    import subprocess
    try:
        if sys.platform == "win32":
            return None
        out = subprocess.run(["pgrep", "-f", "^/.*/Contents/MacOS/(Quad )?Cortex Control( |$)"],
                             capture_output=True, text=True, timeout=5).stdout
        pids = [int(x) for x in out.split() if x.strip().isdigit()]
        return pids[0] if pids else None
    except Exception:
        return None
