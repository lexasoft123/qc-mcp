"""Offline tests for the bench's input-trim ops (qc_mcp.leveling.read/write_input_level).

The QC's IN 1 LEVEL is a -12..+60 dB preamp trim stored normalized; these pin
the dB round trip, the clamp, the port -> param mapping and the write shape (send only the level field and verify using a fresh READ)."""
import os
import sys
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from qc_mcp import catalog, leveling  # noqa: E402


class _Port:
    def __init__(self, pid, level):
        self.input_port_id = pid
        self.level = level


class _IO:
    def __init__(self, ports):
        self.settings = self
        self.in_port = ports

    def HasField(self, name):
        return name == "settings"


class FakeQC:
    """Holds the port state that a correlated transport read returns."""

    def __init__(self, levels=(0.166667, 0.513889)):
        self.levels = {1: levels[0], 2: levels[1]}
        self.writes = []
        self.reads = 0

    def set_io_port(self, kind, port, **fields):
        self.writes.append((kind, port, fields))
        self.levels[port] = fields["level"]

    def read_message(self, command):
        assert command == "IOSettings"
        self.reads += 1
        return _IO([_Port(p, v) for p, v in sorted(self.levels.items())])


class TestInputTrim(unittest.TestCase):
    def test_temporary_recording_gain(self):
        qc = FakeQC((20 / 72, 0.3))
        recorder = Mock(state="idle", IDLE="idle")
        recorder.arm.return_value = {"state": "armed"}
        recorder.discard.return_value = {"state": "idle"}
        recorder.stop.return_value = {"audio": "wave"}
        with patch("qc_mcp.audio_io.sampler", return_value=recorder):
            ops = leveling.measure_ops(SimpleNamespace(qc=qc), lambda _: None)
            arm = ops["sample_arm"]
            req = {"preview": True, "gain_db": 0}
            self.assertEqual(arm(req)["confirm_gain_db"], 8)
            self.assertEqual(arm(dict(req, confirmed_db=7))["confirm_gain_db"], 8)
            for value in (float("nan"), 61, -13, "0"):
                self.assertIn("error", arm(dict(req, gain_db=value)))
            self.assertFalse(qc.writes)
            recorder.arm.assert_not_called()
            req["confirmed_db"] = 8
            for stop in ("sample_discard", "cloud_take"):
                self.assertEqual(arm(req)["state"], "armed")
                self.assertEqual(leveling.read_input_level(qc)["db"], 0)
                self.assertNotIn("error", ops[stop]({}))
                self.assertEqual(leveling.read_input_level(qc)["db"], 8)
                self.assertEqual(qc.levels[2], 0.3)
            recorder.arm.side_effect = RuntimeError("audio unavailable")
            self.assertIn("audio unavailable", arm(req)["error"])
            self.assertEqual(leveling.read_input_level(qc)["db"], 8)
            recorder.arm.side_effect = None
            arm(req)
            qc.levels[1] = 15 / 72
            ops["sample_discard"]({})
            self.assertEqual(leveling.read_input_level(qc)["db"], 3)

    def test_restore_failure_preserves_the_take_and_allows_retry(self):
        qc = FakeQC((20 / 72, 0.3))
        recorder = Mock(state="idle", IDLE="idle")
        recorder.stop.return_value = {"audio": "wave"}
        recorder.discard.return_value = {"state": "idle"}
        with patch("qc_mcp.audio_io.sampler", return_value=recorder):
            ops = leveling.measure_ops(SimpleNamespace(qc=qc), lambda _: None)
            ops["sample_arm"]({"preview": True, "gain_db": 0, "confirmed_db": 8})
            with patch.object(qc, "read_message", return_value=None):
                result = ops["cloud_take"]({})
            self.assertEqual(result["audio"], "wave")
            self.assertIn("8 dB", result["gain_warning"])
            ops["sample_discard"]({})
            self.assertEqual(leveling.read_input_level(qc)["db"], 8)

    def test_reads_the_measured_calibration(self):
        got = leveling.read_input_level(FakeQC(), 1)
        self.assertAlmostEqual(got["db"], 0.0, places=1)     # untouched default = 0 dB
        self.assertEqual((got["min_db"], got["max_db"]), (-12.0, 60.0))
        self.assertAlmostEqual(leveling.read_input_level(FakeQC(), 2)["db"], 25.0, places=1)

    def test_round_trip_lands_where_asked(self):
        for db in (-12.0, -3.5, 0.0, 6.0, 25.0, 60.0):
            qc = FakeQC()
            got = leveling.write_input_level(qc, db, port=1)
            self.assertAlmostEqual(got["db"], db, places=1)
            self.assertFalse(got["clamped"])

    def test_sends_only_the_level_field(self):
        qc = FakeQC()
        leveling.write_input_level(qc, 6.0)
        self.assertEqual(len(qc.writes), 1)
        kind, port, fields = qc.writes[0]
        self.assertEqual((kind, port), ("in", 1))
        self.assertEqual(set(fields), {"level"}, "a full port record is silently rejected")
        self.assertAlmostEqual(fields["level"], catalog.io_level_from_db(0, 6.0))

    def test_records_prior_level_and_rejects_a_write_that_did_not_land(self):
        qc = FakeQC()
        qc.set_io_port = lambda *_a, **_kw: None
        with self.assertRaisesRegex(RuntimeError, "readback"):
            leveling.write_input_level(qc, 6.0)
        self.assertEqual(qc.reads, 2)

    def test_clamps_to_the_range_and_says_so(self):
        got = leveling.write_input_level(FakeQC(), 99.0)
        self.assertAlmostEqual(got["db"], 60.0, places=1)
        self.assertTrue(got["clamped"])
        got = leveling.write_input_level(FakeQC(), -40.0)
        self.assertAlmostEqual(got["db"], -12.0, places=1)
        self.assertTrue(got["clamped"])

    def test_only_the_calibrated_ports(self):
        with self.assertRaises(ValueError):
            leveling.read_input_level(FakeQC(), 3)
        with self.assertRaises(ValueError):
            leveling.write_input_level(FakeQC(), 0.0, port=7)

    def test_ops_speak_the_stdio_shape(self):
        class B:
            qc = FakeQC()
        ops = leveling.io_ops(B())
        self.assertEqual(ops["input_level"]({"port": 2})["port"], 2)
        r = ops["set_input_level"]({"db": 3.0})
        self.assertEqual(r["port"], 1)
        self.assertAlmostEqual(r["db"], 3.0, places=1)


if __name__ == "__main__":
    unittest.main()
