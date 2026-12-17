"""Opt-in Windows USB MIDI monitor. No forwarding and no on-disk capture."""
import os
from pathlib import Path
import re
import struct
import subprocess
import time
from threading import Thread

from .backend import QC_PIDS, QC_VID, list_devices
from .midi_tap import Decoder

# USB MIDI 1.0 event packet payload length indexed by Code Index Number.
LENGTH = (0, 0, 2, 3, 3, 1, 2, 3, 3, 3, 3, 3, 2, 2, 3, 1)
HEADER = struct.Struct("<HQIHBHHBBI")


def executable():
    root = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    for folder in ("USBPcap", "Wireshark/extcap"):
        path = root / folder / "USBPcapCMD.exe"
        if path.is_file():
            return str(path)


def find_device(tool):
    def query(*args):
        return subprocess.check_output([tool, *args], timeout=3, creationflags=0x08000000,
                                       stderr=subprocess.DEVNULL).decode("utf8", "replace")
    found = set()
    for bus in re.findall(r"interface \{value=(\\\\\.\\USBPcap\d+)\}", query("--extcap-interfaces")):
        listing = query("--extcap-interface", bus, "--extcap-config")
        # Composite devices can have several child nodes with the same address.
        for addr, label in re.findall(r"\{value=(\d+)(?:_\d+)?\}\{display=([^}]+)\}", listing):
            if 1 <= int(addr) <= 127 and re.search(r"\bQuad Cortex\b", label, re.I):
                found.add((bus, int(addr)))
    if len(found) != 1:
        raise ValueError("Connect exactly one Quad Cortex and check USBPcap.")
    return found.pop()


def midi_endpoints(config):
    total, = struct.unpack_from("<H", config, 2)
    if total != len(config):
        raise ValueError("Incomplete USB configuration")
    endpoints = set()
    offset, midi = 0, False
    while offset < total:
        size, kind = config[offset:offset+2]
        if size < 2 or offset + size > total:
            raise ValueError("Malformed USB descriptor")
        desc = config[offset:offset+size]
        if kind == 4:
            midi = size >= 9 and desc[5:8] == b"\x01\x03\x00" and desc[3] == 0
        elif kind == 5 and midi and size >= 7 and desc[3] & 3 == 2:
            endpoints.add(desc[2])
        offset += size
    if not any(0 < ep < 128 for ep in endpoints):
        raise ValueError("No USB MIDI output endpoint")
    return endpoints


class Capture:
    def __init__(self, address):
        self.address = address
        self.verified = False
        self.endpoints = set()
        self.decoders = {}

    def feed(self, raw, at, record):
        n, _, status, _, info, _, address, ep, kind, length = HEADER.unpack_from(raw)
        if address != self.address or n < HEADER.size or n + length != len(raw):
            return
        data = raw[n:]
        if kind == 2 and n == 28 and raw[27] == 3 and info == 1 and ep == 128 and not status:
            if data.startswith(b"\x12\x01") and len(data) == 18:
                vid, pid = struct.unpack_from("<HH", data, 8)
                if vid != QC_VID or pid not in QC_PIDS:
                    raise ValueError("Unexpected USB device")
                self.verified = True
            elif self.verified and data.startswith(b"\x09\x02"):
                self.endpoints = midi_endpoints(data)
            return
        # OUT submission and IN completion only. Ignore audio, HID, other
        # interfaces, and every packet before descriptor verification.
        incoming = bool(ep & 128)
        if (kind != 3 or ep not in self.endpoints or bool(info & 1) != incoming
                or (incoming and status) or length % 4):
            return
        for offset in range(0, length, 4):
            cin = data[offset]
            key = ep, cin >> 4
            if key not in self.decoders:
                self.decoders[key] = Decoder()
            payload = data[offset+1:offset+1+LENGTH[cin & 15]]
            for packet, size in self.decoders[key].feed(payload):
                record("qcIn" if incoming else "qcDest", packet, at=at, size=size)


class UsbTap:
    """USBPcapCMD manages its own elevated worker. Never elevate Patchbay."""
    def __init__(self, record):
        tool = executable()
        if not tool:
            raise OSError("Install USBPcap and restart Windows.")
        devices = list_devices()
        if len(devices) != 1:
            raise ValueError("Connect exactly one Quad Cortex for direct MIDI capture.")
        self.device = devices[0]["device_id"]
        self.check_at = time.monotonic() + 2
        bus, address = find_device(tool)
        self.capture = Capture(address)
        self.process = subprocess.Popen(
            [tool, "-d", bus, "--devices", str(address), "--inject-descriptors", "-o", "-"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=0x08000000)
        self.deadline = time.monotonic() + 20
        self.thread = Thread(target=self._read, args=(record,), daemon=True)
        self.thread.start()

    @property
    def active(self):
        return bool(self.capture.endpoints) and self.process.poll() is None

    def status(self):
        now = time.monotonic()
        if now >= self.check_at:
            self.check_at = now + 2
            try:
                if [d["device_id"] for d in list_devices()] != [self.device]:
                    return "failed"
            except (OSError, RuntimeError):
                return "failed"
        if self.active:
            return "active"
        return "pending" if self.process.poll() is None and time.monotonic() < self.deadline else "failed"

    def _read(self, record):
        try:
            with self.process.stdout as stream:
                header = stream.read(24)
                if header[:4] != b"\xd4\xc3\xb2\xa1" or struct.unpack_from("<I", header, 20)[0] != 249:
                    return
                while packet := stream.read(16):
                    sec, usec, length, _ = struct.unpack("<IIII", packet)
                    if not HEADER.size <= length <= 2**20:
                        return
                    self.capture.feed(stream.read(length), sec * 1000 + usec // 1000, record)
        except (OSError, ValueError, struct.error):
            pass
        finally:
            self.close()

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=1)
