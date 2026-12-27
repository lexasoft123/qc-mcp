"""Read-only DSP telemetry. Grid meter values are sparse parameter updates."""
import math
import time
from contextlib import ExitStack

from . import InputError, catalog, protocol as P
from .transport import QCError, QuadCortex


def limiter_reduction(message, field):
    """Estimated dB of gain reduction. Missing fields are not measurements."""
    if message.HasField(field):
        value = getattr(message, field)
        if 0 <= value <= 1:
            return round(40 * (1 - value), 2)
    return None


def _targets(models):
    samples = {}
    for location, mid in models.items():
        info = catalog.lookup(mid)
        if info:
            for index, param in enumerate(info["params"]):
                if param["type"] == "grMeter":
                    samples[(*location, index)] = []
    return samples


def _meters(models, samples, updates):
    for msg in updates:
        for chain in msg.preset.chains:
            for model in chain.models:
                for p in model.params:
                    key = (chain.row, model.column, p.index)
                    if key not in samples or len(p.param_values) != 1:
                        continue
                    v = p.param_values[0]
                    if v.HasField("float_value") and 0 <= v.float_value <= 1:
                        mid = models[chain.row, model.column]
                        samples[key].append(round(-catalog.to_display(mid, p.index, v.float_value), 2))
    return [{"row": r, "col": c, "name": catalog.name_of(models[r, c]).split(" [")[0], "index": i,
             "samples": len(values), "peak_reduction_db": max(values, default=None),
             "last_reduction_db": values[-1] if values else None}
            for (r, c, i), values in samples.items()]


def _diagnostics(msg):
    cores = []
    for soc in (1, 2):
        for local in (1, 2):
            field = f"SOC{soc}Core{local}Diagnostics"
            if not msg.HasField(field):
                continue
            d = getattr(msg, field)
            cores.append({"core": (soc - 1) * 2 + local, "soc": soc,
                          "percent": round(d.process_cpu, 2), "max_percent": round(d.process_cpu_max, 2),
                          "dma_percent": round(d.ext_dma_usage, 2), "error_flags": d.error_flags,
                          "internal_heap_bytes": d.internal_heap_usage,
                          "external_heap_bytes": d.external_heap_usage,
                          "pm_heap_bytes": d.internal_pm_heap_usage})
    return cores


def _capture_file(model):
    if model.hash not in (QuadCortex.CAPTURE_V1, QuadCortex.CAPTURE_V2):
        return None
    params = model.params
    idx = QuadCortex.CAPTURE_FILE_NAME_PARAM
    if len(params) <= idx or not params[idx].param_values:
        return None
    return params[idx].param_values[0].string_value


def capture_name(model):
    """The catalog name is a placeholder. The file stores the name after the 64-hex key."""
    return (_capture_file(model) or "")[64:].strip() or None


def _blocks(msg, preset):
    weights = {f"core{i}": 0.0 for i in range(1, 5)}
    blocks = []
    for r, chain in enumerate(msg.chains[:4]):
        for c, cell in enumerate(chain.columns[:8]):
            if cell.cpu_load <= 0:
                continue
            core = 2 * (r // 2) + 1 + cell.is_on_core2
            weights[f"core{core}"] += cell.cpu_load
            name = ""
            if preset is not None and r < len(preset.chains) and c < len(preset.chains[r].models):
                model = preset.chains[r].models[c]
                if model.hash:
                    name = capture_name(model) or catalog.name_of(model.hash).split(" [")[0]
            blocks.append({"row": r, "col": c, "cpu": round(cell.cpu_load, 4), "core": core,
                           "name": name})
    return {"by_core_weight": {k: round(v, 3) for k, v in weights.items()},
            "blocks": sorted(blocks, key=lambda b: -b["cpu"])}


def _is_meter(name, msg):
    return (name == "Grid" and msg is not None and msg.HasField("update_type")
            and msg.update_type == msg.METER_UPDATE)


def _edits(qc):
    # Synchronous reads also enqueue scene and parameter echoes. Leave these for their consumer.
    edits = []
    for cmd, msg, _, _ in qc._pending:
        name = P.COMMANDS.get(cmd)
        if (name in ("Scene", "Grid") and msg is not None and not _is_meter(name, msg)
                and msg.action == P.ACTION["UPDATE"]
                and msg.HasField("selected_scene" if name == "Scene" else "preset")):
            edits.append(msg)
    return edits


def _drain(qc, streams, queued):
    """Only take unsolicited DSP frames. Grid also carries ordinary edit replies."""
    keep = []
    for i, frame in enumerate(qc._pending):
        cmd, msg, _, _ = frame
        name = P.COMMANDS.get(cmd)
        if ((name in ("CPULoad", "Diagnostics") or _is_meter(name, msg)) and msg is not None
                and not msg.request_id and msg.action == P.ACTION["UPDATE"]):
            if i >= queued:
                streams[name].append(msg)
        else:
            keep.append(frame)
    qc._pending = keep


def _collect(qc, seconds, on_grid=None, *, edits=None):
    streams = {"CPULoad": [], "Diagnostics": [], "Grid": []}
    queued = len(qc._pending)
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        qc._collect(min(0.1, left))
        if on_grid:
            _drain(qc, streams, queued)
            queued = len(qc._pending)
            if _edits(qc) != edits:
                break
            if streams["Grid"]:
                on_grid(streams["Grid"])
                streams["Grid"].clear()
    _drain(qc, streams, queued)
    return streams


def _grid(preset):
    if preset is None:
        return None
    return {(r, c): (m.hash, _capture_file(m)) for r, ch in enumerate(preset.chains)
            for c, m in enumerate(ch.models) if m.hash}


def sample(qc, *, detail=True, meters=False, hold_s=1.3, emit=None):
    """Take a bounded snapshot without racing a request for the same frames."""
    if not math.isfinite(hold_s) or not 0.1 <= hold_s <= 10:
        raise InputError("hold_s must be between 0.1 and 10 seconds")
    with qc._io_lock, ExitStack() as cleanup:
        def subscribe(command, **fields):
            def send(action):
                qc.send(command, P.message_class(command)(
                    action=P.ACTION[action], request_id=qc.next_request_id(), **fields))
            send("CREATE")
            cleanup.callback(send, "DELETE")

        edits = _edits(qc) if detail else None
        preset = qc.get_current_preset() if detail else None
        if meters and preset is None:
            raise QCError("Could not read the grid for block meters")
        grid = _grid(preset)
        models = {cell: mid for cell, (mid, _) in (grid or {}).items()}
        targets = _targets(models) if meters else {}
        # Listen for existing subscriptions before adding any on a shared session.
        shared = qc.bridge or qc.shared or qc.attached
        previous = _collect(qc, 1.1 if shared else 0.05)
        if detail and _edits(qc) != edits:
            raise QCError("The scene or grid changed during DSP measurement. Measure again.")
        if not detail and previous["CPULoad"]:
            return {"total_percent": round(previous["CPULoad"][-1].cpu_total_load, 1)}
        if not previous["CPULoad"]:
            subscribe("CPULoad")
        if detail and (not shared or not previous["Diagnostics"]):
            subscribe("Diagnostics")
        # CorOS 4.2 keeps added cells in another listener's stream even after per-cell DELETE.
        passive = shared and bool(previous["Grid"])
        if not passive:
            for r, c in sorted({(r, c) for r, c, _ in targets}):
                subscribe("GridModelMeter", row=r, column=c)

        def live(updates):
            emit({"event": "reduction", "meters": _meters(models, targets, updates)})

        # The bridge flushes CREATEs at the next app message. Wait for our reply before timing.
        flags = qc.read_message("CompilerInhibitedModules", strict=True, timeout_ms=2500) if detail else None
        fresh = _collect(qc, hold_s, live if emit and targets else None, edits=edits)
        # Flush queued DELETEs with the grid verification below before releasing the lock.
        cleanup.close()
        loads = fresh["CPULoad"]
        if loads:
            out = {"total_percent": round(loads[-1].cpu_total_load, 1)}
        else:
            out = {"note": "no CPULoad update captured"}
        if not detail:
            return out
        out["inhibited"] = ({"global_gate": flags.global_gate, "global_eq": flags.global_eq}
                            if flags is not None and flags.action == P.ACTION["UPDATE"] else None)
        diag = fresh["Diagnostics"]
        out["cores"] = _diagnostics(diag[-1]) if diag else []
        if (preset is not None and _grid(qc.get_current_preset()) != grid) or _edits(qc) != edits:
            raise QCError("The scene or grid changed during DSP measurement. Measure again.")
        if loads:
            out.update(_blocks(loads[-1], preset))
        if meters:
            out["shared_meter_stream"] = passive
            out["meters"] = _meters(models, targets, fresh["Grid"])
        return out
