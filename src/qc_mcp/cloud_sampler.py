"""Audition synced Cortex Cloud presets in the serialized Leveling service."""
import base64
from contextlib import closing, contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import sqlite3
import threading
import time
import uuid

from . import audio_io, autolevel, catalog, directory, preset_grids, riffs, telemetry, transfer
from .backend import BridgeError
from .transport import QCError
from . import cloud_auth, cloud_session, protocol as P


SYNC_TIMEOUT = 35
PREVIEW_GRACE = 30


@dataclass
class _Audition:
    pointer: dict
    serial: str
    date: int | None
    original: object
    expected: object
    output: int = 0
    routed: bool = False


def _output(value):
    # GainCalOutputPortParameter.OutputPortId. Zero means use the saved routing.
    if type(value) is not int or value not in (0, 1, 2, 19):
        raise QCError("Invalid temporary output.")
    return value


def _instrument_outputs(grid):
    head = next((ch.in_portid for ch in grid.chains if ch.in_portid in autolevel.PHYSICAL_IN_PORTS), None)
    if head is None:
        return []
    inputs = [i for i, ch in enumerate(grid.chains) if ch.in_portid == head]
    rows = autolevel._reachable_outputs(grid, inputs, follow_splits=True)
    if not rows:
        # Parallel amps can sum into one otherwise disconnected output row.
        external = [i for i, ch in enumerate(grid.chains) if ch.out_portid not in autolevel.INTERNAL_OUT_PORTS]
        return external if len(external) == 1 and grid.chains[inputs[0]].out_portid == 0 else []
    # Preserve a separate effects send alongside the main guitar signal.
    return [r for r in rows if grid.chains[r].out_portid not in (3, 8, 9)] or rows


def _stimulus(message):
    if "riff" in message:
        if message["riff"] not in riffs.RECORDINGS:
            raise ValueError("Choose a built-in guitar DI.")
        return riffs.render(message["riff"])
    return audio_io.decode_di(message.get("channels"))


def di_info(message):
    return audio_io.sample_facts(_stimulus(message), audio_io.QC_RATE)


def _same_routed_grid(actual, expected):
    if actual is None or expected is None:
        return False
    if actual == expected:
        return True
    # CorOS can stamp both version fields seconds after a temporary port edit.
    check = deepcopy(actual)
    check.modified_version[:] = expected.modified_version
    check.oldest_compatible_version[:] = expected.oldest_compatible_version
    return check == expected


def _restore(qc, original, scene, target_id, baseline):
    active, _, dirty = qc.read_preset_status(with_scene=False)
    if active == original:
        return
    if not active.get("is_downloads") or active.get("downloads_key") != target_id:
        raise QCError("The selection changed. Left the new preset untouched.")
    if getattr(qc, "_reamp_incomplete", False):
        raise QCError("Check USB routing on the Quad Cortex before continuing.")
    # Routing already verified the restored ports. Only a dirty preset needs
    # another full grid read to distinguish user edits from temporary routing.
    if dirty.is_dirty and not _same_routed_grid(qc.get_current_preset(), baseline):
        transfer._require_clean_reply(dirty)
    qc.recall_verified(original["folder_key"], original["position"] or 0, original["is_factory"],
                       downloads_key=original["downloads_key"], plugin_key=original["plugin_key"],
                       expected_before=active)
    current_scene = qc._active_scene()
    autolevel.require_active(qc, original)
    if current_scene != scene:
        qc.confirm_scene(scene)


def _grid(preset):
    # Full readbacks use array positions. Model.column is for incremental edits.
    lanes = []
    scene = preset.default_scene
    for row, chain in enumerate(preset.chains):
        blocks = []
        for slot, model in enumerate(chain.models):
            if model.hash:
                info = catalog.lookup(model.hash) or {}
                block = {"slot": slot, "category": info.get("category_id"),
                         "name": telemetry.capture_name(model) or info.get("name") or str(model.hash)}
                if row < len(preset.bypass) and slot < len(preset.bypass[row].colBypass):
                    flags = preset.bypass[row].colBypass[slot].sceneBypass
                    if 0 <= scene < 8 and len(flags) in (1, 8):
                        block["bypassed"] = flags[0 if len(flags) == 1 else scene].bypass
                capture = telemetry._capture_file(model)
                if capture:
                    block["captureKey"] = capture[:64]
                blocks.append(block)
        lanes.append({"input": chain.in_portid, "output": chain.out_portid, "blocks": blocks,
                      "splits": [[s.split, s.mix] for s in chain.split_control_points
                                 if (s.split, s.mix) != (-1, -1)]})
    if any("bypassed" in b for lane in lanes for b in lane["blocks"]):
        lanes[0]["scene"] = scene
    return lanes


def _downloads_snapshot(serial, entries=None):
    """Display metadata only. Never populate the live directory or preview journal from disk."""
    if not serial:
        return []
    path = cloud_session.default_session_path().with_name("downloads-v1.sqlite")
    device = hashlib.sha256(serial.encode()).hexdigest()
    try:
        if entries is None and not path.is_file():
            return []
        if entries is not None:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=0.1)) as db, db:
            if entries is not None:
                db.execute("CREATE TABLE IF NOT EXISTS downloads (device TEXT PRIMARY KEY, products TEXT)")
                db.execute("INSERT OR REPLACE INTO downloads VALUES (?,?)",
                           (device, json.dumps(list(entries.values()))))
                return
            row = db.execute("SELECT products FROM downloads WHERE device=?", (device,)).fetchone()
            products = json.loads(row[0]) if row else []
            if isinstance(products, list) and all(
                isinstance(p, dict) and isinstance(p.get("productId"), str) and isinstance(p.get("name"), str)
                and all(p.get(k) is None or isinstance(p[k], str) for k in ("authorUsername", "creatorVersion", "description"))
                and isinstance(p.get("tags"), list) and all(isinstance(t, str) for t in p["tags"])
                and (p.get("deviceDate") is None or type(p["deviceDate"]) is int)
                and p.keys() <= {"productId", "name", "authorUsername", "creatorVersion", "deviceDate", "tags", "description"}
                for p in products
            ):
                return products
    except (OSError, sqlite3.Error, TypeError, ValueError):
        pass
    return []


class Sampler:
    def __init__(self, qc, emit):
        self.emit = emit
        self.qc = qc
        self.entries = {}
        self.live = None
        self.live_until = 0
        self.live_serial = None
        self.factory_captures = None
        self.collect_at = float("inf")
        self.protected_until = {}
        self.audition = None

    def _check_captures(self, grids, live):
        # The fast Downloads scan omits factory files. Only look them up on a miss.
        references = []
        for grid in grids:
            for lane in grid:
                for block in lane["blocks"]:
                    block.pop("unlistedCapture", None)
                    key = block.pop("captureKey", None)
                    if live and live.get("captures") and key:
                        references.append((block, key))
        if not references:
            return

        def devices(catalog):
            # Folder entries can be key-only. Metadata lives in the library entry.
            result = {}
            for _, f in directory.iter_files(catalog, "captures"):
                result[f["key"]] = f.get("device") or result.get(f["key"])
            return result

        known = devices(live)
        if self.factory_captures is None and any(key not in known for _, key in references):
            try:
                catalog = self.qc.list_directory(strict=True, captures_only=True, quiet_ms=500, timeout_ms=12000)
            except (QCError, BridgeError):
                return  # An incomplete directory cannot prove a capture is missing.
            factory = {f["key"] for folder, f in directory.iter_files(catalog, "captures") if folder.get("is_factory")}
            if not factory or not any(f.get("is_downloads") for f in catalog["captures"]):
                return
            known = devices(catalog)
            self.factory_captures = {key: known[key] for key in factory}
            live["captures"] = [f for f in catalog["captures"] if not f.get("is_factory")]
        factory = self.factory_captures or {}
        for block, key in references:
            if key not in factory and key not in known:
                block["unlistedCapture"] = True
            else:
                device = known.get(key) or factory.get(key)
                block["captureType"] = {1: "amp_head", 2: "amp_and_cab", 3: "amp_combo", 4: "cab",
                                        5: "pedal", 6: "fuzz", 7: "compressor", 8: "overdrive"}.get(device, "default")

    def cleanup(self, message):
        # Pausing or changing DIs leaves the device queue idle, but the audition is still open.
        self.collect_at = time.monotonic() + PREVIEW_GRACE if message.get("enabled") is True else float("inf")
        return {}

    @contextmanager
    def _journal(self):
        serial = self.qc._cached_version().device_serial_number
        if not serial:
            raise QCError("No verified QC identity for temporary downloads.")
        path = cloud_session.default_session_path().with_name(
            "previews-" + hashlib.sha256(serial.encode()).hexdigest() + ".sqlite")
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS previews (id TEXT PRIMARY KEY, queued REAL, stamp INTEGER, name TEXT)")
            yield db

    def _folder(self):
        folders = [f for f in self.live["presets"] if f["is_downloads"]]
        if len(folders) != 1 or folders[0].get("key") != "cloud-0-1" or folders[0].get("is_factory"):
            raise QCError("Cannot confirm the Downloads folder on this device.")
        return folders[0]

    def _mark_previews(self):
        # Bind a new arrival to its first observed revision, never to a later replacement.
        with self._journal() as db:
            for key, queued, stamp, name in db.execute("SELECT * FROM previews").fetchall():
                p = self.entries.get(key)
                if stamp is None and time.time() - queued < 86400:
                    if not p or not p.get("deviceDate"):
                        continue
                    stamp, name = p["deviceDate"], p["name"]
                    db.execute("UPDATE previews SET stamp=?, name=? WHERE id=?", (stamp, name, key))
                if p and stamp and (stamp, name) == (p.get("deviceDate"), p["name"]):
                    p["temporary"] = True
                    self.protected_until.setdefault(key, time.monotonic() + PREVIEW_GRACE)
                else:
                    db.execute("DELETE FROM previews WHERE id=?", (key,))

    def collect_idle(self):
        """One verified removal per idle turn on the same worker as recall and restore."""
        now = time.monotonic()
        if now < self.collect_at:
            return
        self.collect_at = now + 10
        with self._journal() as db:
            keys = [row[0] for row in db.execute("SELECT id FROM previews ORDER BY queued")]
        if not keys:
            self.collect_at = float("inf")
            self.protected_until.clear()
            return
        recorder = audio_io.sampler()
        if recorder.state in (recorder.ARMED, recorder.RECORDING) or getattr(self.qc, "_reamp_incomplete", False):
            return
        if any(key not in self.entries for key in keys):
            # A cancelled transfer may have arrived after the renderer stopped waiting.
            self.downloads({"refresh": True}, preview=True)
        eligible = [key for key in keys if self.protected_until.get(key, 0) <= now
                    and self.entries.get(key, {}).get("temporary")]
        if not eligible:
            return
        active = autolevel.require_active(self.qc).get("downloads_key")
        for key in eligible:
            if key == active:
                continue
            self.protected_until[key] = now + PREVIEW_GRACE
            transfer._require_clean_destination(self.qc)
            self.manage({"action": "remove", "product_id": key, "confirm": True})
            self.emit({"event": "cloudCollected", "productId": key})
            self.collect_at = time.monotonic() + 1
            return

    def downloads(self, message, *, preview=False):
        serial = self.qc._cached_version().device_serial_number
        if message.get("snapshot"):
            products = _downloads_snapshot(serial)
            preset_grids.attach(products, serial=serial)
            self._check_captures((p["grid"] for p in products if p.get("gridSource") == "qc"), None)
            return {"products": products}
        if (self.live is None or message.get("refresh") or serial != self.live_serial
                or time.monotonic() >= self.live_until):
            if serial != self.live_serial:
                self.factory_captures = None
            previous = self.live if serial == self.live_serial else None
            self.live = None
            self.entries = {}
            opts = {"downloads_only": True, "timeout_ms": 4500} if preview else {}
            live = self.qc.list_directory(strict=True, omit_factory_content=True, **opts)
            if preview and previous:
                # Only the presets were requested. Keep capture names for grid readback.
                live = {**previous, "presets": live["presets"]}
            if serial != self.qc._cached_version().device_serial_number:
                raise QCError("The connected Quad Cortex changed. Refresh Downloads.")
            if not any(f["is_downloads"] for f in live.get("presets", [])):
                raise QCError("No directory response. Refresh the Quad Cortex downloads.")
            self.entries = {
                f["cloud_id"]: {"productId": f["cloud_id"], "name": f["name"],
                                "authorUsername": f.get("author"), "creatorVersion": f.get("version"),
                                "deviceDate": f.get("date_ms"), "tags": f.get("tags", []),
                                "description": f.get("description", "")}
                for folder, f in directory.iter_files(live, "presets")
                if folder["is_downloads"] and f.get("cloud_id") and f.get("name")
            }
            if serial:
                _downloads_snapshot(serial, self.entries)
                self._mark_previews()
            self.live = live
            self.live_serial = serial
            self.live_until = time.monotonic() + 60
        products = [dict(p) for p in self.entries.values()]
        preset_grids.attach(products, serial=serial)
        self._check_captures((p["grid"] for p in products if p.get("gridSource") == "qc"), self.live)
        return {"products": products}

    def _readback(self, key, preset):
        grid = _grid(preset)
        serial = self.qc._cached_version().device_serial_number
        if serial:
            preset_grids.save(key, grid, self.entries[key].get("deviceDate"), serial=serial)
        self._check_captures([grid], self.live)
        return grid

    def _prepare(self, key, message):
        cancel = message.get("_cancel") or threading.Event()
        qc = self.qc
        serial = qc._cached_version().device_serial_number
        if not serial or (self.live_serial is not None and serial != self.live_serial):
            raise QCError("The connected Quad Cortex changed. Refresh Downloads.")

        def phase(value):
            self.emit({"event": "cloudPreview", "productId": key, "phase": value})

        def refresh():
            result = self.downloads({"refresh": True}, preview=True)
            if self.live_serial != serial:
                raise QCError("The connected Quad Cortex changed. Refresh Downloads.")
            matches = [f for f in self._folder()["files"] if key in (f["key"], f["cloud_id"])]
            if matches and (len(matches) != 1 or key not in self.entries or matches[0]["key"] != key):
                raise QCError("Could not verify the preset in QC Downloads.")
            return result

        stopped = {"products": []}
        phase("checking")
        if cancel.is_set():
            return stopped
        original = autolevel.require_active(qc)
        result = refresh()
        if cancel.is_set():
            return stopped
        if key in self.entries:
            autolevel.require_active(qc, original)
            return result
        if message["action"] == "prepare":
            audio_io.find_device(device_id=qc.device_id)
        self._check_switch(original, key, qc.read_message("PresetDirty", strict=True))
        phase("requesting")
        client = cloud_auth._client(timeout=6)
        with self._journal() as db:
            # A permanent request must never clear a claim just before we insert it.
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM previews WHERE id=?", (key,)).fetchone():
                if cloud_auth.queue_preset(client, key, temporary=True, absent_on_qc=True, cancel=cancel):
                    db.execute("INSERT INTO previews VALUES (?, ?, NULL, NULL)", (key, time.time()))
        if cancel.is_set():
            return stopped
        result = refresh()
        if key not in self.entries and not cancel.is_set():
            phase("syncing")
            self._check_switch(original, key, qc.read_message("PresetDirty", strict=True))
            autolevel.require_active(qc, original)
            if qc._cached_version().device_serial_number != serial:
                raise QCError("The connected Quad Cortex changed. Refresh Downloads.")
            if cancel.is_set():
                return stopped
            name = "ProcessDownloadsQueue"
            qc.send(name, P.message_class(name)(action=P.ACTION["UPDATE"],
                                                request_id=qc.next_request_id(), type=0))
            deadline = time.monotonic() + SYNC_TIMEOUT
            delay = .25
            while time.monotonic() < deadline:
                if cancel.wait(delay):
                    return stopped
                result = refresh()
                if key in self.entries:
                    break
                if delay == .25:
                    phase("waiting")
                    delay = .65
        if cancel.is_set():
            return stopped
        if key in self.entries:
            autolevel.require_active(qc, original)
        return result

    def manage(self, message):
        key = message["product_id"]
        action = message["action"]
        if (str(uuid.UUID(key)) != key or action not in {"prepare", "prepareOpen", "keep", "remove"}
                or message.get("confirm") is not True):
            raise QCError("Invalid preview request.")
        if action == "keep":
            with self._journal() as db:
                db.execute("DELETE FROM previews WHERE id=?", (key,))
            if key in self.entries:
                self.entries[key].pop("temporary", None)
            self.protected_until.pop(key, None)
            return self.downloads({})

        if action in ("prepare", "prepareOpen"):
            result = self._prepare(key, message)
            if self.entries.get(key, {}).get("temporary"):
                self.protected_until[key] = time.monotonic() + PREVIEW_GRACE
            return result
        prior = self.entries.get(key)
        serial = self.live_serial
        self.downloads({"refresh": True}, preview=True)
        folder = self._folder()
        files = [f for f in folder["files"] if key in (f["key"], f["cloud_id"])]
        p = self.entries.get(key)
        if (not serial or self.live_serial != serial or not prior or not prior.get("temporary")
                or prior != p or len(files) != 1 or files[0]["key"] != key or files[0]["cloud_id"] != key
                or files[0].get("is_readonly")):
            raise QCError("Preview changed or was not temporary. Nothing removed.")
        qc = self.qc
        version = qc.read_message("Version", strict=True)
        if not version or version.device_serial_number != serial or qc._cached_version().device_serial_number != serial:
            raise QCError("Cannot confirm the original Quad Cortex.")
        if autolevel.require_active(qc).get("downloads_key") == key:
            raise QCError("Select another preset on the Quad Cortex before removing this preview.")
        # One exact file key. Never send a folder-only DELETE or delete dependencies.
        msg = P.message_class("File")(action=P.ACTION["DELETE"], type=0,
                                      request_id=qc.next_request_id(), delete_from_library=False)
        msg.folder.key = folder["key"]
        msg.folder.is_downloads = True
        msg.folder.files.add(key=key)
        before = set(self.entries)
        qc.request("File", msg, strict=True, timeout_ms=5000)
        result = self.downloads({"refresh": True}, preview=True)
        self._folder()
        if self.live_serial != serial or set(self.entries) != before - {key}:
            raise QCError("Removal not confirmed. Check Downloads on the QC before retrying.")
        self.protected_until.pop(key, None)
        return result

    def _check(self, key, *, working_grid=False):
        qc = self.qc
        if not working_grid and (key not in self.entries or self.live is None
                or self.live_serial != qc._cached_version().device_serial_number):
            raise QCError("Sync this preset to Quad Cortex Downloads and refresh first.")
        if getattr(qc, "_reamp_incomplete", False):
            raise QCError("Previous reamp routing was not restored. Check the device.")
        recorder = audio_io.sampler()
        if recorder.state in (recorder.ARMED, recorder.RECORDING):
            raise QCError("Stop recording in Leveling before previewing a preset.")

    def _current_audition(self, pointer):
        live = self.audition
        if live and (live.pointer != pointer or live.serial != self.qc._cached_version().device_serial_number):
            self.audition = None
        return self.audition

    def _check_switch(self, pointer, key, dirty):
        live = self._current_audition(pointer)
        if live and dirty is not None and dirty.action == P.ACTION["UPDATE"] and dirty.is_dirty:
            active = pointer["downloads_key"]
            row = self.entries.get(active, {})
            if active != key and live.date and row.get("temporary") and row.get("deviceDate") == live.date:
                return
            # A port edit alone also marks a permanent preset dirty.
            if (live.routed and row.get("deviceDate") == live.date
                    and _same_routed_grid(self.qc.get_current_preset(), live.expected)):
                return
        transfer._require_clean_reply(dirty)

    def _route(self, live, output, current=None):
        qc = self.qc
        rows = _instrument_outputs(live.original)
        before = live.expected if current is None else current
        if len(before.chains) != len(live.expected.chains) or any(
                (a.in_portid, a.out_portid) != (b.in_portid, b.out_portid)
                for a, b in zip(before.chains, live.expected.chains)):
            raise QCError("The routing changed on your QC. Check the output before switching.")
        expected = deepcopy(before)
        for i in rows:
            expected.chains[i].out_portid = output or live.original.chains[i].out_portid
        if before == expected:
            live.output = output
            return
        touched = []
        try:
            for i in rows:
                port = expected.chains[i].out_portid
                if before.chains[i].out_portid != port:
                    autolevel.require_active(qc, live.pointer)
                    touched.append(i)
                    qc.set_routing(i, out_portid=port)
            for delay in (0, autolevel.ROUTING_SETTLE_S):
                time.sleep(delay)
                actual = qc.get_current_preset()
                autolevel.require_active(qc, live.pointer)
                if _same_routed_grid(actual, expected):
                    # Never adopt external edits into the grid allowed past the dirty guard.
                    if live.expected is live.original:
                        live.expected = deepcopy(live.original)
                    for i in rows:
                        live.expected.chains[i].out_portid = expected.chains[i].out_portid
                    live.output, live.routed = output, True
                    return
            raise QCError("Could not verify the temporary output.")
        except Exception:
            for i in touched:
                autolevel.require_active(qc, live.pointer)
                qc.set_routing(i, out_portid=before.chains[i].out_portid)
            if not _same_routed_grid(qc.get_current_preset(), before):
                raise QCError("Check the output on your QC. Could not confirm the original routing.")
            raise

    def output(self, message):
        value = message.get("output")
        port = _output(0 if value is None else value)
        if not self.audition:
            return {}
        live = self._current_audition(autolevel.require_active(self.qc))
        if not live:
            if value is None:
                return {}
            raise QCError("The selection changed. Select a preset in Live again.")
        if port != live.output:
            if self.entries.get(live.pointer["downloads_key"], {}).get("deviceDate") != live.date:
                raise QCError("The preset changed. Check its output on your QC.")
            grid = self.qc.get_current_preset()
            if grid is None:
                raise QCError("Could not read the current routing.")
            self._route(live, port, grid)
        return {}

    @contextmanager
    def _activate(self, key, *, temporary):
        qc = self.qc
        original, scene, dirty = qc.read_preset_status()
        if not (qc._is_local_pointer(original) or original["downloads_key"] or original["plugin_key"]):
            raise QCError("Cannot restore this preset. Select a saved preset first.")
        self._check_switch(original, key, dirty)
        autolevel.require_active(qc, original)
        previous = self.audition
        baseline = None
        keep = False
        try:
            if original["is_downloads"] and original["downloads_key"] == key:
                baseline, target = qc.get_current_preset(), original
            else:
                baseline, target = qc.recall_verified(downloads_key=key, expected_before=original)
            if baseline is None or not any(m.hash for ch in baseline.chains for m in ch.models):
                raise QCError("Empty preset. Check Downloads and refresh before retrying.")
            yield baseline, target
            keep = not temporary
        finally:
            if self.entries.get(key, {}).get("temporary"):
                self.protected_until[key] = time.monotonic() + PREVIEW_GRACE
            if not keep:
                try:
                    if temporary:
                        self.emit({"event": "reamp", "phase": "restore"})
                finally:
                    _restore(qc, original, scene, key, baseline)
                    if previous and original.get("downloads_key") != key:
                        self.audition = previous
                        if previous.routed:
                            restored = qc.get_current_preset()
                            if not _same_routed_grid(restored, previous.original):
                                self.audition = None
                                raise QCError("The original preset changed. Check its output on your QC.")
                            previous.expected = restored
                            self._route(previous, previous.output)

    def open(self, message):
        key = message["product_id"]
        self._check(key)
        port = _output(message.get("output", 0))
        with self._activate(key, temporary=False) as (preset, pointer):
            live = self._current_audition(pointer)
            if live is None or not _same_routed_grid(preset, live.expected):
                live = _Audition(pointer, self.live_serial, self.entries[key].get("deviceDate"), preset, preset)
            grid = self._readback(key, live.original)
            self._route(live, port)
            self.audition = live if "output" in message or self.entries[key].get("temporary") else None
            return {"grid": grid}

    def reamp(self, message):
        import numpy as np

        qc = self.qc
        key = message["product_id"]
        cancel = message["_cancel"]
        self._check(key, working_grid=key is None)
        stim = _stimulus(message)
        audio_io.find_device(device_id=qc.device_id)
        if cancel.is_set():
            return {"cancelled": True}
        if key is None:
            # Phasing auditions the unsaved grid. Never recall or restore a saved preset.
            pointer = autolevel.require_active(qc)
            activation = nullcontext((qc.get_current_preset(), pointer))
        else:
            self.emit({"event": "reamp", "phase": "recall"})
            activation = self._activate(key, temporary=True)
        with activation as (baseline, target):
            if cancel.is_set():
                return {"cancelled": True}
            head, tail = autolevel.measurement_rows_from_grid(baseline, preview=True)
            if cancel.is_set():
                return {"cancelled": True}
            with autolevel.reamp_routing(qc, in_row=head, out_row=tail, expected=target, preview=True):
                if cancel.is_set():
                    return {"cancelled": True}
                self.emit({"event": "reamp", "phase": "record"})
                played = message.get("_played")

                def send(block, last):
                    self.emit({"event": "reampAudio", "request": message["id"], "last": last,
                               "pcm": base64.b64encode(block.astype("<f4", copy=False)).decode("ascii")})

                args = {"monitor": send} if played is not None else {}
                wet, rate = audio_io.play_and_record(stim, device_id=qc.device_id, cancel=cancel, **args)
                # Keep the QC selected until the player's last scheduled block finishes.
                if played is not None:
                    deadline = time.monotonic() + 5
                    while not cancel.is_set() and not played.wait(0.05):
                        if time.monotonic() >= deadline:
                            raise QCError("Preview playback did not finish. Check your audio output.")

        if cancel.is_set():
            return {"cancelled": True}
        # USB noise alone is nonzero even when the preset returns no guitar.
        if not np.isfinite(wet).all() or np.max(np.abs(wet), initial=0) <= 1e-5:
            raise QCError("No usable USB 5/6 return. Check the preset and microphone permission.")
        if key is None:
            return {"audio": audio_io.encoded_wav(wet, rate), "grid": _grid(baseline)}
        if self.audition and self.audition.pointer == target:
            baseline = self.audition.original
        return {"audio": audio_io.encoded_wav(wet, rate), "grid": self._readback(key, baseline)}
