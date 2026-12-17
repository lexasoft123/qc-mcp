"""A READ looks for its reply often; a write keeps its pause."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from qc_mcp import protocol as P  # noqa: E402
from qc_mcp.transport import READ_LOOK_S, QuadCortex


class Reply:
    """A device that answers the moment it is asked, and records how long each look waited."""
    def __init__(self):
        self.waits = []


def session():
    qc = QuadCortex(io=object())
    io = Reply()

    def send(command, message=None, raw=None):
        reply = P.message_class(command)(request_id=message.request_id, action=P.ACTION["UPDATE"])
        if command == "RecallPreset":
            for _ in range(4):
                reply.preset.chains.add()
        payload = reply.SerializeToString()
        qc._pending.append((P.NAME_TO_CMD[command], reply, payload, payload))
    qc.send = send
    qc._collect = io.waits.append
    qc._require_direct_handle = lambda: None
    return qc, io


def test_reads_look_often():
    for read in (lambda qc: qc.read_message("PresetDirty"), lambda qc: qc.read_state("Scene"),
                 lambda qc: qc.get_current_preset()):
        qc, io = session()
        assert read(qc) is not None
        assert io.waits == [READ_LOOK_S]


def test_other_requests_keep_their_pause():
    qc, io = session()
    qc.request("Scene", P.message_class("Scene")(request_id=7, action=P.ACTION["UPDATE"]))
    assert io.waits == [0.1]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
    print(f"{len(fns)}/{len(fns)} passed")
