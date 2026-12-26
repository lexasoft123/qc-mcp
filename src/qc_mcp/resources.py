"""Offline estimate of a proposed grid using stock CorOS 4.2 ModuleStats."""
from functools import lru_cache
from itertools import combinations
from pathlib import Path

from . import InputError, catalog, protocol as P

# Keep program code last. Reusable code occupies space once per core.
_FIELDS = ("cpu_percent", "edma_percent", "dm_heap_bytes", "pm_heap_bytes",
           "sd_heap_bytes", "dmda_bytes", "pmda_bytes", "pmco_bytes")
_SECOND_MONO = {12000: 12014, 12100: 12114, 12115: 12116}
_SENDS = {13000, 13001, 13006}
_RETURNS = {13002, 13003, 13007}
_LOOPS = {13004, 13005, 13008}
_FX = _SENDS | _RETURNS | _LOOPS
_IO_TRANSFER = (0.9067, 3.2, 624, 1808, 8456, 0, 0, 0)
_GLOBALS = [(0, 10), (7, 3), (0, 7), (7, 0), (0, 0)]


def _local_route(send=False, receive=False, mix=False):
    """Fixed routing allocations on the block's own core."""
    return (0.336 * send + 0.3343 * receive + 0.1003 * mix, 3.2 * mix,
            304 * send + 176 * receive + 440 * mix, 1808 * mix, 8456 * mix, 0, 0, 0)


def _junction(ch):
    """build_preset uses splitter, get_current_preset uses split_points."""
    sp = ch.get("splitter", {})
    points = ch.get("split_points", [])
    if not isinstance(sp, dict) or not isinstance(points, list) or len(points) > 1 or (sp and points):
        raise InputError("Expected one split/mix pair")
    pair = points[0] if points else [sp.get("split_col", -1), sp.get("mix_col", -1)]
    if not isinstance(pair, list) or len(pair) != 2 or any(type(x) is not int or not -1 <= x < 8 for x in pair):
        raise InputError("Split and mix columns must be -1 or 0..7")
    return tuple(pair)


def _decode(pair, cells, points, words):
    """Bits index compiler items, including invisible split path heads."""
    if not (isinstance(words, list) and len(words) == 1 and type(words[0]) is int
            and 0 <= words[0] < 2**32):
        return None
    items = []
    split, merge = points
    first = 2 * pair

    def append(kind, row, col, mid):
        bit = len(items)
        items.append({"bit": bit, "kind": kind, "row": row, "col": col, "hash": mid,
                      "core": first + 1 + ((words[0] >> bit) & 1)})

    for row in (first, first + 1):
        if row != first and split >= 0:
            append("path_head", row, split, 10003)
        for col in range(8):
            if row == first and col == split:
                append("splitter", row, col, 10004)
                append("path_head", row, col, 10003)
            if (row, col) in cells:
                append("block", row, col, cells[row, col])
            if row == first and col == merge:
                append("mixer", row, col, 11000)
    return items


def decode_layout(preset, chains):
    """Keep raw arrays intact. An absent mask differs from a valid zero mask."""
    layout = {key: list(getattr(preset, key)) for key in
              ("layout_code_1", "layout_code_2", "recompile_code_1", "recompile_code_2")}
    cells = {(ch["row"], b["slot"]): b["model_hash"] for ch in chains for b in ch["blocks"]}
    layout["pairs"] = []
    for pair in range(2):
        points = chains[2 * pair]["split_points"] if len(chains) > 2 * pair else []
        items = None
        if len(points) <= 1 and all(-1 <= v < 8 for point in points for v in point):
            items = _decode(pair, cells, points[0] if points else (-1, -1), layout[f"layout_code_{pair+1}"])
        layout["pairs"].append(items)
    return layout


def _lower_routing(cells, junction, sidechains):
    """Fixed Core 2 charges from rows 3–4 in Tetrad's fit.rs, before placing upper blocks."""
    split, merge = junction
    active = len({row for row, _ in cells if row >= 2})
    through = 0 if split or merge else 2 - active
    inputs = 1 if split else 2 - through
    outputs = 1 if merge else 2 - through
    transfers = inputs + outputs + through
    endpoints = channels = loopers = 0
    blocks = []
    for (row, col), mid in sorted(cells.items()):
        if row < 2:
            continue
        if mid in sidechains:
            kind, count, width = "sidechain", 1, 1
        elif mid in _SENDS:
            kind, count, width = "send", 1, 0
        elif mid in _FX:
            kind = "return" if mid in _RETURNS else "loop"
            count, width = (1 if mid in _RETURNS else 2), (2 if mid in (13007, 13008) else 1)
        elif mid == 27000:
            kind, count, width = "looper_x", 0, 0
            loopers += 1
        else:
            continue
        endpoints += count
        channels += width
        blocks.append({"row": row, "col": col, "hash": mid, "kind": kind,
                       "core2_cpu_budget": round(count * 0.7833 if count else 1.7, 4)})
    # The fit checker reserves four inbound channels for the two stereo lanes.
    cost = [transfers * v for v in _IO_TRANSFER]
    cost[0] += endpoints * 0.7833 + loopers * 1.7
    cost[2] += endpoints * 184
    return cost, {"lane_inputs": inputs, "lane_outputs": outputs, "pass_throughs": through,
                  "blocks": blocks, "core2_slots": transfers + endpoints + loopers,
                  "inbound_channels": 4 + channels, "inbound_limit": 8,
                  "core2_reserve": {k: round(v, 4) for k, v in zip(_FIELDS, cost) if v}}


@lru_cache(maxsize=1)
def _stats():
    data = P.message_class("ModuleStats", "4.2").FromString(
        Path(__file__).with_name("ModuleStats-4.2.pb").read_bytes())
    return {m.id: m for m in data.stats}, [_cost(c) for c in data.core_stats]


def _cost(item):
    return tuple(getattr(item, name) for name in _FIELDS)


def _placed_routes(nodes, pair, stats):
    """Local links and junctions with a known mask. Lower I/O is already reserved."""
    costs = [[0] * len(_FIELDS) for _ in range(2)]
    previous = [None, None]
    mixer = None
    head_cores = set()

    def charge(core, cost):
        costs[core] = [a + b for a, b in zip(costs[core], cost)]

    def link(source, target):
        if source != target:
            if source is not None:
                charge(source, _local_route(send=True))
            charge(target, _local_route(receive=True))

    for node in nodes:
        core = (node["core"] - 1) % 2
        lane = node["row"] % 2
        source = previous[lane]
        link(source, core)
        if node["kind"] == "splitter":
            previous[1] = core
            if source is None or source == core:
                charge(core, _local_route(send=source == core, receive=source is None))
        elif node["kind"] == "path_head":
            head = _cost(stats[10003])
            charge(core, head[:-1] + (0,) if core in head_cores else head)
            head_cores.add(core)
        elif node["kind"] == "mixer":
            mixer = core
            charge(core, _local_route(receive=True, mix=True))
        previous[lane] = core
    if mixer is not None:
        source = previous.pop()
        link(source, mixer)
        charge(mixer if source is None else source, _local_route(send=source == mixer, mix=True))
    for source in previous:
        if not pair and source == 1:
            charge(1, _local_route(mix=True))
            charge(1, (0.7297, 0, 304, 0, 0, 0, 0, 0))
        else:
            if source is not None:
                charge(source, _local_route(send=True))
            if not pair:
                charge(1, _IO_TRANSFER)
    return costs


def _place(items, limits, reserve, io, routes=None, fixed=None):
    """Try both cores for each block, pruning placements over any budget."""
    start = [(cpu,) + (0,) * (len(_FIELDS) - 1) for cpu in reserve]
    if io:
        start[1] = tuple(a + b for a, b in zip(start[1], io))
    if routes:
        start = [tuple(a + b for a, b in zip(base, extra)) for base, extra in zip(start, routes)]
    if any(a > b for used, budget in zip(start, limits) for a, b in zip(used, budget)):
        return None
    ordered = sorted(items, key=lambda x: max(a / b for a, b in zip(x[1], limits[0])),
                     reverse=True)

    def visit(i, used, code):
        if i == len(ordered):
            return used
        mid, cost, cell = ordered[i]
        options = []
        for core in ((fixed[cell],) if fixed is not None else (0, 1)):
            delta = cost if mid not in code[core] else cost[:-1] + (0,)
            total = tuple(a + b for a, b in zip(used[core], delta))
            peak = max(a / b for a, b in zip(total, limits[core]))
            if peak <= 1:
                options.append((peak, core, total))
        for _, core, total in sorted(options):
            next_used, next_code = used.copy(), code.copy()
            next_used[core] = total
            if mid is not None:
                next_code[core] = code[core] | {mid}
            result = visit(i + 1, next_used, next_code)
            if result:
                return result
        return None

    return visit(0, start, [set(), set()])


def _candidates(nodes, pair):
    # shortcut: search up to two core changes. Extend if a measured
    # grid needs more transitions to recover the gate or EQ.
    n = len(nodes)
    for changes in range(3):
        for cuts in combinations(range(1, n), changes):
            mask = 0
            for cut in cuts:
                mask ^= (1 << cut) - 1
            for candidate in (mask ^ ((1 << n) - 1), mask):
                yield [dict(node, core=2 * pair + 1 + ((candidate >> node["bit"]) & 1)) for node in nodes]


def _fit_pair(pair, items, budgets, io, nodes, stored, recompile, stats):
    def fit(placement):
        routes = fixed = None
        if placement is not None:
            routes = _placed_routes(placement, pair, stats)
            fixed = {(n["row"], n["col"]): (n["core"] - 1) % 2
                     for n in placement if n["kind"] == "block"}
        for reserve in (_GLOBALS if not pair else [(0, 0)]):
            usage = _place(items, budgets, reserve, io, routes, fixed)
            if usage:
                return usage, reserve
        return None, (0, 0)

    best = None
    if stored:
        usage, reserve = fit(nodes)
        if usage:
            # A zero upper word retries a placement which would inhibit EQ.
            # No corresponding effect was observed for the lower word.
            if pair or recompile != [0] or sum(reserve) == 10:
                return usage, reserve, nodes, "device_layout"
            best = usage, reserve, nodes
    source = "recompiled" if best else "search"
    for candidate in _candidates(nodes, pair):
        usage, reserve = fit(candidate)
        if usage and (not best or sum(reserve) > sum(best[1])):
            best = usage, reserve, candidate
            if pair or sum(reserve) == 10:
                break
    if best:
        return *best, source
    # Test the raw module budgets before ruling out more fragmented layouts.
    usage, reserve = fit(None)
    return usage, reserve, None, "modules_only" if usage else "search"


def predict(spec):
    """Use build_preset input or get_current_preset output, without touching USB."""
    if not isinstance(spec, dict) or not isinstance(spec.get("chains"), list):
        raise InputError("Expected a preset with a chains list")
    stats, limits = _stats()
    models = catalog._bundled(True)
    cells = {}
    unknown = []
    junctions = {}
    for ch in spec["chains"]:
        if not isinstance(ch, dict) or not isinstance(ch.get("blocks", []), list):
            raise InputError("Expected a chain with a blocks list")
        row = ch.get("row", 0)
        if type(row) is not int or not 0 <= row < 4:
            raise InputError("Row must be 0..3")
        if ch.get("splitter") or ch.get("split_points"):
            if row % 2 or row // 2 in junctions:
                raise InputError("Expected one split/mix pair")
            junctions[row // 2] = _junction(ch)
        for block in ch.get("blocks", []):
            if not isinstance(block, dict):
                raise InputError("Expected a block with col and hash")
            col = block.get("col", block.get("slot"))
            mid = block.get("hash", block.get("model_hash"))
            if type(col) is not int or not 0 <= col < 8 or (row, col) in cells:
                raise InputError("Each cell needs a unique column 0..7 within its row")
            if type(mid) is not int or mid <= 0:
                raise InputError("Expected a positive model hash")
            cells[row, col] = mid

    pairs = [[], []]
    mono = set()
    sidechains = {mid for mid, item in stats.items() if item.has_sidechain}
    counts = [0, 0]
    lower = junctions.get(1, (-1, -1))
    io, routing = _lower_routing(cells, tuple(x >= 0 for x in lower), sidechains)
    for (row, col), mid in sorted(cells.items()):
        pair = row // 2
        info = models.get(mid)
        engine = mid
        if info and info["category_id"] in (12, 21, 32, 33):
            engine = info["clones"] or mid
            if engine in _SECOND_MONO:
                if pair in mono:
                    engine = _SECOND_MONO[engine]
                mono.add(pair)
        # These routing blocks have no positive ModuleStats entry. The send
        # cost on upper rows depends on placement, so leave that case unknown.
        if pair and (mid in _FX or mid == 27000):
            cost = _local_route(send=mid not in _RETURNS, receive=mid not in _SENDS,
                                mix=mid in _RETURNS or mid in _LOOPS)
            pairs[pair].append((None, cost, (row, col)))
            continue
        item = stats.get(engine)
        if item is None:
            unknown.append({"row": row, "col": col, "hash": mid})
            continue
        cost = _cost(item)
        if item.has_sidechain:
            counts[pair] += 1
            rx = mid not in (16008, 16013, 18012, 30001)
            local = _local_route(receive=rx, mix=True)
            cost = tuple(a + b for a, b in zip(cost, local))
        pairs[pair].append((engine if item.reuse_pmco else None, cost, (row, col)))

    loopers = [r // 2 for (r, _), mid in cells.items() if mid in (27000, 27002)]
    reports = []
    layout = spec.get("dsp_layout", {})
    if not isinstance(layout, dict):
        raise InputError("Expected dsp_layout from get_current_preset")
    for pair, items in enumerate(pairs):
        budgets = limits[2 * pair:2 * pair + 2]
        words = layout.get(f"layout_code_{pair+1}")
        points = junctions.get(pair, (-1, -1))
        nodes = _decode(pair, cells, points, words)
        captured = layout.get("pairs")
        # A proposed edit may have retained the previous preset's metadata.
        stored = nodes is not None and isinstance(captured, list) and len(captured) == 2 and captured[pair] == nodes
        if not stored:
            nodes = _decode(pair, cells, points, [0])
        usage, reserve, placement, source = _fit_pair(
            pair, items, budgets, None if pair else io, nodes, stored, layout.get(f"recompile_code_{pair+1}"), stats)
        status = "over_budget" if not usage else "estimated_fit"
        if usage and not pair and sum(reserve) < 10:
            status = "gate_or_eq_at_risk"
        # An unknown lower block can also require resources on the I/O processor.
        if source == "modules_only" or any(m["row"] // 2 >= pair for m in unknown):
            status = "unknown"
        violations = []
        if counts[pair] > 2:
            violations.append("At most two sidechain blocks per row pair")
        if pair and routing["inbound_channels"] > routing["inbound_limit"]:
            violations.append("Interprocessor input channel limit exceeded")
        if len(loopers) > 1 and pair in loopers:
            violations.append("At most one looper per preset")
        if violations:
            status, usage = "over_budget", None
        cores = []
        for i, used in enumerate(usage or []):
            ratios = [a / b for a, b in zip(used, budgets[i])]
            cores.append({"core": 2 * pair + i + 1, "cpu_percent": round(used[0], 2),
                          "cpu_budget": round(budgets[i][0], 2),
                          "limiting_resource": _FIELDS[ratios.index(max(ratios))],
                          "budget_used_percent": round(100 * max(ratios), 2)})
        report = {"rows": [pair * 2, pair * 2 + 1], "status": status, "cores": cores,
                  "sidechains": counts[pair], "violations": violations,
                  "placement": source}
        if placement is not None:
            report["layout_mask"] = sum(((n["core"] - 1) % 2) << n["bit"] for n in placement)
            report["items"] = placement
        if not pair and usage and status != "unknown":
            report["estimated_inhibited"] = {"global_eq": sum(reserve) < 10, "global_gate": sum(reserve) == 0}
        reports.append(report)
    return {"profile": "Quad Cortex 4.2.0", "pairs": reports, "unknown_blocks": unknown,
            "lower_sidechains": counts[1], "core2_forwarding_budget": round(counts[1] * 0.7833, 3),
            "lower_routing": routing,
            "note": "Compiler estimate. Local routing, split processing, slot limits, global placement and firmware "
                    "can change the result. Check cpu_load after building."}
