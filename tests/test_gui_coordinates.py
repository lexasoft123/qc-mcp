"""Offline checks for app targeting in the macOS GUI harness."""

import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, call, patch


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "tools/gui/gui.py"
        spec = importlib.util.spec_from_file_location("qc_gui_test", path)
        cls.gui = importlib.util.module_from_spec(spec)
        # Import the harness without requiring PyObjC or re-executing in its venv.
        with patch.dict(sys.modules, {"Quartz": types.ModuleType("Quartz")}):
            spec.loader.exec_module(cls.gui)

    def test_negative_monitor_positions_are_absolute(self):
        self.assertEqual(self.gui._cliclick_coords(100, -200), "100,=-200")
        self.assertEqual(self.gui._cliclick_coords(-100, 200), "=-100,200")
        self.assertEqual(self.gui._cliclick_coords(100, 200), "100,200")
        info = {"bounds": {"x": 198, "y": -1176}, "scale": 2}
        with patch.object(self.gui, "activate"), patch.object(self.gui.subprocess, "run") as run:
            self.gui.click(321, 300, info=info)
            run.assert_called_once_with(["cliclick", "c:358,=-1026"], check=True)

    def test_main_app_is_preferred_over_named_widget_services(self):
        main = Mock()
        main.localizedName.return_value = "Cortex Control"
        main.processIdentifier.return_value = 1
        widget = Mock()
        widget.localizedName.return_value = "AutoFill (Cortex Control)"
        workspace = types.SimpleNamespace(runningApplications=lambda: [widget, main])
        modules = {
            "AppKit": types.SimpleNamespace(NSWorkspace=Mock(sharedWorkspace=lambda: workspace)),
            "ApplicationServices": types.SimpleNamespace(AXUIElementCreateApplication=lambda pid: pid),
        }
        with patch.dict(sys.modules, modules):
            element, app = self.gui._ax_app("Cortex Control")
        self.assertEqual(element, 1)
        self.assertIs(app, main)

    def test_press_uses_absolute_coordinates_for_click_and_cursor_restore(self):
        previous = Mock()
        workspace = types.SimpleNamespace(frontmostApplication=lambda: previous)
        cursor = types.SimpleNamespace(x=-40, y=100)
        modules = {
            "AppKit": types.SimpleNamespace(NSWorkspace=Mock(sharedWorkspace=lambda: workspace)),
            "Quartz": types.SimpleNamespace(CGEventCreate=Mock(), CGEventGetLocation=lambda _: cursor),
        }
        target = {"frame": (-200, -100, 40, 20), "label": "Scene A", "role": "AXButton"}
        with patch.dict(sys.modules, modules), patch.object(self.gui, "ax_find", return_value=[target]), \
                patch.object(self.gui, "activate"), patch.object(self.gui.time, "sleep"), \
                patch.object(self.gui.subprocess, "run") as run:
            self.gui.press("Scene A")
        self.assertEqual(run.call_args_list, [
            call(["cliclick", "c:=-180,=-90"], check=True),
            call(["cliclick", "m:=-40,100"], check=False),
        ])
        previous.activateWithOptions_.assert_called_once()


if __name__ == "__main__":
    unittest.main()
