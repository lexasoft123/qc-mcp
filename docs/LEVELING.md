# Loudness metering and preset leveling

Level presets by measurement instead of by ear. Patchbay/the MCP plays one riff of
yours into every preset, measures what comes back, and trims each one until they sit
at the same loudness.

Needs the optional audio extra:

```bash
pip install -e '.[audio]'
```

All of it ships as prebuilt wheels on macOS arm64 / CPython 3.14 — no compiler, and
PortAudio is bundled inside the `sounddevice` wheel. `matplotlib` is in the list only
because **mosqito imports it without declaring it**; drop it and Zwicker loudness fails
at runtime. Without the extra the server still starts and every audio tool returns a
clear "install the audio extra" error.

## Choose the unit before recording

Leave only the intended Quad Cortex or Mini connected for USB recording,
reamping and automatic leveling. Selecting a HID device in [Patchbay](../app/README.md#which-unit-will-receive-my-edits)
or using `--device` controls preset edits. Audio discovery is separate.
After reconnecting, confirm `device_info()` and `audio_devices()` before
arming the recorder. Patchbay keeps a separate Bench list for each saved
device. Save pending edits before switching.

## The workflow

1. **Choose a reference.** In Patchbay, pick a built-in riff under **Source**, or record your own with `sample_arm()`.
2. **See what needs changing.** `suggest_levels(...)` reports the needed trims. It temporarily changes reamp routing and verifies restoration after measuring.
3. **Apply.** `level_preset()`, `level_scenes()`, or `level_setlist([...])`.
4. **Save** when you're happy (`save=True`, or `save_preset()` separately).

## USB channel map (manual 4.1.0, "USB Channels")

Host-side numbering — what `sounddevice`'s 1-based `mapping` uses.

| Host records (in) | Source | Grid-selectable |
|---|---|---|
| 1, 2 | Dry DI from analog Input 1 / 2 | no |
| 3, 4 | **Analog Output 1/L and 2/R** | no |
| 5–8 | **Grid USB Output 5–8**, one per output block | **yes** |

| Host plays (out) | Destination | Grid-selectable |
|---|---|---|
| 1, 2 | Analog Out 1/L, 2/R | no |
| 3, 4 | Analog Out 3/L, 4/R | no |
| 5–8 | **Grid USB Input 5–8**, pick on any input block | **yes** |

Two rules follow, and the code enforces both:

- **Measure on host 5/6, never 3/4.** Inputs 3/4 are fed from the *analog outputs*, so
  they ride the output stage — master volume would fold into the reading and the loop
  would end up levelling the master rather than the preset. Host 5–8 come from
  dedicated grid output blocks and bypass it.
- **Never play the stimulus on host outputs 1–4.** Those go straight to the analog
  jacks, bypassing The Grid: full-level audio into whatever you are monitoring on.
  `play_and_record` raises rather than doing it.

The Dry/Wet swap in I/O Settings only changes what 1/2 vs 3/4 carry, and the manual
notes channel names update on the host only after reconnecting or power cycling.

## The measurement rig

```
Mac  --host out 5/6-->  Grid USB Input 5/6    (in_portid 12, on the HEAD lane)
                              |
                        preset under test
                              |
Mac  <--host in 5/6---  Grid USB Output 5/6   (out_portid 14, on the TAIL lane)
```

**The head and the tail are usually different lanes.** A two-row preset takes In 1 on
row 0, hands off over the internal bus (`out_portid` 16–18), and leaves from row 2.
Swapping both ends of one row would cut the chain in half and measure nothing.
`autolevel.measurement_rows()` finds them: the first lane on a physical input, and the
last lane with blocks whose output is not internal. Pass `in_row`/`out_row` to override.

Both ends are temporary. `reamp_routing` records the original ports and restores them in
a `finally`, so an aborted run never leaves a preset wired to USB and silent to the
player. `feed=False` taps only the output, leaving the instrument input alone — the shape
for measuring what the player is actually playing.

**A measurement is silent in the room.** While the tail lane's output is tapped to USB it
is no longer going to the XLRs, so nothing reaches the monitors during a run.

### Reference riffs

Choose a part and guitar under **Source**, for example **Chords · Strat**.
Each pair comes from Strat take 2 and the Les Paul take. Both used the bridge
pickup with volume and tone at 10 and QC Input 1 at 0 dB. The individual
48 kHz, 24-bit mono WAVs preserve the original samples and natural decays.
Choose the same clip for every scene in a comparison.

| Part | Playing | Strat (duration, peak) | Les Paul (duration, peak) |
| --- | --- | ---: | ---: |
| Chords | Open Em, G, D, A | 10.5 s, −19.71 dBFS | 11.5 s, −11.10 dBFS |
| Chug | 16 palm-muted low E notes | 10.5 s, −16.41 dBFS | 10.9 s, −13.42 dBFS |
| Dynamics | E5 and A5, soft then hard | 10.0 s, −10.98 dBFS | 10.4 s, −5.13 dBFS |
| Lead | High E phrase, repeated on Les Paul | 11.6 s, −21.07 dBFS | 11.6 s, −13.16 dBFS |

For a shorter pass, use `chords`, `chug`, `lead`, `dynamics`, or `sweep`.
Only these synthetic riffs are normalized to −6 dBFS peak and cached in
`~/.qc-mcp/riffs/` on macOS. Preview volume has no effect on reamping.

    from qc_mcp import riffs
    riffs.catalogue()          # [(name, what it is for, seconds)]
    riffs.ensure("Chords · Strat")  # -> original-level packaged clip
    riffs.ensure("chords")     # -> path to a wav, rendered on first use

The bench lists the built-in riffs with `riffs`. Selecting one with `use_riff`
uses its WAV for playback, metering and measurement during the session.
Your recording stays in `~/.qc-mcp/reference_di.wav`. Choose **Your take**
to switch back, or send an empty name to `use_riff`.

### Keyboard

Every binding is declared once, in `app/src/renderer/src/keys.ts`, and the
legend and the `?` sheet are generated from it. They used to be written
separately and had already drifted: the strip along the bottom of the bench
listed five keys and omitted `space`, which is the one a player uses most and
the only one that works with both hands on the guitar.

### Proposals, not changes

Measuring produces a **proposal per preset**, and nothing is written until it is
applied. The number is editable first: the measurement is a good opinion about
loudness and a bad one about taste, and a lead that should sit two dB above the
rest is a decision the player makes. `apply_trim` writes what the report shows —
re-deriving it at Apply time would make the table describe a change nobody was
going to make.

Three states, kept apart because they behave differently:

| state | where it lives | survives a preset reload |
|---|---|---|
| proposed | the screen | — |
| applied | the device's lane fader | no |
| saved | the preset file | yes |

An applied-but-unsaved trim carries a **yellow dot** in the report. It is the
only thing on screen that distinguishes the middle row from the last one, and
the difference is silent otherwise: reloading the preset loses the trim with no
warning at all.

### Verified on hardware (2026-09-03, CorOS 4.1.0, a split-lane preset)

    rows: input row 0, output row 2
    pass 1: -13.29 LUFS, off by -4.7 dB
    pass 2: wrote -9.59 dB -> -17.92 LUFS, off by -0.08 dB — converged

Routing and the fader were both restored afterwards.

## What gets trimmed

A final **Gain** block (hash `16005`, param 0 `LEVEL`, −60 to +12 dB) is the default
for MCP auto-leveling. For one final output lane, `level_scenes(trim="lane")` uses
the lane's **Volume** (−40 to +12 dB) after the last effect and uses no grid slot.
`set_lane_output_scenes` also takes explicit A–H values in dB. Use `null` to leave
a scene's value alone. Lane Volume is a preset control. Hardware I/O and the
Master Volume knob are separate controls.

`LEVEL` carries a JUCE `skew` of 3.8018, so 0 dB sits at normalized **0.5** exactly, a
deliberate unity centre detent. `catalog.py` honours the declared skew on all 773
skewed parameters; before this it treated them as linear and a requested "+6 dB" landed
somewhere else entirely.

Both trim controls store independent scene values. The writer confirms each scene
switch before editing. A fixed delay can land a write in the wrong scene.

## Stage a guitar preset before matching scenes

1. **Input and amp response.** Check the instrument input on strong attacks and
   leave headroom. Resolve input clipping at the input. Set amp Gain or preamp
   Volume for breakup, Master for the modeled power-amp response, and the tone
   stack by ear. A blackface `US TWN Normal` or `US DLX Normal` uses **Volume**
   for preamp drive. `Brit TM45 Patch` has two channel gains, and `Solo 100
   Crunch Normal` has separate Gain and Master. Use **Amp Output** to set the
   signal feeding the cab once the amp's response is dialed in.
2. **Cab and effects feed.** Set the cab microphones' individual Level controls
   for their blend. Use **Cab Output Volume** to trim the whole mic'd cabinet
   before the effects. Set HPF and LPF in Hz and read back the actual values.
   A clean cab can keep more top end than a fizzy driven cab. Put studio-style
   stereo delays and reverbs after mono cabs when the repeats and tails should
   retain their width. Put delays or reverbs before a driven amp when you want
   the amp to color and compress the repeats or tails.
3. **Final scene balance.** Use a scene-specific amp or cab output change when
   the level mismatch is already present at that stage. Use the final lane's
   Volume if the FX feed is already right and the finished scene is too loud.
   Because lane Volume is last, a scene change there also scales any delay or
   reverb tail still running. Trim upstream when the outgoing tail should keep
   its level as it decays.
   Trim high-gain scenes down when they measure louder. Compression can raise
   average loudness even when the peak is lower than a clean scene's peak.
   Check for clipping upstream as well as at the final output.

Neural DSP documents the [amp controls](https://downloads.neuraldsp.com/file/quad-cortex/Quad%20Cortex%20User%20Manual%20v3.0.0.pdf#page=43),
[cab editor](https://downloads.neuraldsp.com/file/cortex-control-installers/v_1.2.0/Cortex%20Control%20v1.2.0.pdf#page=22),
and [lane output and USB routing](https://neuraldsp.com/manual/quad-cortex).

### How factory presets use the controls

On CorOS 4.1.1, **Solo 100 Lead** used −4.18 dB amp Output with its cab and final
lane at 0 dB. **Go To Scene Mode** used scene-specific amp Output (0 and +1.815 dB)
with a 0 dB cab and final lane. **Major Strat Vibes** scenes its two Plexis' Output
controls, leaves both cab outputs at 0 dB, varies one cab's mic blend by scene,
and trims both contributing lanes to −7.7 dB. Those are examples from different
topologies. Match the amp, cab and number of summed lanes when choosing a reference.

### Match loudness under a peak ceiling

Use the **same dry DI** for each scene, ideally at a level representative of the
player's stronger attacks. The built-in riffs in `src/qc_mcp/riffs.py` provide a
repeatable alternative. Measure LUFS to compare scene loudness, then true peak to
set headroom. Compare input peaks when using live strums, even with the guitar
volume at maximum.

For example, `level_scenes(trim="lane", target_lufs=-18, peak_ceiling_dbtp=-8,
dry_run=True)` lowers the requested LUFS target until the highest predicted true
peak fits. It uses a *shared* target for the measured scenes, so a dynamic clean
sets headroom without raising a compressed lead to the same peak. The ceiling
applies to the input sample used for the measurement.
Run the same measurement after applying, audition scene transitions, verify the
restored routing, and save only after checking the result.

In an eight-scene Knopfler preset, a common +10.9 dB lane setting left a 12.15 LU
spread. With separate amp/EQ Output settings and a 0 dB final lane, the same
Strat DI measured a 0.10 LU spread. Sultans of Swing used +5.5 dB at the Twin's
Output and peaked at −8.76 dBTP. Brothers in Arms used −7.3 dB at the Soldano's
Output and peaked at −16.12 dBTP at essentially the same integrated loudness.
The highest true peak across all eight was −7.92 dBTP.

## Metrics

| Field | What it is |
|---|---|
| `lufs_integrated` | ITU-R BS.1770 K-weighted, −70/−10 gated. The default target. |
| `lufs_short_term_max/p95` | 3 s windows. Approximated — see below. |
| `true_peak_dbtp` | BS.1770-4 Annex 2, 4× oversampled. Drives the guard. |
| `rms_dbfs`, `sample_peak_dbfs` | Plain, for sanity checks. |
| `zwicker_n5_rel`, `zwicker_n50_rel` | ISO 532-1, **relative** sones. Opt-in. |
| `spectral_balance` | Energy in 9 bands, dB relative to the whole signal. Opt-in. |
| `crest_db` | Peak-to-RMS. High = dynamic and peaky, low = compressed and dense. |

**Why two loudness metrics.** Two presets at equal LUFS do not sound equally loud when
one is dense distortion and the other is a clean. LUFS is the cheap, standard,
reproducible number; Zwicker is closer to the ear. Pass `metric="perceived"` to level by
it — but it costs about 0.9× realtime, so a 7 s riff takes ~6 s to analyse.

**Honest limits.**

- Short-term loudness is an approximation: pyloudnorm exposes only *gated* integrated
  loudness, so each 3 s window is measured with its own meter. A real short-term meter
  is ungated. Fine on a window that is mostly signal, less so on one straddling silence.
- Zwicker values are **relative**. There is no acoustic calibration between dBFS and
  Pascals, so the sone figures compare our own captures to each other and to nothing
  else. Never present them as calibrated sones.

## Failure modes the code refuses to paper over

- **Digital silence** → reported as an error, never as a quiet preset. On macOS a
  *denied microphone permission returns silence rather than failing*, so an all-zero
  capture almost always means permission, not level.
- **Below the −70 LUFS gate** → integrated loudness is −inf, so the tools say the signal
  gates out rather than reporting nothing. Usually the wrong channels, or nothing routed
  to that output.
- **Shorter than 0.4 s** → BS.1770 needs at least one block; reported as an error.
- **True peak above −1.0 dBTP** → the loop backs the trim off and marks the preset
  `limited_by: "true_peak"` instead of pushing it into the output limiter.

## Microphone permission

macOS attributes a TCC microphone grant to the *responsible process*, not to the python
that opens the stream. Running from a terminal inherits that terminal's grant. When
**Patchbay** spawns the MCP server, the request is attributed to Patchbay, which needs:

- `NSMicrophoneUsageDescription` in the packaged Info.plist (electron-builder
  `mac.extendInfo`). Without the string the prompt never appears and the read is denied.
- Possibly `com.apple.security.device.audio-input` under Hardened Runtime — **not
  established**. SingZ ships a notarised, hardened-runtime Electron app that captures
  audio and does *not* declare it. Settle it by test: add only the usage string, build
  signed locally, try a capture, and add the entitlement only if that fails (it costs a
  re-notarisation).

## Tools

| Tool | What it does |
|---|---|
| `output_meter` | Per-port peak hold and over-full-scale indicators from device telemetry. |
| `audio_devices` | CoreAudio devices, flagging the Quad Cortex. |
| `sample_arm` / `sample_status` / `sample_stop` / `sample_discard` | The looper-style reference recorder. |
| `measure_loudness` | Measure whatever is currently coming out. |
| `measure_preset` | Play the riff into the current preset and measure. |
| `suggest_levels` | Report-only table of corrections. |
| `level_preset` | Close the loop on one preset. |
| `level_scenes` | Per-scene Gain or final lane trims, with optional shared true-peak ceiling. |
| `set_lane_output_scenes` | Write explicit final lane volumes in dB for selected scenes. |
| `level_setlist` | Unattended pass over several presets. |
| `compare_presets` | Is the difference LEVEL or TONE? Report only. |

## Level or tone?

`compare_presets` plays the same riff through each preset and reports the loudness gap,
a 9-band spectral difference (sub / low / low-mid / mid / upper-mid / presence / edge /
brilliance / air), the crest factor, and a verdict:

| Verdict | Meaning |
|---|---|
| `match` | No meaningful difference. |
| `level` | Trimming will fix it. |
| `tone` | Trimming will **not** fix it — the EQ, cab or drive is what differs. |
| `both` | Level it first, then compare again; what is left is genuinely tonal. |

Spectral balance is normalised against the signal's own total energy, so it is
level-independent by construction: a pure gain change leaves every band untouched. That
is what lets the verdict separate the two causes instead of confusing them. A band has
to move by 3 dB or more, in at least two bands, before it counts as tonal.

## Tests

```bash
.venv/bin/python tests/test_loudness.py     # metrics, gates, channel safety
.venv/bin/python tests/test_sampler.py      # sampler state machine (fake sounddevice)
.venv/bin/python tests/test_leveling.py     # the loop: convergence, guards, routing
.venv/bin/python tests/test_meters.py       # IOMeter decoding
.venv/bin/python tests/test_catalog_skew.py # the dB taper
```

They run without the audio extra — the ones needing numpy skip cleanly.
