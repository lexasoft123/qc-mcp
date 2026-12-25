# What Tetrad can teach qc-mcp and Patchbay

**Implementation update.** The first four recommendations are now in the project.
See the stock CorOS 4.2.0 [DSP and resource tests](CPU.md) and [meter measurements](METERS.md).
The original offline assessment follows.

**Use Tetrad as a device-side reference. Keep stock CorOS as the baseline.** The first change worth making is a more complete transfer check. The best new feature to investigate is live gain reduction for individual blocks.

Compared [Tetrad main at 5cb087a](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/README.md) with qc-mcp `00132d2` (Patchbay 0.6.0). All checks below were offline. Tetrad's handlers show what its authors implemented, including some explicitly inferred behavior. Only a capture from stock hardware can establish which details apply to each firmware.

## Where it runs

Our [transport](../src/qc_mcp/transport.py) speaks the desktop side of Cortex Control over USB HID, directly or through a bridge. Tetrad runs on the other end.

1. A [boot selector](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/docs/launcher.md) starts either the original ZenUI or Tetrad, a Rust application on the QC's ARM processor. The Linux kernel, drivers and stock DSP firmware remain in use. Installation changes startup on the unit.
2. Tetrad reads the unit's own catalog, presets and assets. Its [engine](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-engine/src/lib.rs) turns the grid into routes, checks resource budgets, assigns blocks to cores and aligns latency. Its [DSP host](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-dsp-host/src/lib.rs) sends those plans and live parameter changes over shared memory. The desktop build does not provide a faithful software QC for rendering our recorded riffs.
3. [ControlLink](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-control/src/link.rs) accepts HID report bodies, reconstructs messages, tracks the session and dispatches to a [device model](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-control/src/device.rs). This lets us study which requests get replies, delayed updates or silence. Tetrad also has a separate [Wi-Fi Remote](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/docs/remote.md) and [extensions](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/docs/extensions.md).

The authors [report testing](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/README.md#known-gaps) one original non-ESS Quad Cortex on CorOS 4.1.0 and 4.1.1. The Mini, ESS hardware and 4.2 fall outside that tested combination. No modification of a QC is needed for the work below.

## Findings in priority order

### 1. Check cabinet IR references before transferring presets

**Reproduced offline.** [Transfer preflight](../src/qc_mcp/transfer.py#L51) checks captures and dedicated IR loaders. A [Tetrad cabinet test](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-dsp-host/src/setup/drivers/cab/tests.rs#L80-L101) puts a user impulse response in a cabinet's mic selector. Our own [directory notes](DIRECTORY.md#L251-L270) describe those selectors.

I built synthetic RecallPreset messages with one `CIR_…` reference and a mock destination with no IRs. With each of the 4.0, 4.1 and 4.2 schemas, model 29001 at indices 2 and 10 failed preflight as expected. Cabinet models 12001 and 32001 at indices 1 and 9 passed without calling the destination directory. A sweep of the bundled 4.1 and 4.2 catalogs found 402 skipped selector positions in 201 models apiece. Those are candidate fields, not 201 hardware reproductions.

**Proposed fix.** Inspect catalog parameters named `ir selector` for actual `CIR_` references across all stored values. Keep ordinary factory mic names valid. Avoid hard-coded indices because Parallax (3008) uses 15 and 23. Add missing, present and factory-mic cases to [test_transfer.py](../tests/test_transfer.py). A successful preset readback alone cannot establish that the receiver can play a referenced file.

For a later local WAV import feature, [Tetrad's import handler](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-app/src/device/control/files.rs#L928-L978) and [our captures](DIRECTORY.md#L432-L440) agree that an identical IR can rename an existing entry. Preview duplicates and verify the returned key before offering automatic import. Treat capture transfer separately.

### 2. Verify the limiter warning against real gain reduction

**Reproduced offline.** [Our measurements](METERS.md#L60-L73) show output limiter fields at 1.0 even in silence. Feeding a synthetic frame with just `xlr_1_limiter=1.0` into [output_meter](../src/qc_mcp/server.py#L1156-L1164) sets `any_limiting=true`. The [Patchbay dock](../app/src/renderer/src/components/Dock.tsx#L41-L51) also lights at 0.5 or higher. An existing [test](../tests/test_meters.py#L54-L64) encodes 1.0 as engaged.

**Explanation to test.** Tetrad [negates output gain reduction](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-app/src/device/meters.rs#L451-L480) and [encodes it on a 40 dB bar](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-app/src/device/control/status.rs#L19-L38). In that model 1.0 means zero reduction and 0.85 means 6 dB of reduction. The headphone flag has separate semantics and Tetrad approximates it. Compare idle and active readings with the stock UI before changing thresholds. Keep the existing over-full-scale indication independent.

### 3. Add live gain-reduction meters to Patchbay

[Our open question](METERS.md#L88-L91) is where the numbers go when command 37 contains only coordinates. Tetrad's [receiver](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-control/src/dispatch/receivers.rs#L844-L879) and [sender](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-app/src/device/control/model.rs#L1111-L1218) give a precise experiment.

- In a dedicated direct session, subscribe with `GridModelMeter CREATE` for a known active compressor. Look for sparse `Grid UPDATE` messages (command 1) with row, column, parameter index and value. The meter update enum defaults to zero. Use the coordinates and shape to distinguish telemetry from edit echoes.
- Start with Legendary 87 (M), model 5001, parameter 6. Compare the reported movement with the editor while replaying the same riff. Tetrad polls about every 100 ms and skips bypassed models. Remove the subscription afterward. Its all-target delete clears other targets too, so avoid that in shared sessions.
- All 34 primary indices in [Tetrad's table](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-app/src/device/meters.rs#L176-L217) match `grMeter` in both bundled catalogs. The catalogs have 45 such models on 4.1 and 49 on 4.2. Discover candidates through the catalog and verify support by observing data. These are model-specific meters, not arbitrary audio taps or LUFS measurements.

### 4. Measure DSP headroom and report disabled modules

[Our CPU guide](CPU.md#L30-L43) interprets load as the busier of two cores. [cpu_load](../src/qc_mcp/server.py#L1017-L1069) sums block weights into two buckets. Tetrad [places each row pair on its own two-core processor](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-engine/src/fit.rs#L1-L41), treats [is_on_core2 as local to that pair](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-app/src/device/control/status.rs#L96-L129), and [averages four runtime measurements](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-app/src/device/meters.rs#L407-L432). Its [block weight](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-engine/src/fit.rs#L262-L275) reflects the most constrained resource, including memory. Two blocks in different row pairs can both say “core 2” while running on different hardware.

**Stock validation.** Compare simultaneous `CPULoad` samples and [Diagnostics](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-app/src/device/control/status.rs#L165-L229) across several steady, asymmetrical presets. Compare mean and maximum of the four `process_cpu` values against the headline number. Check the [subscription](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-control/src/dispatch/receivers.rs#L150-L161) and [CompilerInhibitedModules READ](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-control/src/dispatch/receivers.rs#L485-L490) outside capture mode. If verified, report when Global EQ or the input gate has been inhibited. That is more useful than guessing from a percentage. All three of our descriptor sets contain the fields.

### 5. Improve offline protocol tests

Tetrad models [coalesced 100 ms parameter echoes](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-control/src/device.rs#L56-L72) and [different undo behavior by edit type](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-app/src/device/control/grid.rs#L1-L16). Test rapid edits to the same knob, sparse meter updates between replies, and missing intermediate echoes against our transport. Confirm with stock traces before changing timeouts. Its [dispatcher tests](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-control/tests/control_dispatch.rs) are useful scenario descriptions. A full emulator would require a device model and transport.

## Optional integrations

- **MIDI for other pedals.** Tetrad's [OpenMIDI browser](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-openmidi/src/lib.rs) labels outbound CC values by target device. I counted 607 devices and 26,801 CC rows in its snapshot. Patchbay could use [Morningstar's upstream OpenMIDI data](https://github.com/Morningstar-Engineering/openmidi) for a pedal picker and descriptions alongside numeric messages. The [data notice](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-openmidi/data/NOTICE) identifies Apache-2.0 separately from Tetrad's GPL-3.0-or-later code. Prefer our own implementation for this [MIT project](../LICENSE).
- **Tetrad-aware transfers.** Tetrad uses [unknown preset fields](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-preset/src/model.rs#L71-L82) 7001 for mappings, 7002 for extension blocks and 7003 for custom footswitch layouts. Synthetic fields survived our Python protobuf copy, serialization and comparison on all three schemas. Hardware persistence is unverified. A [full preset export](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-app/src/device/preset.rs#L355-L373) presents a stock placeholder for an extension block. A copied NAM preset could pass verification yet play a plain gain block on stock firmware. A warning would be useful if those records are present.
- **Wi-Fi for existing Tetrad users.** The [HTTP routes](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/crates/tetrad-remote/src/http.rs#L171-L182) include status, IR management, mappings, footswitch layouts and backups. The [mobile documentation](https://github.com/JudahZF/Tetrad/blob/5cb087ac2e54d50b9cf1489c838d95a5d5dd4b47/mobile/README.md) distinguishes demo preset editing from device support. Prioritize a read-only status and library view only if there is demand. A general wireless replacement for the USB editor is outside this API's current scope.

## Verification boundary

The existing transfer suite passed 17/17 and the meter script passed 13/13. The targeted checks above used this checkout's code, bundled descriptors and model catalogs, with no external device. Neither suite establishes real-world audio behavior. Tetrad was inspected as source only.
