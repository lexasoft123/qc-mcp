# Quad Cortex DSP load and preset planning

Use `predict_preset_resources(spec)` before building a preset. After the build,
check `cpu_load()` or open **Leveling → DSP** in Patchbay. The UI samples the
current grid on demand. **Measure again** takes another reading.

## Read the hardware

On a full-size Quad Cortex with stock CorOS 4.2.0, `Diagnostics` (7) reported
four SHARC cores. The first two serve grid rows 1–2 and the last two serve
rows 3–4. In the zero-based MCP grid, the displayed core number is
`2 * (row // 2) + 1 + is_on_core2`. Two blocks in a row can run on different
cores. The flag is local to the row pair.

- `total_percent` is the device's headline `CPULoad` (26) reading. With
  76.43%, 58.10%, 29.15% and 78.11% on the cores we saw 60.45%, consistent
  with their mean. The two streams update independently.
- `cores` reports current and maximum CPU, DMA, heap use and error flags
  from Diagnostics. Check individual peaks for saturation. An empty list
  means the unit supplied no core readings during the window.
- `blocks` lists individual resource weights and `by_core_weight` sums them
  for cores 1–4. Weights can reflect memory pressure. Use them to rank blocks,
  never as percentages or as a substitute for Diagnostics.
- `inhibited` reports `global_gate` and `global_eq` from a correlated
  `CompilerInhibitedModules` (42) READ. True means the compiler inhibited
  that module. False does not say whether the player enabled it. A missing
  reply gives null. On one test grid both were inhibited at only 45.5%
  headline load.
- `cpu_load(detail=False)` requests only the headline meter.

Measure total CPU before and after each edit and verify placement on the
target grid. For example, from a 6.1% baseline, one Poly Octaver Ensemble
(weight 0.611) reached 21.4%, while four blocks weighing 0.736 together
reached only 15.9% ([#87](https://github.com/lexasoft123/qc-mcp/issues/87)).
Capture blocks use their loaded capture name when available.

## Why a lower-row Transparent Blend uses Core 2

Tetrad's [device code](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-app/src/device/linux.rs#L114-L121)
references SC589 firmware. [Analog Devices](https://www.analog.com/en/products/ADSP-SC589.html)
specifies two SHARC+ DSP cores and one Arm Cortex-A5 per SC589.
Tetrad's [core map](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-engine/src/fit.rs#L1-L24)
groups the four DSP cores into two processors and puts I/O on Core 2.
USB Diagnostics confirmed the grouping. We did not inspect the board.

The second processor can run the effect itself while the first handles I/O.
The QC marks Transparent Blend (16013) as a sidechain model. Tetrad's
[router](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-engine/src/routers.rs#L729-L779)
allocates a source forward on Core 2 and a link to the second processor for
lower-row sidechains. This reservation depends on the sink, even when the
visible source is also on the lower rows.

Stock 4.2.0 readings with USB 5/6 in and out on row 3, a Myth Drive at the
start and no audio playback gave the following settled samples.

| Transparent Blends | Core 1 | Core 2 | Core 3 | Core 4 |
|---|---:|---:|---:|---:|
| None | 3.320% | 16.005% | 5.591% | 15.292% |
| One | 3.320% | 16.203% | 5.592% | 16.362% |
| Two | 3.320% | 16.398% | 5.594% | 16.977% |
| Removed both | 3.319% | 16.005% | 5.591% | 15.292% |

Both Blend cells reported Core 4. The reversible increase of about **0.20
percentage points per Blend on Core 2** supports the routing explanation.
The test did not sweep every SOURCE setting. The measured runtime increment
differs from the compiler allowance.

## What else reaches Core 2

The stock 4.2.0 ModuleStats report flags 20 models with `has_sidechain`.
All 20 were tested individually after a Myth Drive on row 3, with USB 5/6
selected for input and output and no playback. These are the catalog names
and IDs. The mono and stereo versions can have different IDs.

| Model | IDs |
|---|---|
| Solid State Comp, Legendary 87, Opto Comp, VCA Comp (M S/C) | 5018, 5019, 5020, 5021 |
| Solid State Comp, Legendary 87, VCA Comp, Opto Comp (ST S/C) | 5031, 5032, 5033, 5034 |
| Harmony Reverb | 8043 |
| Adaptive Gate (M S/C, ST S/C) | 16007, 16015 |
| Plugin Blend, Transparent Blend | 16008, 16013 |
| Doubler, Plugin Doubler | 16011, 16012 |
| Multivoicer | 18012 |
| Envelope Filter (S/C) | 24004, 24007 |
| Overlord Synth, Drawbar Organ | 30001, 30002 |

Core 2 internal heap read **2,752 bytes** with the drive, **2,936** with
each sidechain model, and **3,120** with both Transparent Blend and Doubler.
Ordinary Legendary 87 (M) (5001) and Chief BD2 (18) left it at 2,752.
Mono Return 1 and stereo Return 1/2 each added 184 bytes. This deterministic
change was easier to distinguish than small changes in runtime CPU.
With both sidechains present the QC refused 5018 as a third, matching
[Neural DSP's two-per-pair limit](https://neuraldsp.com/manual/quad-cortex).
Only default source settings on this unit were tested.

### The cost of the lane itself

Tetrad [assigns the lower pair first](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-engine/src/fit.rs#L541-L567).
It carries the lower pair's I/O costs and execution slots into the upper
pair's budget. [Inputs and outputs](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-engine/src/routers.rs#L532-L614)
each cross via Core 2. Tetrad models 32 samples per hop. An unmerged empty
lane has one pass-through. A split shares the input, a merge shares the
output. An ordinary block added inside a populated lane has no separate
Core 2 endpoint. The first block in an empty lane can change the routing.

With Myth Drive on row 3 and Chief BD2 on row 4, both USB 5/6, changing
only the split and merge points gave these settled snapshots on stock 4.2.0.
The third column is a calculation. The last two are measurements.

| Routing | Transfers | Core 2 compiler allowance | Core 2 CPU | Core 2 internal heap |
|---|---:|---:|---:|---:|
| Independent | 4 | 3.6268 | 17.246% | 2,936 B |
| Split only | 3 | 2.7201 | 16.694% | 2,304 B |
| Split and merge | 2 | 1.8134 | 16.238% | 2,120 B |
| Merge only | 3 | 2.7201 | 16.548% | 2,304 B |
| Independent again | 4 | 3.6268 | 17.247% | 2,936 B |

Sharing lanes changes the signal path and can add lower-core processing.
Only use that arrangement when it suits the sound. Core 1 stayed between
3.31% and 3.34% here. Changing the grid can still relocate upper blocks
or the input gate between Cores 1 and 2.

### Extra allocations per lower block

The [fit rules](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-engine/src/fit.rs#L1009-L1118)
give these additional **compiler** costs on Core 2. The inbound link
budget starts at four of eight channels for the stereo lanes, independent
of the live channel counters. Sends leave in the opposite direction.

| Block | CPU allowance | Inbound channels | Core 2 slots |
|---|---:|---:|---:|
| Each sidechain | 0.7833 | 1 | 1 |
| Send 1, 2 or 1/2 | 0.7833 | 0 | 1 |
| Return 1, 2 or 1/2 | 0.7833 | 1 mono, 2 stereo | 1 |
| FX Loop 1, 2 or 1/2 | 1.5666 | 1 mono, 2 stereo | 2 |
| Looper X (27000) | 1.7 | 0 | 1 |

The tests did not drive physical sends or full FX loops. At idle, Core 2
read 16.5323% with the drive alone and 16.5333% with either looper. Neither
changed Core 2 heap use. Tetrad's [router](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-engine/src/routers.rs#L867-L878)
has two send/receive pairs for 2-Track Looper (27002), but the cost table
only charges 27000. The predictor leaves 27002 unknown. No looper audio
was played or recorded.

## Reading the preset's core assignments

`get_current_preset()["dsp_layout"]` contains four raw repeated uint32
fields and a decoded `pairs` list. On stock CorOS 4.2.0 each array had one
entry. A layout word of zero puts every item on the first core of its pair.
A missing or multiword layout has no reliable decode.

| BinaryPreset field | Wire number | Interpretation |
|---|---:|---|
| `layout_code_1` | 20 | Rows 1–2. A zero bit selects Core 1 and a one bit selects Core 2. |
| `layout_code_2` | 21 | Rows 3–4. A zero bit selects Core 3 and a one bit selects Core 4. |
| `recompile_code_1` | 29 | On a changed grid, 0 allows a retry when the proposed layout loses EQ. With 1 the QC kept a feasible layout even if it lost EQ. |
| `recompile_code_2` | 30 | Accepted and returned both 0 and 1. No independent effect observed. Preserved without changing placement decisions. |

Bits run least significant first. Count the occupied cells of the first row
from left to right, then the second row. Skip holes. The compiler also counts
the following hidden items, in the order reconstructed by
[Tetrad's group builder](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-engine/src/fit.rs#L277-L367).

1. Insert the splitter and first path head before the split column's block.
2. Insert the mixer after the merge column's block, even at an empty column.
3. If split, insert the second path head before the second row's blocks.

For example, mask 49 is binary `110001`. Six upper blocks execute on
**2, 1, 1, 1, 2, 2**. With the same four visible lower blocks the QC
reported 3 before a split and 15 after removing it. Both masks matched
the respective live cores. In between, with all items on Core 4, split
only gave 127 (seven bits), split and merge 255 (eight), and merge only
31 (five). Core assignments of hidden items are inferred from the mask.
The live block stream directly checks visible cells only.

### Controlled recall experiment

The test used a clean, empty slot on a full-size QC, USB 5/6 routing, no
playback and no saves. Each trial alternated a light control grid with the
test grid using a complete working-preset recall (`UNDO`). A fresh
`RecallPreset` read established the returned words, `CPULoad` measured
the assigned cores and command 42 reported actual inhibition. Sending
only changed words with the same block grid left the previous placement
in place on this unit.

Row 1 contained two US DLX 65 Reissues (1167) followed by four Myth Drives
(1). The supplied upper mask was 14. The populated lower grid had a Myth
Drive and Chief BD2 (18) on row 3 and a US DLX and Myth Drive on row 4,
with lower mask 3. Each row of results was repeated with lower word 0 and 1.

| Lower grid | Upper recompile word in | Upper mask out | Gate inhibited | EQ inhibited |
|---|---:|---:|---|---|
| Empty | 0 | 49 | No | No |
| Empty | 1 | 14 | Yes | Yes |
| Populated | 0 | 49 | No | Yes |
| Populated | 1 | 14 | Yes | Yes |

The upper word came back as 1 in all eight trials. It also stayed at 1
after removing the overload and even after clearing the grid. This
supports [Tetrad's EQ retry interpretation](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-engine/src/fit.rs#L449-L480)
for the upper word. Always use `cpu_load()["inhibited"]` to check the
current state. The lower word's effect outside these cases is unresolved.

Across five runs, replaying 94 captured snapshots through the decoder and
predictor matched 539 visible cell assignments and both inhibition flags
in every snapshot. These totals include repeated controls. The eight
controlled recall cases above separately test predictions from the supplied
words before seeing the resulting placement. Tests are in
[test_dsp.py](../tests/test_dsp.py). No device write is part of the decoder
or predictor.

## Offline resource prediction

```python
predict_preset_resources({"chains": [{"row": 2, "blocks": [
    {"col": 0, "hash": 1167}, {"col": 1, "hash": 1167}
]}]})
```

Supply the whole proposed grid in `build_preset` format or pass the result
of `get_current_preset`. This is an advisory check. It never connects,
modifies the preset or blocks a build. Row indices here start at zero.

Each pair reports `placement`, a zero-based list of `items` with their
one-based core numbers when known, and the resulting `layout_mask`.
`device_layout` uses the captured assignment. `recompiled` models the
upper EQ retry. `search` estimates a fresh assignment for a new grid or
a pair whose cells, model IDs or junctions changed, or whose layout is
missing or infeasible. `modules_only` means the block budgets fit but a
routed assignment was not found. The upper pair's `estimated_inhibited`
assumes both global features are requested.

| Pair status | Meaning |
|---|---|
| `estimated_fit` | Found a placement within the modeled budgets. |
| `gate_or_eq_at_risk` | Found space only after releasing global reservations. |
| `over_budget` | No modeled placement fits or a shared limit is exceeded. See `violations`. |
| `unknown` | A block lacks usable costs. Unknown lower blocks also affect the upper estimate. |

`lower_routing.core2_reserve` includes the lane overhead and lower blocks'
CPU, DMA and heap reservations. `lower_routing.blocks` identifies each extra
charge by zero-based row and column. The older `core2_forwarding_budget`
is just the sidechain subtotal. For example, a drive and two Blends in
one lower row reserve 3 × 0.9067 + 2 × 0.7833 = 4.2867 CPU points on
Core 2, including the other lower row's pass-through.

The bundled profile is from a full-size stock QC 4.2.0. To reproduce it, read
`ModuleStats` (35) with a matching request ID. Keep only the four `core_stats`
and the 429 positive-CPU `stats` records sorted by ID, discard unknown fields
and serialize the new ModuleStatsMessage as `src/qc_mcp/ModuleStats-4.2.pb`.
It contains no account, preset or device identifiers.

The search tests CPU, DMA, heap and program/data memory on both cores in
each pair. It shares reusable program code, accounts for mono cabinet engine
selection and reserves resources for the gate, Global EQ and lower routing using
[Tetrad's compiler estimates](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-engine/src/fit.rs#L94-L116).
The predictor charges local links, split heads, mixers and lane routing for
each evaluated mask. The bounded search tries up to two core changes in
item order. The device may choose a different assignment. The predictor
does not check every latency constraint, local channel or execution slot.
Upper FX and looper placements remain unmodeled.
The estimate cannot validate routing, licenses or assets. Check the real
grid after each change. Other firmware and the Mini were not calibrated.

**Hardware checks.** Row 3 accepted two US DLX 65 Reissue blocks (1167)
and refused a third, as predicted. On row 1, two 1167s plus four Myth
Drives (1) fit with both global modules available. Adding Chief BD2 (18)
changed the prediction to `gate_or_eq_at_risk` and both inhibition flags
became true. Reloading the original preset cleared both flags.

To free resources, remove redundant blocks. Bypassing retains the allocation.
Share front-end effects before a split, try mono alternatives and spread
heavy blocks across row pairs where the routing allows.

## Full grid benchmark on stock 4.2.0

[Four Corners 32](benchmarks/four-corners-32.json) and
[Four Corners 32 Lite](benchmarks/four-corners-32-lite.json) are
`build_preset` input files. Each fills all 32 cells with four parallel
amp/cab chains, effects at their defaults and USB 5/6 in and out on all
rows. These stress tests do not route a guitar input to the analog outputs.
Only build in a verified empty working slot. Send the JSON directly to
`predict_preset_resources` to reproduce the offline forecast without a QC.

The full build went in row order 3, 4, 1, 2. Lite replaced Crying Wah
with Adaptive Gate on row 1 and Poly Octaver with Chief OC2 on row 2.
Readback confirmed all 32 model IDs and positions each time. The forecast
predates hardware readback and uses no layout words. The fitted column
uses the measured placement. Both are compiler CPU allowances.

| Grid | Core | Forecast | Fitted | Idle CPU | USB tone CPU |
|---|---:|---:|---:|---:|---:|
| Full | 1 | 91.17 | 91.17 | 88.09% | 89.04% |
| Full | 2 | 89.09 | 89.09 | 86.29% | 86.29% |
| Full | 3 | 88.41 | 87.50 | 81.46% | 81.61% |
| Full | 4 | 93.14 | 94.72 | 89.91% | 89.91% |
| Lite | 1 | 88.89 | 89.61 | 87.30% | 87.30% |
| Lite | 2 | 90.84 | 89.71 | 82.59% | 83.46% |
| Lite | 3 | 88.41 | 87.50 | 81.46% | 81.61% |
| Lite | 4 | 93.14 | 94.72 | 90.10% | 90.10% |

With a 440 Hz, 0.0025 peak test signal over USB at 48 kHz, the average
of six headline readings was **86.714%** for Full and **85.618%** for Lite.
The forecast means were 90.45 and 90.32. The quiet-window means were
86.436% and 85.363%. All four DSP error flags stayed zero in sampled
diagnostics. The QC inhibited the input gate and Global EQ on Full and
allowed both on Lite, as predicted. CPU budgets include headroom, so
the differences are specific to these grids and this signal.

Full used masks 255/1023 versus forecast 255/65280. Lite used 65024/1023
versus forecast 127/65280. These differences are why a correct fit decision
does not guarantee an exact prediction of which core will run each block.
