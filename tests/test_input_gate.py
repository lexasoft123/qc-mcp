"""Offline gate edits against the same lane and scene fields as a preset read."""
import os
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from qc_mcp import preset, server
from qc_mcp.transport import QuadCortex


class InputGateTests(unittest.TestCase):
    def setUp(self):
        self.qc = QuadCortex(io=object())
        self.bp = preset.BinaryPreset()
        self.gate = self.bp.chains.add().input_control.add(hash=28000)
        for value in (0.25, 1.0):
            self.gate.params.add().param_values.add(float_value=value)
        self.qc.get_current_preset = Mock(return_value=self.bp)
        self.qc._active_scene = Mock(return_value=2)
        self.qc.send = Mock(side_effect=self.apply)
        connect = patch.object(server, "_conn", return_value=self.qc)
        self.connect = connect.start()
        self.addCleanup(connect.stop)
        delay = patch("time.sleep")
        delay.start()
        self.addCleanup(delay.stop)

    def apply(self, command, grid):
        self.assertEqual(command, "Grid")
        lane = grid.preset.chains[0]
        self.assertEqual(lane.row, 0)
        edit = lane.input_control[0].params[0]
        param = self.gate.params[edit.index]
        param.param_values[2 if param.scene_mode else 0].CopyFrom(edit.param_values[0])

    def test_enable_and_adjust_then_bypass_without_changing_amount(self):
        self.assertEqual(server.set_input_gate(0, True, 35),
                         {"row": 0, "enabled": True, "noise_reduction": 35.0})
        self.assertEqual(self.gate.params[1].param_values[0].float_value, 0)
        self.assertEqual(server.set_input_gate(0, enabled=False),
                         {"row": 0, "enabled": False, "noise_reduction": 35.0})
        self.assertEqual(self.qc.send.call_count, 3)
        self.qc._active_scene.assert_not_called()

    def test_scene_amount_and_shared_bypass(self):
        amount = self.gate.params[0]
        amount.scene_mode = True
        for _ in range(7):
            amount.param_values.add(float_value=0.25)
        self.assertEqual(server.set_input_gate(0, noise_reduction=50),
                         {"row": 0, "enabled": False, "noise_reduction": 50.0})
        self.assertEqual([v.float_value for v in amount.param_values], [0.25, 0.25, 0.5] + [0.25] * 5)
        self.qc._active_scene.side_effect = [2, 3]
        with self.assertRaisesRegex(server.ToolError, "scene"):
            server.set_input_gate(0, enabled=True, noise_reduction=75)
        self.assertEqual(self.gate.params[1].param_values[0].float_value, 1)

    def test_invalid_requests_never_connect(self):
        for args in [(0,), (-1, True), (4, True), (0, None, -1), (0, None, 101), (0, None, float("nan"))]:
            with self.subTest(args=args), self.assertRaises(server.ToolError):
                server.set_input_gate(*args)
        self.connect.assert_not_called()

    def test_missing_wrong_or_incomplete_gate_never_writes(self):
        with self.assertRaises(server.ToolError):
            server.set_input_gate(1, True)
        self.gate.hash = 23000
        with self.assertRaises(server.ToolError):
            server.set_input_gate(0, True)
        self.gate.hash = 28000
        self.gate.params[1].ClearField("param_values")
        with self.assertRaises(server.ToolError):
            server.set_input_gate(0, True)
        self.qc.send.assert_not_called()

    def test_dropped_write_is_not_reported_as_success(self):
        self.qc.send.side_effect = None
        with self.assertRaisesRegex(server.ToolError, "confirm"):
            server.set_input_gate(0, True)


if __name__ == "__main__":
    unittest.main()
