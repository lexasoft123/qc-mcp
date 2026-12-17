"""Windows MIDI providers. Only open explicitly named Patchbay ports."""
import ctypes as c
import os
from pathlib import Path
import re
import subprocess
import time

DAW_NAMES = {"dawIn": "Patchbay In", "dawOut": "Patchbay Out"}


def matches(names, target):
    # WinMM appends a numeric device index.
    return [i for i, name in enumerate(names) if re.fullmatch(re.escape(target) + r"(?: \d+)?", name)]


class VirtualPort:
    """Own one port on a separately installed virtualMIDI driver."""
    def __init__(self, dll, route, record):
        self.dll = dll
        ptr = c.c_void_p
        callback = c.WINFUNCTYPE(None, ptr, ptr, c.c_uint32, c.c_size_t)

        def receive(handle, data, size, context):
            if data and size and route == "dawIn":
                record(route, c.string_at(data, min(size, 16)), size=size)

        self.callback = callback(receive)
        create = dll.virtualMIDICreatePortEx2
        create.argtypes = [c.c_wchar_p, callback, c.c_size_t, c.c_uint32, c.c_uint32]
        create.restype = ptr
        dll.virtualMIDISendData.argtypes = [ptr, c.c_char_p, c.c_uint32]
        dll.virtualMIDIClosePort.argtypes = [ptr]
        dll.virtualMIDIClosePort.restype = None
        # PARSE_RX gives one complete message per callback.
        self.handle = create(DAW_NAMES[route], self.callback, 0, 0x1fffe, 1)
        if not self.handle:
            raise c.WinError(c.get_last_error())

    def send_message(self, packet):
        if not self.handle or not self.dll.virtualMIDISendData(self.handle, bytes(packet), len(packet)):
            raise OSError("Patchbay Out send failed")

    def close_port(self):
        if self.handle:
            self.dll.virtualMIDIClosePort(self.handle)
            self.handle = None


def virtual_driver():
    for name in ("teVirtualMIDI64.dll", "teVirtualMIDI.dll"):
        try:
            # LOAD_LIBRARY_SEARCH_SYSTEM32 only, never the working directory.
            return c.WinDLL(name, winmode=0x800, use_last_error=True)
        except (AttributeError, OSError):
            pass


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


def prepare(route, port, record):
    """Return a virtual port or the local end of a named WinMM loopback."""
    name = DAW_NAMES[route]
    local = name + " Link"
    names = port.get_ports()
    # MIDI Services pairs cross over. Patchbay listens/sends on the Link
    # side. The DAW always uses the public name, in either provider.
    if matches(names, local) or matches(names, name):
        return existing(names, route)
    dll = virtual_driver()
    if dll:
        try:
            return VirtualPort(dll, route, record)
        except (AttributeError, OSError):
            pass
    console = midi_console()
    if not console:
        return None
    try:
        # Keep the pair for other clients until the service stops. Do not
        # save to MIDI Services config or remove user-created endpoints.
        subprocess.run([console, "loopback", "create", "--name-a", name, "--name-b", local,
                        "--unique-identifier", "PBQC" + route.upper()],
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
                       creationflags=0x08000000, check=True)
        for _ in range(25):
            names = port.get_ports()
            if existing(names, route) == local:
                return local
            time.sleep(.08)
    except (OSError, subprocess.SubprocessError):
        pass
    return None
