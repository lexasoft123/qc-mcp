"""Locate the installed macOS editor across the 4.2 rename."""
from pathlib import Path
import plistlib

_ROOT = Path("/Applications/Neural DSP")
DEFAULT_APP = _ROOT / "Quad Cortex Control.app"
if not DEFAULT_APP.is_dir():
    DEFAULT_APP = _ROOT / "Cortex Control.app"


def executable(app=DEFAULT_APP):
    contents = Path(app) / "Contents"
    with (contents / "Info.plist").open("rb") as stream:
        return contents / "MacOS" / plistlib.load(stream)["CFBundleExecutable"]
