"""Offline unit tests for qc_mcp.leveling — the dB calibration the preset-leveling
bench is built on, and how it reads a lane's output block. Fakes stand in for the
decoded protobuf, so this needs no device."""
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from qc_mcp import leveling  # noqa: E402


class _Val:
    def __init__(self, v):
        self.float_value = v


class _Param:
    def __init__(self, v, scenes=8):
        # one entry per scene; a list of values makes a per-scene param
        self.param_values = [_Val(x) for x in v] if isinstance(v, list) \
            else [_Val(v) for _ in range(scenes)]


class _Block:
    def __init__(self, *values):
        self.hash = leveling.LANE_OUTPUT_HASH
        self.params = [_Param(v) for v in values]


class _Model:
    def __init__(self, h):
        self.hash = h


class _Chain:
    """A grid row as a whole-preset READ delivers it: `row` is 0 and the array
    position carries the index."""

    def __init__(self, out_portid, block, models=()):
        self.row = 0
        self.out_portid = out_portid
        self.output_control = [block] if block else []
        self.models = [_Model(h) for h in models]


class TestCalibration(unittest.TestCase):
    """0.5 reads -14.0 dB in Cortex Control and the untouched default
    0.769230783 is 0 dB; those two points are what pin -40..+12."""

    def test_anchor_points(self):
        self.assertAlmostEqual(leveling.db_of(0.5), -14.0, places=4)
        self.assertAlmostEqual(leveling.db_of(0.769230783), 0.0, places=4)
        self.assertAlmostEqual(leveling.db_of(0.0), -40.0, places=4)
        self.assertAlmostEqual(leveling.db_of(1.0), 12.0, places=4)

    def test_range_is_what_the_bench_reports(self):
        self.assertEqual(leveling.db_range(), (-40.0, 12.0))

    def test_round_trip(self):
        for db in (-40.0, -14.0, -3.5, 0.0, 6.25, 12.0):
            self.assertAlmostEqual(leveling.db_of(leveling.norm_of(db)), db, places=4)

    def test_unity_is_not_the_middle_of_the_dial(self):
        # the trap a symmetric guess falls into: 0 dB is 10/13 up, not halfway
        self.assertAlmostEqual(leveling.norm_of(0.0), 10 / 13, places=6)


def _lane_db(block, scene):
    return leveling._lane(0, _Chain(19, block), scene)["db"]


class TestLane(unittest.TestCase):
    def test_reads_volume_pan_and_switches(self):
        # VOLUME 0.5, PAN 0.35, MUTE off, SOLO off
        lane = leveling._lane(2, _Chain(19, _Block(0.5, 0.35, 0.0, 0.0), models=(1, 0, 2)))
        self.assertEqual(lane["row"], 2)          # position, not chain.row
        self.assertEqual(lane["db"], -14.0)
        self.assertEqual(lane["pan"], -15)        # the app shows this as "15 L"
        self.assertFalse(lane["mute"])
        self.assertEqual(lane["out"], "Multi Out")
        self.assertEqual(lane["blocks"], 2)       # hash 0 is an empty slot

    def test_merge_bus_is_active_but_not_physical(self):
        """A mix bus feeds another row, so the master knob must skip it."""
        lane = leveling._lane(1, _Chain(16, _Block(0.769230783, 0.5, 0.0, 0.0)))
        self.assertTrue(lane["active"])
        self.assertFalse(lane["physical"])
        self.assertEqual(lane["db"], 0.0)

    def test_unrouted_lane_is_neither(self):
        lane = leveling._lane(3, _Chain(0, _Block(0.5, 0.5, 0.0, 0.0)))
        self.assertFalse(lane["active"])
        self.assertFalse(lane["physical"])

    def test_mute_and_solo_flags(self):
        lane = leveling._lane(0, _Chain(19, _Block(0.5, 0.5, 1.0, 1.0)))
        self.assertTrue(lane["mute"])
        self.assertTrue(lane["solo"])

    def test_reads_the_active_scene_not_always_scene_a(self):
        """Output level can be scened; showing scene A's value while the device
        is on scene C would report a level the rig is not playing at."""
        vols = [0.5] * 8
        vols[2] = 0.769230783                     # scene C sits at 0 dB
        block = _Block(vols, 0.5, 0.0, 0.0)
        self.assertEqual(_lane_db(block, scene=0), -14.0)
        self.assertEqual(_lane_db(block, scene=2), 0.0)

    def test_scene_beyond_the_stored_values_falls_back(self):
        block = _Block(0.5, 0.5, 0.0, 0.0)
        self.assertEqual(_lane_db(block, scene=99), -14.0)

    def test_row_without_an_output_block_is_skipped(self):
        self.assertIsNone(leveling._lane(0, _Chain(19, None)))


class TestOpenVerifiesRecall(unittest.TestCase):
    def _device(self, actual_folder="f", actual_slot=7):
        from qc_mcp import protocol as P, preset
        from qc_mcp.transport import QuadCortex
        qc = QuadCortex(io=object())
        sent = []
        qc._collect = lambda _: None
        bp = preset.BinaryPreset()
        bp.name = "Wanted"
        for _ in range(4):
            bp.chains.add()

        def frame(command, message):
            qc._pending.append((P.NAME_TO_CMD[command], message, b"",
                                message.SerializeToString()))

        def send(command, m):
            sent.append((command, m.action))
            if command == "SetlistPosition":
                # Even a late reply naming the desired slot cannot count without
                # the request ID assigned to this specific write.
                frame(command, type(m)(request_id=m.request_id - 1, folder_key="f", position=7))
                frame(command, type(m)(request_id=m.request_id,
                                       folder_key=actual_folder, position=actual_slot))
            elif command == "RecallPreset":
                stale = P.message_class(command)(request_id=m.request_id - 1)
                stale.preset.CopyFrom(bp)
                stale.preset.name = "Saved One"
                frame(command, stale)
                frame(command, P.message_class(command)(request_id=m.request_id, preset=bp))

        qc.send = send
        qc.read_state = lambda *_a, **_k: None
        return qc, sent

    def test_stale_reply_is_ignored_and_empty_grid_is_valid(self):
        qc, sent = self._device()
        st = leveling.Bench(qc).open("f", 7)
        self.assertEqual(st["name"], "Wanted")
        self.assertEqual(st["position"], 7)
        self.assertEqual([c for c, _ in sent], [
            "SetlistPosition", "SetlistPosition", "RecallPreset", "SetlistPosition"])

    def test_wrong_folder_or_slot_is_rejected_before_grid_read(self):
        from qc_mcp.transport import QCError
        for folder, slot in (("other", 7), ("f", 8)):
            qc, sent = self._device(folder, slot)
            with self.assertRaisesRegex(QCError, "Recall unconfirmed"):
                leveling.Bench(qc).open("f", 7)
            self.assertEqual([c for c, _ in sent], ["SetlistPosition"] * 3)


class TestDeviceDirectory(unittest.TestCase):
    def test_empty_slots_are_distinct_from_a_failed_directory_read(self):
        qc = Mock(device_id="fixture")
        qc.list_directory.side_effect = [
            {"presets": [{"key": "mine", "files": []}]},
            {"presets": []},
            RuntimeError("device offline"),
        ]
        bench = leveling.Bench(qc)
        with patch.object(leveling, "_save_snapshot") as save:
            self.assertEqual(bench.folders(refresh=True), [])
            with self.assertRaisesRegex(RuntimeError, "preset directory"):
                bench.folders(refresh=True)
            with self.assertRaisesRegex(RuntimeError, "device offline"):
                bench.folders(refresh=True)
            save.assert_called_once()

    def test_bench_fallback_reads_only_the_selected_devices_catalog(self):
        def device(device_id):
            qc = Mock(device_id=device_id)
            qc.list_directory.return_value = {"presets": [
                {"key": "shared-folder", "files": [{"index": 0, "name": device_id}]}
            ]}
            return qc

        first, second = device("first"), device("second")
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
                "QC_CATALOG_JSON": os.path.join(temp, "catalog.json")}):
            self.assertEqual(leveling.Bench(first).folders()[0]["presets"][0]["name"], "first")
            self.assertEqual(leveling.Bench(second).folders()[0]["presets"][0]["name"], "second")
            first.list_directory.side_effect = RuntimeError("device offline")
            self.assertEqual(leveling.Bench(first).folders()[0]["presets"][0]["name"], "first")
            first.list_directory.assert_called_once()
            second.list_directory.assert_called_once()


if __name__ == "__main__":
    r = unittest.main(exit=False, verbosity=0).result
    total = r.testsRun
    print(f"{total - len(r.failures) - len(r.errors)}/{total} passed")
    sys.exit(1 if (r.failures or r.errors) else 0)
