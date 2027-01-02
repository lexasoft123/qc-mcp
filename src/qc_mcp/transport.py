"""High-level Quad Cortex transport over the platform HID backend (see
`backend.open_hid`: IOKit on macOS, hid.dll on Windows).

Direct mode requires exclusive HID access, so Cortex Control must be quit.
The macOS and Windows backends specify which report statuses are benign for
the Quad Cortex.
"""
from __future__ import annotations
import functools
import itertools
import math
import threading
import time
from contextlib import nullcontext, suppress
from ctypes import c_float

from . import protocol as P
from .backend import open_bridge, open_hid
from .directhid import DirectHID


#: How often a READ looks for its reply. The device answers most reads within a few
#: milliseconds, so looking every 0.15 s was most of the time a read took. Writes, and
#: waits for what the device streams, keep their own longer pauses.
READ_LOOK_S = 0.005

_DIRECT_REQUEST_IDS = itertools.count(0x51C_00001)


class QCError(Exception):
    pass


class UnconfirmedWrite(QCError):
    """A sent write may have landed. Check the device before retrying."""


def bypass_pedal(model):
    """Only the bypass assignment controls engagement, not a knob's EXP sweep."""
    return next((e.expression for e in model.bypass_expression if e.expression > 0), None)


def _serialized(method):
    """Hold the device for one whole exchange (send, then collect the reply).

    A read is send-then-consume-until-matching, and `_pending` is shared, so two
    interleaved exchanges eat each other's replies and both come back empty —
    the same failure as running two readers on the bridge FIFO. Harmless under
    mcp 1.x, which runs sync tool handlers one at a time on the event loop, but
    mcp 2.x dispatches them to worker threads and really does run them at once.
    """
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._io_lock:
            return method(self, *args, **kwargs)
    return wrapper


class QuadCortex:
    managed_direct = False

    def __init__(self, session_id="claudemcp0000000000000000000000", bridge=False,
                 share=False, io=None, require_riding=False, managed_direct=False,
                 device_id=None):
        # Three ways in, all behind the same backend API:
        #   bridge=True  share Cortex Control's session through the interposer
        #                (macOS: the app seizes the device, so this is the only way)
        #   share=True   our own NON-exclusive handle next to the running app
        #                (Windows: the HID stack copies every input report to every
        #                open handle, so no interposer is needed - see docs/WINDOWS.md)
        #   neither      seize the device for ourselves
        #   io=...       ride a session someone else already owns (the qc-mcp
        #                daemon), so the handshake and heartbeat are theirs
        self.bridge = bridge
        self.shared = share
        self.require_riding = require_riding
        #: A shared handle that found Cortex Control's session live and rides it
        #: (no handshake/heartbeat of our own) - set by open().
        self.riding = False
        self.attached = io is not None
        self.managed_direct = managed_direct and not (bridge or share or self.attached)
        if device_id is not None and (bridge or share or self.attached):
            raise QCError("Device selection requires a direct USB-HID connection")
        target = {"device_id": device_id} if device_id is not None else {}
        if io is not None:
            self.io = io
        elif bridge:
            self.io = open_bridge()
        elif self.managed_direct:
            self.io = DirectHID(open_hid(seize=True, finish_cancellation=True, **target))
        else:
            self.io = open_hid(seize=not share, **target)
        self._rx = P.Reassembler()
        # High, distinctive base so our request_ids never collide with Cortex
        # Control's (small, incrementing) ids when sharing its session in bridge mode.
        # The device echoes request_id in solicited replies, so we match on it to
        # reject stale/buffered responses and the app's own traffic.
        self._req_id = 0x51C_00000    # "QC" — arbitrary high base
        self._session_id = session_id
        self._pending = []  # decoded (cmd, obj, raw) not yet consumed
        self._send_lock = threading.Lock()
        # Re-entrant: the exchange methods below call _collect() while holding it.
        self._io_lock = threading.RLock()
        self._hb_stop = None
        self._hb_thread = None
        self._closed = False
        self._direct_needs_probe = False
        self._direct_failed = False
        self.direct_serial = ""
        # Filled in by detect_version() once the device answers a Version READ.
        self._version_info = b""
        self.firmware = None          # CorOS version, e.g. "4.1.0"
        self.device_type = None       # "QC" | "ATMA" (Quad Cortex mini)
        self.custom_name = ""         # user label, for multi-device setups (4.1+)
        self.protocol_version = P.LATEST_VERSION
        self.protocol_version_verified = False
        # Non-benign set_report codes seen this session. Reads that time out with
        # a non-zero count here mean our frames are not reaching the device.
        self.write_errors = 0
        self.last_write_error = None

    @property
    def device_id(self):
        return getattr(self.io, "device_id", None)

    # -- lifecycle --
    def open(self, handshake=True, *, verify_direct=False, expected_serial=""):
        self.direct_serial = expected_serial
        try:
            self.io.open()
            self.riding = bool(handshake and self.shared and self._session_live())
            if self.require_riding and not self.riding:
                raise QCError("Cortex Control has not established a shareable device session")
            if handshake and not (self.bridge or self.attached or self.riding):
                self._start_heartbeat()
                self._handshake()
            try:
                self.detect_version()
            except QCError:
                if not self.riding or self.require_riding:
                    raise
            if self.riding and self.firmware is None and not self.require_riding:
                # A recently stopped application may still have a fading session.
                self.riding = False
                self._start_heartbeat()
                self._handshake()
                self.detect_version()
            if self.managed_direct:
                serial = self._cached_version().device_serial_number
                if expected_serial and serial != expected_serial:
                    raise QCError("reopened USB-HID handle does not identify the original Quad Cortex")
                self.direct_serial = serial
            if verify_direct and not self.check_direct():
                raise QCError("reopened direct USB-HID session did not answer a liveness check")
            return self
        except Exception:
            # Do not leave a report reader behind when negotiation fails.
            try:
                self.close(stale=self.managed_direct)
            except Exception:
                pass
            raise

    def _session_live(self, seconds=1.5):
        """Is some other client already keeping this device online? True when
        the device is streaming on its own — it does so only under a heartbeat."""
        self._pending.clear()
        try:
            self._collect(seconds)
        except Exception:
            return False
        live = bool(self._pending)
        self._pending.clear()
        return live

    @_serialized
    def _overheard_version(self, seconds=2.5):
        """A Version message the APP asked for, taken off the shared wire.

        Returns None if none arrives in the window — the caller then asks, once,
        and accepts that Cortex Control will see that one reply.

        Serialized and self-clearing for the same reason every other exchange is:
        `_pending` is shared, and listening for 2.5s fills it with whatever the
        app was doing. The handshake clears it at the end for exactly this
        reason, and bridge mode skips the handshake — so this has to.
        """
        want = P.NAME_TO_CMD.get("Version")
        found = None
        deadline = time.time() + seconds
        try:
            while found is None and time.time() < deadline:
                self._collect(0.25)
                for cmd, obj, _raw, _pb in reversed(self._pending):
                    if obj is None or cmd != want:
                        continue
                    # a READ going the other way has none of these filled in
                    if any(getattr(obj, f, "") for f in ("zenos_git_hash", "app_fw_version")):
                        found = obj
                        break
        finally:
            # Nothing overheard is ours to answer: drop it all rather than leave
            # the app's traffic sitting where the next request() will sift it.
            self._pending.clear()
        return found

    def detect_version(self):
        """Read the device's firmware and select the matching wire schema.

        CorOS releases change the protobuf schema (4.1 reuses GlobalEQ field 5
        for something else, and adds ModelPreset/RemoteControl), so every
        connection re-negotiates rather than assuming the newest generation.
        """
        self.protocol_version_verified = False
        v = None
        if self.bridge or self.attached:
            self._version_info = b""
            self.firmware = None
            v = self._cached_version()
        else:
            if self.riding:
                v = self._overheard_version()
            for _ in range(3):
                if v is not None:
                    break
                try:
                    v = self.read_state("Version", timeout_ms=3000)
                except QCError:
                    if self.managed_direct and self._direct_failed:
                        raise
                    time.sleep(0.5)

        self.firmware = None
        if v is not None:
            for field in ("zenos_git_hash", "app_fw_version"):
                value = getattr(v, field, "")
                if len(P.parse_version(value)) >= 2:
                    self.firmware = value
                    break
        if self.firmware is None:
            self.protocol_version_verified = False
            raise QCError("could not negotiate a valid CorOS version")
        identity = type(v)()
        identity.CopyFrom(v)
        identity.ClearField("comms_version")
        self._version_info = identity.SerializeToString()
        self.custom_name = getattr(v, "custom_name", "") or ""
        try:
            dt = v.DESCRIPTOR.fields_by_name["device_type"].enum_type
            self.device_type = dt.values_by_number[v.device_type].name
        except Exception:
            self.device_type = None
        self.protocol_version = P.set_version(self.firmware)
        self.protocol_version_verified = self.firmware is not None
        return self.protocol_version

    def _cached_version(self):
        if getattr(self, "_version_info", b""):
            payload = self._version_info
        else:
            try:
                payload = self.io.cached_version()
            except Exception as exc:
                raise QCError(f"could not read session owner's identity: {exc}") from exc
        try:
            v = P.message_class("Version").FromString(payload)
        except Exception as exc:
            raise QCError("invalid cached session identity") from exc
        v.ClearField("comms_version")
        return v

    @property
    def direct_needs_check(self):
        return self.managed_direct and (self._closed or self._direct_failed or self._direct_needs_probe)

    @property
    def direct_released(self):
        return self.io.released

    def _note_timeout(self):
        if self.managed_direct:
            self._direct_needs_probe = True

    def check_direct(self):
        """Check a standalone direct session with a fresh, correlated pointer read."""
        if not self._io_lock.acquire(blocking=False):
            raise QCError("Direct USB-HID is busy with another device operation")
        try:
            if self._closed or self._direct_failed:
                return False
            try:
                rid = self.next_request_id()
                pointer = P.message_class("SetlistPosition")(action=P.ACTION["READ"], request_id=rid)
                self.send("SetlistPosition", pointer)
                live = self._read_pointer_reply(rid, timeout_s=0.8, require_state=True) is not None
            except QCError:
                live = False
            if not live:
                self._direct_failed = True
            self._direct_needs_probe = False
            return not self._direct_failed
        finally:
            self._io_lock.release()

    def close(self, *, stale=False):
        if self.managed_direct:
            if not self._io_lock.acquire(timeout=0.25):
                raise QCError("Direct USB-HID is busy with another device operation")
            try:
                if not self._closed:
                    self._stop_heartbeat()
                    if not stale and not self.direct_needs_check:
                        self._end_session()
                    self._closed = True
                # Wait until any heartbeat write has left send(). The native
                # worker sequences close after any call that exceeded its deadline.
                with self._send_lock:
                    try:
                        self.io.close()
                    except Exception as exc:
                        raise QCError("Could not release the direct USB-HID handle; "
                                      "reconnect after it is released or replug the device") from exc
            finally:
                self._io_lock.release()
            return

        # Idempotent. The daemon closes twice on every SIGTERM — the handler
        # calls close() and then sys.exit(), and the SystemExit unwinds
        # serve_forever()'s `finally: self.close()`. With a send inside close()
        # the second pass wrote to a released device and segfaulted the process,
        # so "Disconnect" killed the daemon instead of stopping it.
        if getattr(self, "_closed", False):
            return
        self._closed = True
        self._stop_heartbeat()
        self._end_session()
        self.io.close()

    def _end_session(self):
        if self._owns_session():
            # End our session now. Without this the device keeps it alive ~10 s
            # after the last KeepAlive (still streaming GlobalTempo), and a
            # shared handle opened in that window would "ride" our own corpse.
            # Never send it on a ridden/bridged session: it is the app's.
            try:
                conn = P.message_class("Connection")()
                conn.connected = False
                self.send("Connection", conn)
                time.sleep(0.2)
            except Exception:
                pass

    def _owns_session(self):
        """Did this object run the handshake, i.e. is the device session ours
        to end? False when bridged, attached or riding another client's."""
        return not self.bridge and not self.attached and not getattr(self, "riding", False) \
            and self._hb_stop is not None

    # -- heartbeat: the QC only streams/answers reads while it receives a
    #    steady KeepAlive{action:UPDATE, is_online:true}. --
    def _start_heartbeat(self, interval=0.2):
        if self._hb_thread:
            return
        self._hb_stop = threading.Event()
        ka = P.message_class("KeepAlive")()
        for f, v in (("action", P.ACTION["UPDATE"]), ("is_online", True)):
            if f in [x.name for x in ka.DESCRIPTOR.fields]:
                setattr(ka, f, v)

        def loop():
            while not self._hb_stop.is_set():
                try:
                    self.send("KeepAlive", ka)
                except Exception:
                    if self.managed_direct and self._direct_failed:
                        return
                self._hb_stop.wait(interval)
        self._hb_thread = threading.Thread(target=loop, daemon=True)
        self._hb_thread.start()

    def _stop_heartbeat(self):
        # Join it: the thread calls send() every 200ms, so signalling and
        # walking away leaves it free to write into a device close() is about
        # to release.
        if self._hb_stop:
            self._hb_stop.set()
        t, self._hb_thread = self._hb_thread, None
        if t and t is not threading.current_thread():
            t.join(timeout=1.0)

    def __enter__(self):
        return self.open()

    def __exit__(self, *a):
        self.close()

    def _reported_firmware(self):
        """CorOS version from any Version reply already in the pending queue.

        Same field order as detect_version: zenos_git_hash carries the human
        version, app_fw_version a build hash — announcing the latter back as our
        `cortex_control_version` would fail the device's compatibility check.
        """
        for cmd, obj, _raw, _pb in self._pending:
            if cmd == P.NAME_TO_CMD["Version"] and obj is not None:
                for field in ("zenos_git_hash", "app_fw_version"):
                    value = getattr(obj, field, "") or ""
                    if len(P.parse_version(value)) >= 2:
                        return value
        return None

    def _handshake(self, client_version=None):
        # Faithfully mirror Cortex Control's connect sequence, which the QC
        # requires before it will stream state and accept grid edits.
        try:
            rcb = P.message_class("ResetCommsBuffers")()
            if "session_id" in [f.name for f in rcb.DESCRIPTOR.fields]:
                rcb.session_id = self._session_id
            if "request_id" in [f.name for f in rcb.DESCRIPTOR.fields]:
                rcb.request_id = 0
            self.send("ResetCommsBuffers", rcb)
            self._collect(0.15)

            # READ then announce our client version (compatibility check).
            # Mirror back whatever firmware the device reports, so we always
            # claim a matching Cortex Control rather than a hardcoded release.
            self.send("Version", P.message_class("Version")(action=P.ACTION["READ"]))
            self._collect(0.15)
            if client_version is None:
                client_version = self._reported_firmware() or f"{P.LATEST_VERSION}.0"
            vmsg = P.message_class("Version")()
            vmsg.action = P.ACTION["UPDATE"]
            vmsg.request_id = self.next_request_id()
            for fld in ("cortex_control_version", "app_version"):
                if fld in [f.name for f in vmsg.DESCRIPTOR.fields]:
                    setattr(vmsg, fld, client_version)
            self.send("Version", vmsg)
            self._collect(0.15)

            conn = P.message_class("Connection")()
            conn.connected = True
            self.send("Connection", conn)

            # Subscribe to live state (the app READs these on connect, which
            # makes the QC start streaming and marks the session active).
            for st in ("ModelRepo", "ModuleStats", "UndoRedo", "IOSettings",
                       "GeneralSettings", "Mode", "GlobalEQ", "MasterVolume",
                       "GlobalTempo", "Scene", "PresetDirty", "SetlistPosition"):
                try:
                    cls = P.message_class(st)
                    m = cls()
                    if "action" in [f.name for f in cls.DESCRIPTOR.fields]:
                        m.action = P.ACTION["READ"]
                    if "request_id" in [f.name for f in cls.DESCRIPTOR.fields]:
                        m.request_id = self.next_request_id()
                    self.send(st, m)
                except Exception:
                    pass
            time.sleep(0.3)
            self._collect(0.4)
            self._pending.clear()
        except Exception:
            pass

    def next_request_id(self):
        if self.managed_direct:
            # A late reply from the retired handle must not match the new session.
            return next(_DIRECT_REQUEST_IDS)
        self._req_id += 1
        return self._req_id

    # -- io --
    def send(self, command, proto_message=None, proto_bytes=None):
        if (self.bridge or self.attached) and command in ("Version", P.NAME_TO_CMD["Version"]):
            raise QCError("Version is owned by the bridge or daemon session")

        if proto_bytes is None:
            proto_bytes = proto_message.SerializeToString() if proto_message else b""
        full = P.encode_message(command, proto_bytes)
        reports = P.message_to_reports(full)
        # serialize against the heartbeat thread so frames don't interleave.
        benign = getattr(self.io, "BENIGN_WRITE_CODES", frozenset({0}))
        heartbeat = command in ("KeepAlive", P.NAME_TO_CMD["KeepAlive"])
        exchange = self._io_lock if self.managed_direct and not heartbeat else nullcontext()
        with exchange, self._send_lock:
            self._require_direct_handle()
            for rpt in reports:
                try:
                    rc = self.io.set_report(P.REPORT_HOST_TO_QC, rpt[1:], include_id=True)
                except Exception as exc:
                    if not self.managed_direct:
                        raise
                    self._direct_failed = True
                    raise self._write_failure(command, str(exc)) from exc
                if rc is not None and rc not in benign:
                    # Preserve the shared/legacy diagnostics. Managed direct
                    # stops here because delivery of this frame is uncertain.
                    self.write_errors += 1
                    self.last_write_error = rc
                    if self.managed_direct:
                        self._direct_failed = True
                        raise self._write_failure(command, f"HID status {rc:#x}")

    @staticmethod
    def _write_failure(command, reason):
        return QCError(f"Direct USB-HID send of {command} failed ({reason}); "
                       "the device may have received it. Inspect the device before retrying an edit.")

    def _require_direct_handle(self):
        if self.managed_direct and (self._closed or self._direct_failed):
            raise QCError("Direct USB-HID session became unavailable; inspect the device before "
                          "retrying an edit")

    @_serialized
    def _collect(self, seconds):
        """Pump input, decode any complete messages into self._pending."""
        self._require_direct_handle()
        try:
            reports = self.io.read_reports(seconds)
        except Exception as exc:
            if not self.managed_direct:
                raise
            self._direct_failed = True
            raise QCError(f"Direct USB-HID read failed ({exc})") from exc
        for report_id, data in reports:
            # the IOKit input callback delivers [reportId][chunkLen][flags][payload]
            for raw in self._rx.feed(data, has_report_id=True):
                cmd, pb, h = P.decode_message(raw)
                obj = None
                try:
                    obj = P.message_class(cmd).FromString(pb)
                except Exception:
                    obj = None
                self._pending.append((cmd, obj, raw, pb))

    @_serialized
    def latest_broadcast(self, command, hold_s=1.0, settle_s=0.25):
        """Collect streamed telemetry for `hold_s` and return every fresh message.

        Broadcast telemetry (CPULoad, IOMeter, LooperStatus) arrives unsolicited with
        `request_id=0`, so `request()` cannot be used — it correlates on request_id.
        The buffer also holds stale copies, so drop what is already queued first and
        only then sample. Returns oldest-first; callers that want one value take
        [-1], callers that want a peak-hold fold over the whole list.

        Serialized for the same reason `request` is: this drains the shared `_pending`,
        so running it alongside another exchange would eat that exchange's replies.
        """
        import time
        want = command if isinstance(command, int) else P.NAME_TO_CMD[command]
        self._pending = [t for t in self._pending if t[0] != want]
        fresh = []
        deadline = time.time() + max(hold_s, settle_s)
        while time.time() < deadline:
            self._collect(settle_s)
            got = [obj for cmd, obj, raw, pb in self._pending
                   if cmd == want and obj is not None]
            self._pending = [t for t in self._pending if t[0] != want]
            fresh.extend(got)
        return fresh

    @_serialized
    def request(self, command, proto_message=None, proto_bytes=None,
                expect=None, timeout_ms=2000, strict=False, look_s=0.1):
        want = command if isinstance(command, int) else P.NAME_TO_CMD[command]
        if expect is not None:
            want = expect if isinstance(expect, int) else P.NAME_TO_CMD[expect]
        # The device echoes request_id; match it to reject stale/buffered replies and
        # (in bridge mode) Cortex Control's own responses. Fall back to a command match
        # only if nothing with our id arrives (some message types may not echo it).
        exp_rid = int(getattr(proto_message, "request_id", 0) or 0) if proto_message is not None else 0
        self.send(command, proto_message, proto_bytes)
        deadline = time.time() + timeout_ms / 1000.0
        # prefer a response whose protobuf actually decodes (skip bare READ acks)
        best = None
        while time.time() < deadline:
            self._collect(look_s)
            keep = []
            for n, (cmd, obj, raw, pb) in enumerate(self._pending):
                if cmd == want:
                    rid = int(getattr(obj, "request_id", 0) or 0) if obj is not None else 0
                    if (exp_rid and rid == exp_rid or not exp_rid) \
                            and obj is not None and len(pb) > 2:
                        # Drop the reply, keep everything not yet looked at. This
                        # used to be `keep + [t for t in _pending if t is not (…)]`:
                        # a fresh tuple is never `is` an element, so it re-appended
                        # the WHOLE buffer after `keep` and the buffer doubled on
                        # every reply — scene-by-scene writes slowed to a halt
                        # (1.4 s, 12 s, then >5 min) on a QC Mini, CorOS 4.1.1.
                        self._pending = keep + self._pending[n + 1:]
                        return cmd, obj, raw
                    best = best or (cmd, obj, raw)   # fallback: right command, id absent/mismatched
                    if exp_rid and rid == 0:
                        # The device's own message of the same kind (request_id 0), sent while
                        # we wait: not our reply, so leave it for whoever follows the device.
                        # Dropping it lost e.g. a RecentsFavorites push (a capture chosen on the
                        # unit's screen) during a favorites read, or a Grid push during a preset
                        # read.
                        keep.append((cmd, obj, raw, pb))
                else:
                    keep.append((cmd, obj, raw, pb))
            self._pending = keep
        self._note_timeout()
        if best and not strict:
            # used as the reply after all: not left behind as news too
            self._pending = [t for t in self._pending if t[1] is not best[1]]
            return best
        raise QCError(f"no response to {command} within {timeout_ms}ms")

    @_serialized
    def add_block(self, model_hash, row=0, column=0, wait_echo_ms=800, params=None):
        """Place a device block on the grid at (row, column). Sends a Grid
        UPDATE carrying just that block; the device echoes it back on success.
        `params` ({index: value}, a str goes as string_value, else float_value) ride
        in the same message - what a capture block needs (set_capture).
        Returns the echoed block info or None."""
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        ch = g.preset.chains.add()
        ch.row = row
        m = ch.models.add()
        m.hash = int(model_hash)
        m.column = int(column)
        for index, value in (params or {}).items():
            p = m.params.add()
            p.index = int(index)
            if isinstance(value, str):
                p.param_values.add().string_value = value
            else:
                p.param_values.add().float_value = float(value)
        self.send("Grid", g)
        # capture echo
        import time
        deadline = time.time() + wait_echo_ms / 1000.0
        while time.time() < deadline:
            self._collect(0.1)
            for cmd, obj, raw, pb in list(self._pending):
                if cmd == P.NAME_TO_CMD["Grid"] and obj is not None \
                        and obj.HasField("preset"):
                    for c in obj.preset.chains:
                        for mm in c.models:
                            if mm.hash == int(model_hash):
                                self._pending.remove((cmd, obj, raw, pb))
                                return {"row": c.row, "column": mm.column,
                                        "hash": mm.hash}
        return None

    @_serialized
    def move_block(self, from_row, from_column, to_row, to_column):
        """Move a block to an empty cell with the device's native GridMove."""
        source = (from_row, from_column)
        target = (to_row, to_column)
        if (source == target or any(not 0 <= row < 4 or not 0 <= col < 8
                                    for row, col in (source, target))):
            raise QCError("move requires two different cells in the 4×8 grid")
        expected = self.require_setlist_position()
        before = self.get_current_preset()
        if before is None or len(before.chains) != 4 or any(len(c.models) != 8 for c in before.chains):
            raise QCError("could not read a complete grid before moving the block")
        layout = [[m.hash for m in c.models] for c in before.chains]
        model_hash = layout[from_row][from_column]
        if not model_hash or layout[to_row][to_column]:
            raise QCError("move requires an occupied source and an empty destination")
        self._check_scene_target(expected)
        move = P.message_class("GridMove")()
        move.move.add(from_row=from_row, from_col=from_column, to_row=to_row,
                      to_col=to_column, is_drop=True)
        # Cortex Control sends the BEFORE layout in the outbound drop message.
        for models in layout:
            move.grid.rows.add().modelIds.extend(models)
        self.send("GridMove", move)
        layout[from_row][from_column] = 0
        layout[to_row][to_column] = model_hash
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            after = self.get_current_preset(timeout_ms=1200)
            self._check_scene_target(expected)
            if after is not None and [[m.hash for m in c.models] for c in after.chains] == layout:
                break
            time.sleep(0.05)
        else:
            raise QCError("device did not confirm the requested block move")
        old_model = before.chains[from_row].models[from_column]
        new_model = after.chains[to_row].models[to_column]
        from . import catalog
        schema = (catalog.lookup(model_hash) or {}).get("params", ())
        for index, (old, new) in enumerate(zip(old_model.params, new_model.params)):
            if index < len(schema) and schema[index]["type"] == "grMeter":
                continue
            if old != new:
                raise QCError("block moved but a stored parameter changed; inspect before saving")
        if (len(old_model.params) != len(new_model.params)
                or old_model.bypass_expression != new_model.bypass_expression
                or old_model.expression_bypass_info != new_model.expression_bypass_info):
            raise QCError("block moved but its controls changed; inspect before saving")
        try:
            old_bypass = before.bypass[from_row].colBypass[from_column]
            new_bypass = after.bypass[to_row].colBypass[to_column]
        except IndexError as exc:
            raise QCError("could not verify bypass after moving the block") from exc
        if (old_bypass.sceneBypass != new_bypass.sceneBypass
                or old_bypass.sceneMode != new_bypass.sceneMode):
            raise QCError("block moved but scene bypass changed; inspect before saving")
        def assignments(preset, cell):
            return [(a.stomp_index, getattr(a, "type", 0))
                    for a in preset.stomp_mode_assignments if (a.row, a.column) == cell]
        if assignments(before, source) != assignments(after, target) or assignments(after, source):
            raise QCError("block moved but a stomp assignment changed; inspect before saving")
        return model_hash

    def get_current_preset(self, timeout_ms=6000):
        """Read the full currently-loaded preset (BinaryPreset) from the device,
        the way Cortex Control does on boot. Requires the heartbeat (started in
        open()). Returns the BinaryPreset or None. In bridge mode, an empty result
        can mean a stale reader connection, so we reopen the bridge and retry once."""
        bp = self._read_preset_once(timeout_ms)
        if bp is None and self.bridge:
            self.reconnect()
            bp = self._read_preset_once(timeout_ms)
        return bp

    @_serialized
    def _read_preset_once(self, timeout_ms):
        cls = P.message_class("RecallPreset")
        m = cls(action=P.ACTION["READ"])
        rid = None
        if "request_id" in [f.name for f in cls.DESCRIPTOR.fields]:
            rid = self.next_request_id()
            m.request_id = rid
        want = P.NAME_TO_CMD["RecallPreset"]
        self.send("RecallPreset", m)
        deadline = time.time() + timeout_ms / 1000.0
        while time.time() < deadline:
            self._collect(READ_LOOK_S)
            for cmd, obj, raw, pb in list(self._pending):
                # match our request_id so a buffered/older push or the app's own
                # recall echo can't be mistaken for the response to THIS read.
                if cmd == want and obj is not None and obj.HasField("preset") \
                        and len(obj.preset.chains) == 4 \
                        and (rid is None or int(getattr(obj, "request_id", 0) or 0) == rid):
                    self._pending.remove((cmd, obj, raw, pb))
                    return obj.preset
        self._note_timeout()
        return None

    @_serialized
    def set_preset_midi_out_value(self, preset_name, source, slot, expected, value,
                                  preset_position):
        """Change the value of one existing Preset MIDI Out slot and verify readback."""
        return self.edit_midi_slot(preset_name, source, slot, expected, preset_position, value=value)

    @_serialized
    def edit_midi_slot(self, preset_name, source, slot, expected, preset_position, *,
                       message=None, value=None):
        from .midi import (absolute_uses_param2, encode_slot, require_42, same_assignment,
                           same_general_slots, slot_fields)
        if not (message is None and self.device_type == "ATMA"
                and P.parse_version(self.firmware) == (4, 1, 1)):
            require_42(self)
        if not (preset_name and -1 <= source <= 9 and 0 <= slot < 12
                and (message is not None or type(value) is int and 0 <= value <= 127)):
            raise QCError("Expected a preset name, source -1–9, slot 0–11 and value 0–127")

        if not preset_position or self.get_setlist_position() != preset_position:
            raise QCError("The active preset position differs from the requested state")
        bp = self.get_current_preset()
        if (bp is None or bp.name != preset_name or len(bp.midi_messages) != 12
                or len(bp.midi_messages_general_v2) != 120):
            raise QCError("The loaded preset or its MIDI layout differs from the requested state")

        on_load = source == -1
        slots = bp.midi_messages if on_load else bp.midi_messages_general_v2
        start = 0 if on_load else 12 * source
        msg = slots[start + slot]
        previous = slot_fields(msg)
        live_encoders = self.protocol_version == "4.2"
        if not same_assignment(source, expected, previous, live_encoders=live_encoders):
            raise QCError("The current MIDI slot differs from the expected fields")
        if message is not None:
            target = encode_slot(source, message)
        else:
            allowed_types = (1, 3) if on_load else (1,) if source >= 8 else (1, 2, 3)
            if msg.type not in allowed_types:
                raise QCError("The slot must contain a supported MIDI message")
            if (msg.type == 2 or source >= 8) and value < msg.param2:
                raise QCError("The requested maximum is below the current minimum")
            foot_cc = self.protocol_version == "4.2" and msg.type == 1 and absolute_uses_param2(source)
            target = {**previous, "param2" if foot_cc else "param3": value}
        if self.get_setlist_position() != preset_position:
            raise QCError("The active preset changed during the MIDI Out edit")
        if same_assignment(source, target, previous, live_encoders=live_encoders):
            return {"previous": previous, "current": previous, "changed": False}

        for field, number in target.items():
            setattr(msg, field, number)
        update = P.message_class("MIDISettings")(
            action=P.ACTION["UPDATE"], request_id=self.next_request_id())
        if on_load:
            group = update.preset_load_messages.messages.add()
        else:
            group = update.general_midi_messages.messages.add(source=source)
        group.msg.extend(slots[start:start + 12])
        self.send("MIDISettings", update)

        verified = self.get_current_preset()
        if (verified is None or verified.name != preset_name
                or verified.midi_messages != bp.midi_messages
                or not same_general_slots(bp.midi_messages_general_v2, verified.midi_messages_general_v2,
                                          live_encoders=live_encoders)
                or self.get_setlist_position() != preset_position):
            raise QCError("MIDI write readback differed from the requested state; inspect before retrying")
        actual = verified.midi_messages if on_load else verified.midi_messages_general_v2
        return {"previous": previous, "current": slot_fields(actual[start + slot]), "changed": True}

    def reconnect(self):
        """Recover a stale connection in place. In bridge mode this reopens the
        FIFO reader/writer (fixing a dead reader thread after the app restarted or
        the connection aged out) without tearing down the session."""
        reopen = getattr(self.io, "reopen", None)
        if callable(reopen):
            reopen()
            self._rx = P.Reassembler()   # drop any half-decoded frame from before
            self._pending = []
            if self.bridge:
                self.detect_version()

    @_serialized
    def clear_grid(self):
        """Delete every block in the current grid (rows = chain index, columns =
        models-array index in the full-preset read)."""
        bp = self.get_current_preset()
        if bp is None or len(bp.chains) != 4:
            raise QCError("could not read all four rows before clearing the grid")
        n = 0
        for ridx, ch in enumerate(bp.chains):
            for cidx, m in enumerate(ch.models):
                if m.hash:
                    self.delete_block(ridx, cidx)
                    n += 1
                    time.sleep(0.05)
            self.set_split_points(ridx, -1, -1)   # collapse any parallel split
            time.sleep(0.05)
        # reset to clean single-chain routing (row0 -> main out, others idle)
        self.set_routing(0, in_portid=1, out_portid=19); time.sleep(0.05)
        for r in (1, 2, 3):
            self.set_routing(r, in_portid=0, out_portid=0); time.sleep(0.05)
        bp = self.get_current_preset()
        if (bp is None or len(bp.chains) != 4
                or any(m.hash for ch in bp.chains for m in ch.models)
                or any((sp.split, sp.mix) != (-1, -1)
                       for ch in bp.chains for sp in ch.split_control_points)
                or [(ch.in_portid, ch.out_portid) for ch in bp.chains]
                != [(1, 19), (0, 0), (0, 0), (0, 0)]):
            raise QCError("could not verify the cleared grid")
        return n

    def apply_spec(self, spec, per_scene=False, pace=0.06):
        """Build a full preset onto the (cleared) current grid from a preset spec
        (see preset.describe): routing, splitters/mixers, blocks, and params."""
        for ridx, ch in enumerate(spec.get("chains", [])):
            # lane routing
            if ch.get("in_portid") or ch.get("out_portid"):
                self.set_routing(ridx, ch.get("in_portid"), ch.get("out_portid"))
                time.sleep(pace)
            # parallel split geometry (auto-creates splitter/mixer), then params
            for pair in ch.get("split_points", []):
                if tuple(pair) != (-1, -1):
                    self.set_split_points(ridx, pair[0], pair[1])
                    time.sleep(pace)
            for sp in ch.get("splitter", []):
                if sp.get("hash"):
                    self._apply_lane_params(ridx, "splitter", sp, pace)
            for mx in ch.get("mixer", []):
                if mx.get("hash"):
                    self.add_mixer(ridx, mx["hash"], mx.get("column", 0))
                    time.sleep(pace)
                    self._apply_lane_params(ridx, "mixer", mx, pace)
            # blocks + params (param index == array position)
            for cidx, m in enumerate(ch.get("models", [])):
                if not m.get("hash"):
                    continue
                self.add_block(m["hash"], row=ridx, column=cidx)
                time.sleep(pace)
                for pidx, p in enumerate(m.get("params", [])):
                    valspecs = p.get("values", [])
                    if not any(any(x is not None for x in v) for v in valspecs):
                        continue
                    # scene-varying float param with per-scene values -> assign + write
                    if per_scene and p.get("scene_mode") and len(valspecs) >= 8 \
                            and all(v[0] is not None for v in valspecs):
                        self.set_param_scenes(ridx, cidx, pidx, [v[0] for v in valspecs])
                    else:
                        self.set_param_typed(ridx, cidx, pidx, valspecs[:1])
                    time.sleep(0.03)
            # input/output lane blocks (auto-created with the row) — set their params
            for field in ("input_control", "output_control"):
                for sub in ch.get(field, []):
                    if sub.get("hash"):
                        self._apply_lane_params(ridx, field, sub, pace)

    def _apply_lane_params(self, row, field, sub, pace=0.04):
        for pidx, p in enumerate(sub.get("params", [])):
            vals = p.get("values", [])
            f = vals[0][0] if vals else None
            if f is not None:
                self.set_lane_param(row, field, pidx, f, column=sub.get("column", 0))
                time.sleep(pace)

    def set_routing(self, row, in_portid=None, out_portid=None):
        """Set a lane's input/output routing (Chain.in_portid / out_portid)."""
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        ch = g.preset.chains.add()
        ch.row = row
        if in_portid is not None:
            ch.in_portid = in_portid
        if out_portid is not None:
            ch.out_portid = out_portid
        self.send("Grid", g)

    def set_split_points(self, row, split=-1, mix=-1):
        """Set a lane's parallel-routing geometry via split_control_points (the QC
        auto-manages the splitter/mixer blocks). split = column of the split,
        mix = column of the merge; -1 = none. (-1, -1) removes the split entirely."""
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        ch = g.preset.chains.add()
        ch.row = row
        scp = ch.split_control_points.add()
        scp.split = split
        scp.mix = mix
        self.send("Grid", g)

    def remove_split(self, row):
        """Collapse a lane's parallel split back to a single path."""
        self.set_split_points(row, -1, -1)

    def add_splitter(self, row, model_hash=10004, column=0, split=-1, mix=-1):
        # scp-based: split at `split` (or `column`), merge at `mix`
        self.set_split_points(row, split if split >= 0 else column, mix)

    def set_lane_param(self, row, field, param_index, value, column=0):
        """Set a parameter on a lane sub-block: field is 'splitter', 'combined_splitter', 'mixer',
        'input_control', or 'output_control'."""
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        ch = g.preset.chains.add()
        ch.row = row
        sub = getattr(ch, field).add()
        sub.column = column
        p = sub.params.add()
        p.index = param_index
        p.param_values.add().float_value = float(value)
        self.send("Grid", g)

    @_serialized
    def set_splitter_balance(self, row, balance):
        """Set the combined splitter's Balance knob, 0 to A and 1 to B."""
        if row not in (0, 2) or not 0 <= balance <= 1:
            raise QCError("balance requires grid row 0 or 2 and a value from 0 to 1")
        expected = self.require_setlist_position()

        def splitter():
            bp = self.get_current_preset()
            self._check_scene_target(expected)
            if bp is None or row >= len(bp.chains):
                raise QCError("could not read the splitter")
            chain = bp.chains[row]
            model = next((m for m in chain.combined_splitter if m.hash == 10004), None)
            if (not any(p.split >= 0 for p in chain.split_control_points)
                    or model is None or len(model.params) < 3
                    or not model.params[0].param_values or not model.params[2].param_values
                    or model.params[0].param_values[0].float_value != 0):
                raise QCError("the row needs an active splitter of type Balance")
            if model.params[0].scene_mode or model.params[2].scene_mode:
                raise QCError("the splitter type and balance must be shared across scenes")
            return model.params[2].param_values[0].float_value

        if not math.isclose(splitter(), balance, abs_tol=1e-5):
            self.set_lane_param(row, "combined_splitter", 2, balance)
            time.sleep(0.1)
            if not math.isclose(splitter(), balance, abs_tol=1e-5):
                raise QCError("device did not confirm the requested splitter balance")
        return balance

    def lane_volume_values(self, row):
        """Return (assigned, eight normalized values) for a final lane Volume."""
        bp = self.get_current_preset()
        if bp is None or not 0 <= row < len(bp.chains):
            raise QCError("could not read the requested output lane")
        ch = bp.chains[row]
        model = next((m for m in ch.output_control if m.hash == 23000), None)
        if ch.out_portid in (0, 16, 17, 18) or model is None or not model.params:
            raise QCError("the row must have a lane output routed to an output port")
        param = model.params[0]
        values = [v.float_value for v in param.param_values if v.WhichOneof("value") == "float_value"]
        if (len(values) not in (1, 8) or len(values) != len(param.param_values)
                or not all(0 <= v <= 1 for v in values) or (param.scene_mode and len(values) != 8)):
            raise QCError("could not read all lane Volume values")
        return param.scene_mode, values if param.scene_mode else values[:1] * 8

    @_serialized
    def set_lane_volume_scenes(self, row, changes, *, expected=None):
        """Assign lane Volume to scenes and write only the supplied wire values."""
        if not changes or any(not 0 <= i < 8 or not 0 <= v <= 1 for i, v in changes.items()):
            raise QCError("specify normalized Volume values for scenes 0 to 7")
        if expected is None:
            expected = self.require_setlist_position()
        assigned, before = self.lane_volume_values(row)
        self._write_scene_values(row, 0, 0, changes.items(), expected=expected,
                                 assign=not assigned, field="output_control")
        assigned, after = self.lane_volume_values(row)
        self._check_scene_target(expected)
        if not assigned or any(not math.isclose(value, changes.get(i, before[i]), abs_tol=1e-5)
                               for i, value in enumerate(after)):
            raise QCError("lane Volume scene readback differed from the request")
        return after

    def add_mixer(self, row, model_hash=11000, column=0):
        # the mixer/merge is created by the mix column in set_split_points; kept
        # for API compatibility (no-op — call set_split_points with a mix column).
        pass

    def delete_block(self, row, column, action="DELETE"):
        """Remove the block at (row, column). Tries a Grid message with the given
        action carrying just that cell."""
        g = P.message_class("Grid")()
        g.action = P.ACTION[action]
        g.request_id = self.next_request_id()
        ch = g.preset.chains.add()
        ch.row = row
        m = ch.models.add()
        m.column = column
        self.send("Grid", g)

    def set_param(self, row, column, param_index, value):
        """Set a block parameter (float) at a grid position, matching the app's
        Grid UPDATE param-edit message."""
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        ch = g.preset.chains.add()
        ch.row = row
        m = ch.models.add()
        m.column = column
        p = m.params.add()
        p.index = param_index
        pv = p.param_values.add()
        pv.float_value = float(value)
        self.send("Grid", g)

    def load_preset(self, binary_preset, timeout_ms=2000):
        """Apply a full BinaryPreset to the current grid via Grid UPDATE (does
        not persist). Returns the device's echoed preset if any."""
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        g.preset.CopyFrom(binary_preset)
        self.send("Grid", g)
        deadline = time.time() + timeout_ms / 1000.0
        while time.time() < deadline:
            self._collect(0.15)
            for cmd, obj, raw, pb in list(self._pending):
                if cmd in (P.NAME_TO_CMD["Grid"], P.NAME_TO_CMD["RecallPreset"]) \
                        and obj is not None and obj.HasField("preset"):
                    self._pending.remove((cmd, obj, raw, pb))
                    return obj.preset
        return None

    def save_preset(self, binary_preset=None, reason="SAVE"):
        """Persist the preset. If binary_preset is None, saves the current grid.
        Uses RecallPreset UPDATE with reason=SAVE."""
        m = P.message_class("RecallPreset")()
        m.action = P.ACTION["UPDATE"]
        m.request_id = self.next_request_id()
        if binary_preset is not None:
            m.preset.CopyFrom(binary_preset)
        m.reason = P.pool().FindEnumTypeByName(
            "cortex_protobuf_v2.RecallPresetReason.Enum").values_by_name[reason].number
        self.send("RecallPreset", m)

    def write_preset_file(self, folder_key, position, name, binary_preset=None):
        """Save the current WORKING preset to a setlist slot via File CREATE — exactly
        how Cortex Control's Save works (decoded from the wire): File{action=CREATE,
        folder{key, files{index=<position>, name}}} and **no preset_payload**. The
        device commits its live working grid to <folder>/<name>.pb at <position>. Do NOT
        use RecallPreset SAVE for this (it hangs on an empty/Unsaved slot). binary_preset
        is accepted for back-compat but intentionally NOT sent (the app sends none)."""
        f = P.message_class("File")()
        f.action = P.ACTION["CREATE"]
        # A File CREATE WITHOUT `type` is silently ignored by the device (0 = presets,
        # 1 = IRs, 2 = captures) — the app always sends it, and omitting it made every
        # save here look successful while writing nothing (docs/DIRECTORY.md).
        f.type = 0
        f.request_id = self.next_request_id()
        f.folder.key = folder_key
        f.folder.is_factory = False
        fi = f.folder.files.add()
        fi.index = int(position)
        fi.name = name
        self.send("File", f)
        return f.request_id

    @_serialized
    def read_message(self, command, timeout_ms=4000, strict=None):
        """Send a READ and return the decoded reply message (or None)."""
        if command == "Version" and (self.bridge or self.attached):
            return self._cached_version()
        cls = P.message_class(command)
        m = cls()
        if "action" in [f.name for f in cls.DESCRIPTOR.fields]:
            m.action = P.ACTION["READ"]
        if "request_id" in [f.name for f in cls.DESCRIPTOR.fields]:
            m.request_id = self.next_request_id()
        self.send(command, m)
        want = P.NAME_TO_CMD[command]
        strict = command == "IOSettings" if strict is None else strict
        rid = getattr(m, "request_id", 0)
        deadline = time.time() + timeout_ms / 1000.0
        while time.time() < deadline:
            self._collect(READ_LOOK_S)
            for cmd, obj, raw, pb in list(self._pending):
                if (cmd == want and obj is not None and len(pb) > 2
                        and (not strict or (rid and obj.request_id == rid))):
                    self._pending.remove((cmd, obj, raw, pb))
                    return obj
        self._note_timeout()
        return None

    def set_param_typed(self, row, column, param_index, valspecs, scene_mode=False):
        """Set a param preserving value TYPE (float/int/string). valspecs = list of
        [f|None, i|None, s|None] per scene, as produced by preset.describe — so cab
        mic/IR-name strings, capture file_name, and IR paths survive a rebuild, not
        just floats. scene_mode writes all 8 per-scene values."""
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        ch = g.preset.chains.add()
        ch.row = row
        m = ch.models.add()
        m.column = column
        p = m.params.add()
        p.index = param_index
        if scene_mode:
            p.scene_mode = True
        for f, i, s in valspecs:
            pv = p.param_values.add()
            if f is not None:
                pv.float_value = f
            elif i is not None:
                pv.int_value = i
            elif s is not None:
                pv.string_value = s
        self.send("Grid", g)

    def assign_expression(self, row, column, param_index, expression,
                          expr_min=0.0, expr_max=1.0):
        """Assign a block parameter to an expression pedal (the QC's per-parameter
        MIDI handle), matching the app's Grid UPDATE. `expression`: 0 = none (clears
        the assignment), 1 = Expression Pedal 1 (driven by MIDI CC#1), 2 = Expression
        Pedal 2 (MIDI CC#2, no physical jack). `expr_min`/`expr_max` bound the swept
        range in NORMALIZED units (0.0-1.0 = full range). Decoded from a preset that
        already carried assignments (ROOT->exp2, MODE->exp1). Like set_param, this is
        a partial Param UPDATE: only the expression fields are sent, and the device's
        field-level merge preserves the param's existing value and per-scene data
        (verified — clearing an assignment leaves the value intact)."""
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        ch = g.preset.chains.add()
        ch.row = row
        m = ch.models.add()
        m.column = column
        p = m.params.add()
        p.index = param_index
        p.expression = int(expression)
        p.expression_min = float(expr_min)
        p.expression_max = float(expr_max)
        self.send("Grid", g)

    def set_scene(self, scene):
        m = P.message_class("Scene")(action=P.ACTION["UPDATE"],
                                     request_id=self.next_request_id(),
                                     selected_scene=int(scene))
        self.send("Scene", m)

    def set_mode(self, mode):
        """Set the active performance mode: Mode(14) UPDATE {mode} (device echoes)."""
        m = P.message_class("Mode")(action=P.ACTION["UPDATE"],
                                    request_id=self.next_request_id(), mode=int(mode))
        self.send("Mode", m)

    def set_mode_cycle(self, mode_ids):
        """Set the footswitch mode cycle: Mode(14) UPDATE {available_modes{modes[]}}
        (captured from Cortex Control's Modes Configuration). Does not change the
        active mode."""
        m = P.message_class("Mode")(action=P.ACTION["UPDATE"],
                                    request_id=self.next_request_id())
        for i in mode_ids:
            m.available_modes.modes.append(int(i))
        self.send("Mode", m)

    def set_scene_label(self, index, label):
        """Label scene index (0-7 = A-H) on the LIVE preset. Verified wire op (captured
        from Cortex Control's scene rename): SceneLabel(23) UPDATE {index, label}. A
        Grid UPDATE carrying preset-level scene_labels is silently IGNORED — don't."""
        m = P.message_class("SceneLabel")(action=P.ACTION["UPDATE"],
                                          request_id=self.next_request_id(),
                                          index=int(index), label=str(label))
        self.send("SceneLabel", m)

    def set_scene_color(self, index, color):
        """Color scene index (0-7). Verified: SceneColor(48) UPDATE {index, color}
        (color = ARGB int; the app auto-sends one alongside each label)."""
        m = P.message_class("SceneColor")(action=P.ACTION["UPDATE"],
                                          request_id=self.next_request_id(),
                                          index=int(index), color=int(color))
        self.send("SceneColor", m)

    def set_preset_meta(self, name=None, tempo=None, default_scene=None,
                        scene_labels=None, scene_colors=None):
        """Set preset-level metadata on the live preset.
        VERIFIED paths: scene_labels/scene_colors -> dedicated SceneLabel(23)/
        SceneColor(48) UPDATEs (a Grid UPDATE with these preset fields is a silent
        no-op — confirmed live). `name` CANNOT be set on the live grid at all: preset
        names live on the preset FILE and are set by the save op (write_preset_file) —
        it is ignored here. tempo/default_scene still go via Grid UPDATE (unverified —
        never observed working; treat as best-effort)."""
        if scene_labels is not None:
            for i, lbl in enumerate(list(scene_labels)[:8]):
                if lbl is not None:
                    self.set_scene_label(i, lbl)
                    time.sleep(0.03)
        if scene_colors is not None:
            for i, c in enumerate(list(scene_colors)[:8]):
                if c is not None:
                    self.set_scene_color(i, c)
                    time.sleep(0.03)
        if tempo is not None or default_scene is not None:
            g = P.message_class("Grid")()
            g.action = P.ACTION["UPDATE"]
            g.request_id = self.next_request_id()
            if tempo is not None:
                g.preset.tempo = int(tempo)
            if default_scene is not None:
                g.preset.default_scene = int(default_scene)
            self.send("Grid", g)

    def assign_param_to_scenes(self, row, column, param_index, *, field="models"):
        """Make a param scene-varying — the "Assign to Scenes" right-click action in
        Cortex Control. Verified message: Grid UPDATE with the param carrying only
        scene_mode:true (no param_values)."""
        self._set_param_scene_mode(row, column, param_index, True, field=field)

    def unassign_param_from_scenes(self, row, column, param_index):
        """Make a scene-assigned param shared by every scene again: the same message
        as the assign with scene_mode:false, captured from Cortex Control (see
        tests/test_bypass_scenes.py). scene_mode tracks presence, so an explicit
        false goes on the wire."""
        self._set_param_scene_mode(row, column, param_index, False)

    def _set_param_scene_mode(self, row, column, param_index, enabled, *, field="models"):
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        ch = g.preset.chains.add()
        ch.row = row
        m = getattr(ch, field).add()
        m.column = column
        p = m.params.add()
        p.index = param_index
        p.scene_mode = bool(enabled)
        self.send("Grid", g)

    def _write_active_scene_param(self, row, column, param_index, value):
        """Plain value write. Once a param is scene-assigned, this lands on the ACTIVE
        scene; otherwise it's global. No scene_mode flag (matches the app)."""
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        ch = g.preset.chains.add()
        ch.row = row
        m = ch.models.add()
        m.column = column
        p = m.params.add()
        p.index = param_index
        p.param_values.add().float_value = value
        self.send("Grid", g)

    def _await_scene(self, scene, timeout_s=4.0):
        """Block until the device reports `scene` active (Scene READ). Racing a plain
        param write against an un-settled scene switch lands the value on the WRONG
        scene — found live when a batch scene write dropped a value.
        A slow reply raises QCError from read_state; that is a retry, not a failure
        (seen on a QC Mini mid-build, CorOS 4.1.1)."""
        return self._poll_scene(lambda s: s == int(scene), timeout_s) is not None

    def _poll_scene(self, accept, timeout_s):
        """Scene READ until `accept(selected_scene)` holds; that scene, or None at
        the deadline."""
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            try:
                st = self.read_state("Scene", timeout_ms=800, strict=True)
            except QCError:
                if self.managed_direct and (self._closed or self._direct_failed):
                    raise
                st = None
            if (st is not None and st.HasField("selected_scene")
                    and accept(st.selected_scene)):
                return int(st.selected_scene)
            time.sleep(0.05)
        return None

    def _active_scene(self, timeout_s=4.0):
        """The scene the unit is on now. Scene walks return here when done, and
        refuse before writing anything when it cannot be read."""
        home = self._poll_scene(lambda s: 0 <= s < 8, timeout_s)
        if home is None:
            raise QCError("could not read the active scene")
        return home

    def confirm_scene(self, scene):
        if not 0 <= int(scene) < 8:
            raise QCError(f"invalid scene: {scene}")
        self.set_scene(scene)
        if not self._await_scene(scene):
            raise QCError(f"could not confirm scene {scene + 1}")
        return int(scene)

    @_serialized
    def set_param_scenes(self, row, column, param_index, values, *, expected=None):
        """Assign a parameter to scenes and set up to eight scene values."""
        return self._write_scene_values(row, column, param_index, enumerate(list(values)[:8]),
                                        expected=expected)

    @_serialized
    def set_assigned_param_scenes(self, row, column, param_index, changes, *, expected=None):
        """Update only named scenes of a parameter already assigned to scenes."""
        return self._write_scene_values(row, column, param_index, changes.items(),
                                        expected=expected, assign=False)

    def _write_scene_values(self, row, column, param_index, values, *, expected=None,
                            assign=True, bypass=False, field="models"):
        # Validate the entire batch in wire precision before assigning or switching.
        edits = []
        for scene, value in values:
            if not isinstance(scene, int) or not 0 <= scene < 8:
                raise QCError(f"invalid scene: {scene}")
            if not bypass:
                try:
                    value = c_float(float(value)).value
                except (TypeError, ValueError, OverflowError) as exc:
                    raise QCError(f"invalid parameter value for scene {scene + 1}") from exc
                if not math.isfinite(value):
                    raise QCError(f"parameter value for scene {scene + 1} must be finite")
            edits.append((scene, value))
        if not edits:
            return

        expected = self._check_scene_target(expected)
        home = self._active_scene()
        active = home
        try:
            if assign and field == "output_control":
                self._check_scene_target(expected)
                self.assign_param_to_scenes(row, column, param_index, field=field)
                time.sleep(0.1)
                assigned, _ = self.lane_volume_values(row)
                if not assigned:
                    raise QCError("device did not assign lane Volume to scenes")
            elif assign:
                self._check_scene_target(expected)
                self.confirm_scene(0)
                active = 0
                self._check_scene_target(expected)
                self.assign_param_to_scenes(row, column, param_index)
                time.sleep(0.05)
            for scene, value in edits:
                if active != scene:
                    self._check_scene_target(expected)
                    self.confirm_scene(scene)
                    active = scene
                self._check_scene_target(expected)
                if bypass:
                    self._write_bypass(row, column, value)
                elif field == "output_control":
                    self.set_lane_param(row, field, param_index, value, column=column)
                else:
                    self._write_active_scene_param(row, column, param_index, value)
                time.sleep(0.04)
        except Exception:
            # Preserve the edit error if the preset changed or recovery also fails.
            with suppress(Exception):
                self._check_scene_target(expected)
                self.confirm_scene(home)
            raise
        self._check_scene_target(expected)
        if active != home:
            self.confirm_scene(home)
        return home

    def _check_scene_target(self, expected=None):
        pointer = self.get_setlist_position() or {}
        if not (self._is_local_pointer(pointer) or pointer.get("downloads_key")
                or pointer.get("plugin_key")):
            raise QCError("could not identify the active preset for the scene edit")
        if expected is not None and pointer != expected:
            raise QCError("the active preset changed during the scene edit")
        return pointer

    # Neural Capture block model ids (Neural Capture catalog category).
    CAPTURE_V1 = 14000
    CAPTURE_V2 = 14001
    CAPTURE_FILE_NAME_PARAM = 5

    def set_capture(self, row, column, capture_key, capture_name="", version="v1"):
        """Place a Neural Capture block at (row, column) and load a specific capture
        into it. The capture is selected by param[5] `file_name` = the capture's 64-hex
        key concatenated with its display name (how the device binds a capture to a
        block; see docs/DIRECTORY.md). version 'v1'->block 14000, 'v2'->14001. The
        capture must already be on the device (factory, or downloaded from Cortex
        Cloud). Returns the echoed block or None.

        Model and capture go in ONE Grid UPDATE, as Cortex Control sends them. Placing
        the empty model first and writing param[5] after it leaves the block bypassed
        with no capture loaded (CorOS 4.1.1, docs/DIRECTORY.md)."""
        hash_ = self.CAPTURE_V2 if str(version).lower() in ("v2", "2") else self.CAPTURE_V1
        return self.add_block(hash_, row=row, column=column,
                              params={self.CAPTURE_FILE_NAME_PARAM: f"{capture_key}{capture_name}"})

    # IR-loader block ids + param indices (see docs/DIRECTORY.md).
    IR_SINGLE_M = 29001
    IR_SINGLE_ST = 29002
    IR_PATH_PARAM = 2
    IR_NAME_PARAM = 22

    def set_ir(self, row, column, ir_key, ir_name="", stereo=False):
        """Place an IR-loader block at (row, column) and load an impulse response into
        it. The IR is bound by param[2] IR PATH = the IR's `CIR_…` key, and param[22]
        IR NAME = display name (two separate string params). The IR must be on the
        device. Returns the echoed block or None."""
        hash_ = self.IR_SINGLE_ST if stereo else self.IR_SINGLE_M
        echo = self.add_block(hash_, row=row, column=column)
        time.sleep(0.08)
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        ch = g.preset.chains.add(); ch.row = row
        m = ch.models.add(); m.column = column
        p1 = m.params.add(); p1.index = self.IR_PATH_PARAM
        p1.param_values.add().string_value = str(ir_key)
        p2 = m.params.add(); p2.index = self.IR_NAME_PARAM
        p2.param_values.add().string_value = str(ir_name)
        self.send("Grid", g)
        return echo

    def bypass_param_index(self, row, column, preset=None):
        """The index of a block's bypass param: ONE PAST its last readable param.

        A read returns N param slots for a block; the bypass control lives at
        index N, which never appears in a read. Captured from Cortex Control's
        own "Assign to Scenes" right-click on the bypass button: a 7-slot amp
        emits `params{index:7, scene_mode:true}` and a 23-slot delay emits
        `index:23`. Both verified against the device.

        This used to be hardcoded to 4, which is a REAL param on anything but a
        4-slot block — VOLUME on a Neural Capture, TONE CUT on UK C30 TopBoost,
        LOW PASS on Tape Delay. That is also the whole of the old "per-scene
        bypass is a silent no-op on Delay blocks" note: delays were never
        special, the write just landed on a filter knob.
        """
        bp = preset if preset is not None else self.get_current_preset()
        if bp is None:
            raise QCError("cannot read the preset to locate the bypass param")
        # positional addressing: in a read the row/column FIELDS are 0
        try:
            model = bp.chains[row].models[column]
        except IndexError:
            model = None
        if model is None or not model.hash:
            raise QCError(f"no block at row {row}, column {column} to bypass")
        return len(model.params)

    @_serialized
    def set_block_bypass(self, row, column, bypassed=True, scenes=None,
                         bypass_param=None, shared=False):
        """Bypass or re-enable the block at (row, column).

        scenes=None -> one sceneBypass flag for the CURRENT scene, which is
        exactly what the app sends. Pass up to 8 bools for per-scene (A-H)
        bypass; the block is assigned to scenes first (it silently keeps one
        shared value otherwise) and then each scene is made active and given a
        plain single-flag bypass, the same two steps a per-scene param needs.

        Per-scene bypass makes the block's footswitch scene-local: a stomp then
        changes only the scene it is pressed in. shared=True undoes that: the
        bypass param is unassigned from scenes (scene_mode:false, as the app
        sends it) and `bypassed` is written once, for every scene.

        A per-scene walk returns to the scene that was active before it and
        returns that scene's index; it refuses before writing when the active
        scene cannot be read.

        An explicit `bypass_param` is a low-level override that skips preset
        reads. Leave it None for block validation and bypass readback.
        """
        if shared and scenes is not None:
            raise QCError("pass scenes or shared=True, not both")
        if not (0 <= row < 4 and 0 <= column < 8):
            raise QCError("bypass requires a cell in the 4×8 grid")
        if scenes is not None and (not 1 <= len(scenes) <= 8
                                   or not all(isinstance(s, bool) for s in scenes)):
            raise QCError("pass one to eight boolean bypass states")
        expected = self._check_scene_target()
        idx = bypass_param
        if idx is None:
            before = self.get_current_preset()
            if before is None:
                raise QCError("cannot read the preset before bypass")
            idx = self.bypass_param_index(row, column, before)
            model = before.chains[row].models[column]
            pedal = bypass_pedal(model)
            if pedal:
                raise QCError(f"bypass is controlled by expression pedal {pedal}; nothing was written")
        home = None
        if shared:
            self._check_scene_target(expected)
            self.unassign_param_from_scenes(row, column, idx)
            time.sleep(0.05)
        if scenes is None:
            active = self._active_scene() if not shared else None
            self._check_scene_target(expected)
            self._write_bypass(row, column, bool(bypassed))
            wanted = dict.fromkeys(range(8), bypassed) if shared else {active: bypassed}
        else:
            home = self._write_scene_values(row, column, idx, enumerate(scenes),
                                            bypass=True, expected=expected)
            wanted = dict(enumerate(scenes))
        if bypass_param is not None:
            return home
        after = self.get_current_preset()
        self._check_scene_target(expected)
        if after is None:
            raise UnconfirmedWrite("could not read back bypass; inspect before saving")
        try:
            current = after.chains[row].models[column]
            flags = after.bypass[row].colBypass[column]
        except IndexError as exc:
            raise UnconfirmedWrite("missing block or bypass readback; inspect before saving") from exc
        actual = [v.bypass for v in flags.sceneBypass]
        if (current.hash != model.hash or bypass_pedal(current)
                or (shared and flags.sceneMode) or (scenes is not None and not flags.sceneMode)
                or any(i >= len(actual) or actual[i] != value for i, value in wanted.items())):
            raise UnconfirmedWrite(f"device did not confirm bypass at row{row} col{column}: "
                                   f"scene mode={flags.sceneMode}, flags={actual}; inspect before saving")
        return home

    def _write_bypass(self, row, column, bypassed):
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        b = g.preset.bypass.add()
        b.row = row
        cb = b.colBypass.add()
        cb.column = column
        cb.sceneBypass.add().bypass = bool(bypassed)
        self.send("Grid", g)

    def recall(self, folder_key="", position=0, is_factory=False,
               downloads_key="", plugin_key=""):
        """Load a preset via SetlistPosition UPDATE. The addressing differs by source:
          * My Presets / Factory: folder_key + position (+ is_factory).
          * Downloads (cloud):     downloads_key = the preset's cloud_id UUID
                                   (sets is_downloads + key_in_downloads).
          * Plugin banks:          plugin_key = the preset file's key as the catalog
                                   lists it (sets is_plugin + key_in_plugin_folder).
                                   Usually "<folder>/<name>.pb", not always: never
                                   build it from the name (a built key that misses
                                   loads an empty preset; docs/DIRECTORY.md). It is
                                   also the way back to a plugin preset that was
                                   playing: its pointer has no position, and recalling
                                   the folder at 0 loads an empty preset. The device also needs the
                                   folder: folder_key, or the path's folder when not given.
                                   Without folder_key the recall is silently ignored
                                   (CorOS 4.1.1).
        """
        m = P.message_class("SetlistPosition")()
        m.action = P.ACTION["UPDATE"]
        m.request_id = self.next_request_id()
        if downloads_key:
            m.is_downloads = True
            m.key_in_downloads = downloads_key
        elif plugin_key:
            m.is_plugin = True
            m.key_in_plugin_folder = plugin_key
            m.folder_key = folder_key or plugin_key.rsplit("/", 1)[0]
        else:
            m.folder_key = folder_key
            m.position = position
            m.is_factory = is_factory
        self.send("SetlistPosition", m)
        return m.request_id

    @_serialized
    def list_directory(self, timeout_ms=30000, quiet_ms=1500, *, strict=False, omit_factory_content=False,
                       downloads_only=False, captures_only=False):
        """Send a File READ and collect the full stream of File UPDATE folder
        messages the device emits (presets, IRs, captures). Returns the structured
        catalog from directory.structure_directory(). Read-only. Works in BRIDGE
        mode too (verified: the full ~400-message stream arrives in ~12s — hence
        the generous default window; the app's own boot listing is the same READ)."""
        from . import directory as _dir
        cls = P.message_class("File")
        m = cls(action=P.ACTION["READ"])
        if omit_factory_content and "omit_factory_content" in cls.DESCRIPTOR.fields_by_name:
            m.omit_factory_content = True
        if downloads_only and captures_only:
            raise ValueError("Choose one directory filter")
        if downloads_only or captures_only:
            m.type = 2 if captures_only else 0
        if "request_id" in [f.name for f in cls.DESCRIPTOR.fields]:
            m.request_id = self.next_request_id()
        # A buffered editor response can coincidentally use our next request ID.
        first = len(self._pending) if strict else 0
        self.send("File", m)
        want = P.NAME_TO_CMD["File"]
        deadline = time.time() + timeout_ms / 1000.0
        last = time.time()
        folders = []
        while time.time() < deadline:
            self._collect(0.15)
            got = False
            for cmd, obj, raw, pb in self._pending[first:]:
                if (cmd == want and obj is not None and obj.HasField("folder")
                        and (not strict or (obj.request_id == m.request_id and obj.action == P.ACTION["UPDATE"]))):
                    self._pending.remove((cmd, obj, raw, pb))
                    if downloads_only:
                        # The QC sends Downloads in a single complete folder. No
                        # need to wait for other folders or the end-of-stream gap.
                        if (obj.request_id == m.request_id and obj.action == P.ACTION["UPDATE"]
                                and obj.type == 0 and obj.folder.is_downloads
                                and obj.folder.key == "cloud-0-1" and not obj.folder.is_factory):
                            return _dir.structure_directory([obj])
                        continue
                    folders.append(obj)
                    got = True
            if got:
                last = time.time()
            elif folders and (time.time() - last) * 1000 > quiet_ms:
                break
        return _dir.structure_directory(folders)

    def _read_save_folder(self, folder_key, timeout_s=25):
        from .directory import _file_dict
        m = P.message_class("File")(action=P.ACTION["READ"],
                                   request_id=self.next_request_id())
        if "omit_factory_content" in m.DESCRIPTOR.fields_by_name:
            m.omit_factory_content = True
        self.send("File", m)
        want = P.NAME_TO_CMD["File"]
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            self._collect(0.15)
            for frame in self._pending:
                cmd, obj, _raw, _pb = frame
                if (cmd != want or obj is None or obj.request_id != m.request_id
                        or obj.action != P.ACTION["UPDATE"]
                        or not obj.HasField("type") or obj.type != 0
                        or not obj.HasField("folder") or obj.folder.key != folder_key):
                    continue
                self._pending.remove(frame)
                folder = obj.folder
                if (folder.is_factory or folder.is_downloads or folder.is_plugin
                        or folder.is_cloud or folder.is_favorites or len(folder.files) != 256
                        or ([f.index for f in folder.files] not in
                            [[0] * 256, list(range(256))])):
                    raise QCError(f"cannot verify a complete writable setlist {folder_key!r}")
                return [_file_dict(f, i) for i, f in enumerate(folder.files)]
        self._note_timeout()
        raise QCError(f"no complete live directory readback for {folder_key!r}")

    @_serialized
    def save_verified(self, name="", folder_key="", position=None, overwrite=False,
                      expected=None, *, expected_preset=None, expected_name=None):
        """Commit the live grid only with a known pointer and live slot record."""
        if getattr(self, "_reamp_incomplete", False):
            raise QCError("cannot save while temporary reamp routing may remain")
        active = self.get_setlist_position()
        if not self._is_local_pointer(active):
            downloads = active and active.get("is_downloads") and active.get("downloads_key")
            plugin = (active and active.get("is_plugin") and active.get("plugin_key")
                      and active.get("folder_key"))
            if not ((downloads or plugin) and folder_key and position is not None):
                raise QCError("could not verify an active local setlist and slot; a verified "
                              "Downloads or plugin source requires an explicit destination folder and slot")
        if expected is not None and active != expected:
            raise QCError("the active preset changed before saving")
        folder = folder_key or active["folder_key"]
        index = active["position"] if position is None else int(position)
        if not 0 <= index < 256:
            raise QCError(f"invalid destination slot {index}")
        files = self._read_save_folder(folder)
        before = files[index]
        occupied = bool(before["name"] or before["key"])
        if before["is_readonly"]:
            raise QCError(f"slot {index} in {folder!r} is read-only")
        if occupied and not overwrite:
            raise QCError(f"slot {index} in {folder!r} is occupied; use overwrite=True")
        name = name or before["name"]
        if not name or not name.strip():
            raise QCError("pass a preset name to save to an empty slot")
        # CorOS appends a suffix to duplicates, which prevents exact save confirmation.
        for slot, entry in enumerate(files):
            if slot != index and entry["name"].casefold() == name.casefold():
                raise QCError(f"{folder!r} already contains {entry['name']!r} at slot {slot}. "
                              "Choose another preset name.")
        working = self.get_current_preset()
        if working is None or self.get_setlist_position() != active:
            raise QCError("could not verify the working preset before saving")
        if expected_name is not None and (before["name"] != expected_name or working.name != expected_name):
            raise QCError(f"the slot or working preset no longer matches {expected_name!r}")
        if expected_preset is not None and working != expected_preset:
            raise QCError("the working preset changed before saving")
        rid = self.write_preset_file(folder, index, name)
        try:
            committed = self._save_confirmation(rid, folder, index, name)
            # A heavy save can acknowledge CREATE before the directory catches up.
            for delay in (0, 1):
                if delay:
                    time.sleep(delay)
                after = self._read_save_folder(folder)[index]
                if (after["name"] == name and after["key"] == committed.key
                        and committed.date_ms_since_epoch == after["date_ms"]):
                    break
            else:
                raise QCError(f"save to slot {index} in {folder!r} could not be verified")
        except QCError as exc:
            raise UnconfirmedWrite(f"Save unconfirmed: {exc}. Check the slot before retrying.") from exc
        return {"name": name, "position": index, "folder_key": folder,
                "replaced": before["name"] or None}

    def _save_confirmation(self, rid, folder, index, name, timeout_s=6):
        want = P.NAME_TO_CMD["File"]
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            self._collect(0.15)
            for frame in self._pending:
                cmd, obj, _raw, _pb = frame
                if (cmd != want or obj is None or obj.request_id != rid
                        or obj.action != P.ACTION["CREATE"]
                        or not obj.HasField("type") or obj.type != 0
                        or not obj.HasField("folder") or obj.folder.key != folder):
                    continue
                self._pending.remove(frame)
                for f in obj.folder.files:
                    if (f.HasField("index") and f.index == index and f.name == name
                            and f.key and f.date_ms_since_epoch):
                        return f
        self._note_timeout()
        raise QCError(f"device did not confirm saving slot {index} in {folder!r}")

    @_serialized
    def read_preset_status(self, *, with_scene=True, timeout_s=4.0):
        """Send independent READs together. Never substitute editor traffic or a READ echo."""
        first = len(self._pending)
        waiting = {}
        commands = ("SetlistPosition", "Scene", "PresetDirty") if with_scene else (
            "SetlistPosition", "PresetDirty")
        for name in commands:
            msg = P.message_class(name)(action=P.ACTION["READ"], request_id=self.next_request_id())
            self.send(name, msg)
            waiting[P.NAME_TO_CMD[name], msg.request_id] = name
        replies = {}
        deadline = time.monotonic() + timeout_s
        while waiting:
            if time.monotonic() >= deadline:
                self._note_timeout()
                raise QCError(f"Could not confirm preset status: {', '.join(waiting.values())}")
            self._collect(READ_LOOK_S)
            for frame in self._pending[first:]:
                cmd, obj, _, _ = frame
                key = (cmd, getattr(obj, "request_id", None))
                if key in waiting and obj.action == P.ACTION["UPDATE"]:
                    replies[waiting.pop(key)] = obj
                    self._pending.remove(frame)
        scene = replies.get("Scene")
        if with_scene and (not scene.HasField("selected_scene") or not 0 <= scene.selected_scene < 8):
            raise QCError("could not read the active scene")
        return (self._pointer(replies["SetlistPosition"]),
                scene.selected_scene if with_scene else None, replies["PresetDirty"])

    def get_setlist_position(self):
        """Read the active pointer using only our own reply."""
        obj = self.read_message("SetlistPosition", strict=True)
        return self._pointer(obj) if obj is not None else None

    @staticmethod
    def _pointer(obj):
        return {"folder_key": obj.folder_key,
                "position": obj.position if obj.HasField("position") else None,
                "is_factory": obj.is_factory, "is_downloads": obj.is_downloads,
                "downloads_key": obj.key_in_downloads, "is_plugin": obj.is_plugin,
                "plugin_key": obj.key_in_plugin_folder}

    @staticmethod
    def _is_local_pointer(pointer):
        return (pointer and pointer.get("folder_key")
                and isinstance(pointer.get("position"), int)
                and 0 <= pointer["position"] < 256
                and not pointer.get("is_downloads") and not pointer.get("is_plugin"))

    def require_setlist_position(self):
        pointer = self.get_setlist_position()
        if not self._is_local_pointer(pointer):
            raise QCError("could not verify an active local setlist and slot")
        return pointer

    @_serialized
    def recall_verified(self, folder_key="", position=0, is_factory=False,
                        downloads_key="", plugin_key="", timeout_s=6, *, expected_before=None):
        """Confirm the requested identity on both sides of a fresh grid read."""
        position = int(position)
        before = None
        if downloads_key:
            matches = lambda p: p.get("is_downloads") and p.get("downloads_key") == downloads_key
        elif plugin_key:
            folder_key = folder_key or plugin_key.rsplit("/", 1)[0]
            matches = lambda p: (p.get("is_plugin") and p.get("plugin_key") == plugin_key
                                 and p.get("folder_key") == folder_key)
        else:
            if not 0 <= position < 256:
                raise QCError(f"invalid setlist slot {position}")
            if folder_key:
                before = self.get_setlist_position()
            else:
                before = self.require_setlist_position()
                folder_key = before["folder_key"]
                is_factory = before["is_factory"]
            matches = lambda p: (p.get("folder_key") == folder_key
                                 and p.get("position") == position
                                 and p.get("is_factory") == is_factory
                                 and not p.get("is_downloads") and not p.get("is_plugin"))
        if expected_before is not None:
            # Reuse the local recall's preflight read under the same lock as the write.
            active = self.get_setlist_position() if downloads_key or plugin_key else before
            if active != expected_before:
                raise QCError("The selection changed. Left the new preset untouched.")
        rid = self.recall(folder_key, position, is_factory, downloads_key, plugin_key)
        reply = self._read_pointer_reply(rid, timeout_s)
        # A pointer change can establish a missed recall, never a same-slot reload.
        if not matches(reply or {}) and (not before or matches(before)
                                         or not matches(self.get_setlist_position() or {})):
            target = downloads_key or plugin_key or (folder_key, position)
            raise UnconfirmedWrite(f"Recall unconfirmed: check the active preset before retrying {target!r}")
        bp = self.get_current_preset()
        current = self.get_setlist_position()
        if bp is None or not matches(current or {}):
            raise UnconfirmedWrite("Recall unconfirmed: could not verify the recalled preset with a fresh grid read")
        if plugin_key and not bp.name and not any(m.hash for ch in bp.chains for m in ch.models):
            # A plugin key that is not a file in its folder is not refused: the device
            # answers with that key and loads an empty preset (CorOS 4.1.1).
            raise QCError(f"the device loaded an empty preset for {plugin_key!r}: not a "
                          "preset file in that folder (take the key from the catalog)")
        return bp, current

    def _read_pointer_reply(self, rid, timeout_s, *, require_state=False):
        want = P.NAME_TO_CMD["SetlistPosition"]
        deadline = time.monotonic() + timeout_s
        while (remaining := deadline - time.monotonic()) > 0:
            self._collect(min(0.1, remaining))
            for frame in self._pending:
                cmd, obj, _raw, _pb = frame
                if cmd == want and obj is not None and obj.request_id == rid:
                    # A probe requires device state, so even an echo of the
                    # outgoing READ with the correct ID cannot prove liveness.
                    if require_state and not any(
                        obj.HasField(field) for field in
                        ("folder_key", "position", "key_in_downloads", "key_in_plugin_folder")
                    ):
                        continue
                    self._pending.remove(frame)
                    return self._pointer(obj)
        self._note_timeout()
        return None

    FAVORITE_KINDS = {"preset": 0, "ir": 1, "capture": 2}

    def list_recents_favorites(self, favorites=False, kind="preset", timeout_ms=3000):
        """RecentsFavorites READ. favorites=True -> favorites list, else recents.

        CorOS 4.1 split the list into three: presets, impulse responses and
        neural captures (64 entries each). `kind` picks one; on 4.0 the field
        does not exist and the device answers with the single combined list.
        Returns [{name, folder_key, folder_name, is_factory, is_plugin,
        product_key}]."""
        cls = P.message_class("RecentsFavorites")
        fields = [f.name for f in cls.DESCRIPTOR.fields]
        m = cls(action=P.ACTION["READ"])
        if "is_favorites" in fields:
            m.is_favorites = bool(favorites)
        if "type" in fields:
            m.type = self.FAVORITE_KINDS.get(str(kind).lower(), 0)
        if "request_id" in fields:
            m.request_id = self.next_request_id()
        _c, obj, _r = self.request("RecentsFavorites", m, timeout_ms=timeout_ms)
        if obj is None:
            return []
        return [{"name": it.name, "folder_key": it.folder_key,
                 "folder_name": it.folder_name,
                 "is_factory": getattr(it, "is_factory", False),
                 "is_plugin": getattr(it, "is_plugin", False),
                 "product_key": getattr(it, "product_key", "")} for it in obj.items]

    # -- device presets (CorOS 4.1): per-model saved settings --
    def list_model_presets(self, model_hash=None, timeout_ms=25000):
        """ModelPreset(71) READ -> every device preset the QC holds.

        One READ returns the whole index (~2750 factory entries in 4.1.0) as
        {id{value, is_factory, hash}, name, is_default}; `hash` is the model the
        preset belongs to, so filter by it for one block's presets.
        """
        msg = self.read_state("ModelPreset", timeout_ms=timeout_ms)
        out = []
        for pr in getattr(msg, "presets", []):
            if model_hash is not None and pr.id.hash != int(model_hash):
                continue
            out.append({"id": pr.id.value, "name": pr.name,
                        "model_hash": pr.id.hash,
                        "is_factory": pr.id.is_factory,
                        "is_default": pr.is_default})
        return out

    STOMP_TYPES = {"primary": 0, "secondary": 1}

    def assign_stomp(self, row, column, stomp_index, kind="primary",
                     momentary=None, settle_s=1.0):
        """Bind a footswitch (0-7 = A-H) to the block at (row, column).

        Decoded from Cortex Control's "Assign footswitch" menu: a **Grid**(1)
        UPDATE whose preset carries only `stomp_mode_assignments[]{row, column,
        stomp_index, type}` — no other grid state. `kind` is 'primary' (bypass,
        the default) or 'secondary'; SECONDARY is the CorOS 4.1 Dual Footswitch
        feature and only means something on devices that have a second function
        (Vintage Digital, Aeons Reverb).

        `momentary=True` makes the switch momentary rather than latching, via
        the preset's `stomp_is_momentary` map — the device reports that back as
        a separate echo.
        """
        if kind not in self.STOMP_TYPES:
            raise QCError(f"kind must be 'primary' or 'secondary', not {kind!r}")
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        a = g.preset.stomp_mode_assignments.add()
        a.row = int(row)
        a.column = int(column)
        a.stomp_index = int(stomp_index)
        if "type" in [f.name for f in a.DESCRIPTOR.fields]:
            a.type = self.STOMP_TYPES[kind]
        self.send("Grid", g)
        time.sleep(settle_s)
        if momentary is not None:
            # Must be its own message: the device answers an assignment with its
            # own stomp_is_momentary echo, which overwrites a flag sent alongside.
            m = P.message_class("Grid")()
            m.action = P.ACTION["UPDATE"]
            m.request_id = self.next_request_id()
            m.preset.stomp_is_momentary[int(stomp_index)] = bool(momentary)
            self.send("Grid", m)
            time.sleep(settle_s)

    def unassign_stomp(self, row, column, stomp_index, settle_s=1.0):
        """Unbind a footswitch from a block — a Grid **DELETE** naming the same
        assignment. The device also clears that switch's momentary flag."""
        g = P.message_class("Grid")()
        g.action = P.ACTION["DELETE"]
        g.request_id = self.next_request_id()
        a = g.preset.stomp_mode_assignments.add()
        a.row = int(row)
        a.column = int(column)
        a.stomp_index = int(stomp_index)
        self.send("Grid", g)
        time.sleep(settle_s)

    # -- settings presets: Global EQ and I/O Settings ride pseudo-models --
    SETTINGS_MODELS = {"global_eq": 4004, "io_settings": 31000}

    def load_settings_preset(self, target, preset_id, is_factory=True, settle_s=2.0):
        """Apply a Global EQ or I/O Settings preset (CorOS 4.1).

        These are device presets on pseudo-models — Global EQ is catalog hash
        4004 "Output Equalizer" (its 28 params line up 1:1 with GlobalEQ's 28
        parameter indices), I/O Settings is 31000 — but each is applied through
        its OWN message rather than the Grid: `GlobalEQ.model_preset_to_load` /
        `IOSettings.preset_to_load`.
        """
        if target not in self.SETTINGS_MODELS:
            raise QCError(f"target must be one of {sorted(self.SETTINGS_MODELS)}")
        command = "GlobalEQ" if target == "global_eq" else "IOSettings"
        field = "model_preset_to_load" if target == "global_eq" else "preset_to_load"
        m = P.message_class(command)()
        m.action = P.ACTION["UPDATE"]
        m.request_id = self.next_request_id()
        pid = getattr(m, field)
        pid.value = str(preset_id)
        pid.is_factory = bool(is_factory)
        pid.hash = self.SETTINGS_MODELS[target]
        self.send(command, m)
        time.sleep(settle_s)

    def read_global_eq(self):
        """[(parameter_index, value)] plus the bypass flag."""
        g = self.read_state("GlobalEQ", strict=True)
        pairs = [(p.parameter_index, p.value) for p in g.parameters]
        if (not g.HasField("bypassed") or len(pairs) != 28
                or {i for i, _ in pairs} != set(range(28))
                or any(not math.isfinite(value) for _, value in pairs)):
            raise QCError("incomplete Global EQ snapshot")
        return pairs, bool(g.bypassed)

    def write_global_eq(self, params, bypassed=None, settle_s=1.5):
        """Write Global EQ parameters back — the restore path for a preset load."""
        m = P.message_class("GlobalEQ")()
        m.action = P.ACTION["UPDATE"]
        m.request_id = self.next_request_id()
        for index, value in params:
            pp = m.parameters.add()
            pp.parameter_index = int(index)
            pp.value = float(value)
        if bypassed is not None:
            m.bypassed = bool(bypassed)
        self.send("GlobalEQ", m)
        time.sleep(settle_s)

    def set_io_port(self, kind, port_id, settle_s=1.5, **fields):
        """Set individual hardware I/O port fields (`kind` 'in' or 'out').

        **Send only the fields you are changing.** A full port record — every
        field at once, e.g. a protobuf CopyFrom of one the device sent — is
        silently rejected, which is what makes I/O writes look impossible. One
        field per call is always safe.
        """
        if kind not in ("in", "out"):
            raise QCError("kind must be 'in' or 'out'")
        m = P.message_class("IOSettings")()
        m.action = P.ACTION["UPDATE"]
        m.request_id = self.next_request_id()
        port = (m.settings.in_port if kind == "in" else m.settings.out_port).add()
        setattr(port, f"{'input' if kind == 'in' else 'output'}_port_id", int(port_id))
        valid = {f.name for f in port.DESCRIPTOR.fields}
        unknown = [n for n in fields if n not in valid]
        if unknown:
            raise QCError(f"{sorted(unknown)} not settable on an {kind} port; "
                          f"it has {sorted(valid)}")
        for name, value in fields.items():
            setattr(port, name, value)
        self.send("IOSettings", m)
        time.sleep(settle_s)

    def select_model_slot(self, row, column, timeout_ms=3000):
        """Tell the device which grid slot's editor is open, and read back which
        device preset that block currently holds.

        The device tracks exactly **one** active slot for device-preset writes —
        Cortex Control sends this the moment a block editor opens, and the
        firmware's own comment says the loaded-preset field "is correct only for
        the open panel / selected grid slot". Saving without it is silently
        ignored, because the device has no idea which block you mean.

        `ModelPreset`(71) with **no action field** (CREATE=0) plus loaded_row /
        loaded_column. Returns {"value", "is_factory", "hash"} — a value of
        "SpecialFactoryModelPresetID" means the block's settings don't match any
        saved preset.
        """
        cls = P.message_class("ModelPreset")
        m = cls()
        m.request_id = self.next_request_id()
        m.loaded_row = int(row)
        m.loaded_column = int(column)
        _c, obj, _r = self.request("ModelPreset", m, timeout_ms=timeout_ms)
        pid = getattr(obj, "loaded_preset_id", None)
        if pid is None:
            return None
        return {"value": pid.value, "is_factory": pid.is_factory, "hash": pid.hash}

    def save_model_preset(self, row, column, name, model_hash,
                          is_default=False, timeout_ms=5000):
        """Save the block at (row, column)'s current settings as a **user device
        preset** (max 32 per device). Decoded from Cortex Control's own
        "Save Current Parameters as…".

        Two steps: select the slot (above), then `ModelPreset`(71) — again with
        no action field — carrying `presets[0]{id{is_factory:false, hash}, name,
        is_default}`. Note there is no payload of parameter values and no
        `create_from_*`: the device snapshots the selected block itself. Returns
        the created preset's id.
        """
        self.select_model_slot(row, column)
        cls = P.message_class("ModelPreset")
        m = cls()
        m.request_id = self.next_request_id()
        pr = m.presets.add()
        pr.id.is_factory = False
        pr.id.hash = int(model_hash)
        pr.name = name
        pr.is_default = bool(is_default)
        rid = m.request_id
        _c, obj, _r = self.request("ModelPreset", m, timeout_ms=timeout_ms)
        # request() falls back to a command-only match, and the device broadcasts
        # its whole 2700-entry preset index unprompted — without the id check a
        # REFUSED save would report some factory preset as the one just created.
        if obj is None or int(getattr(obj, "request_id", 0) or 0) != rid:
            return None
        for created in getattr(obj, "presets", []):
            if created.id.is_factory:
                continue
            return {"id": created.id.value, "name": created.name,
                    "model_hash": created.id.hash,
                    "is_default": created.is_default}
        return None

    def delete_model_preset(self, preset_id, model_hash, timeout_ms=5000):
        """Delete a **user** device preset. Factory presets can't be removed."""
        cls = P.message_class("ModelPreset")
        m = cls()
        m.action = P.ACTION["DELETE"]
        m.request_id = self.next_request_id()
        pr = m.presets.add()
        pr.id.value = str(preset_id)
        pr.id.is_factory = False
        pr.id.hash = int(model_hash)
        self.send("ModelPreset", m)
        time.sleep(1.0)

    def load_model_preset(self, row, column, model_hash, preset_id,
                          is_factory=True, settle_s=1.5):
        """Apply a device preset to the block at (row, column).

        Not a ModelPreset(71) write — the device takes this as a **Grid UPDATE**
        with `update_type=MODEL_PRESET`, the preset id in `model_preset_to_load`,
        and a one-block grid naming the target (verified on 4.1.0).
        """
        g = P.message_class("Grid")()
        g.action = P.ACTION["UPDATE"]
        g.request_id = self.next_request_id()
        g.update_type = 1                       # GridMessage.UpdateType.MODEL_PRESET
        g.model_preset_to_load.value = str(preset_id)
        g.model_preset_to_load.is_factory = bool(is_factory)
        g.model_preset_to_load.hash = int(model_hash)
        ch = g.preset.chains.add()
        ch.row = int(row)
        mm = ch.models.add()
        mm.hash = int(model_hash)
        mm.column = int(column)
        self.send("Grid", g)
        time.sleep(settle_s)

    def read_state(self, command, timeout_ms=2500, strict=False):
        self._require_direct_handle()
        if command in ("Version", P.NAME_TO_CMD["Version"]):
            if getattr(self, "_version_info", b"") or self.bridge or self.attached:
                return self._cached_version()
        cls = P.message_class(command)
        msg = cls()
        if "action" in [f.name for f in cls.DESCRIPTOR.fields]:
            msg.action = P.ACTION["READ"]
        if "request_id" in [f.name for f in cls.DESCRIPTOR.fields]:
            msg.request_id = self.next_request_id()
        _c, obj, _r = self.request(command, msg, timeout_ms=timeout_ms, strict=strict,
                                   look_s=READ_LOOK_S)
        return obj
