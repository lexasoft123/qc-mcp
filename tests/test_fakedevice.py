"""The shared fake Quad Cortex (tests/fakedevice.py) behaves like the device
where the reply-matching tests depend on it."""
import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from fakedevice import FakeQuadCortex, buffered, keep_protocol_version  # noqa: E402
from qc_mcp import protocol as P  # noqa: E402
from qc_mcp import transport as T  # noqa: E402

SCENE = P.NAME_TO_CMD["Scene"]


class FakeDeviceTest(unittest.TestCase):
    def setUp(self):
        keep_protocol_version(self)
        self.fake = FakeQuadCortex()
        self.qc = T.QuadCortex(io=self.fake)

    def test_host_messages_are_decoded_and_recorded(self):
        msg = P.message_class("Scene")(action=P.ACTION["READ"], request_id=77)
        self.qc.send("Scene", msg)
        self.assertEqual(self.fake.messages("Scene"), [msg])

    def test_a_reply_echoes_the_request_id(self):
        self.fake.on("Scene", lambda m: self.fake.reply(m, selected_scene=4))
        msg = P.message_class("Scene")(action=P.ACTION["READ"], request_id=self.qc.next_request_id())
        _cmd, obj, _raw = self.qc.request("Scene", msg, timeout_ms=500, strict=True)
        self.assertEqual((obj.request_id, obj.selected_scene), (msg.request_id, 4))

    def test_a_frame_arrives_on_the_read_it_was_scheduled_for(self):
        self.fake.push("Scene", read=1, selected_scene=2)
        self.qc._collect(0)
        self.assertEqual(buffered(self.qc), [])
        self.qc._collect(0)
        self.assertEqual([obj.selected_scene for _cmd, obj in buffered(self.qc)], [2])

    def test_fast_reads_wait_for_the_matching_reply_across_generations(self):
        for version in P.PROTOCOL_VERSIONS:
            P.set_version(version)
            for read in ("read_state", "read_message"):
                with self.subTest(version=version, read=read):
                    fake = FakeQuadCortex(firmware=version)
                    qc = T.QuadCortex(io=fake)
                    fake.push("Scene", request_id=17, selected_scene=1)
                    fake.on("Scene", lambda m: fake.reply(m, read=2, selected_scene=4))
                    result = getattr(qc, read)("Scene", strict=True, timeout_ms=500)
                    self.assertEqual(result.selected_scene, 4)
                    self.assertEqual(fake.reads, 3)

    def test_a_message_split_across_reads_is_reassembled(self):
        preset = P.message_class("RecallPreset")(action=P.ACTION["UPDATE"], request_id=5)
        preset.preset.name = "x" * 400
        self.fake.push("RecallPreset", preset, spread=True)
        for _ in range(3):
            self.qc._collect(0)
        self.assertEqual(buffered(self.qc), [])
        for _ in range(5):
            self.qc._collect(0)
        self.assertEqual([obj.preset.name for _cmd, obj in buffered(self.qc)], ["x" * 400])

    def test_a_body_that_does_not_parse_is_buffered_without_a_message(self):
        self.fake.push_raw("Scene", b"\xff\xff\xff")
        self.qc._collect(0)
        self.assertEqual(buffered(self.qc), [(SCENE, None)])

    def test_attached_open_takes_the_firmware_from_the_cache(self):
        self.qc.open()
        self.assertEqual(self.qc.firmware, "4.1.1")
        self.assertEqual(self.fake.messages("Version"), [])

    def test_direct_open_runs_the_handshake_and_heartbeat(self):
        fake = FakeQuadCortex()
        with patch.object(T, "open_hid", return_value=fake):
            qc = T.QuadCortex().open()
        try:
            self.assertEqual(qc.firmware, "4.1.1")
            self.assertTrue(fake.messages("ResetCommsBuffers"))
            deadline = time.time() + 2
            while not fake.messages("KeepAlive") and time.time() < deadline:
                time.sleep(0.05)
            self.assertTrue(fake.messages("KeepAlive"))
        finally:
            qc.close()
        self.assertTrue(fake.closed)


if __name__ == "__main__":
    unittest.main()
