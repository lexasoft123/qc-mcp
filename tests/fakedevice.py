"""A Quad Cortex at the HID-report level, shared by the offline tests.

`QuadCortex` talks to it through the same interface as a real transport,
so a test drives the real reply handling instead of writing into its buffer.

Two ways in:

    qc = QuadCortex(io=fake)      # attached: no handshake or heartbeat; the
                                  # firmware comes from fake.cached_version()

    with patch.object(T, "open_hid", return_value=fake):
        qc = QuadCortex().open()  # direct: real handshake and heartbeat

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

# How long a read of the fake blocks. QuadCortex's wait loops are deadline-based,
# so a read that slept its whole timeout would make every test wait real seconds.
READ_DELAY_S = 0.002


def command_of(message):
    """The command name a message travels under (`SceneMessage` -> "Scene")."""
    return type(message).DESCRIPTOR.name[:-len("Message")]


class FakeQuadCortex:
    BENIGN_WRITE_CODES = frozenset({0, 0xE0005000})

    def __init__(self, firmware="4.1.1", device_id="fake-unit", serial="fake-serial"):
        self.firmware = firmware
        self.device_id = device_id
        self.serial = serial
        self.released = False
        self.closed = False
        self.sent = []
        self.reads = 0
        self._rx = P.Reassembler()
        self._lock = threading.Lock()
        self._schedule = {}
        self._responders = {}
        self.on("Version", self._answer_version)

    def open(self):
        pass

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
        for command, message in messages:
            responder = self._responders.get(command)
            if responder is not None:
                responder(message)
        return 0

    def read_reports(self, timeout=0.1):
        time.sleep(min(timeout, READ_DELAY_S))
        with self._lock:
            number = self.reads
            self.reads += 1
            return self._schedule.pop(number, [])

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
        self._schedule_frame(command, payload, read, False)

    def reply(self, request, *, read=0, **fields):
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
        with self._lock:
            return [message for name, message in self.sent if name == command]

    def version_message(self):
        return P.message_class("Version")(action=P.ACTION["UPDATE"],
                                          zenos_git_hash=self.firmware,
                                          device_serial_number=self.serial)

    def _answer_version(self, message):
        if message.action == P.ACTION["READ"]:
            self.reply(message, zenos_git_hash=self.firmware,
                       device_serial_number=self.serial)

    def _schedule_frame(self, command, payload, read, spread):
        reports = P.message_to_reports(P.encode_message(command, payload),
                                       report_id=P.REPORT_QC_TO_HOST)
        with self._lock:
            for n, report in enumerate(reports):
                slot = self.reads + read + (n if spread else 0)
                self._schedule.setdefault(slot, []).append((P.REPORT_QC_TO_HOST, report))


def buffered(qc):
    """(command, decoded message or None) for every frame `qc` has received and
    not yet consumed. The one place the tests look inside the transport's buffer."""
    return [(cmd, obj) for cmd, obj, _raw, _pb in qc._pending]


def keep_protocol_version(testcase):
    """Restore the process-wide protocol generation when `testcase` ends.

    A direct-mode open() selects the schema for the firmware the fake reports,
    and that choice is global: without this, one test changes what every later
    test in the process encodes and decodes."""
    previous = P.active_version()
    testcase.addCleanup(P.set_version, previous)
