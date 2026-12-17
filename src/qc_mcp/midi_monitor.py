"""Patchbay's opt-in MIDI endpoints. Received messages are never forwarded."""
import json
import sys
import time
from collections import deque
from threading import Lock

from .midi import qc_ports

LIMIT = 512
DAW_IN = "Patchbay In"
DAW_OUT = "Patchbay Out"


def test_packet(msg):
    kind, channel = msg.get("kind"), msg.get("channel")
    fields = ("controller", "value") if kind == "cc" else ("value",)
    values = [msg.get(k) for k in fields]
    if (kind not in ("cc", "pc") or type(channel) is not int or not 1 <= channel <= 16
            or any(type(v) is not int or not 0 <= v <= 127 for v in values)):
        raise ValueError("Invalid CC or program change")
    return [(0xB0 if kind == "cc" else 0xC0) + channel - 1, *values]


class Monitor:
    def __init__(self):
        self.ports = {}
        self.events = deque(maxlen=LIMIT)
        self.lock = Lock()
        self.dropped = 0
        self.tap = None
        self.usb = None

    def record(self, route, packet, *, at=None, size=None):
        if not packet:
            return
        with self.lock:
            self.dropped += int(len(self.events) == LIMIT)
            self.events.append(dict(at=at or time.time_ns() // 1_000_000, route=route,
                                    data=list(packet[:16]), size=size or len(packet)))

    def direct(self):
        if sys.platform != "win32" or self.usb:
            raise RuntimeError("Direct capture unavailable or already started")
        from .midi_usbpcap import UsbTap
        def receive(route, packet, **meta):
            if route != "qcIn" or "qcIn" not in self.ports:
                self.record(route, packet, **meta)
        self.usb = UsbTap(receive)
        return {}

    def drain(self):
        lost = self.tap.poll(self.record) if self.tap and self.tap.active else 0
        status = {}
        if self.usb:
            status["usb"] = self.usb.status()
            if status["usb"] == "active" and "qcIn" in self.ports:
                # Legacy WinMM inputs can be exclusive. Release ours so REAPER
                # can open the same QC while we observe both USB directions.
                port = self.ports.pop("qcIn")
                port.cancel_callback()
                port.close_port()
            status["usbInput"] = ("qcIn" in self.ports or
                                  (status["usb"] == "active" and any(ep & 128 for ep in self.usb.capture.endpoints)))
            if status["usb"] == "failed":
                self.usb.close()
                self.usb = None
        with self.lock:
            result = dict(events=list(self.events), dropped=self.dropped + lost,
                          direct=bool(self.tap and self.tap.active) or status.get("usb") == "active",
                          **status)
            self.events.clear()
            self.dropped = 0
            return result

    def _open(self, route, port):
        if route != "qcIn" and sys.platform == "win32":
            from .midi_windows import existing, matches, prepare
            target = prepare(route, port, self.record)
            if target is None:
                return False
            if not isinstance(target, str):
                self.ports[route] = target
                return True
        if route != "dawOut":
            port.ignore_types(sysex=False, timing=False, active_sense=False)
            port.set_callback(lambda event, _: self.record(route, event[0]))
        if route != "qcIn" and sys.platform != "win32":
            port.open_virtual_port(DAW_IN if route == "dawIn" else DAW_OUT)
        else:
            names = port.get_ports()
            if route == "qcIn":
                hits = qc_ports(names)
            else:
                if existing(names, route) != target:
                    return False
                hits = matches(names, target)
            if len(hits) != 1:
                return False
            port.open_port(hits[0])
            if port.get_ports() != names:
                raise RuntimeError("MIDI ports changed during connection")
        self.ports[route] = port
        return True

    def start(self):
        import rtmidi
        if self.ports:
            raise RuntimeError("Already listening")
        for route, factory in (("qcIn", rtmidi.MidiIn), ("dawIn", rtmidi.MidiIn),
                               ("dawOut", rtmidi.MidiOut)):
            port = None
            try:
                port = factory()
                if self._open(route, port):
                    continue
            except (RuntimeError, OSError):
                pass
            if port is not None:
                port.close_port()
        if sys.platform == 'darwin':
            from .midi_tap import Tap
            self.tap = Tap()
        result = dict(routes=list(self.ports), direct=bool(self.tap and self.tap.active))
        if sys.platform == "win32":
            from .midi_usbpcap import executable
            result["installed"] = bool(executable())
        return result

    def send(self, msg):
        packet = test_packet(msg)
        if "dawOut" not in self.ports:
            raise RuntimeError("Patchbay Out is unavailable")
        self.ports["dawOut"].send_message(packet)
        self.record("dawOut", packet)
        return {}

    def close(self):
        if self.usb:
            self.usb.close()
            self.usb = None
        if self.tap:
            self.tap.close()
            self.tap = None
        for route, port in self.ports.items():
            if route != "dawOut" and hasattr(port, "cancel_callback"):
                port.cancel_callback()
            port.close_port()
        self.ports.clear()


def main():
    monitor = Monitor()
    try:
        for line in sys.stdin:
            msg = json.loads(line)
            try:
                op = msg["op"]
                if op == "start":
                    result = monitor.start()
                elif op == "direct":
                    result = monitor.direct()
                elif op == "read":
                    result = monitor.drain()
                elif op == "send":
                    result = monitor.send(msg)
                else:
                    raise ValueError("Unknown MIDI monitor command")
                reply = dict(ok=True, **result)
            except Exception as exc:
                reply = dict(ok=False, error=str(exc))
            print(json.dumps(dict(id=msg["id"], **reply)), flush=True)
    finally:
        monitor.close()


if __name__ == "__main__":
    main()
