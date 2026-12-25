---
name: optimize-preset-cpu
description: Read the Quad Cortex's per-block/per-core DSP load and reduce a preset's CPU to avoid overloading a core. Use when a preset is CPU-heavy (Cortex Control shows a high CPU meter, or blocks/Global EQ get auto-disabled), or when building multi-amp/parallel presets that risk overloading a core. Explains how the QC reports CPU, which blocks cost most, and the edits that actually lower it.
---

# Optimize a Quad Cortex preset's CPU usage

Use `predict_preset_resources(spec)` before building a whole preset. Its
4.2 profile estimates fit per row pair. See `docs/CPU.md` for the measured limits.

## 1. Read the device

Call `cpu_load(detail=True)`. Check `cores` for individual load and peak CPU,
and `inhibited` for the input gate and Global EQ. The headline `total_percent`
is a four-core average. Rank `blocks` by `cpu`, a relative resource weight.
The four `by_core_weight` totals do not measure runtime utilization.
Measure `total_percent` before and after each edit in the target preset
and verify placement before counting the change.

## 2. Know the cost order
Amps and Neural Captures (~0.5–0.6) ≫ stereo reverb (~0.38) > cabs (~0.18) >
drives/comp/EQ (~0.08–0.16). Stereo (ST) ≈ 2× the mono (M) variant.

## 3. Reduce — edits that actually work (in impact order)
1. **Delete, don't bypass.** Bypassing/disabling frees *no* CPU (manual‑confirmed). Use
   `remove_block` / rebuild without the block.
2. **De‑duplicate across parallel lanes.** The classic trap: a "shared" front‑end copied
   onto every parallel amp row (e.g. `comp→Klon→TS` × 3 = 9 instances). Put the shared FX
   on a single row **before a split** so one instance feeds the branches, or drop the
   copies.
3. **Cut amp count / reuse.** Measure the effect of sharing an amp.
4. **Mono over stereo.** Swap ST cabs/reverb/delay for their M variants.
5. **Balance the cores.** Keep the two heaviest blocks on opposite halves of the grid so
   neither pair overloads. Recheck `cores` and `inhibited`.
6. **Protect Global EQ.** It (and Input Gate) are dropped first on overload — leave margin
   if you depend on them.

## 4. Verify

Check `cpu_load` after edits and confirm the intended grid with `get_current_preset`.
Rows 1–2 use cores 1–2 and rows 3–4 use cores 3–4. A lower-row sidechain
can also consume I/O resources on Core 2. A low average can hide an overloaded pair.
