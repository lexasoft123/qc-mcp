"""The preset-leveling service — the device half of Patchbay's Leveling bench.

Why this exists
---------------
Balancing a setlist means auditioning presets against each other and trimming
each one until they sit at the same loudness. On the device that is a lot of
walking: recall a preset, find its output block, nudge, recall the next one,
walk back. The bench collapses it into one screen — and this module is what
that screen talks to.

It is deliberately a *separate attached client*, not new MCP tools. The daemon
already fans device->host reports out to every client with a disjoint
`request_id` range, so the bench rides the same session Claude and Cortex
Control are on, and the user can keep editing in all three at once.

What "level" means here
-----------------------
The **Lane Output Control** (#23000, `Chain.output_control`) VOLUME parameter —
one per grid row. That is the value the leveling workflow wants because it is
stored *in the preset*, so trimming it and saving makes the balance permanent.
It is normalized 0..1 on the wire over a calibrated -40..+12 dB range
(`catalog.SYMBOLIC`), so the bench talks pure dB and converts at this edge.

Wire protocol — newline-delimited JSON on stdio, same shape as the daemon's.

    -> {"id": 1, "op": "hello"}
    <- {"id": 1, "ok": true, "firmware": "4.1.0", "mixer_db": [-40.0, 12.0]}
    -> {"id": 2, "op": "open", "folder_key": "...", "position": 3}
    <- {"id": 2, "ok": true, "preset": {...}}
    <- {"event": "meter", "outputs": {...}}          (unsolicited, while metering)

Threading: stdin is drained by one reader thread into a queue and **every**
device call happens on the main loop, because `QuadCortex._pending` is shared
state — a meter pump collecting on a second thread would eat the replies a read
is waiting for. See `transport._serialized` for the same trap one layer down.
"""
from __future__ import annotations

import json
import queue
import sys
import threading
import time

from . import catalog, directory, telemetry
from . import protocol as P

#: LaneOutputControl parameter order.
VOLUME, PAN, MUTE, SOLO = 0, 1, 2, 3
LANE_OUTPUT_HASH = 23000

#: How often the loop pumps the device for streamed telemetry, in seconds.
PUMP = 0.04

_IOMETER = P.NAME_TO_CMD["IOMeter"]

#: Physical destinations a lane can be routed to, for the bench's lane labels.
#: `out_portid` values observed on a QC; unknown ids fall back to "Out <id>".
# NB the em-dash label is fine: it travels as JSON to the renderer and is drawn
# in HTML, never printed to a Windows console (the ASCII rule is about consoles).
OUT_PORTS = {
    0: "—", 1: "Out 1/2", 2: "Out 3/4", 3: "Send 1/2",
    16: "Mix bus", 19: "Multi Out",
}

#: Destinations that are NOT a way out of the preset: 0 is unrouted, 16 merges
#: into another row. Levelling a preset means moving what feeds the jacks, so the
#: bench's master knob skips these — moving a merge bus as well would apply the
#: same trim twice to any signal that passes through it.
INTERNAL_OUTS = {0, 16, 17, 18}

#: The IOMeter fields the bench shows, in the order it shows them.
METER_FIELDS = ("xlr_1", "xlr_2", "out_3", "out_4", "hp_l", "hp_r")
LIMITER_FIELDS = {"xlr_1": "xlr_1_limiter", "xlr_2": "xlr_2_limiter",
                  "out_3": "out_3_limiter", "out_4": "out_4_limiter"}


def db_of(norm):
    """Stored 0..1 -> dB on the lane output's calibrated range."""
    return catalog.to_display(LANE_OUTPUT_HASH, VOLUME, float(norm))


def norm_of(db):
    """dB -> the stored 0..1 the device wants."""
    return catalog.to_norm(LANE_OUTPUT_HASH, VOLUME, float(db))


def db_range():
    lo = catalog.SYMBOLIC["MIN_MIXER_DB"]
    hi = catalog.SYMBOLIC["MAX_MIXER_DB"]
    return lo, hi


# ─────────────────────────────────────────────────────────── reading state ────

def _lane(pos, chain, scene=0):
    """One grid row's output block as the bench sees it.

    NB the read-vs-delta indexing rule: in a whole-preset read the array
    *position* is the row and `chain.row` is 0, so the caller passes `pos`.

    `param_values` holds one entry per scene. Reading [0] unconditionally shows
    scene A's level whatever scene the device is actually on, which is wrong for
    any preset that scenes its output level.
    """
    ocs = list(chain.output_control)
    if not ocs:
        return None
    params = list(ocs[0].params)

    def value(idx, default=0.0):
        if idx >= len(params) or not params[idx].param_values:
            return default
        vals = params[idx].param_values
        return float(vals[scene if scene < len(vals) else 0].float_value)

    out_id = int(getattr(chain, "out_portid", 0) or 0)
    return {
        "row": pos,
        "db": round(db_of(value(VOLUME, norm_of(0.0))), 2),
        # PAN is stored 0..1 around centre; the app shows it as 50L..50R.
        "pan": round((value(PAN, 0.5) - 0.5) * 100.0),
        "mute": value(MUTE) >= 0.5,
        "solo": value(SOLO) >= 0.5,
        "out_portid": out_id,
        "out": OUT_PORTS.get(out_id, f"Out {out_id}"),
        # A lane routed nowhere is still in the preset but makes no sound, so the
        # bench shows it greyed rather than hiding it (hiding it would renumber
        # the rows and make the row indices lie).
        "active": out_id != 0,
        # …and only a lane that reaches an output counts toward the preset's level
        "physical": out_id not in INTERNAL_OUTS,
        "blocks": sum(1 for m in chain.models if m.hash),
    }


class Bench:
    """One attached session, plus the little bit of state the bench needs."""

    def __init__(self, qc):
        self.qc = qc
        self.metering = False
        self._last_meter = 0.0

    # -- device reads ------------------------------------------------------

    def preset_state(self):
        """Read the working grid and verify the active preset identity around it."""
        pointer = self.qc.get_setlist_position()
        bp = self.qc.get_current_preset()
        if bp is None or not pointer or pointer != self.qc.get_setlist_position():
            raise RuntimeError("could not verify the active preset and grid")
        return self._state(bp, pointer)

    def _state(self, bp, pointer):
        """One bench column's view of a preset. `bp` is a BinaryPreset, however
        it was obtained — a read, or the device's own recall broadcast."""
        scene = self.current_scene()
        lanes = []
        for pos, ch in enumerate(bp.chains):
            lane = _lane(pos, ch, scene)
            if lane:
                lanes.append(lane)
        return {
            "name": getattr(bp, "name", "") or "",
            "folder_key": pointer.get("folder_key", ""),
            "position": pointer.get("position"),
            "is_factory": pointer.get("is_factory", False),
            "cloud_id": pointer.get("downloads_key", ""),
            "scene": scene,
            "scene_labels": [s for s in getattr(bp, "scene_labels", [])],
            "lanes": lanes,
        }

    def current_scene(self, default=0):
        """The active scene, best-effort.

        A Scene READ is not always answered promptly — and a preset's level is
        still perfectly editable when we don't know which scene is up — so this
        never fails the whole read the way an uncaught `QCError` would.
        """
        try:
            scene = self.qc.read_state("Scene", timeout_ms=1500, strict=True)
        except Exception:
            return default
        if scene is None or not scene.HasField("selected_scene"):
            return default
        return int(scene.selected_scene)

    def folders(self, refresh=False):
        """Preset folders and their occupied slots, for the bench's picker.

        Prefers the on-disk snapshot because a live listing costs ~12s of
        streamed `File` messages; falls back to the live read when there is no
        snapshot yet, and keeps the result for next time.
        """
        device_id = getattr(self.qc, "device_id", None)
        cat = None if refresh else _snapshot(device_id)
        if not cat or not cat.get("presets"):
            cat = self.qc.list_directory(strict=True)
            if not cat or not cat.get("presets"):
                raise RuntimeError("The Quad Cortex did not return a preset directory.")
            _save_snapshot(cat, device_id)
        out = []
        for folder in cat.get("presets", []):
            files = [{"position": f["index"], "name": f["name"],
                      "cloud_id": f.get("cloud_id", "") or ""}
                     for f in folder.get("files", []) if f.get("name")]
            if not files:
                continue
            out.append({
                "key": folder["key"],
                "name": folder.get("name") or folder["key"],
                "is_factory": bool(folder.get("is_factory")),
                # Downloads are addressed by cloud_id, not folder+position — the
                # bench has to carry that through or the recall is silently refused.
                "is_downloads": bool(folder.get("is_downloads")),
                "presets": sorted(files, key=lambda f: f["position"]),
            })
        return out

    # -- device writes -----------------------------------------------------

    def open(self, folder_key, position, is_factory=False, cloud_id="", settle=6.0):
        """Recall and read the target only after the device confirms its identity."""
        bp, pointer = self.qc.recall_verified(folder_key, position, is_factory,
                                               downloads_key=cloud_id, timeout_s=settle)
        return self._state(bp, pointer)

    def active_target(self, folder_key, position, cloud_id="", is_factory=False):
        current = self.qc.get_setlist_position()
        if current is None:
            return None
        if cloud_id:
            return current if current.get("downloads_key") == cloud_id else None
        if (current.get("folder_key"), current.get("position"), current.get("is_factory")) \
                == (folder_key, position, is_factory) and not current.get("is_plugin"):
            return current
        return None

    def set_db(self, row, db):
        lo, hi = db_range()
        db = max(lo, min(hi, float(db)))
        self.qc.set_lane_param(int(row), "output_control", VOLUME, norm_of(db))
        return round(db, 2)

    def set_switch(self, row, which, on):
        idx = MUTE if which == "mute" else SOLO
        self.qc.set_lane_param(int(row), "output_control", idx, 1.0 if on else 0.0)
        return bool(on)

    def set_scene(self, index):
        return self.qc.confirm_scene(int(index))

    def save(self, name="", *, folder_key, position, overwrite=False, expected_name=None):
        expected = self.active_target(folder_key, position)
        if expected is None:
            raise ValueError("the intended setlist and slot are no longer active")
        return self.qc.save_verified(name, overwrite=overwrite, expected=expected,
                                     expected_name=expected_name)

    # -- streamed telemetry -------------------------------------------------

    def pump(self, emit):
        """Collect streamed frames and emit the newest meter reading.

        The device broadcasts telemetry with `request_id=0`, so the newest frame
        wins — never the first one buffered. Levels are already on a **dB
        scale**, 1 + dB/40 (0 at -40 dBFS and below, past 1.0 over full scale);
        the bench passes them through and the UI converts (Meter.tsx `toDb`).

        Frames are not guaranteed: one bridge-mode session produced none at all
        (see PROTOCOL.md 5). Callers should render "no reading" as a resting
        state rather than treating it as a failure.
        """
        try:
            self.qc._collect(PUMP)
        except Exception:
            return
        # DRAIN, don't filter. The loop is single-threaded and only pumps
        # between commands, so nothing here is a reply anyone is waiting for.
        # Keeping "everything that isn't known telemetry" instead leaks: any
        # other broadcast the device makes piles up for ever, the list is
        # rescanned every tick, and the process grows in both memory and CPU
        # until it pegs a core.
        batch, self.qc._pending = self.qc._pending, []
        newest = None
        for cmd, obj, _raw, _pb in batch:
            if cmd == _IOMETER and obj is not None:
                newest = obj          # request_id=0 broadcast: the last one wins
        if newest is None:
            return
        outs = {}
        for f in METER_FIELDS:
            if not hasattr(newest, f):
                continue
            entry = {"level": float(getattr(newest, f))}
            lim = LIMITER_FIELDS.get(f)
            if lim:
                entry["reduction_db"] = telemetry.limiter_reduction(newest, lim)
            outs[f] = entry
        self._last_meter = time.time()
        emit({"event": "meter", "at": self._last_meter, "outputs": outs})


# --------------------------------------------------- measured leveling ----
# The bench trims by ear against the meters. These ops add the measured half:
# a reference riff recorded once, then LUFS through the USB reamp path, and a
# loop that trims until the preset lands on target. All of it needs the optional
# audio extra, so every entry point degrades to a plain message instead of an
# import error the app would have to special-case.
def _audio_unavailable(exc):
    return {"available": False, "error": str(exc),
            "hint": "install the audio extra:  pip install -e '.[audio]'"}


def _audio():
    from . import audio_io, autolevel, loudness
    return audio_io, autolevel, loudness


def measure_ops(bench, emit):
    """The measured-leveling half of the op table, or stubs when audio is absent."""
    try:
        audio_io, autolevel, loudness = _audio()
    except Exception as exc:                       # noqa: BLE001 - reported, not raised
        stub = lambda m: _audio_unavailable(exc)   # noqa: E731
        return {k: stub for k in ("audio", "sample_arm", "sample_status",
                                  "sample_info", "sample_stop", "sample_discard", "cloud_take",
                                  "sample_play", "sample_stop_play", "measure",
                                  "autolevel", "apply_trim", "riffs", "use_riff",
                                  "revert_levels", "measure_many",
                                  "measure_scenes", "level_scenes")}

    device_id = getattr(bench.qc, "device_id", None)
    # Selecting a riff or a managed recording preserves the original reference.
    loaded = selected_path = None

    def audio(m):
        try:
            devs = audio_io.list_devices()
        except Exception as exc:                   # noqa: BLE001
            return _audio_unavailable(exc)
        qc = [d for d in devs if d["is_quad_cortex"]]
        try:
            audio_io.require_unambiguous(device_id)
        except RuntimeError as exc:
            return {"available": False, "devices": devs, "error": str(exc)}
        import os
        current = selected_path or audio_io.DEFAULT_SAMPLE_PATH
        return {"available": True, "devices": devs,
                "quad_cortex": qc[0] if len(qc) == 1 else None,
                "sample": current if os.path.isfile(current) else None}

    def guard(fn):
        def run(m):
            try:
                return fn(m)
            except Exception as exc:               # noqa: BLE001
                return {"error": f"{type(exc).__name__}: {exc}"}
        return run

    def do_play(m):
        """Audition the riff through the preset — heard, not measured.

        The input is fed from USB but the output is left alone, so the preset
        reaches the XLRs as usual and the player hears it in the room. That is the
        opposite of a measurement, which taps the output away and is silent.
        """
        import threading
        audio_io.require_unambiguous(device_id)
        stim, rate = audio_io.load_wav(m.get("path") or selected_path or audio_io.DEFAULT_SAMPLE_PATH)
        expected = autolevel.require_active(bench.qc)
        in_row, out_row = autolevel.measurement_rows(bench.qc)
        seconds = round(stim.shape[0] / float(rate), 2)

        def run():
            try:
                with autolevel.reamp_routing(bench.qc, in_row=in_row, out_row=out_row,
                                             tap=False, expected=expected):
                    audio_io.play(stim, rate=rate, blocking=True, device_id=device_id)
            except Exception as exc:                          # noqa: BLE001
                emit({"event": "play", "error": str(exc)})
            else:
                emit({"event": "play", "done": True})

        threading.Thread(target=run, daemon=True).start()
        return {"playing": True, "seconds": seconds, "through_row": in_row,
                "note": "heard through the preset — the output is not tapped"}

    def do_stop_play(m):
        audio_io.stop_play()
        return {"playing": False}

    def check_name(target, state):
        if target.get("name") and not target.get("cloud_id") and target["name"] != state.get("name"):
            raise ValueError(f"Expected {target['name']!r}, but the slot holds {state.get('name')!r}")

    def do_measure_many(m):
        """Measure a list of presets and report what each one needs. Writes nothing.

        Emits per-preset progress so a table can fill in as it goes rather than
        appearing all at once after a minute of silence.
        """
        target = float(m.get("target", autolevel.DEFAULT_TARGET_LUFS))
        metric = m.get("metric", "lufs")
        perceived = metric == "perceived" or bool(m.get("perceived"))
        rows = []
        cancelled = m.get("_cancel", threading.Event())
        presets = m.get("presets") or []
        if presets and not cancelled.is_set():
            audio_io.require_unambiguous(device_id)
        for i, p in enumerate(presets):
            if cancelled.is_set():
                break
            emit({"event": "measuring", "index": i, "name": p.get("name"),
                  "total": len(presets)})
            try:
                folder, slot, cloud = p["folder_key"], int(p["position"]), p.get("cloud_id", "")
                factory = bool(p.get("is_factory"))
                check_name(p, bench.open(folder, slot, factory, cloud))
                expected = bench.active_target(folder, slot, cloud, factory)
                if expected is None:
                    raise RuntimeError("could not confirm the preset to measure")
                in_row, out_row = autolevel.measurement_rows(bench.qc)
                with autolevel.reamp_routing(bench.qc, in_row=in_row, out_row=out_row,
                                             expected=expected):
                    res = autolevel.measure(di_path=m.get("di_path") or selected_path,
                                            perceived=perceived, device_id=device_id)
                row = {"position": int(p["position"]), "name": p.get("name"),
                       "row": out_row, "error": res.get("error")}
                if not res.get("error"):
                    got = (res.get("zwicker_n5_rel") if metric == "perceived"
                           else res.get("lufs_integrated"))
                    row.update({
                        "lufs": res.get("lufs_integrated"),
                        "n5": res.get("zwicker_n5_rel"),
                        "true_peak": res.get("true_peak_dbtp"),
                        "measured": got,
                        "correction_db": autolevel._delta(res, target, metric),
                    })
            except Exception as exc:                          # noqa: BLE001
                row = {"position": int(p.get("position", -1)), "name": p.get("name"),
                       "error": "%s: %s" % (type(exc).__name__, exc)}
            rows.append(row)
            emit({"event": "measured", "row": row})
            if getattr(bench.qc, "_reamp_incomplete", False):
                break
        vals = [r["measured"] for r in rows if r.get("measured") is not None]
        if cancelled.is_set():
            emit({"event": "cancelled", "done": len(rows), "total": len(presets)})
        return {"target": target, "metric": metric, "rows": rows,
                "cancelled": cancelled.is_set(),
                "spread": (round(max(vals) - min(vals), 2) if len(vals) > 1 else None)}

    def scene_target(m):
        expected = autolevel.require_active(bench.qc)
        state = bench.preset_state()
        slot = m.get("preset")
        if slot:
            active = bench.active_target(slot["folderKey"], slot["position"],
                                         slot.get("cloudId", ""), bool(slot.get("isFactory")))
            if active != expected or (not slot.get("cloudId") and slot["name"] != state["name"]):
                raise ValueError("the active preset changed before scene leveling")
        return expected, state

    def do_measure_scenes(m):
        """Measure confirmed scenes with temporary reamp routing, without trimming."""
        target = float(m.get("target", autolevel.DEFAULT_TARGET_LUFS))
        want = m.get("scenes")
        want = list(range(autolevel.MAX_SCENES)) if want is None else want
        if any(not isinstance(scene, int) or not 0 <= scene < autolevel.MAX_SCENES
               for scene in want):
            return {"error": "scenes must be numbered 0–7"}
        if not want:
            return {"target": target, "rows": []}
        audio_io.require_unambiguous(device_id)
        expected, state = scene_target(m)
        labels = state.get("scene_labels") or []
        cancel = m.get("_cancel", threading.Event())
        before = bench.current_scene(default=None)
        if before is None:
            return {"error": "could not read the active scene before measurement"}
        rows = []
        in_row, out_row = autolevel.measurement_rows(bench.qc)
        try:
            with autolevel.reamp_routing(bench.qc, in_row=in_row, out_row=out_row,
                                         expected=expected):
                for sc in want:
                    if cancel.is_set():
                        break
                    label = labels[sc] if sc < len(labels) else ""
                    emit({"event": "scene_measuring", "scene": sc})
                    row = {"scene": sc, "name": label or None}
                    autolevel.require_active(bench.qc, expected)
                    bench.qc.set_scene(sc)
                    if not bench.qc._await_scene(sc):
                        row["error"] = "scene switch not confirmed"
                        rows.append(row)
                        emit({"event": "scene_measured", "row": row})
                        break
                    res = autolevel.measure(di_path=m.get("di_path") or selected_path, device_id=device_id)
                    if res.get("error"):
                        row["error"] = res["error"]
                    else:
                        row.update({
                            "measured": res.get("lufs_integrated"),
                            "true_peak": res.get("true_peak_dbtp"),
                            "correction_db": autolevel._delta(res, target, "lufs"),
                        })
                        tp = res.get("true_peak_dbtp")
                        if tp is not None and row["correction_db"] is not None:
                            head = autolevel.TRUE_PEAK_CEILING_DBTP - tp
                            row["limited"] = row["correction_db"] > head
                    rows.append(row)
                    emit({"event": "scene_measured", "row": row})
        finally:
            autolevel.require_active(bench.qc, expected)
            bench.set_scene(before)
        return {"target": target, "rows": rows}

    def do_level_scenes(m):
        """Write the per-scene trims. Explicit — nothing here happens by default."""
        audio_io.require_unambiguous(device_id)
        expected, _ = scene_target(m)
        return autolevel.level_scenes(
            bench.qc, scenes=m.get("scenes"), expected=expected, reviewed=m.get("trims"),
            cancel=m.get("_cancel"), on_scene=lambda sc: emit({"event": "scene_measuring", "scene": sc}),
            target=float(m.get("target", autolevel.DEFAULT_TARGET_LUFS)),
            di_path=m.get("di_path") or selected_path, dry_run=bool(m.get("dry_run", False)))

    def do_measure(m):
        # The signal enters on one lane and leaves on another; feeding and tapping
        # the same row would cut the chain and measure a dead end.
        audio_io.require_unambiguous(device_id)
        expected = autolevel.require_active(bench.qc)
        in_row, out_row = autolevel.measurement_rows(bench.qc)
        with autolevel.reamp_routing(bench.qc, in_row=in_row, out_row=out_row,
                                     expected=expected):
            return {"measurement": autolevel.measure(
                di_path=m.get("di_path") or selected_path,
                perceived=bool(m.get("perceived")), device_id=device_id)}

    #: What each lane read before a trim was applied, so it can be put back. Keyed by
    #: (preset identity, row), since different slots can use the same name.
    applied = {}

    def _state_id(state):
        return (state.get("folder_key"), state.get("position"), state.get("cloud_id"))

    def do_revert(m):
        """Put every fader this session moved back where it was."""
        identity = _state_id(bench.preset_state())
        back = []
        for (preset, row), db in list(applied.items()):
            if preset != identity:
                continue
            bench.set_db(row, db)
            back.append({"row": row, "db": db})
            applied.pop((preset, row), None)
        return {"reverted": back, "remaining": len(applied)}

    def do_riffs(m):
        """The riffs the bench brings itself, and which one is loaded.

        Recording was the only way to get a reference signal, and the one thing
        known about recorded ones is that the first attempt is usually unusable
        — the first riff played into this feature peaked at -22.8 dBFS with 74%
        of its samples near silence. A player without a guitar to hand could not
        start at all. These need no guitar and no room.
        """
        from . import riffs
        import os
        recorded = os.path.isfile(audio_io.DEFAULT_SAMPLE_PATH)
        legacy = {}
        if recorded and m.get("include_legacy"):
            legacy["legacyAudio"] = audio_io.encoded_wav(*audio_io.load_wav(audio_io.DEFAULT_SAMPLE_PATH))
        return {**legacy, "riffs": [{"name": n, "why": w, "seconds": s2,
                           "path": riffs.path_for(n),
                           "rendered": os.path.exists(riffs.path_for(n))}
                          for n, w, s2 in riffs.catalogue()],
                "loaded": loaded,
                "recorded": recorded}

    def do_use_riff(m):
        """Select a built-in, a managed recording, or the original take (empty name)."""
        from . import riffs
        nonlocal loaded, selected_path
        name = m.get("name")
        if not isinstance(name, str):
            return {"error": "which riff?"}
        if name.startswith("di:"):
            import os
            import re
            # Main resolves the ID inside Patchbay's private recording directory.
            path, why = m.get("path"), None
            if m.get("if_loaded"):
                if loaded != name:
                    return {"loaded": loaded}
                if path is None:
                    loaded = selected_path = None
                    return {"loaded": None}
            if (not isinstance(path, str) or not re.fullmatch(r"[a-f0-9-]{36}", name[3:])
                    or not os.path.basename(path).startswith(name[3:] + ".")
                    or not path.endswith(".wav") or os.path.islink(path) or not os.path.isfile(path)):
                return {"error": "no such recording"}
        else:
            try:
                # Validate before resolving any cache path, including existing files.
                why = riffs.describe(name) if name else None
                path = riffs.ensure(name) if name else None
            except KeyError:
                return {"error": "no riff called %r" % name}
        info = audio_io.sample_info(path)
        if not info:
            return {"error": "no reference riff yet"}
        loaded, selected_path = name or None, path
        return {**info, "loaded": loaded, "why": why}

    def do_stop(m):
        nonlocal loaded, selected_path
        result = sampler().stop(path=m.get("path") or None)
        if result.get("path") == audio_io.DEFAULT_SAMPLE_PATH:
            loaded = selected_path = None
        return result

    def do_status(m):
        recorder = sampler()
        # A take can auto-stop before the UI asks to keep it. Report its
        # transport state until stop() finishes storing it.
        if recorder.state != recorder.IDLE and recorder.result is None:
            return recorder.status()
        return audio_io.sample_info(selected_path) or recorder.status()

    def do_apply_trim(m):
        """Write ONE proposed correction — the number the report is showing.

        Distinct from `autolevel`, which measures again and decides for itself.
        The report proposes a correction, the user is free to change it, and
        Apply must write what is on the screen: re-deriving it here would make
        the table describe a change nobody is going to make.

        The correction is relative — "3.2 dB quieter than it is now" — because
        that is what a measurement produces. The absolute value it lands on is
        returned so the caller can show where the fader ended up, and the value
        it started from goes into the same undo store `revert_levels` reads.
        """
        expected = None
        if m.get("folder_key") is not None:
            folder, slot, cloud = m["folder_key"], int(m["position"]), m.get("cloud_id", "")
            factory = bool(m.get("is_factory"))
            expected = bench.active_target(folder, slot, cloud, factory)
            if expected is None:
                bench.open(folder, slot, factory, cloud)
                expected = bench.active_target(folder, slot, cloud, factory)
                if expected is None:
                    return {"error": "could not confirm the preset to trim"}
        state = bench.preset_state() or {}
        check_name(m, state)
        row = int(m["row"]) if m.get("row") is not None else autolevel.measurement_rows(bench.qc)[1]
        before = next((l["db"] for l in state.get("lanes", []) if l.get("row") == row), None)
        if before is None:
            return {"error": "row %d has no output control to trim" % row}
        lo, hi = db_range()
        want = float(m["db"]) if m.get("absolute") else float(m["db"]) + before
        landed = max(lo, min(hi, want))
        if expected is not None and bench.qc.get_setlist_position() != expected:
            return {"error": "the active preset changed before applying the trim"}
        applied.setdefault((_state_id(state), row), before)
        bench.set_db(row, landed)
        actual = next((l["db"] for l in bench.preset_state()["lanes"] if l["row"] == row), None)
        if actual is None or abs(actual - landed) > 0.02:
            return {"error": "could not verify the applied trim"}
        out = {"row": row, "from_db": round(before, 2), "db": round(landed, 2),
               "applied_db": round(landed - before, 2),
               "preset": state.get("name"), "position": m.get("position")}
        if abs(landed - want) > 0.01:
            # The fader has ends too, and a trim that could not be given in full
            # has to say so rather than look like it was.
            out["limited_by"] = "range"
            out["short_by_db"] = round(want - landed, 2)
            out["knob_limit_db"] = hi if want > landed else lo
        return out

    def do_autolevel(m):
        # Trim the lane the sound leaves by, not row 0: a preset that enters on one
        # lane and exits on another would otherwise have its head trimmed while its
        # tail is what gets measured.
        audio_io.require_unambiguous(device_id)
        in_row, tail = autolevel.measurement_rows(bench.qc)
        row = int(m["row"]) if m.get("row") is not None else tail
        # The lane's own output volume is the right knob here: it is stored in the
        # preset, it is what the bench's fader already shows, and it adds nothing
        # to the grid. An assigned lane Volume reads and writes the active scene.
        knob = (autolevel.LaneVolumeTrim(bench, row) if m.get("knob", "lane") == "lane"
                else autolevel.GainBlockTrim(bench.qc, row))
        # Report-only unless the caller says otherwise. The measured half exists to
        # tell you what a preset needs; moving somebody's faders is a separate
        # decision and has to be asked for.
        dry = m.get("dry_run")
        dry = True if dry is None else bool(dry)
        if not dry:
            state = bench.preset_state() or {}
            before = next((l["db"] for l in state.get("lanes", [])
                           if l.get("row") == row), None)
            if before is not None:
                applied.setdefault((_state_id(state), row), before)
        return autolevel.level_current(
            bench.qc,
            target=float(m.get("target", autolevel.DEFAULT_TARGET_LUFS)),
            metric=m.get("metric", "lufs"),
            tolerance=float(m.get("tolerance", autolevel.DEFAULT_TOLERANCE_LU)),
            max_iterations=int(m.get("max_iterations",
                                     autolevel.DEFAULT_MAX_ITERATIONS)),
            row=row, in_row=in_row, out_row=tail,
            di_path=m.get("di_path") or selected_path,
            dry_run=dry, trim=knob,
            on_step=lambda step: emit({"event": "autolevel", "row": row, "step": step}))

    # Only the serialized bench thread may change or restore the hardware trim.
    temporary_gain = None

    def restore_gain():
        nonlocal temporary_gain
        if temporary_gain is None:
            return
        previous, target = temporary_gain
        try:
            current = read_input_level(bench.qc)["db"]
            if abs(current - target) <= 0.05:
                write_input_level(bench.qc, previous, expected_db=current)
            # A change made on the hardware while armed belongs to the player.
            temporary_gain = None
        except Exception as exc:
            raise RuntimeError(f"Check QC Input 1 gain. Could not confirm restoration to {previous:g} dB.") from exc

    def finish(fn):
        def run(m):
            try:
                result = fn(m)
            except Exception:
                restore_gain()
                raise
            try:
                restore_gain()
            except RuntimeError as exc:
                # Preserve the recorded audio even if the device disconnected.
                result["gain_warning"] = str(exc)
            return result
        return guard(run)

    def do_arm(m):
        nonlocal temporary_gain
        recorder = sampler()
        if m.get("preview") and recorder.state != recorder.IDLE and recorder.result is None:
            return {"error": "Finish the recording in Leveling first."}
        restore_gain()
        db = m.get("gain_db")
        try:
            if db is not None:
                lo, hi = catalog.io_level_range(_in_level_param(1))
                if not m.get("preview") or type(db) not in (int, float) or not lo <= db <= hi:
                    raise ValueError("Invalid QC Input 1 recording gain")
                current = read_input_level(bench.qc)["db"]
                if abs(current - db) > 0.05:
                    if m.get("confirmed_db") != current:
                        return {"state": "idle", "confirm_gain_db": current}
                    temporary_gain = current, db
                    write_input_level(bench.qc, db, expected_db=current)
            return recorder.arm(
                threshold_dbfs=float(m.get("threshold_dbfs", -40.0)),
                max_seconds=float(m.get("max_seconds", 30.0)),
                silence_seconds=float(m.get("silence_seconds", 1.5)), device_id=device_id)
        except Exception:
            restore_gain()
            raise

    sampler = audio_io.sampler
    return {
        "audio": audio,
        "sample_arm": guard(do_arm),
        "sample_status": guard(do_status),
        "sample_info": guard(lambda m: audio_io.sample_info(m.get("path") or selected_path)
                             or {"state": "idle", "error": "no reference riff yet"}),
        "sample_stop": finish(do_stop),
        "cloud_take": finish(lambda m: sampler().stop(preview=True)),
        "sample_discard": finish(lambda m: sampler().discard()),
        "sample_play": guard(do_play),
        "sample_stop_play": guard(do_stop_play),
        "measure": guard(do_measure),
        "measure_many": guard(do_measure_many),
        "measure_scenes": guard(do_measure_scenes),
        "level_scenes": guard(do_level_scenes),
        "autolevel": guard(do_autolevel),
        "apply_trim": guard(do_apply_trim),
        "riffs": guard(do_riffs),
        "use_riff": guard(do_use_riff),
        "revert_levels": guard(do_revert),
    }


def _snapshot(device_id=None):
    """The gitignored on-disk DIRECTORY snapshot, if one has been written."""
    try:
        with open(directory.snapshot_path(device_id)) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _save_snapshot(cat, device_id=None):
    """Keep a good live listing warm — it holds personal library names, so it
    stays gitignored, exactly like the MCP server's own snapshot."""
    try:
        out = dict(cat)
        out.setdefault("_counts", directory.counts(cat))
        with open(directory.snapshot_path(device_id), "w") as fh:
            json.dump(out, fh, indent=1)
    except (OSError, TypeError):
        pass


# ──────────────────────────────────────────────────────────────── the loop ────

def _stdin_reader(q, emit):
    # Stop changes only the batch's Event, so it can bypass the serialized
    # device queue. Give each queued batch its own Event to retain early Stops.
    cancel = preview = playback = None
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        op = message.get("op")
        if op == "cloud_played":
            if playback and playback[0] == message.get("request"):
                playback[1].set()
            emit({"id": message.get("id"), "ok": True})
            continue
        if op == "cancel":
            if cancel is not None:
                cancel.set()
            emit({"id": message.get("id"), "ok": True, "cancelling": cancel is not None})
            continue
        preparing = op == "cloud_manage" and message.get("action") in ("prepare", "prepareOpen")
        if preparing or op in ("measure_many", "measure_scenes", "level_scenes", "cloud_reamp"):
            cancel = message["_cancel"] = threading.Event()
            if preparing or op == "cloud_reamp":
                preview = cancel
            if op == "cloud_reamp" and message.get("monitor"):
                message["_played"] = threading.Event()
                playback = (message.get("id"), message["_played"])
        q.put(message)
    if preview is not None:
        preview.set()
    q.put(None)


# ── the input trim ──────────────────────────────────────────────────────
#
# The QC's own IN 1/IN 2 LEVEL — a preamp trim on the hardware, global, not
# in any preset. Patchbay's meter rail adjusts it so a quiet guitar can be
# brought up before the riff is recorded. ModelRepo's IOSettings pseudo-model
# (31000) declares it as min=0 max=1, so the generic range code converts
# nothing; catalog.IO_LEVEL_DB carries the measured -12..+60 dB.

IN_LEVEL_PARAM = {1: 0, 2: 5}     # input port id -> param index in model 31000


def _in_level_param(port):
    idx = IN_LEVEL_PARAM.get(int(port))
    if idx is None or catalog.io_level_range(idx) is None:
        raise ValueError(f"input port {port}: no calibrated level range (only 1 and 2)")
    return idx


def read_input_level(qc, port=1):
    """The port's trim in dB, with the calibrated range it sits on."""
    idx = _in_level_param(port)
    io = qc.read_message("IOSettings")
    if io is None or not io.HasField("settings"):
        raise RuntimeError("could not read the I/O settings")
    lo, hi = catalog.io_level_range(idx)
    for p in io.settings.in_port:
        if p.input_port_id == int(port):
            return {"db": round(catalog.io_level_to_db(idx, p.level), 2),
                    "norm": round(p.level, 6), "min_db": lo, "max_db": hi}
    raise RuntimeError(f"input port {port} is not in the I/O settings the device sent")


def write_input_level(qc, db, port=1, *, expected_db=None):
    """Set the port's trim to `db` (clamped to the range) and read back what landed.

    Sends only the level field. A new correlated READ verifies the actual port.
    """
    idx = _in_level_param(port)
    lo, hi = catalog.io_level_range(idx)
    want = max(lo, min(hi, float(db)))
    before = read_input_level(qc, port)
    if expected_db is not None and before["db"] != expected_db:
        raise RuntimeError("Input gain changed. Check the QC before recording.")
    try:
        qc.set_io_port("in", int(port), level=catalog.io_level_from_db(idx, want))
        got = read_input_level(qc, port)
        if abs(got["db"] - want) > 0.05:
            raise RuntimeError("the I/O level readback did not match the requested trim")
    except Exception as exc:
        raise RuntimeError(f"{exc}; previous input level was {before['db']} dB") from exc
    got.update({"asked_db": float(db), "clamped": want != float(db), "previous": before})
    return got


def io_ops(bench):
    """The two stdio ops behind the meter rail's trim stepper."""
    return {
        "input_level": lambda m: {"port": int(m.get("port", 1)),
                                  **read_input_level(bench.qc, m.get("port", 1))},
        "set_input_level": lambda m: {"port": int(m.get("port", 1)),
                                      **write_input_level(bench.qc, m["db"], m.get("port", 1))},
    }


def serve(socket_path):
    """Attach to the daemon and serve the bench on stdio until stdin closes."""
    from .daemon import attach
    from .midi import patchbay_ops

    out_lock = threading.Lock()

    def emit(obj):
        with out_lock:
            sys.stdout.write(json.dumps(obj) + "\n")
            sys.stdout.flush()

    try:
        qc = attach(socket_path, source="patchbay")
    except Exception as exc:
        emit({"event": "fatal", "error": f"{type(exc).__name__}: {exc}"})
        return 1

    bench = Bench(qc)
    q: queue.Queue = queue.Queue()
    threading.Thread(target=_stdin_reader, args=(q, emit), daemon=True).start()

    ops = {
        "hello": lambda m: {"firmware": qc.firmware, "mixer_db": list(db_range())},
        "state": lambda m: {"preset": bench.preset_state()},
        "folders": lambda m: {"folders": bench.folders(bool(m.get("refresh")))},
        "open": lambda m: {"preset": bench.open(m["folder_key"], m["position"],
                                                m.get("is_factory", False),
                                                m.get("cloud_id", ""))},
        "level": lambda m: {"db": bench.set_db(m["row"], m["db"])},
        "switch": lambda m: {"on": bench.set_switch(m["row"], m["which"], m["on"])},
        "scene": lambda m: {"scene": bench.set_scene(m["index"])},
        "save": lambda m: {"saved": bench.save(m.get("name", ""),
                                                folder_key=m["folder_key"], position=m["position"],
                                                expected_name=m.get("expected_name"),
                                                overwrite=bool(m.get("overwrite")))},
        "dsp": lambda m: telemetry.sample(qc, meters=True, hold_s=1.5, emit=emit),
        "meter": lambda m: {"metering": _set_metering(bench, qc, m.get("on", True))},
    }
    from .phasing import Phasing
    phase = Phasing(qc, emit)
    ops.update(phase_scan=phase.scan, phase_apply=phase.apply, phase_undo=phase.undo)
    from .cloud_sampler import Sampler, di_info
    sampler = Sampler(qc, emit)
    ops.update(cloud_cleanup=sampler.cleanup, cloud_downloads=sampler.downloads, cloud_open=sampler.open, cloud_di_info=di_info,
               cloud_manage=sampler.manage, cloud_reamp=sampler.reamp, cloud_output=sampler.output)
    ops.update(measure_ops(bench, emit))
    ops.update(io_ops(bench))
    ops.update(patchbay_ops(qc))

    while True:
        # Block for a command, and pump once per idle tick. `get_nowait` here
        # burns a core: the QC streams metronome ticks continuously, so the
        # transport almost always has something buffered and returns instantly
        # without its own sleep — the loop then spins as fast as it can and
        # hammers the daemon socket with reads.
        try:
            msg = q.get(timeout=PUMP)
        except queue.Empty:
            bench.pump(emit)
            try:
                sampler.collect_idle()
            except Exception as exc:
                print(f"Preview cleanup deferred ({type(exc).__name__})", file=sys.stderr)
            continue
        if msg is None:
            if sampler.audition and sampler.audition.output:
                try:
                    sampler.output({"output": None})
                except Exception as exc:
                    print(f"Check temporary output ({exc})", file=sys.stderr)
            ops["sample_discard"]({})
            break
        rid = msg.get("id")
        op = msg.get("op")
        try:
            fn = ops.get(op)
            if fn is None:
                emit({"id": rid, "ok": False, "error": f"unknown op {op!r}"})
                continue
            emit({"id": rid, "ok": True, **fn(msg)})
        except Exception as exc:           # never let one bad call kill the bench
            emit({"id": rid, "ok": False, "error": f"{type(exc).__name__}: {exc}"})

    try:
        qc.close()
    except Exception:
        pass
    return 0


def _set_metering(bench, qc, on):
    """Ask the device to stream IOMeter (what Cortex Control sends on connect).

    Observed: the QC answers this with frames only while audio is actually
    moving — a silent rig produces none at all, on our subscription or the app's.
    """
    m = P.message_class("IOMeter")()
    m.action = P.ACTION["CREATE" if on else "DELETE"]
    m.request_id = qc.next_request_id()
    qc.send("IOMeter", m)
    bench.metering = bool(on)
    return bench.metering
