"""Windows MIDI providers. Only open explicitly named Patchbay ports."""
import os
from pathlib import Path
import re
import subprocess
import time

DAW_NAMES = {"dawIn": "Patchbay In", "dawOut": "Patchbay Out"}


def matches(names, target):
    # WinMM appends a numeric device index.
    return [i for i, name in enumerate(names) if re.fullmatch(re.escape(target) + r"(?: \d+)?", name)]


HELPER = Path(__file__).resolve().with_name("patchbay-midi.exe")


def midi_console():
    # Avoid executing an unrelated midi.exe on PATH. Older previews gave
    # each tool its own subfolder under Windows MIDI Services.
    root = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Windows MIDI Services"
    if root.is_absolute():
        for exe in (root / "Tools/midi.exe", *root.glob("*/midi.exe")):
            if exe.is_file():
                return str(exe)


def existing(names, route):
    """Return a unique local endpoint, or None if absent or ambiguous."""
    name = DAW_NAMES[route]
    local = name + " Link"
    if len(matches(names, name)) != 1:
        return None
    count = len(matches(names, local))
    if count > 1:
        return None
    return local if count else name


def prepare(route, port):
    """Reuse a named loopback, or create a transient MIDI Services pair."""
    name = DAW_NAMES[route]
    local = name + " Link"
    names = port.get_ports()
    if matches(names, local) or matches(names, name):
        return existing(names, route)

    def run(command):
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=5, creationflags=0x08000000).returncode

    try:
        # Only fall back when the native API is unavailable. A failed create
        # can leave an endpoint registering asynchronously, so never retry it.
        status = run([str(HELPER), route]) if HELPER.is_file() else 3
        if status == 3:
            console = midi_console()
            if not console:
                return None
            status = run([console, "loopback", "create", "--name-a", name,
                          "--name-b", local, "--unique-identifier", "PBQC" + route.upper()])
        if status == 0:
            # MIDI Services pairs cross over. Only open the Link side once
            # WinMM sees both endpoints unambiguously.
            for _ in range(25):
                if existing(port.get_ports(), route) == local:
                    return local
                time.sleep(.08)
    except (OSError, subprocess.SubprocessError):
        pass
    return None
