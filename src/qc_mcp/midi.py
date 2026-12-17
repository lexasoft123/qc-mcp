"""CorOS MIDI messages, global settings and QC-only USB MIDI delivery."""
from __future__ import annotations

import base64
import io
import re
import time

from . import backend, protocol as P
from .transport import QCError

OFF = 0xFFFFFFFF
TYPES = {"none": 0, "cc_absolute": 1, "cc_toggle": 2, "pc": 3, "cc_relative": 11}
SETTINGS = {
    "midi_over_usb": bool, "midi_channel": range(17), "ignore_duplicate_pc": bool,
    "internal_midi_clock_enabled": bool, "midi_clock_in_enabled": bool,
    "midi_clock_out": range(4), "midi_thru": range(3),
}


def require_42(qc):
    if (not qc.protocol_version_verified or qc.protocol_version != "4.2"
            or P.parse_version(qc.firmware)[:2] != (4, 2)):
        raise QCError("Requires a verified CorOS 4.2 connection")


def settings(qc):
    require_42(qc)
    return _settings(qc.read_state("GeneralSettings", strict=True))


def _settings(msg):
    if msg is None or msg.action != P.ACTION["UPDATE"] or any(
            not msg.HasField(k) or rule is not bool and getattr(msg, k) not in rule
            for k, rule in SETTINGS.items()):
        raise QCError("Incomplete MIDI settings readback")
    return {k: getattr(msg, k) for k in SETTINGS}


def update_settings(qc, expected, changes):
    with qc._io_lock:
        before = settings(qc)
        if expected != before:
            raise QCError("MIDI settings changed. Read them again before editing.")
        if not changes or changes.keys() - SETTINGS.keys():
            raise QCError("Pass only MIDI settings from get_midi_settings")
        for key, value in changes.items():
            rule = SETTINGS[key]
            valid = type(value) is bool if rule is bool else type(value) is int and value in rule
            if not valid:
                raise QCError(f"Invalid value for {key}")
        # Mini 4.2.0 echoes Merge, then stops responding. Keep mode 2 readable
        # so a unit already in this state can be switched back to Off or On.
        if qc.device_type == "ATMA" and changes.get("midi_thru") == 2:
            raise QCError("MIDI Thru Merge can freeze the Quad Cortex Mini. Select Off or On.")
        target = {**before, **changes}
        if target != before:
            msg = P.message_class("GeneralSettings")(action=P.ACTION["UPDATE"],
                                                    request_id=qc.next_request_id(), **changes)
            qc.send("GeneralSettings", msg)
            time.sleep(.15)
            current = settings(qc)
            if current != target:
                return {"error": "MIDI settings readback differed", "previous": before, "current": current}
        return {"previous": before, "current": target, "changed": target != before}


def absolute_uses_param2(source):
    """CorOS 4.2 transmits param2 for a footswitch CC Absolute press."""
    return 0 <= source < 8


def slot_fields(msg):
    return {f.name: getattr(msg, f.name) for f in msg.DESCRIPTOR.fields}


def _encoder_change(source, kind, before, after):
    """On 4.2 a relative encoder writes its last transmitted byte to param2."""
    return (source in range(8) and kind == TYPES["cc_relative"]
            and type(before) is int and 0 <= before <= 127 and 0 <= after <= 127)


def same_assignment(source, expected, actual, *, live_encoders):
    if live_encoders and isinstance(expected, dict) and _encoder_change(
            source, actual["type"], expected.get("param2"), actual["param2"]):
        expected = {**expected, "param2": actual["param2"]}
    return expected == actual


def same_general_slots(expected, actual, *, live_encoders):
    """Keep protobuf equality (including unknown fields) outside live encoder values."""
    if not live_encoders:
        return expected == actual
    if len(expected) != len(actual):
        return False
    for i, (a, b) in enumerate(zip(expected, actual)):
        if a == b:
            continue
        if not _encoder_change(i // 12, a.type, a.param2, b.param2):
            return False
        normalized = type(b)()
        normalized.CopyFrom(b)
        normalized.param2 = a.param2
        if normalized != a:
            return False
    return True


def encode_slot(source, message):
    """Build all five wire fields. Off is distinct from program/bank zero."""
    kind = message.get("kind")
    if not isinstance(kind, str) or kind not in TYPES or source not in range(-1, 10):
        raise QCError("Invalid message kind or source")
    if kind in ("cc_relative", "cc_toggle") and source not in range(8):
        raise QCError("Relative and toggle messages require footswitch A-H")
    if source >= 8 and kind == "pc":
        raise QCError("Expression sources only support CC Absolute")
    fields = {
        "none": (), "pc": ("bank_msb", "bank_lsb", "program"),
        "cc_relative": ("cc",), "cc_toggle": ("cc", "minimum", "maximum"),
        "cc_absolute": ("cc", "minimum", "maximum") if source >= 8 else (
            ("cc", "value", None) if absolute_uses_param2(source) else ("cc", None, "value")),
    }[kind]
    channel = message.get("channel", 0)
    if kind == "none":
        if set(message) != {"kind"}:
            raise QCError("Clearing a slot only takes kind=none")
    elif type(channel) is not int or not 1 <= channel <= 16:
        raise QCError("MIDI channel must be 1–16")
    if message.keys() - {"kind", "channel", *fields}:
        raise QCError("Unexpected fields for this MIDI message type")
    args = [0, 0, 0]
    for i, key in enumerate(fields):
        if key is None:
            continue
        v = message.get(key)
        if kind == "pc" and v is None:
            v = OFF
        elif type(v) is not int or not 0 <= v <= 127:
            raise QCError(f"{key} must be 0–127")
        args[i] = v
    if "maximum" in fields and args[1] > args[2]:
        raise QCError("Maximum is below minimum")
    return dict(type=TYPES[kind], channel=channel, param1=args[0], param2=args[1], param3=args[2])


def control(action, row=None, column=None, enabled=None):
    if action in ("previous", "next"):
        return 63, int(action == "next")
    if type(enabled) is not bool:
        raise QCError("Specify enabled=true or false")
    if action == "looper_editor":
        return 48, 64 if enabled else 0
    if type(row) is not int or row not in range(4):
        raise QCError("Specify a zero-based grid row 0–3")
    if action == "block":
        if type(column) is not int or column not in range(8):
            raise QCError("Specify a zero-based block column 0–7")
        value = (column + 1) * 10
    elif action in ("gate", "mute", "solo"):
        value = {"gate": 0, "mute": 90, "solo": 100}[action]
    else:
        raise QCError("Unknown MIDI control")
    return 65 + row, value + 5 * enabled


def clip_events(data):
    """Parse an in-memory SMF and validate the entire performance before output."""
    try:
        import mido
    except ImportError as exc:
        raise QCError("Install qc-mcp[midi] for MIDI clips") from exc
    if len(data) > 90000:
        raise QCError("MIDI clip too large")
    events = []
    elapsed = 0.
    try:
        clip = mido.MidiFile(file=io.BytesIO(base64.b64decode(data, validate=True)))
        if clip.type == 2 or clip.ticks_per_beat <= 0:
            raise QCError("Only synchronous MIDI files are supported")
        for msg in clip:
            elapsed += msg.time
            if msg.is_meta:
                continue
            if msg.type not in ("control_change", "program_change"):
                raise QCError("Only CC and Program Change clips are supported")
            if len(events) >= 1024 or not 0 <= elapsed <= 30:
                raise QCError("Maximum clip length is 30 seconds or 1024 messages")
            events.append((elapsed, msg.bytes()))
    except (ValueError, EOFError, OSError, IndexError, TypeError, OverflowError, ZeroDivisionError) as exc:
        raise QCError("Invalid MIDI clip") from exc
    if not events:
        raise QCError("Empty MIDI clip")
    return events


def qc_ports(names):
    return [i for i, n in enumerate(names) if re.fullmatch(
        r"(?:Quad Cortex(?: mini)?:)?Quad Cortex(?: mini)?(?: MIDI(?: 1| Control)?)?(?: \d+(?::\d+)?)?",
        n, re.I)]


def host_ports():
    import rtmidi
    result = {}
    for label, factory in (("to_qc", rtmidi.MidiOut), ("from_qc", rtmidi.MidiIn)):
        names = factory().get_ports()
        result[label] = [names[i] for i in qc_ports(names)]
    return result


def patchbay_ops(qc):
    """Keep global edits tied to the attached session that supplied the snapshot."""
    import secrets
    session = secrets.token_hex(16)

    def read(_):
        require_42(qc)
        msg = qc.read_state("GeneralSettings", strict=True)
        result = dict(session=session, firmware=qc.firmware, mini=qc.device_type == "ATMA",
                      settings=_settings(msg), bpm=msg.external_midi_clock_tempo,
                      outOfRange=msg.external_midi_clock_out_of_range)
        try:
            result["ports"] = host_ports()
        except (ImportError, RuntimeError, OSError):
            result["ports"] = None
        return result

    def apply(request):
        if request.get("confirm") is not True or request.get("session") != session:
            raise QCError("MIDI session changed. Refresh and confirm your changes.")
        outcome = update_settings(qc, request["expected"], request["changes"])
        if "error" in outcome:
            raise QCError(outcome["error"])
        return {"settings": outcome["current"]}

    def scene(request):
        value = request.get("scene")
        if (request.get("session") != session or request.get("confirm") is not True
                or type(value) is not int or value not in range(8)):
            raise QCError("Refresh the session and choose scene A–H")
        channel = request.get("channel")
        if type(channel) is not int or not 1 <= channel <= 16:
            raise QCError("Select MIDI channel 1–16")
        result = send(qc, [(0, [176, 43, value])], channel)
        return {"at": time.time_ns() // 1_000_000, "route": "qcOut",
                "data": result["first"], "size": 3}

    def foot(request):
        from .preset import describe_midi_out
        require_42(qc)
        if request.get("session") != session:
            raise QCError("Refresh the MIDI session")
        position = qc.require_setlist_position()
        bp = qc.get_current_preset()
        if bp is None:
            raise QCError("No current preset")
        current = qc.read_state("Scene", strict=True).selected_scene
        mode = qc.read_state("Mode", strict=True).mode
        if position != qc.require_setlist_position():
            raise QCError("Preset changed during read")
        groups = describe_midi_out(bp).get("footswitches", [])
        blocks = {}
        for r, row in enumerate(bp.bypass):
            for col, cell in enumerate(row.colBypass):
                if r >= len(bp.chains) or col >= len(bp.chains[r].models):
                    continue
                model = bp.chains[r].models[col]
                index = current if cell.sceneMode else 0
                if not model.hash or index >= len(cell.sceneBypass):
                    continue
                switches = "".join("ABCDEFGH"[a.stomp_index] for a in bp.stomp_mode_assignments
                                   if (a.row, a.column) == (r, col) and 0 <= a.stomp_index < 8
                                   and not getattr(a, "type", 0))
                blocks[f"{r+1}.{col+1}"] = dict(bypass=cell.sceneBypass[index].bypass,
                                                switches=switches, model=model.hash)
        return dict(name=bp.name, position=position, scene=current, mode=mode, blocks=blocks,
                    slots=[group["messages"] for group in groups])

    def edit(request):
        require_42(qc)
        if request.get("session") != session or request.get("confirm") is not True:
            raise QCError("Refresh the MIDI session and confirm the edit")
        source, slot = request.get("source"), request.get("slot")
        msg, expected = request.get("message"), request.get("expected")
        if (type(source) is not int or source not in range(8)
                or type(slot) is not int or slot not in range(12)
                or not isinstance(msg, dict) or not isinstance(expected, dict)
                or expected.get("type") not in TYPES.values()
                or not isinstance(request.get("name"), str)
                or not isinstance(request.get("position"), dict)):
            raise QCError("Invalid or unsupported footswitch slot")
        encode_slot(source, msg)
        return qc.edit_midi_slot(request["name"], source, slot, expected, request["position"],
                                 message=msg)

    return {"midi_read": read, "midi_apply": apply, "midi_scene": scene,
            "midi_foot": foot, "midi_edit": edit}


def send(qc, events, channel=None):
    """Route only to a single connected QC, never to the system default."""
    require_42(qc)
    try:
        import rtmidi
    except ImportError as exc:
        raise QCError("Install qc-mcp[midi] for USB MIDI") from exc
    with qc._io_lock:
        config = settings(qc)
        if not config["midi_over_usb"]:
            raise QCError("Enable MIDI over USB first")
        if config["midi_thru"]:
            raise QCError("Disable MIDI Thru to prevent forwarding to other devices")
        devices = backend.list_devices()
        if len(devices) != 1 or qc.device_id and devices[0]["device_id"] != qc.device_id:
            raise QCError("USB MIDI requires one matching physical QC")
        if channel is not None and (type(channel) is not int or not 1 <= channel <= 16):
            raise QCError("Channel must be 1–16")
        batch = []
        for delay, packet in events:
            ch = channel or (packet[0] & 15) + 1
            if config["midi_channel"] not in (0, ch):
                raise QCError("Channel differs from the QC MIDI input channel")
            batch.append((delay, [(packet[0] & 0xF0) | (ch - 1), *packet[1:]]))
        if any(p[0] >> 4 == 12 or p[1] == 63 for _, p in batch):
            dirty = qc.read_state("PresetDirty", strict=True)
            if dirty is None or dirty.action != P.ACTION["UPDATE"] or dirty.is_dirty:
                raise QCError("Preset navigation requires a clean working preset")
        port = rtmidi.MidiOut()
        try:
            names = port.get_ports()
            hits = qc_ports(names)
            if len(hits) != 1:
                raise QCError("No unique Quad Cortex MIDI output")
            index = hits[0]
            port.open_port(index)
            if port.get_ports() != names:
                raise QCError("MIDI endpoints changed")
            start = time.monotonic()
            for delay, packet in batch:
                time.sleep(max(0, start + delay - time.monotonic()))
                port.send_message(packet)
            return {"sent": len(batch), "port": names[index], "first": batch[0][1]}
        finally:
            port.close_port()
