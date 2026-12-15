"""How each QuadCortex reader picks its reply out of what the device sends.

These pin today's matching rules through the shared fake device, one reader
at a time, so a change to how incoming frames are buffered has to keep them.
Each test scripts the frames, calls the public reader, and checks what it
returned and what a later reader can still get. `buffered()` is the only
place that looks inside the transport's buffer. No device needed.
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from fakedevice import FakeQuadCortex, keep_protocol_version  # noqa: E402
from qc_mcp import protocol as P  # noqa: E402
from qc_mcp import transport as T  # noqa: E402

SCENE = P.NAME_TO_CMD["Scene"]
GRID = P.NAME_TO_CMD["Grid"]
UNPARSEABLE = b"\xff\xff\xff"


def buffered(qc):
    """(command, decoded message or None) for every frame still buffered."""
    return [(cmd, obj) for cmd, obj, _raw, _pb in qc._pending]


def recall_preset(rid, name):
    msg = P.message_class("RecallPreset")(action=P.ACTION["UPDATE"], request_id=rid)
    msg.preset.name = name
    for row in range(4):
        msg.preset.chains.add(row=row)
    return msg


class ReplyMatchingTest(unittest.TestCase):
    def setUp(self):
        keep_protocol_version(self)
        self.fake = FakeQuadCortex()
        self.qc = T.QuadCortex(io=self.fake)
        self.qc.open()

    def scene_read(self):
        return P.message_class("Scene")(action=P.ACTION["READ"],
                                        request_id=self.qc.next_request_id())

    # -- request() --
    def test_a_reply_is_taken_and_everything_else_stays_once(self):
        self.fake.push("CPULoad", cpu_total_load=40)
        self.fake.push("Scene", action=P.ACTION["UPDATE"], selected_scene=5)                   # the device's own
        self.fake.on("Scene", lambda m: self.fake.reply(m, selected_scene=3))
        _cmd, obj, _raw = self.qc.request("Scene", self.scene_read(), timeout_ms=500)
        self.assertEqual(obj.selected_scene, 3)
        self.fake.on("Scene", None)
        self.assertEqual(self.qc.read_message("CPULoad", timeout_ms=100).cpu_total_load, 40)
        self.assertEqual(self.qc.read_message("Scene", timeout_ms=100).selected_scene, 5)
        self.assertIsNone(self.qc.read_message("Scene", timeout_ms=100))

    def test_without_our_id_a_frame_of_the_kind_is_the_fallback_unless_strict(self):
        self.fake.push("Scene", selected_scene=6)
        _cmd, obj, _raw = self.qc.request("Scene", self.scene_read(), timeout_ms=200)
        self.assertEqual(obj.selected_scene, 6)
        self.fake.push("Scene", selected_scene=6)
        with self.assertRaises(T.QCError):
            self.qc.request("Scene", self.scene_read(), timeout_ms=200, strict=True)

    def test_a_stale_reply_with_another_id_is_discarded(self):
        self.fake.push("Scene", request_id=999, selected_scene=1)
        self.fake.on("Scene", lambda m: self.fake.reply(m, selected_scene=2))
        _cmd, obj, _raw = self.qc.request("Scene", self.scene_read(), timeout_ms=500)
        self.assertEqual(obj.selected_scene, 2)
        self.assertEqual(buffered(self.qc), [])

    def test_an_unparseable_fallback_takes_every_unparseable_frame_with_it(self):
        # Today's behaviour, pinned so a change to it is deliberate: the frame
        # used as the fallback is removed by matching "no decoded message",
        # which also removes an unrelated unparseable frame of another kind.
        self.fake.push_raw("Grid", UNPARSEABLE)
        self.fake.push_raw("Scene", UNPARSEABLE)
        cmd, obj, _raw = self.qc.request("Scene", self.scene_read(), timeout_ms=200)
        self.assertEqual((cmd, obj), (SCENE, None))        # it did reach the fallback
        self.assertEqual(buffered(self.qc), [])

    # -- read_message() --
    def test_read_message_takes_the_oldest_frame_of_the_kind_unless_strict(self):
        self.fake.push("Scene", request_id=999, selected_scene=1)
        self.fake.on("Scene", lambda m: self.fake.reply(m, selected_scene=2))
        self.assertEqual(self.qc.read_message("Scene", timeout_ms=300).selected_scene, 1)
        self.assertEqual(self.qc.read_message("Scene", timeout_ms=300, strict=True).selected_scene, 2)

    def test_a_strict_io_settings_read_skips_the_write_echo(self):
        def answer(m):
            self.fake.push("IOSettings", request_id=m.request_id - 1, action=P.ACTION["UPDATE"],
                           xlr1_2_linked=True)                    # echo of an earlier write
            self.fake.reply(m, out3_4_linked=True)
        self.fake.on("IOSettings", answer)
        reply = self.qc.read_message("IOSettings", timeout_ms=300)
        self.assertTrue(reply.out3_4_linked)
        self.assertFalse(reply.xlr1_2_linked)

    # -- latest_broadcast() --
    def test_latest_broadcast_ignores_what_was_queued_before_it(self):
        self.fake.push("CPULoad", cpu_total_load=10)
        self.assertIsNone(self.qc.read_message("Mode", timeout_ms=50))   # buffers the 10
        self.fake.push("CPULoad", cpu_total_load=20)
        self.fake.push("CPULoad", cpu_total_load=30, read=1)
        got = self.qc.latest_broadcast("CPULoad", hold_s=0.1, settle_s=0.01)
        self.assertEqual([m.cpu_total_load for m in got], [20, 30])

    # -- list_directory() --
    def test_list_directory_drains_the_folder_stream_and_leaves_the_rest(self):
        def answer(m):
            for n, name in enumerate(("A", "B", "C")):
                folder = P.message_class("File")(action=P.ACTION["UPDATE"], request_id=m.request_id)
                folder.folder.key = f"/presets/{name}"
                folder.folder.name = name
                self.fake.push("File", folder, read=n)
            self.fake.push("Scene", action=P.ACTION["UPDATE"], selected_scene=7)
        self.fake.on("File", answer)
        catalog = self.qc.list_directory(timeout_ms=3000, quiet_ms=50)
        self.assertEqual([f["name"] for f in catalog["presets"]], ["A", "B", "C"])
        self.assertEqual(self.qc.read_message("Scene", timeout_ms=100).selected_scene, 7)

    # -- add_block() --
    def test_add_block_takes_the_grid_echo_holding_its_model(self):
        def echo(m):
            grid = P.message_class("Grid")(action=P.ACTION["UPDATE"])
            chain = grid.preset.chains.add(row=1)
            chain.models.add(hash=12013, column=2)
            self.fake.push("Grid", grid)
        self.fake.on("Grid", echo)
        self.assertEqual(self.qc.add_block(12013, row=1, column=2, wait_echo_ms=300),
                         {"row": 1, "column": 2, "hash": 12013})

    def test_add_block_without_an_echo_returns_none(self):
        self.assertIsNone(self.qc.add_block(12013, wait_echo_ms=100))

    # -- get_current_preset() --
    def test_a_stale_recall_broadcast_does_not_answer_a_preset_read(self):
        def answer(m):
            self.fake.push("RecallPreset", recall_preset(m.request_id - 1, "Saved One"))
            self.fake.push("RecallPreset", recall_preset(m.request_id, "Newly Recalled"))
        self.fake.on("RecallPreset", answer)
        self.assertEqual(self.qc.get_current_preset(timeout_ms=500).name, "Newly Recalled")

    # -- check_direct() and its pointer read --
    def test_a_pointer_probe_skips_an_echo_without_state(self):
        def answer(m):
            self.fake.push("SetlistPosition", m)                     # echo, our id, no state
            self.fake.reply(m, folder_key="/presets/My Presets", position=2)
        self.fake.on("SetlistPosition", answer)
        self.assertTrue(self.qc.check_direct())

    def test_a_pointer_probe_answered_only_by_an_echo_fails(self):
        self.fake.on("SetlistPosition", lambda m: self.fake.push("SetlistPosition", m))
        self.assertFalse(self.qc.check_direct())


class SessionSniffTest(unittest.TestCase):
    """A shared handle rides a session that is already streaming, and makes its
    own when the wire is silent."""

    def setUp(self):
        keep_protocol_version(self)

    def open_shared(self, fake):
        with patch.object(T, "open_hid", return_value=fake):
            qc = T.QuadCortex(share=True).open()
        self.addCleanup(qc.close)
        return qc

    def test_traffic_on_the_wire_means_riding(self):
        fake = FakeQuadCortex()
        fake.push("Version", fake.version_message())               # the app's session
        fake.push("Version", fake.version_message(), read=1)
        qc = self.open_shared(fake)
        self.assertTrue(qc.riding)
        self.assertEqual(fake.messages("ResetCommsBuffers"), [])

    def test_silence_means_our_own_session(self):
        fake = FakeQuadCortex()
        qc = self.open_shared(fake)
        self.assertFalse(qc.riding)
        self.assertTrue(fake.messages("ResetCommsBuffers"))


if __name__ == "__main__":
    unittest.main()
