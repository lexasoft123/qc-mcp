"""Device catalog: maps a block's numeric hash (== ModelRepo id) to its name,
the real gear it emulates (`tm`), category, and parameter schema.

Sourced from the QC's ModelRepo.xml (delivered over USB as the ModelRepo message,
a gzip+tar of ModelRepo.xml). A snapshot is bundled with the package; if the live
device sends a newer one, call load_from_bytes() to refresh.

The device names and emulated-gear references are Neural DSP's public device list:
https://neuraldsp.com/device-list
"""
from __future__ import annotations
from functools import lru_cache
import math
import os
import xml.etree.ElementTree as ET

from . import InputError, protocol

_live = {}


def _parse(xml_bytes):
    root = ET.fromstring(xml_bytes)
    models = {int(m.get("id")): (cat, m)
              for cat in root.findall("Category") for m in cat.findall("Model")}
    out = {}
    resolving = set()
    fields = {"name": "name", "type": "type", "defaultValue": "default",
              "min": "min", "max": "max", "units": "units", "skew": "skew",
              "stepNames": "step_names", "hidden": "hidden", "dynamic": "dynamic",
              "showAsInteger": "show_as_integer"}

    def resolve(mid):
        if mid in out:
            return out[mid]
        if mid in resolving:
            raise ValueError(f"cyclic model inheritance at model {mid}")
        if mid not in models:
            raise ValueError(f"missing clone parent model {mid}")
        resolving.add(mid)
        cat, mdl = models[mid]
        parent_id = mdl.get("clones")
        parent = resolve(int(parent_id)) if parent_id is not None else None
        params = [dict(p) for p in parent["params"]] if parent else []
        for p in mdl.findall("Parameter"):
            # An absent attribute inherits; an explicit empty attribute clears it.
            attrs = {key: p.get(xml) for xml, key in fields.items() if xml in p.attrib}
            replacement = p.get("replaces") if parent else None
            if replacement is not None:
                index = int(replacement)
                if not 0 <= index < len(params):
                    raise ValueError(f"model {mid}: replaces index {index} is out of range")
                params[index].update(attrs)
            else:
                params.append({key: attrs.get(key) for key in fields.values()})
        out[mid] = {
            "id": mid, "name": mdl.get("name", parent["name"] if parent else None),
            "tm": mdl.get("tm", parent["tm"] if parent else ""),
            "category": cat.get("name"), "category_id": int(cat.get("id")),
            "params": params, "clones": int(parent_id) if parent_id else None,
        }
        resolving.remove(mid)
        return out[mid]

    for mid in models:
        resolve(mid)
    return out


@lru_cache(maxsize=2)
def _bundled(current):
    name = "ModelRepo.xml" if current else "ModelRepo-4.1.xml"
    with open(os.path.join(os.path.dirname(__file__), name), "rb") as f:
        return _parse(f.read())


def _catalog():
    return _live.get(protocol.active_version()) or _bundled(protocol.supports("4.2"))


def require_model(model_hash):
    """Reject known newer blocks before a preset build clears the grid."""
    if not protocol.supports("4.2") and int(model_hash) not in _catalog():
        model = _bundled(True).get(int(model_hash))
        if model:
            raise InputError(f"{model['name']} needs CorOS 4.2 or newer")


def load_from_bytes(model_repo_payload):
    """Refresh the catalog from a live ModelRepo payload (gzip+tar of the xml)."""
    import io, tarfile, zlib
    data = model_repo_payload
    if data[:3] == b"\x1f\x8b\x08":
        data = zlib.decompress(data, 16 + zlib.MAX_WBITS)
    tf = tarfile.open(fileobj=io.BytesIO(data))
    xml = tf.extractfile("ModelRepo.xml").read()
    models = _parse(xml)
    _live[protocol.active_version()] = models
    return len(models)


# Some ranges in ModelRepo.xml are symbolic names the app resolves from a table
# compiled into its binary, so the XML alone cannot convert those parameters to
# a display value. Each entry here is CALIBRATED against Cortex Control — read a
# stored normalized value, read the dB the app shows for it, solve the line — so
# only add a name once it has actually been measured. An unresolved name still
# falls through to "no conversion", exactly as before.
#
#   MIXER  LaneOutputControl(23000) VOLUME and the merge Mixer(11000) levels.
#          Measured: 0.5 -> -14.0 dB and the untouched default 0.769230783 -> 0 dB
#          on two lanes, which fits -40..+12 dB linear exactly (-40/52 = 10/13).
#   EQ     Parametric-8 (4000), Parametric-3 (4001) and Output EQ (4004) band
#          GAIN, -12..+12 dB linear, 0 dB at 0.5. Cortex Control shows 0.4417
#          as -1.4 dB and 0.2901 as -5.0 dB. Measured by sound (Quad Cortex mini,
#          CorOS 4.1.1): a Peak band written 1.0 boosts +12.0 dB at its
#          frequency, 0.0 cuts -12.0 dB, a Lo shelf written 0.75 is a +6 dB
#          shelf within 0.4 dB.
#          The 256 Factory presets hold 1,859 band gains, the 23 stock Global EQ
#          presets 115 more, all within 0..1 and mostly 0.5. A raw dB float
#          written there reads back as written, but the device plays it on the
#          0..1 scale (0 dB sent raw is 0.0, a -12 dB cut).
SYMBOLIC = {
    "MIN_MIXER_DB": -40.0,
    "MAX_MIXER_DB": 12.0,
    "MIN_EQ_DB": -12.0,
    "MAX_EQ_DB": 12.0,
}

# I/O port levels, which SYMBOLIC cannot reach: ModelRepo declares IOSettings
# (31000) levels as a literal min=0 max=1, so `display_range` treats the display
# range IS 0..1 and every conversion is a no-op. The real range has to be
# measured against the app and kept here, keyed by (block, param index).
#
#   IN 1 LEVEL  -12 .. +60 dB, linear. Measured on a QC (CorOS 4.1.0) 2026-09-09
#               against Cortex Control's I/O panel: the knob at minimum reads
#               -12.00 dB, at maximum +60.00 dB, and the untouched setting
#               0.166667 reads 0.00 dB — an interior point that lands exactly on
#               the line (-12 + 72/6 = 0), which is what rules out a taper.
#               Yes, it goes well above 0: it is a preamp trim, not a fader.
#   IN 2 LEVEL  the same -12 .. +60. Confirmed the same day from a different
#               resting value entirely: 0.513889 reads 25.00 dB, and
#               -12 + 0.513889*72 = 25.000. Two ports, four points, one line.
IO_LEVEL_DB = {
    (31000, 0): (-12.0, 60.0),      # IN 1 LEVEL
    (31000, 5): (-12.0, 60.0),      # IN 2 LEVEL
}


def io_level_range(param_index, block_hash=31000):
    """The measured dB range of an I/O level param, or None if never measured."""
    return IO_LEVEL_DB.get((block_hash, param_index))


def io_level_to_db(param_index, norm, block_hash=31000):
    """Normalized 0-1 -> dB for a measured I/O level param."""
    r = io_level_range(param_index, block_hash)
    if r is None:
        return None
    lo, hi = r
    return lo + float(norm) * (hi - lo)


def io_level_from_db(param_index, db, block_hash=31000):
    """dB -> normalized 0-1, clamped to the range. None if never measured."""
    r = io_level_range(param_index, block_hash)
    if r is None:
        return None
    lo, hi = r
    return max(0.0, min(1.0, (float(db) - lo) / (hi - lo)))


# Pitch pedals whose position is a number of semitones. ModelRepo gives the Gojira
# WOW's PEDAL as a plain 0..100 %; how far it shifts depends on MODE and is in no
# file, so it was measured: QC mini, CorOS 4.1.1, 2026-11-27, a 220 Hz sine through
# the block, PEDAL written at every whole semitone of each mode, the pitch read back.
# All within 1 cent (FATSO -1..+0.1 cent, Blade 1 and Blade 2 -0.5..+0.1): the line
# needs no correction. MODE is a switch, stored as its step like any other switch
# (stepNames "Blade 2,Blade 1,FATSO", so FATSO = 2, the default):
#   Blade 2  0 .. +24   +12 at 50 %          PEDAL % = st * 100/24
#   Blade 1  0 .. +12   a fifth at 58.33 %   PEDAL % = st * 100/12
#   FATSO  -12 .. +12   the note at 50 %     PEDAL % = 50 + st * 100/24
# FATSO MIX (FATSO only) mixes the note as played with the shifted one: 100 % is the
# shifted note alone (a transpose), 50 % both. Only add a block once measured.
PEDAL_SEMITONES = {
    18009: {"pedal": 1, "mode": 11, "mix": 0,              # Gojira WOW
            "modes": {0: ("Blade 2", 0, 24), 1: ("Blade 1", 0, 12), 2: ("FATSO", -12, 12)},
            "mix_mode": 2},
}


def semitone_pedal(block_hash):
    """The measured pitch pedal of a block ({pedal, mode, modes: {step: (name, lo, hi)},
    mix, mix_mode}), or None."""
    return PEDAL_SEMITONES.get(int(block_hash or 0))


def pedal_from_semitones(block_hash, mode, semitones):
    """PEDAL % for a shift of `semitones` in MODE step `mode`; None when the block has no
    measured pedal or the shift is outside that mode's span."""
    sp = semitone_pedal(block_hash)
    if not sp or mode not in sp["modes"]:
        return None
    _name, lo, hi = sp["modes"][mode]
    st = float(semitones)
    if not lo - 1e-9 <= st <= hi + 1e-9:
        return None
    return 100.0 * (st - lo) / (hi - lo)


def semitones_from_pedal(block_hash, mode, percent):
    """The shift in semitones a PEDAL % gives in MODE step `mode`, or None."""
    sp = semitone_pedal(block_hash)
    if not sp or mode not in sp["modes"]:
        return None
    _name, lo, hi = sp["modes"][mode]
    return lo + (hi - lo) * float(percent) / 100.0


def _bound(v):
    """A parameter bound as a float: a literal, a calibrated symbolic name, or None."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return SYMBOLIC.get(v)


def _parameter(block_hash, param_index):
    model = lookup(block_hash)
    if model and 0 <= param_index < len(model["params"]):
        return model["params"][param_index]
    return None


def _bounds(param):
    if param is not None:
        lo, hi = _bound(param["min"]), _bound(param["max"])
        if lo is not None and hi is not None:
            return lo, hi
    return None


def display_range(block_hash, param_index):
    """The display-unit (lo, hi) of a param, calibrated symbolic bounds included, or None."""
    return _bounds(_parameter(block_hash, param_index))


class ParameterConversionError(InputError):
    """A value cannot be converted using the catalog's available metadata."""


def _conversion(block_hash, param_index):
    param = _parameter(block_hash, param_index)
    bounds = _bounds(param)
    if bounds is None:
        return None
    lo, hi = bounds
    label = f"model {block_hash} parameter {param_index}"
    if not math.isfinite(lo) or not math.isfinite(hi) or hi < lo:
        raise ParameterConversionError(f"invalid bounds for {label}")
    raw_skew = (param.get("skew") or "").strip()
    try:
        # ModelRepo follows JUCE: normalized = fraction ** skew.
        skew = 1.0 if raw_skew in ("", "LIN_SKEW") else float(raw_skew)
    except ValueError as exc:
        raise ParameterConversionError(
            f"unresolved skew {raw_skew!r} for {label}; use wire values directly"
        ) from exc
    if not math.isfinite(skew) or skew <= 0:
        raise ParameterConversionError(f"invalid skew {raw_skew!r} for {label}")
    return lo, hi, skew


def _finite(value):
    value = float(value)
    if not math.isfinite(value):
        raise ParameterConversionError("parameter value must be finite")
    return value


def to_norm(block_hash, param_index, display_value):
    """Convert a display value to the normalized 0-1 the device stores."""
    value = _finite(display_value)
    conversion = _conversion(block_hash, param_index)
    if conversion is None:
        return value
    lo, hi, skew = conversion
    if hi == lo:
        return 0.0
    fraction = max(0.0, min(1.0, (value - lo) / (hi - lo)))
    return fraction ** skew


def to_display(block_hash, param_index, nv):
    """Convert a stored normalized 0-1 value back to its display value."""
    value = _finite(nv)
    conversion = _conversion(block_hash, param_index)
    if conversion is None:
        return value
    lo, hi, skew = conversion
    fraction = max(0.0, min(1.0, value)) ** (1.0 / skew)
    display = lo + fraction * (hi - lo)
    if _shows_integer(block_hash, param_index):
        # What the app and the device show: Transpose SEMITONES stored at
        # 0.43875 reads -1.47 on the line but is displayed (and dialled) as -1.
        display = float(math.floor(display + 0.5))
    return display


def _shows_integer(block_hash, param_index):
    param = _parameter(block_hash, param_index)
    return bool(param) and (param.get("show_as_integer") or "").strip().lower() == "true"


def lookup(block_hash):
    """Return catalog info for a block hash, or None (hash 0 = empty slot)."""
    if not block_hash:
        return None
    return _catalog().get(int(block_hash))


def name_of(block_hash):
    m = lookup(block_hash)
    if not m:
        return "(empty)" if not block_hash else f"unknown#{block_hash}"
    tm = f" [{m['tm']}]" if m["tm"] else ""
    return f"{m['name']}{tm}"


def find(query=None, category=None):
    """Search the catalog by name/tm substring and/or category name substring."""
    q = (query or "").lower()
    c = (category or "").lower()
    res = []
    for m in _catalog().values():
        if q and q not in m["name"].lower() and q not in m["tm"].lower():
            continue
        if c and c not in m["category"].lower():
            continue
        res.append(m)
    return sorted(res, key=lambda m: m["id"])


def categories():
    cats = {}
    for m in _catalog().values():
        cats.setdefault((m["category_id"], m["category"]), 0)
        cats[(m["category_id"], m["category"])] += 1
    return sorted([(cid, cn, n) for (cid, cn), n in cats.items()])
