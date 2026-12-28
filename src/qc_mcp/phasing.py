"""Measure parallel amp branches on one USB clock. No preset saves or recalls."""
from __future__ import annotations

import base64
import io
import itertools
import math
import threading
import time
import uuid
import wave
from contextlib import ExitStack, contextmanager
from copy import deepcopy

from . import audio_io, catalog, riffs
from .autolevel import INTERNAL_OUT_PORTS, OUT_PORT_USB_5_6, reamp_routing, require_active
from .telemetry import capture_name
from .transport import bypass_pedal

RATE = audio_io.QC_RATE
DOCTOR = 16016
SEND = 13000
BLEND = 16013
RECEIVER = (3, 7)
BANDS = [80, 150, 350, 800, 2500, 6000]


def _db(power):
    return 10 * math.log10(max(float(power), 1e-12))


def _levels(wet):
    """Stereo power and channel levels in dBFS, without folding L and R to mono."""
    import numpy as np

    powers = np.mean(wet.astype(float)**2, axis=0)
    return [_db(powers.mean()), _db(powers[0]), _db(powers[1])]


def _delta(before, after):
    gain, left, right = (a-b for b, a in zip(before, after))
    return gain, [left, right]


def _improves(gain, channels):
    return gain >= .25 and min(channels) >= -.25


def _spectrum(power, freq):
    """Integrate power over contiguous twelfth-octave bands centered on 1 kHz."""
    import numpy as np

    edges = 1000 * 2 ** ((np.arange(-48, 38) - .5) / 12)
    total = np.r_[0., np.cumsum(power, dtype=float)]
    return np.diff(total[np.searchsorted(freq, edges)])


def stereo_spectrum(wet):
    """RMS dBFS per band, averaging channel power so stereo width survives."""
    import numpy as np

    n = len(wet)
    window = np.hanning(n)
    fft = np.fft.rfft(wet * window[:, None], axis=0)
    power = np.mean(abs(fft)**2, axis=1) * 2 / (n * (window @ window))
    return [round(_db(p), 2) for p in _spectrum(power, np.fft.rfftfreq(n, 1 / RATE))]


def analyse(tracks, slots):
    """Mono cross spectra. Band angle is arg(B * conj(A)), never a delay estimate."""
    import numpy as np

    if not np.isfinite(tracks).all():
        raise ValueError("Invalid USB samples")
    tracks = tracks.astype(float)
    tracks -= tracks.mean(axis=1, keepdims=True)
    gram = tracks @ tracks.T / tracks.shape[1]
    rms = np.sqrt(gram.diagonal())
    if min(rms) < 1e-5:
        raise ValueError("A branch is silent. Check the active amps, cabs and mixer.")
    n = len(rms)
    freq = np.fft.rfftfreq(tracks.shape[1], 1 / RATE)
    fft = np.fft.rfft(tracks * np.hanning(tracks.shape[1]))
    bands = []
    for lo, hi in zip(BANDS, BANDS[1:]):
        z = fft[:, (freq >= lo) & (freq < hi)]
        bands.append(z @ z.conj().T)
    pairs = []
    for i, j in itertools.combinations(range(n), 2):
        degrees = []
        for g in bands:
            energy = math.sqrt(abs(g[i, i] * g[j, j]))
            usable = energy > 1e-10 and abs(g[j, i]) > 0.1 * energy
            degrees.append(round(float(np.angle(g[j, i], deg=True)), 1) if usable else None)
        pairs.append(dict(a=i, b=j, degrees=degrees,
                          correlation=round(float(gram[i, j] / rms[i] / rms[j]), 3)))

    # A global inversion sounds the same. Prefer fewer inserts for equivalent sums.
    normal = np.ones(n)
    best = normal
    for signs in itertools.product(*[(1, -1) if slot else (1,) for slot in slots]):
        candidate = np.array(signs)
        power = candidate @ gram @ candidate
        previous = best @ gram @ best
        if power > previous or (power == previous and candidate.sum() > best.sum()):
            best = candidate
    gain = _db(best @ gram @ best) - _db(normal @ gram @ normal)
    if gain < 0.25:
        best, gain = normal, 0

    def interaction(sign):
        return [round(_db((sign @ g.real @ sign) / max(g.trace().real, 1e-12)), 2) for g in bands]

    independent = _spectrum(np.sum(abs(fft)**2, axis=0), freq)

    def spectrum(sign):
        summed = _spectrum(abs(sign @ fft)**2, freq)
        floor = independent.max() * 1e-6
        return [round(_db(p / ref), 2) if ref > floor else None
                for p, ref in zip(summed, independent)]

    return dict(pairs=pairs, bands=BANDS, gain=round(gain, 2),
                phaseSpectrum=spectrum(normal), predictedSpectrum=spectrum(best),
                proposed=[slot for slot, sign in zip(slots, best) if sign < 0],
                interaction=interaction(normal), predicted=interaction(best))


def _value(bp, key):
    row, col, index = key
    param = bp.chains[row].models[col].params[index]
    if param.scene_mode or param.expression:
        raise ValueError(f"Row {row+1}, block {col+1} has a scene or pedal controlled level.")
    return param.param_values[0].float_value


def _active(bp, scene, row, col):
    if bypass_pedal(bp.chains[row].models[col]):
        raise ValueError("Pedal-controlled bypass cannot be isolated reliably.")
    if row >= len(bp.bypass) or col >= len(bp.bypass[row].colBypass):
        raise ValueError("Missing bypass state. Read the preset again.")
    flags = bp.bypass[row].colBypass[col].sceneBypass
    if not flags:
        raise ValueError("Cannot verify which amps are active.")
    return not flags[scene if len(flags) > scene else 0].bypass


def layout(bp, scene, inserted=()):
    """Only insert between a branch's own cab and its merge, never on a shared bus."""
    if len(bp.chains) != 4 or any(len(ch.models) != 8 for ch in bp.chains):
        raise ValueError("USB phase capture requires a complete 4 × 8 grid.")
    amps, taps, slots = [], [], []
    inputs, outputs = [], []
    for row, ch in enumerate(bp.chains):
        if ch.in_portid == 1:
            inputs.append(row)
        elif ch.in_portid not in (0, 7):
            raise ValueError("Phasing needs a single instrument source on Input 1.")
        if ch.out_portid not in INTERNAL_OUT_PORTS:
            outputs.append(row)
        amp, cab, captures = [], [], []
        for col, model in enumerate(ch.models):
            info = catalog.lookup(model.hash) if model.hash else None
            if not info or not _active(bp, scene, row, col):
                continue
            category = info['category_id']
            if category in (1, 2):
                amp.append((col, info['name']))
            name = capture_name(model)
            if name:
                captures.append((col, name))
            if category in (12, 21, 32, 33):
                cab.append((col, info))
        # A drive capture may precede the amp. Prefer an explicit amp, then the last capture.
        if not amp and cab:
            amp = [item for item in captures if item[0] < cab[0][0]][-1:]
        if not amp:
            continue
        if len(amp) != 1 or len(cab) != 1 or amp[0][0] >= cab[0][0]:
            raise ValueError("Use one active amp followed by its own cab per parallel row.")
        col, info = cab[0]
        amps.append(dict(row=row, name=amp[0][1], cab=info['name']))
        end = len(ch.models)
        # A lower row may merge into the upper one before the end of the grid.
        for parent in ([ch, bp.chains[row-1]] if row % 2 else [ch]):
            for point in parent.split_control_points:
                if point.mix >= col:
                    end = min(end, point.mix)
                if point.split > col:
                    end = min(end, point.split)
        cell = (row, col+1)
        free = col+1 < end and cell != RECEIVER and not ch.models[col+1].hash
        # SOURCE can read an existing cab without disturbing the next block or the mixer.
        taps.append(cell if free or cell in inserted else (row, col))
        slots.append(dict(row=row, column=col+1) if free and not any(
            m.hash == DOCTOR for m in ch.models) else None)
    if len(amps) < 2 or not inputs or len({bp.chains[r].out_portid for r in outputs}) != 1:
        raise ValueError("Use two or more parallel amp/cab rows feeding one shared output.")
    if bp.chains[3].models[7].hash or (bp.chains[3].out_portid and 3 not in outputs):
        raise ValueError("USB phase capture needs row 4, column 8 free and no internal bus from row 4.")
    for ch in bp.chains:
        for model in ch.models:
            if model.sidechain_source_flag or model.hash in (SEND, 13004, 13006, 13008):
                raise ValueError("USB phase capture needs an unused Send 1 and no block sidechains.")
    lower = bp.chains[2]
    merge = [(p.split, p.mix) for p in lower.split_control_points]
    if any(mix >= 0 for _, mix in merge):
        if merge != [(-1, 0)] or not _default_mixer(lower):
            raise ValueError("USB phase capture needs a free fourth row or the default lower mixer.")
    return amps, taps, slots, inputs, outputs


def _default_mixer(ch):
    if len(ch.mixer) != 1 or any(b.bypass for b in ch.mixBypass):
        return False
    mixer = ch.mixer[0]
    defaults = [10/13, .5, 10/13, .5, 0, 10/13, 0, 0]
    return (mixer.hash == 11000 and not bypass_pedal(mixer) and len(mixer.params) == len(defaults)
            and all(not p.expression and not p.scene_mode and p.param_values
                    and all(abs(v.float_value - value) < 1e-6 for v in p.param_values)
                    for p, value in zip(mixer.params, defaults)))


def _stimulus(message):
    import numpy as np

    if "channels" in message:
        data = audio_io.decode_di(message["channels"])[:, 0]
    else:
        riff = message["riff"]
        data = riffs.render(riff) if riff else audio_io.load_wav(audio_io.DEFAULT_SAMPLE_PATH)[0][:, 0]
    # Use the same strongest two seconds on every pass, including after adjustment.
    size = 2 * RATE
    if len(data) < size:
        data = np.pad(data, (0, size-len(data)))
    starts = range(0, len(data)-size+1, RATE//2)
    start = max(starts, key=lambda i: np.sum(data[i:i+size]**2))
    x = data[start:start+size].copy()
    peak = np.max(abs(x))
    if not np.isfinite(peak) or peak < 0.001:
        raise ValueError("Choose a reference with a usable guitar signal.")
    x *= min(1, 0.16 / peak)
    ramp = np.linspace(0, 1, 240)
    x[:240] *= ramp
    x[-240:] *= ramp[::-1]
    return x


def _wav(data):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wav:
        wav.setparams((2, 2, RATE, 0, 'NONE', ''))
        wav.writeframes((data * 32767).astype('<i2').tobytes())
    return base64.b64encode(buf.getvalue()).decode('ascii')


@contextmanager
def _stream(device_id, di):
    """Keep the USB clock running while the device switches sources in silence."""
    import numpy as np

    play = np.pad(di, (RATE//4, RATE//5)).astype('float32')
    data = np.empty((len(play), 2), dtype='float32')
    done = threading.Event()
    pos = len(play)
    dropped = False

    def callback(indata, outdata, frames, timing, status):
        nonlocal pos, dropped
        outdata.fill(0)
        if pos == len(play):
            return
        dropped |= bool(status)
        end = min(pos + frames, len(play))
        outdata[:end-pos, 4:6] = play[pos:end, None]
        data[pos:end] = indata[:end-pos, 6:8]
        pos = end
        if pos == len(play):
            done.set()

    def capture():
        nonlocal pos
        done.clear()
        pos = 0
        if not done.wait(len(play)/RATE + 3) or dropped:
            raise RuntimeError("USB audio dropped samples. Retry the measurement.")
        if not np.isfinite(data).all() or abs(data).max() >= .999:
            raise ValueError("Invalid or clipped post-cab signal. Lower the cab level and retry.")
        return data[RATE//4:].mean(axis=1)

    # PortAudio indices can change while the grid is being routed.
    dev = audio_io.find_device(device_id=device_id)
    audio_io._check_channels(dev, (7, 8), (5, 6))
    with audio_io._sd().Stream(samplerate=RATE, device=dev['index'], channels=(8, 6),
                               dtype='float32', blocksize=512, callback=callback):
        yield capture


def _verify_grid(actual, expected):
    if actual == expected:
        return False
    # CorOS can reassign DSP cores after a topology edit, even on deletion.
    normalized = deepcopy(actual)
    for key in ('layout_code_1', 'layout_code_2', 'recompile_code_1', 'recompile_code_2'):
        getattr(normalized, key)[:] = getattr(expected, key)
    layout_changed = normalized != actual
    # Editing a legacy factory grid also refreshes its CorOS version stamps.
    for key in ('modified_version', 'oldest_compatible_version'):
        getattr(normalized, key)[:] = getattr(expected, key)
    if normalized != expected:
        raise RuntimeError("Grid differs after measurement. Check temporary blocks and routing before saving.")
    return layout_changed


class Phasing:
    """One pending proposal per bench. Renderer tokens never specify grid writes."""

    def __init__(self, qc, emit):
        self.qc = qc
        self.emit = emit
        self.token = None
        self.inserted = []

    def progress(self, step, **status):
        self.emit(dict(event='phase', step=step, **status))

    def _read(self, *, cleanup=False):
        # Inserts belong to the preset across scenes. A scene switch stops the
        # trial, but we can still remove our blocks on the same verified preset.
        require_active(self.qc, self.pointer)
        bp = self.qc.get_current_preset()
        if bp is None:
            raise RuntimeError("Cannot verify the active grid. Check temporary blocks and routing.")
        if not cleanup and self.qc._active_scene() != self.scene:
            raise RuntimeError("Cannot verify the active scene. Return to the measured scene.")
        require_active(self.qc, self.pointer)
        return bp

    def _set(self, key, value):
        self.qc.set_param(*key, value)
        time.sleep(.04)

    @contextmanager
    def _temporary(self, cell, model, param, value):
        row, col = cell
        if self._read().chains[row].models[col].hash:
            raise RuntimeError("The temporary measurement cell is no longer free.")
        try:
            self.qc.add_block(model, row, col, params={param: value})
            time.sleep(.3)
            state = self._read()
            if state.chains[row].models[col].hash != model or not _active(state, self.scene, row, col):
                raise RuntimeError(f"Could not engage the temporary block on row {row+1}. Check DSP.")
            # CorOS can ignore initial parameter values in an insert message.
            self._set((*cell, param), value)
            yield state
        finally:
            state = self._read(cleanup=True)
            if state.chains[row].models[col].hash not in (0, model):
                raise RuntimeError("Cannot verify temporary block identity. Check the grid.")
            if state.chains[row].models[col].hash:
                self.qc.delete_block(*cell)
                time.sleep(.35)

    def _route_taps(self, bp, restore):
        current = self._read()
        # A fourth row sharing the final destination is already routed to USB during reamp.
        port = OUT_PORT_USB_5_6 if bp.chains[3].out_portid else 0
        if (current.chains[2].mixer != bp.chains[2].mixer
                or current.chains[2].split_control_points != bp.chains[2].split_control_points
                or current.chains[2].mixBypass != bp.chains[2].mixBypass
                or current.chains[3].out_portid != port):
            raise RuntimeError("The lower routing changed during recording. Scan again.")

        def reset():
            require_active(self.qc, self.pointer)
            self.qc.set_routing(3, out_portid=port)
            time.sleep(.2)

        def merge():
            require_active(self.qc, self.pointer)
            self.qc.set_split_points(2, -1, 0)
            time.sleep(.4)

        if any(p.mix == 0 for p in bp.chains[2].split_control_points):
            restore.callback(merge)
            self.qc.remove_split(2)
            time.sleep(.35)
        require_active(self.qc, self.pointer)
        restore.callback(reset)
        self.qc.set_routing(3, out_portid=15)
        time.sleep(.35)

    def _clear_source(self):
        if self._read(cleanup=True).chains[3].models[7].hash == BLEND:
            self._set((*RECEIVER, 6), 0.)
            time.sleep(.15)

    def _isolate(self, bp, amps, taps):
        import numpy as np

        tracks, unstable = [], []
        with ExitStack() as restore:
            self._route_taps(bp, restore)
            restore.enter_context(self._temporary(RECEIVER, BLEND, 4, 1.))
            capture = restore.enter_context(_stream(self.qc.device_id, self.di))
            for i, (amp, cell) in enumerate(zip(amps, taps)):
                self.progress('isolating', name=amp['name'], index=i+1, total=len(amps))
                row, col = cell
                with ExitStack() as branch:
                    model = bp.chains[row].models[col].hash
                    if model:
                        state = self._read()
                        if state.chains[row].models[col].hash != model:
                            raise RuntimeError("The source block changed during measurement.")
                    else:
                        state = branch.enter_context(self._temporary(cell, SEND, 0, 0.))
                    # SOURCE lists 14 fixed inputs followed by occupied cells in grid order.
                    sources = [(r, c) for r, ch in enumerate(state.chains)
                               for c, m in enumerate(ch.models) if m.hash and (r, c) < RECEIVER]
                    if state.chains[3].models[7].hash != BLEND:
                        raise RuntimeError("The USB receiver was replaced.")
                    branch.callback(self._clear_source)
                    self._set((*RECEIVER, 6), (14 + sources.index(cell)) / (13 + len(sources)))
                    time.sleep(.25)
                    current = self._read()
                    flags = [(r, c) for r, ch in enumerate(current.chains)
                             for c, m in enumerate(ch.models) if m.sidechain_source_flag]
                    if (flags != [cell] or current.chains[3].out_portid != 15
                            or current.chains[3].models[7].hash != BLEND
                            or _value(current, (*RECEIVER, 4)) != 1
                            or not _active(current, self.scene, *RECEIVER)
                            or not _active(current, self.scene, *cell)
                            or current.chains[row].models[col].hash != (model or SEND)
                            or (not model and (
                                _value(current, (*cell, 0)) != 0
                                or _value(current, (*cell, 1)) != 1))):
                        raise RuntimeError(f"Could not verify the USB tap on row {row+1}.")
                    tracks.append(capture())
                    if i == len(amps)-1:
                        self.progress('checking')
                    repeat = capture()
                    if np.mean((repeat-tracks[-1])**2) > .01 * np.mean(repeat**2):
                        unstable.append(f"R{row+1}")
            self.progress('restoring')
        if unstable:
            raise ValueError(f"Repeat recordings differ on {', '.join(unstable)}. "
                             "Check modulation before the cab and USB timing, then measure again.")
        return np.stack(tracks)

    def _record(self):
        import numpy as np

        wet, _ = audio_io.play_and_record(self.di, tail_s=.65, device_id=self.qc.device_id,
                                          reject_dropouts=True)
        if (wet.ndim != 2 or wet.shape[1] != 2 or not len(wet) or not np.isfinite(wet).all()
                or not 1e-5 < abs(wet).max() < .999):
            raise ValueError("The stereo recording was silent, clipped or invalid. Check the output level.")
        return wet

    def _routing(self, inputs, outputs):
        return reamp_routing(self.qc, in_row=inputs[0], out_row=outputs[0], expected=self.pointer,
                             extra_inputs=inputs[1:], extra_outputs=outputs[1:])

    def _audition(self, adjusted):
        """Compare every relative polarity through the intact mixer and effects."""
        _, _, _, inputs, outputs = layout(adjusted, self.scene, self.inserted)
        slots = self.test_slots
        trials = []
        with self._routing(inputs, outputs):
            def select(bits):
                current = self._read()
                for (r, c), bit in zip(self.inserted, bits):
                    if (current.chains[r].models[c].hash != DOCTOR
                            or not _active(current, self.scene, r, c)):
                        raise RuntimeError("Phase Doctor was replaced or bypassed.")
                    if _value(current, (r, c, 0)) != bit:
                        self._set((r, c, 0), float(bit))
                state = self._read()
                for (r, c), bit in zip(self.inserted, bits):
                    if (state.chains[r].models[c].hash != DOCTOR
                            or not _active(state, self.scene, r, c)
                            or _value(state, (r, c, 0)) != bit):
                        raise RuntimeError("Could not verify Phase Doctor polarity.")
                if any(state.chains[r].out_portid != OUT_PORT_USB_5_6 for r in outputs):
                    raise RuntimeError("Stereo output routing changed during measurement.")

            for bits in itertools.product((1, 0), repeat=len(slots)):
                self.progress('comparing', index=len(trials)+1, total=2**len(slots))
                select(bits)
                gain, channels = _delta(self.baseline, _levels(self._record()))
                trials.append(dict(inverted=[s['row'] for s, bit in zip(slots, bits) if bit],
                                   gain=gain, channels=channels))
            best = max(trials, key=lambda t: (_improves(t['gain'], t['channels']), t['gain']))
            select([s['row'] in best['inverted'] for s in slots])
        final = self._read()
        for row, col in self.inserted:
            if final.chains[row].models[col].hash != DOCTOR:
                raise RuntimeError("Phase Doctor was replaced.")
            param = final.chains[row].models[col].params[0]
            if _value(final, (row, col, 0)) != (row in best['inverted']):
                raise RuntimeError("Phase Doctor polarity changed during measurement.")
            adjusted.chains[row].models[col].params[0].CopyFrom(param)
        _verify_grid(final, adjusted)
        return final, best, trials

    def _measure(self, bp):
        import numpy as np

        amps, taps, slots, inputs, outputs = layout(bp, self.scene, self.inserted)
        qc = self.qc
        if audio_io.sampler().state in ('armed', 'recording') or getattr(qc, '_reamp_incomplete', False):
            raise RuntimeError("Wait for the other recording or reamp to finish.")
        dev = audio_io.find_device(device_id=qc.device_id)
        audio_io._check_channels(dev, (7, 8), (5, 6))
        # One fixed reference removes the redundant global inversion.
        test_slots = [s for s in slots if s]
        if len(test_slots) == len(amps):
            test_slots = test_slots[1:]
        self.progress('routing')
        try:
            with self._routing(inputs, outputs):
                self.progress('recording')
                wet = self._record()
                require_active(qc, self.pointer)
                solos = self._isolate(bp, amps, taps)
        finally:
            self.grid = self._read()
            changed = _verify_grid(self.grid, bp)
        if changed:
            # The last tap can cause a DSP reallocation. Score the resulting grid.
            self.progress('recording')
            with self._routing(inputs, outputs):
                wet = self._record()
            if self._read() != self.grid:
                raise RuntimeError("The grid changed during stereo confirmation. Scan again.")
        for amp, signal in zip(amps, solos):
            amp['db'] = _db(np.mean(signal**2))
        return dict(layoutChanged=changed, measurementOnly=not test_slots, testSlots=test_slots,
                    stereoLevels=_levels(wet), preset=bp.name, scene=self.scene, amps=amps,
                    audio=_wav(wet), stereoSpectrum=stereo_spectrum(wet),
                    sumDb=_db(np.mean(solos.sum(axis=0)**2)),
                    **analyse(solos, slots))

    def _publish(self, take):
        self.token = uuid.uuid4().hex
        return {'take': dict(take, token=self.token)}

    def scan(self, message):
        self.token = None
        self.inserted = []
        self.di = _stimulus(message)
        self.pointer = require_active(self.qc)
        self.scene = self.qc._active_scene()
        bp = self._read()
        self.original = bp
        take = self._measure(bp)
        self.baseline = take['stereoLevels']
        self.test_slots = take['testSlots']
        return self._publish(take)

    def _check(self, message):
        if not self.token or message.get('token') != self.token or self._read() != self.grid:
            raise RuntimeError("The preset or session changed. Scan again before editing.")

    def _remove(self):
        while self.inserted:
            row, col = self.inserted[-1]
            current = self._read(cleanup=True).chains[row].models[col]
            if current.hash:
                if current.hash != DOCTOR:
                    raise RuntimeError("Phase Doctor was replaced. No other block was removed.")
                self.qc.delete_block(row, col)
                time.sleep(.35)
                if self._read(cleanup=True).chains[row].models[col].hash:
                    raise RuntimeError("Could not verify removal of Phase Doctor.")
            self.inserted.pop()
        return _verify_grid(self._read(cleanup=True), self.original)

    def apply(self, message):
        self._check(message)
        if self.inserted or not self.test_slots:
            raise ValueError("No pending Phase Doctor adjustment.")
        if audio_io.sampler().state in ('armed', 'recording') or getattr(self.qc, '_reamp_incomplete', False):
            raise RuntimeError("Wait for the other recording or reamp to finish.")
        self.progress('applying')
        adjusted = self.grid
        try:
            for slot in self.test_slots:
                row, col = slot['row'], slot['column']
                if self._read() != adjusted or adjusted.chains[row].models[col].hash:
                    raise RuntimeError("The target cell is no longer available.")
                self.inserted.append((row, col))
                # Linked polarity inversion. Keep the frequency-dependent shifter off.
                params = {0: 1., 1: 0., 4: 1.}
                self.qc.add_block(DOCTOR, row, col, params=params)
                expected = deepcopy(adjusted)
                adjusted = self._read()
                if (adjusted.chains[row].models[col].hash != DOCTOR
                        or not _active(adjusted, self.scene, row, col)
                        or any(_value(adjusted, (row, col, i)) != v for i, v in params.items())):
                    raise RuntimeError("Phase Doctor did not engage. Check available DSP.")
                # Do not credit a concurrent level or routing change to Phase Doctor.
                expected.chains[row].models[col].CopyFrom(adjusted.chains[row].models[col])
                expected.bypass[row].colBypass[col].CopyFrom(adjusted.bypass[row].colBypass[col])
                _verify_grid(adjusted, expected)
            adjusted, best, trials = self._audition(adjusted)
            take = self._measure(adjusted)
            gain, channels = _delta(self.baseline, take['stereoLevels'])
            keep = _improves(best['gain'], best['channels']) and _improves(gain, channels)
            take.update(testSlots=self.test_slots, measurementOnly=False,
                        normalRows=[r for r, c in self.inserted if r not in best['inverted']],
                        trials=trials, measuredGain=round(gain, 2), channelGain=channels, kept=keep)
            if not keep:
                self.token = None
                take['layoutChanged'] |= self._remove()
                return {'take': dict(take, token='')}
        except Exception as error:
            if self.inserted and self._remove():
                raise RuntimeError(f"{error} Phase Doctor removed. CorOS reassigned DSP cores.") from error
            raise
        return self._publish(take)

    def undo(self, message):
        self._check(message)
        if not self.inserted:
            raise ValueError("No Phase Doctor adjustment to undo.")
        changed = self._remove()
        self.token = None
        return {"take": {"layoutChanged": changed}}
