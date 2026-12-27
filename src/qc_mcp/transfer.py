"""Transfer a working Quad Cortex preset directly over USB."""
import re
from contextlib import contextmanager

from . import backend, catalog, directory, lockfile, protocol as P
from .transport import QCError, QuadCortex


@contextmanager
def _direct_device(device_id):
    try:
        with lockfile.Lock("mcp", "direct", device_id=device_id,
                           launched_by="preset-transfer"):
            qc = QuadCortex(device_id=device_id).open()
            try:
                yield qc
            finally:
                qc.close()
    except lockfile.Held as exc:
        raise QCError(str(exc)) from exc


def _source_preset(qc):
    pointer = qc.get_setlist_position()
    if pointer is None:
        raise QCError("Could not verify the source preset position.")
    preset = qc.get_current_preset()
    if preset is None or qc.get_setlist_position() != pointer:
        raise QCError("The source preset could not be read at a stable position.")
    return preset


def _empty_destination(qc, folder, position, name):
    files = qc._read_save_folder(folder)
    slot = files[position]
    if slot["name"] or slot["key"] or slot["is_readonly"]:
        raise QCError(f"Destination position {position} is occupied or read-only.")
    if any(entry["name"].casefold() == name.casefold() for entry in files):
        raise QCError(f"The destination setlist already contains {name!r}; choose another name.")
    return files


def _require_clean_destination(qc):
    _require_clean_reply(qc.read_message("PresetDirty", strict=True))


def _require_clean_reply(dirty):
    if dirty is None or dirty.action != P.ACTION["UPDATE"]:
        raise QCError("Could not confirm whether the destination has unsaved edits.")
    if dirty.is_dirty:
        raise QCError("The destination has unsaved edits. Save them or select an empty preset.")


def _require_assets(qc, source):
    assets = {"captures": set(), "irs": set()}
    for chain in source.chains:
        for model in chain.models:
            if model.hash in (qc.CAPTURE_V1, qc.CAPTURE_V2):
                category, pattern = "captures", r"[a-fA-F0-9]{64}"
                references = ((qc.CAPTURE_FILE_NAME_PARAM, False),)
            else:
                info = catalog.lookup(model.hash)
                if not info:
                    continue
                category, pattern = "irs", r"CIR_.+"
                references = ((i, param["name"] == "ir selector")
                              for i, param in enumerate(info["params"])
                              if param["name"] in ("IR PATH", "ir selector"))
            for i, selector in references:
                if i >= len(model.params):
                    continue
                for value in model.params[i].param_values:
                    if not value.string_value:
                        continue
                    # A cabinet selector can also name a factory microphone.
                    if selector and not value.string_value.startswith("CIR_"):
                        continue
                    key = re.match(pattern, value.string_value)
                    if key is None:
                        raise QCError(f"Could not identify a referenced {category} asset in the source.")
                    assets[category].add(key.group())
    if any(assets.values()):
        live = qc.list_directory(quiet_ms=5000)
        for category, keys in assets.items():
            available = {item["key"] for _, item in directory.iter_files(live, category)}
            if missing := keys - available:
                raise QCError(f"Could not confirm {len(missing)} referenced {category} "
                              "on the destination. Install the assets before transferring.")


def _require_content(source, actual, *, saved=False):
    phase = "Saved preset" if saved else "Staged preset"
    if actual is None:
        raise QCError(f"{phase} returned no full preset readback.")
    normalized = type(actual)()
    normalized.CopyFrom(actual)
    # A working slot has its own name/date. The saved file also has its own hash.
    for field in ("name", "date", "hash") if saved else ("name", "date"):
        normalized.ClearField(field)
        if source.HasField(field):
            setattr(normalized, field, getattr(source, field))
    if normalized != source:
        left = {f.name: value for f, value in source.ListFields()}
        right = {f.name: value for f, value in normalized.ListFields()}
        changed = ", ".join(sorted(k for k in left.keys() | right.keys()
                                   if left.get(k) != right.get(k)))
        raise QCError(f"{phase} differs from source ({changed or 'unknown protobuf fields'}).")


def _stage_preset(qc, source):
    # UNDO here replaces the complete working preset and preserves the slot pointer.
    msg = P.message_class("RecallPreset")(action=P.ACTION["UPDATE"],
                                          request_id=qc.next_request_id())
    msg.reason = msg.DESCRIPTOR.fields_by_name["reason"].enum_type.values_by_name["UNDO"].number
    msg.preset.CopyFrom(source)
    _, reply, _ = qc.request("RecallPreset", msg, timeout_ms=6000, strict=True)
    if reply is None or reply.action != P.ACTION["UPDATE"] or not reply.HasField("preset"):
        raise QCError("The destination did not acknowledge loading the working preset.")


def _is_destination(pointer, folder, position):
    return (QuadCortex._is_local_pointer(pointer) and not pointer["is_factory"]
            and pointer["folder_key"] == folder and pointer["position"] == position)


def _recall(qc, pointer):
    return qc.recall_verified(pointer["folder_key"], pointer["position"], pointer["is_factory"])


def _restore_destination(qc, original, detour, folder, position, save_attempted):
    current = qc.get_setlist_position()
    if current is None:
        raise QCError("Could not read the active destination slot.")
    if _is_destination(current, folder, position):
        if current != original:
            _recall(qc, original)
        elif not save_attempted:
            _recall(qc, detour)
            _recall(qc, original)
    elif current == detour and current != original:
        _recall(qc, original)
    elif current != original:
        raise QCError("The destination selection changed during the transfer.")


def _write_and_verify(qc, source, folder, position, name):
    _require_assets(qc, source)
    files = _empty_destination(qc, folder, position, name)
    original = qc.require_setlist_position()
    detour = original
    if _is_destination(original, folder, position):
        spare = next((f["index"] for f in files if f["index"] != position
                      and not (f["name"] or f["key"] or f["is_readonly"])), None)
        if spare is None:
            raise QCError("Select another preset before transferring so the copy can be reloaded.")
        detour = {**original, "position": spare}
    _require_clean_destination(qc)
    if qc.get_setlist_position() != original:
        raise QCError("The active destination preset changed before staging.")
    save_attempted = False
    try:
        _, target = qc.recall_verified(folder, position)
        _stage_preset(qc, source)
        if qc.get_setlist_position() != target:
            raise QCError("The active destination slot changed while staging.")
        _require_content(source, qc.get_current_preset())
        qc.confirm_scene(source.default_scene)
        working = qc.get_current_preset()
        _require_content(source, working)
        save_attempted = True
        result = qc.save_verified(name, folder, position, expected=target,
                                  expected_preset=working)
        _recall(qc, detour)
        reloaded, _ = qc.recall_verified(folder, position)
        if reloaded.name != name:
            raise QCError("The recalled preset name does not match the saved name.")
        _require_content(source, reloaded, saved=True)
    except (Exception, KeyboardInterrupt) as exc:
        interrupted = isinstance(exc, KeyboardInterrupt)
        error = KeyboardInterrupt if interrupted else QCError
        message = "Transfer interrupted." if interrupted else str(exc)
        try:
            _restore_destination(qc, original, detour, folder, position, save_attempted)
        except (QCError, OSError, RuntimeError) as restore:
            raise error(f"{message} Also could not restore the previous destination selection: "
                        f"{restore}. Inspect position {position} before retrying.") from exc
        if save_attempted:
            raise error(f"{message} Check destination position {position} before retrying.") from exc
        raise
    try:
        _restore_destination(qc, original, detour, folder, position, save_attempted)
    except (QCError, OSError, RuntimeError) as exc:
        result["restore_warning"] = f"The copy was verified but the previous selection could not be restored: {exc}"
    return result


def transfer_preset(*, source_id, destination_id, destination_setlist, destination_position,
                    name=None):
    """Copy the source's loaded preset into an empty slot on another USB unit."""
    from .server import _require_cortex_closed

    if source_id == destination_id:
        raise QCError("Choose different source and destination devices.")
    if not destination_setlist or not 0 <= destination_position < 256:
        raise QCError("Choose a destination setlist and position from 0 to 255.")
    connected = {d["device_id"]: d for d in backend.list_devices()}
    if source_id not in connected or destination_id not in connected:
        raise QCError("The source and destination must both appear in qc-mcp --list-devices.")
    _require_cortex_closed()
    with _direct_device(source_id) as qc:
        source = _source_preset(qc)
        generation = qc.protocol_version
    name = source.name if name is None else name
    if not name.strip() or name == "Unsaved" or re.search(r"[/\\\x00-\x1f]", name):
        raise QCError("Supply a valid destination preset name with --name.")
    _require_cortex_closed()
    with _direct_device(destination_id) as qc:
        if qc.protocol_version != generation:
            raise QCError("The source and destination must use the same CorOS protocol generation.")
        result = _write_and_verify(qc, source, destination_setlist, destination_position, name)
    return {**result, "source_device_id": source_id, "destination_device_id": destination_id,
            "verified": True}
