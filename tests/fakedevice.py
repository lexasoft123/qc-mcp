"""A Quad Cortex at the HID-report level, shared by the offline tests.

`QuadCortex` talks to it through the same interface as a real transport
(`open`, `set_report`, `read_reports`, `close`, `cached_version`, `released`),
so a test drives the real reply handling instead of writing into its buffer.
The fake decodes every host report into a protobuf message, records it, and
answers with device-to-host frames built by the project's own encoder.

Two ways in:

    qc = QuadCortex(io=fake)      # attached: no handshake or heartbeat; the
                                  # firmware comes from fake.cached_version()

    with patch.object(T, "open_hid", return_value=fake):
        qc = QuadCortex().open()  # direct: real handshake and heartbeat

Script what the device sends with `push` (any message, on any later read),
`push_raw` (a frame whose body does not parse), `reply` (a response echoing a
request's id) and `on` (a responder called for every host message of a kind).
Each read of the fake delivers only what was scheduled for it, so a test
controls whether a frame arrives before a wait starts or during it.

Not named test_*.py on purpose: CI runs every such file as a test. Scripts
import it as `from fakedevice import FakeQuadCortex`, since a script's own
directory is first on sys.path.
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from qc_mcp import protocol as P  # noqa: E402


class FakeQuadCortex:
    BENIGN_WRITE_CODES = frozenset({0, 0xE0005000})

    def __init__(self, firmware="4.1.1", device_id="fake-unit", serial="fake-serial"):
        self.firmware = firmware
        self.device_id = device_id
        self.serial = serial
        self.released = False
        self.opened = False
        self.closed = False
        self.sent = []           # (command name, decoded message), in send order
        self.reads = 0           # read_reports calls so far
        self._rx = P.Reassembler()
        self._lock = threading.Lock()
        self._schedule = {}      # read number -> [(report_id, report)]
        self._responders = {}
        self.on("Version", self._answer_version)

    # -- the transport interface QuadCortex uses --
    def open(self):
        self.opened = True

    def close(self):
        self.closed = True

    def cached_version(self):
        return self.version_message().SerializeToString()

    def set_report(self, report_id, data, include_id=False):
        with self._lock:
            messages = []
            for raw in self._rx.feed(bytes([report_id]) + bytes(data), has_report_id=True):
                cmd, pb, _hash = P.decode_message(raw)
                command = P.COMMANDS.get(cmd, cmd)
                message = P.message_class(command).FromString(pb)
                self.sent.append((command, message))
                messages.append((command, message))
        # Outside the lock: a responder schedules replies, which takes it again.
        for command, message in messages:
            responder = self._responders.get(command)
            if responder is not None:
                responder(message)
        return 0

    def read_reports(self, timeout=0.1):
        # Every wait loop in QuadCortex is deadline-based: return quickly rather
        # than sleep the whole timeout, or a test waits real seconds per read.
        time.sleep(min(timeout, 0.002))
        with self._lock:
            number = self.reads
            self.reads += 1
            return self._schedule.pop(number, [])

    # -- scripting what the device sends --
    def push(self, command, message=None, *, read=0, spread=False, **fields):
        """Send `message` (or a new one built from `fields`) on a later read.

        `read=0` delivers it on the next read_reports call, `read=1` on the one
        after, and so on. `spread=True` puts each report of a multi-report
        message on its own read, so the message arrives split across reads.
        """
        if message is None:
            message = P.message_class(command)(**fields)
        self._schedule_frame(command, message.SerializeToString(), read, spread)
        return message

    def push_raw(self, command, payload, *, read=0):
        """Send a frame of `command` whose body is `payload` as given, so a
        body that does not parse arrives just as the device could send it."""
        self._schedule_frame(command, payload, read, False)

    def reply(self, request, *, read=0, **fields):
        """Answer `request` with a message of its kind carrying its request_id."""
        fields.setdefault("request_id", request.request_id)
        if "action" in type(request).DESCRIPTOR.fields_by_name:
            fields.setdefault("action", P.ACTION["UPDATE"])
        return self.push(command_of(request), read=read, **fields)

    def on(self, command, responder):
        """Call `responder(message)` for every host message of `command`.
        Pass None to stop responding."""
        if responder is None:
            self._responders.pop(command, None)
        else:
            self._responders[command] = responder

    def messages(self, command):
        """Every message of `command` the host sent, in order."""
        with self._lock:
            return [message for name, message in self.sent if name == command]

    def version_message(self):
        return P.message_class("Version")(action=P.ACTION["UPDATE"],
                                          zenos_git_hash=self.firmware,
                                          device_serial_number=self.serial)

    # -- internals --
    def _answer_version(self, message):
        if message.action == P.ACTION["READ"]:
            reply = self.version_message()
            reply.request_id = message.request_id
            self.push("Version", reply)

    def _schedule_frame(self, command, payload, read, spread):
        reports = P.message_to_reports(P.encode_message(command, payload),
                                       report_id=P.REPORT_QC_TO_HOST)
        with self._lock:
            for n, report in enumerate(reports):
                slot = self.reads + read + (n if spread else 0)
                self._schedule.setdefault(slot, []).append((P.REPORT_QC_TO_HOST, report))

def command_of(message):
    """The command name a message travels under (`SceneMessage` -> "Scene")."""
    return type(message).DESCRIPTOR.name[:-len("Message")]


def keep_protocol_version(testcase):
    """Restore the process-wide protocol generation when `testcase` ends.

    A direct-mode open() selects the schema for the firmware the fake reports,
    and that choice is global: without this, one test changes what every later
    test in the process encodes and decodes."""
    previous = P.active_version()
    testcase.addCleanup(P.set_version, previous)
