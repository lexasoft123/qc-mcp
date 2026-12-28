# Quad Cortex ↔ Cortex Control — reverse-engineered control protocol

Status: **fully reverse-engineered and working** — transport, framing, session,
and the message layer for presets, scenes, modes, the signal-chain grid, hardware
I/O, and the device catalog. Read and write both work against a live device.

Everything here was derived by inspecting a connected Quad Cortex and the
`Cortex Control.app` binary on macOS — no Neural DSP source or docs. Covers
**CorOS 4.0.1 and 4.1.0**; where the two differ the release is called out, and
§12 explains how the MCP negotiates between them. Unofficial; not affiliated
with Neural DSP.

---

## 1. Transport — USB-HID

- Device: **Neural DSP Quad Cortex**, USB `VID 0x152A` / `PID 0x880A`, composite
  (class 0xEF/IAD): USB-audio interfaces + a **HID interface** (interface 5).
- Model family: the **Quad Cortex Mini** is `PID 0x892F` (`Version.device_type
  ATMA`, vs `QC`) and is otherwise identical — same interface 5, same 128-byte
  reports, same schema. Match the product ids as a set (`backend.QC_PIDS`);
  hardcoding `0x880A` makes a plugged-in Mini look like no device at all.
- Control is **not** MIDI, not raw bulk. Cortex Control links `IOKit` and uses the
  **IOHIDManager** API (`IOHIDDeviceSetReport` for host→device, an input-report
  callback for device→host). We replicate this via ctypes in `iohid.py`, and the
  same wire protocol via setupapi/`hid.dll` in `winhid.py` on Windows
  (`backend.open_hid` picks) — the framing below is identical either way.
- HID report descriptor (interface 5):
  - **Report ID 1** — Input, **128 bytes** (device → host)
  - **Report ID 2** — Output, **128 bytes** (host → device)
- Access is exclusive: the device is opened with **seize**
  (`IOHIDOptionsTypeSeizeDevice`). Only one app at a time — **Cortex Control must be
  quit** while the MCP is connected, and vice-versa.
- macOS quirk: `IOHIDDeviceSetReport` returns a **benign `0xe0005000`** on this
  device — the official app ignores it too, and the data is still sent. Not an error.
- The input-report callback buffer **must** be 129 bytes (report id + 128); a
  128-byte buffer silently truncates the last payload byte of every full chunk.
- Windows differences (same wire, different plumbing — see `docs/WINDOWS.md`):
  exclusivity is `CreateFile` with `dwShareMode = 0`; reads come back **padded**
  to the full 129 bytes regardless of the frame's `chunkLen`; writes must be
  **exactly** `OutputReportByteLength` bytes including the report id; and the
  driver's per-handle input queue (32 reports) must be raised with
  `HidD_SetNumInputBuffers` or a directory dump overruns it.

---

## 2. Framing

### 2a. HID report chunking
Each 128-byte report buffer (the report-id byte is included by the app / hidapi):
```
byte 0      : report id   (0x02 = host→QC output, 0x01 = QC→host input)
byte 1      : chunkLen    (0..126 payload bytes carried in this report)
byte 2      : flags       0x40=FIRST  0x00=MIDDLE  0x80=LAST  0xC0=SINGLE
byte 3..    : payload      (rest zero-padded to 128)
```
Reassemble a logical message by concatenating `payload` across FIRST..LAST.

### 2b. Message layout
```
message = <protobuf payload>  +  <8-byte trailer>
trailer = [command : uint16 LE]   // CortexMessageType.Enum
          [reserved: uint32 = 0]
          [hash    : uint16]       // payload_hash; 0 on host→QC requests
```
Large payloads gzip the **entire** protobuf before the trailer (`1f 8b 08 …`); the
receiver auto-detects by magic. Sub-fields (e.g. a `BinaryPreset`) can themselves be
a gzip blob inside a protobuf `bytes` field.

Implemented in `protocol.py`: `encode_message`, `decode_message` (auto-gunzip),
`message_to_reports`, `Reassembler`.

---

## 3. Session lifecycle — the critical part

The QC answers **identity** requests (Version) from any session, but it only
**streams state, answers most READs, and pushes the current preset** once the client
looks like Cortex Control:

1. `ResetCommsBuffers` UPDATE with a `session_id`.
2. `Version` READ, then `Version` UPDATE announcing `cortex_control_version = "4.0.1"`.
3. `Connection` UPDATE `connected = true`.
4. A burst of state READs (ModelRepo, ModuleStats, IOSettings, Mode, GlobalTempo,
   Scene, SetlistPosition, …).
5. **A steady `KeepAlive` heartbeat** — `{action: UPDATE, is_online: true}` roughly
   every 200 ms. An *empty* KeepAlive does **not** count; without a proper heartbeat
   the QC treats the session as inactive and stays silent.

With the heartbeat running, `RecallPreset` READ returns the full current preset —
exactly what Cortex Control gets on boot. `transport.py` runs the heartbeat on a
background thread and serializes all sends behind a lock (concurrent sends from the
heartbeat + main thread will corrupt frames otherwise).

**Writes** (grid edits, scene/preset/mode/volume) land regardless of the heartbeat;
**reads** require it.

---

## 4. Command map — `CortexMessageType.Enum`

The trailer's `command` selects the payload message type. 71 values in CorOS 4.0,
**73 in 4.1** (`71 ModelPreset`, `72 RemoteControl`). The ones the MCP uses:

| id | message | id | message |
|----|---------|----|---------|
| 1  | Grid (add/move/param blocks) | 26 | CPULoad |
| 2  | SetlistPosition (recall preset) | 32 | KeepAlive |
| 3  | IOSettings | 33 | GlobalTempo |
| 6  | Tuner | 48 | SceneColor |
| 10 | Version | 49 | Connection |
| 12 | GridMove | 51 | ModelRepo (device catalog) |
| 13 | Scene | 52 | ResetCommsBuffers |
| 14 | Mode | 15 | RecallPreset |
| 17 | MasterVolume | 22/23 | SceneCopy / SceneLabel |
| 20 | RecentsFavorites | 71 | ModelPreset *(4.1)* |

Full list in `proto/ProductionAutomation.proto` → `CortexMessageType`. Every message
has field 1 = `action` (`MessageAction.Enum`: CREATE=0, UPDATE=1, DELETE=2, READ=3,
MOVE=4, COPY=5, SWAP=8) and field 2 = `request_id`, so **the same message reads and
writes** — send READ to query, UPDATE to change.

---

## 5. The signal-chain grid

### Data model (`Preset.proto`)
```
BinaryPreset { name, tempo, volume, pan, default_scene,
               chains[], bypass[], scene_labels[], scene_colors[], … }
Chain  { in_portid, out_portid, row,
         models[],           // the fx blocks in this lane
         input_control[],    // the lane input block  (Input Gate Control)
         output_control[],   // the lane output block (Lane Output Control)
         splitter[], mixer[], combined_splitter[], … }
Model  { hash, column, params[], bypass_expression[], … }   // one block
Param  { index, param_values[], scene_mode, expression, … } // param_values = per-scene
ParamValue { int_value | float_value | string_value }
```
The grid is **4 rows × 8 columns**. `Chain` = a row; `Model.column` = the slot (0–7);
`Model.hash` = the device id (== catalog id, §9). `hash = 0` = empty slot. Rows 1&3 =
Path A, rows 2&4 = Path B (parallel), joined via Splitter/Mixer.

### Editing (verified against live traffic)
- **Add / replace a block** — `Grid`(1) UPDATE:
  `preset{ chains{ row:R, models{ hash:H, column:C } } }`.
  Adds overwrite whatever occupies `(row, column)`.
- **Set a parameter** — `Grid`(1) UPDATE:
  `preset{ chains{ row:R, models{ column:C, params{ index:I, param_values{ float_value:V } } } } }`.
- **Move a block** — `GridMove`(12). Send one `move{from_row, from_col, to_row,
  to_col, is_drop:true}` with the full **pre-move** `grid{rows{modelIds[]}}`
  (four rows of eight hashes, zero for empty). The device moves the model and
  scene state. Use `move_block` for empty destinations and check the new
  routing after crossing rows. Verified on CorOS 4.1.1.
- **Delete a block** — `Grid`(1) `action=DELETE` with `chains{ row, models{ column } }`.
- **Parallel split / mixer** — controlled entirely by `Chain.split_control_points
  { split, mix }`: `split` = column of the split, `mix` = column of the merge, `-1`
  = none. Add a split → `(C, -1)`; add the mixer/merge → `(-1, M)`; **remove the
  whole split → `(-1, -1)`**. The QC auto‑manages the splitter/mixer block objects;
  DELETE / hash=0 do **not** remove them — only the split points do.
  The combined Balance splitter is `combined_splitter` model 10004, param 2
  (wire 0=A, 0.5=center, 1=B). In a serial handoff with only B routed onward,
  set it to 1. Two centered handoffs lost 6 dB in a bypassed-amp scene and also
  changed the drive into the amp scenes. Full B restored the original levels.
- **Lane routing** — `Chain.in_portid` / `out_portid`. `out_portid = 19` is the main
  output for a single chain; `16` is a parallel mix bus. Clean single‑chain default:
  row0 `in=1, out=19, scp=(-1,-1)`, rows 1–3 `in=0, out=0`.
- **Read vs edit indexing:** in a full‑preset READ, a block's row = chain‑array
  index, column = models‑array index, and a param's index = params‑array index (the
  `.row`/`.column`/`.index` *fields* are 0 there; they are only meaningful in delta
  edits, where you set them explicitly).
- The device echoes edits back (and emits `UndoRedo`).

`transport.py`: `add_block`, `delete_block`, `set_param`, `set_split_points`,
`set_routing`, `set_lane_param`, `clear_grid`, `apply_spec`, `get_current_preset`.
Whole‑preset building: `preset.PresetBuilder` / `apply_spec` (a `Grid` UPDATE with a
full preset only *merges* blocks, so build incrementally then `save_preset`).

### Parameter values and display conversion

For continuous parameters, `catalog.to_norm` and `to_display` use the model's XML
bounds and JUCE skew. With `r = (display - min) / (max - min)`, the wire value is
`r ** skew`. The inverse is `min + (max - min) * nv ** (1 / skew)`. Missing or
empty skew and `LIN_SKEW` use a linear scale. The catalog resolves the parameter
schema from `clones` and merges partial `replaces` overrides before conversion.

Unresolved symbolic skew such as `LOG_SKEW` rejects display-unit writes. Supply a
verified wire value through `set_parameter` without `device_hash`. Preset
readback includes the wire value and names the affected parameter in
`raw_params`.

`set_parameter` checks the live block and parameter before sending, then reads
the active value back. For example, requesting 100 ms on Analog Delay (6010)
reports the 200 ms minimum after verification. A mismatched block, scene or
value after a write means the edit is unconfirmed. Inspect the grid before
retrying. For batch edits, `add_block`, `build_preset` and
`set_parameter_scenes` report catalog limits applied during conversion.

Cabinet HPF and LPF inherit `skew=0.3`. The fixed test vectors are 75 Hz →
`0.5220792537061181` for HPF and 9 kHz → `0.779498518844052` for LPF. The old
range-based taper wrote values that Cortex Control displayed as 26 Hz and
4206 Hz for those targets. Compare against Cortex Control when validating new
mappings.

**Symbolic bounds.** Some `ModelRepo.xml` ranges are names, not numbers —
`MIN_MIXER_DB`, `MIN_EQ_DB`, `MIN_FXLOOP_OUT_GAIN_DB`, `MIN_TEMPO`… (~90
parameters). The app resolves them from a table compiled into its binary, so the
XML alone cannot convert those params. Unresolved names still fall through and
`to_display` returns the stored float as-is. `catalog.SYMBOLIC` holds the ones
we have **calibrated against Cortex Control** as a 0–1 ↔ dB map. Add a name
only once it has been measured. A write that reads back as written does not
measure it: the device keeps any float it is sent, in range or not. Solved so far:

| name | value | how it was measured |
|---|---|---|
| `MIN_MIXER_DB` | **-40 dB** | Lane output VOLUME `0.5` reads **-14.0 dB** in the app, |
| `MAX_MIXER_DB` | **+12 dB** | and the untouched default `0.769230783` is 0 dB. Two points ⇒ linear over -40..+12 (-40/52 = 10/13 exactly). Confirmed on a second lane. |
| `MIN_EQ_DB` | **-12 dB** | A band's GAIN on Parametric-8 (`#4000`), Parametric-3 (`#4001`) and Output EQ (`#4004`, the Global EQ), CorOS 4.1.1. Linear over -12..+12, 0 dB at `0.5`, like every other parameter. Cortex Control shows `0.4417` as **-1.4 dB** and `0.2901` as **-5.0 dB**. |
| `MAX_EQ_DB` | **+12 dB** | By sound on a Quad Cortex mini: a Peak band at `1.0` measures **+12.0 dB** at its frequency, `0.0` **-12.0 dB**, a Lo shelf at `0.75` is a **+6 dB** shelf within 0.4 dB. The 256 Factory presets hold 1,859 band gains and the 23 stock Global EQ presets 115 more, all within 0–1 and mostly `0.5`. `steps="241"` ⇒ 0.1 dB = 1/240. Graphic-9 (`#4005`) has literal -12..12 bounds, the same scale. |

Lane **PAN** (idx 1) is stored 0..1 and displayed as 50L…C…50R, i.e.
`display = (nv - 0.5)·100` — `0.35` reads "15 L", `0.65` reads "15 R".

**Lane Volume scenes.** Model 23000, param 0 uses the standard scene sequence
in the `Chain.output_control` sub-block. Send a Grid UPDATE with
`output_control{column:0,params{index:0,scene_mode:true}}` and no values. Confirm
each scene before an ordinary `output_control` Volume write. Read back the eight
values and scene flag. `set_lane_output_scenes` handles this in dB. The native
Cab Output Volume (param 18 on conventional cabsims) uses the regular block
scene sequence. Both were verified on CorOS 4.1.1.

### Metering — `IOMeter`(5) and `GridModelMeter`(37)

IOMeter CREATE subscribes to output telemetry. The device broadcasts fresh
values with request ID zero. A bar of 1.0 is full scale and 0.5 is −20 dBFS.
GridModelMeter CREATE selects a grid cell. Its meter values return as sparse
Grid UPDATEs. See [measurements and limiter semantics](docs/METERS.md)
and [four-core diagnostics](docs/CPU.md) for stock CorOS 4.2.0 results.

*Caveat:* one **bridge**-mode session produced zero inbound `IOMeter` frames over
a 26k-message capture, on our subscription and on Cortex Control's own, with the
app's I/O page open and its meter parked at the -40 dB floor. The same
subscription in **direct** mode streams normally. Whether that is a bridge-mode
quirk or that session's device state is unresolved — so a client should treat
"no frames" as a resting state to display honestly, not as an error.

---

## 6. Presets & setlists

- Recall = `SetlistPosition`(2) UPDATE. **`folder_key` is REQUIRED** for user/factory
  recalls — a folderless UPDATE is silently refused, and the device *answers your
  request_id with the unchanged position* (that echo-mismatch is the failure signal;
  verified live). **Addressing differs by preset source:**
  - **My Presets / Factory:** `folder_key` + `position` (0-based) [+ `is_factory`].
    User setlists live under `/media/p4/Presets/My Presets`.
  - **Downloads (cloud):** `is_downloads:true` + `key_in_downloads:<cloud_id UUID>` —
    folder+position do **not** work for Downloads.
  - **Plugin banks:** `is_plugin:true` + `key_in_plugin_folder:"<folder>/<name>.pb"`
    **+ `folder_key:<folder>`** — without `folder_key` the recall is silently ignored
    (CorOS 4.1.1, 2026-09-20).
  - `transport.recall(folder_key, position, is_factory, downloads_key, plugin_key)`.
- On recall the QC pushes the full `RecallPreset` (new preset).
- Capacity: setlists ≤ 256 presets, up to 10 user setlists, 3072 presets total.
- `transport.recall`, MCP `switch_preset` / `recall_preset`.

### Saving (decoded from Cortex Control's own Save, 2026-07)

- **Save = `File`(4) `action=CREATE`** with `folder{key, files[{index:<position>,
  name:<preset name>}]}` and **no `preset_payload`** — the device commits its live
  working grid to `<folder>/<name>.pb` at `<position>` (~65-byte request). The correlated
  `File{CREATE}` reply includes the destination folder, slot, path, name, and save
  timestamp; the device then pushes `RecallPreset` + `Scene` + `SetlistPosition` +
  `RecentsFavorites` + `PresetDirty:false`.
- **Do NOT save via `RecallPreset`(15) UPDATE `reason=SAVE`** — on a slot with no
  preset file yet ("Unsaved") it **hangs the device** (hard reboot required) and
  commits nothing.
- `transport.write_preset_file(folder_key, position, name)`; MCP `save_preset`
  (current local slot) / `save_preset_as` (verified local destination). Both
  require a correlated active pointer and a complete live 256-entry folder
  table. Any previous occupant requires `overwrite=True`. A matching File CREATE
  carrying the destination and assigned file metadata, followed by a new complete
  folder read, verifies the commit even when reusing the name. A verified Downloads
  or plugin grid can be saved to an explicitly supplied local folder and slot.

### DSP placement in BinaryPreset

Fields 20 and 21 (`layout_code_1/2`) are repeated uint32 values. Decode a
single word per row pair, low bit first, counting hidden splitter, path
head and mixer items. Fields 29 and 30 (`recompile_code_1/2`) are separate
words. On stock 4.2.0 a zero upper word triggered a new placement when the
supplied mask would lose Global EQ. A one allowed the mask to remain.
The lower word showed no effect in the same trials. Read command 42 for
actual inhibition. See the [placement experiment](docs/CPU.md#controlled-recall-experiment).

### Direct USB preset transfer

`RecallPreset`(15) UPDATE with `reason=UNDO` and a complete `preset` replaces
the working grid while retaining the selected setlist position. Verified between
the Quad Cortex Mini and full-size Quad Cortex on CorOS 4.1.1. The transfer
selects a confirmed empty slot, checks a fresh full preset read, and saves with
the normal `File CREATE` request. It then recalls another slot and reloads the
copy to verify the persisted preset. Name, timestamp and file hash belong to
the destination file; the remaining protobuf content is compared as-is.

If the transfer is interrupted, the client attempts to restore the prior
destination selection. A lost response after `File CREATE` leaves persistence
uncertain. Inspect the destination before retrying. A `restore_warning` after
successful verification concerns only the selection. See the [transfer
walkthrough](README.md#transfer-a-preset-directly-over-usb).

### 6a. DIRECTORY — catalog listing, captures & IRs

The full DIRECTORY (presets + neural captures + IRs) is reversed in **docs/DIRECTORY.md**.

- **Listing** = `File`(4) READ (empty) → the device streams one `File{UPDATE}` **per
  folder**. `File.type`: `0 = Presets`, `1 = IRs` (keys `CIR_…`), `2 = Captures` (keys
  are 64-hex content hashes). Each folder carries `files[{key, index, name, author,
  coros_version, instrument, is_readonly, date_ms_since_epoch}]`; `index` is the
  `SetlistPosition` position. `transport.list_directory` collects the stream;
  `qc_mcp/directory.py` structures + searches it. MCP: `directory_summary`,
  `search_directory`.
- **Recents / Favorites** = `RecentsFavorites`(20) READ `{is_favorites}` →
  `items[{name, folder_key, folder_name, is_factory, is_plugin}]`.
  `transport.list_recents_favorites`, MCP `list_favorites`.
- **Current pointer** = `SetlistPosition` READ. `transport.get_setlist_position`,
  MCP `current_preset_position`.
- **Multi-select** = `BulkOperation`(57) `{is_multiselection_active}` (batch export/
  delete/move; destructive payloads intentionally not exercised).
- Captures/IRs are *used* by referencing their file `key` as a grid block model hash
  (same path as any device model). Cloud/Downloads listing is HTTPS, off the USB wire.

---

## 7. Scenes

- `Scene`(13) UPDATE `{ selected_scene }`, 0–7 = A–H. 8 scenes per preset.
- Scenes store **per-block parameter values and bypass states**: `Param.param_values`
  is an array indexed by scene, and `Param.scene_mode` marks a param as scene-varying.
  `BinaryPreset.default_scene` is the boot scene.
- `transport.set_scene`, MCP `switch_scene`. Verified live (A→C→A).
- **Labels & colors** (captured from Cortex Control's scene rename, 2026-07): dedicated
  per-scene commands, NOT preset fields — `SceneLabel`(23) UPDATE `{index, label}` and
  `SceneColor`(48) UPDATE `{index, color}` (ARGB int; the app auto-sends a color with
  each label). A `Grid` UPDATE carrying `BinaryPreset.scene_labels[]` is a **silent
  no-op** (confirmed live). Labeled state reflects into `BinaryPreset.scene_labels[]`
  on read; a scene holding data but no label displays "Undefined" on the device.
  `transport.set_scene_label` / `set_scene_color`, MCP `set_preset_meta`.
- **Refinement:** `set_param`/param display currently target scene 0; to be fully
  scene-accurate they should target the active/default scene.

---

## 8. Performance modes

- `Mode`(14) `{ action, request_id, mode:uint, available_modes{ modes:uint[] },
  atma_page:uint }`. Fully captured (2026-07-24):
  - **Read current mode:** `Mode` READ → reply `{ mode, available_modes{modes[]} }`
    — `mode` = active id, `available_modes.modes` = the footswitch cycle. MCP `get_mode`.
  - **Switch mode:** `Mode` UPDATE `{ mode:id }`; device echoes (same request_id).
    Must be in `available_modes` or it's refused. MCP `switch_mode`, `transport.set_mode`.
  - **Set the cycle** (Modes Configuration): `Mode` UPDATE
    `{ available_modes{ modes:[...] } }`. MCP `set_mode_cycle`, `transport.set_mode_cycle`.
- **Id space `0–8` — fully mapped, every id verified live.** `mode`/`modes` are raw uints.
  - **Base:** `0 = Preset`, `1 = Scene`, `2 = Stomp`.
  - **Hybrids `3–8`** = a **top row A–D / bottom row E–H** pairing of two base modes
    (a hybrid always combines exactly two — one per footswitch row). The row order is
    part of the id; the app's ⇅ swap toggles a pairing's two ids. Formula
    **`id = 3 + 2·top + bottom_rank`** (top = base id of the top-row mode; bottom_rank
    = 0/1 for which of the other two base modes is on the bottom, lower id first):

    | id | top A–D / bottom E–H | | id | top / bottom |
    |----|----|----|----|----|
    | 3 | Preset / Scene | | 6 | Scene / Stomp |
    | 4 | Preset / Stomp | | 7 | Stomp / Preset |
    | 5 | Scene / Preset  | | 8 | Stomp / Scene |
  - The hybrid ids are **not** a bitmask of the base ids.
- **`available_modes` (the cycle)** can hold **1..N** entries (Modes Configuration lets
  you remove modes down to a single one, or add several). Reordering within the cycle
  and its length are both free.
- **Behavior:** setting `available_modes` so it no longer contains the currently-active
  mode makes the device **fall back to `mode 0` (Preset)** (device emitted `mode: 0`
  right after the cycle dropped the active hybrid). So change the cycle first, then
  `switch_mode`.
- Manual (CorOS 4.0): three base modes — Preset / Scene / Stomp — plus Hybrid combos
  (drag one mode onto another); on-device cycling = BANK DOWN + TEMPO; MIDI CC#47
  switches modes. Ids for Scene/Stomp remain to be captured.
- **Hybrid = one mode per footswitch row** (confirmed live from the owner's Modes
  Configuration screen): the top row A–D gets one mode, the bottom E–H the other, order
  swappable. The observed cycle is **PRESET ⟷ SCENE+STOMP hybrid** (top A–D = Scene,
  bottom E–H = Stomp), and available_modes was `{0, 6}` → **`6` = the Scene+Stomp
  hybrid**, `0` = Preset. Only one switch row is left for presets, which is why Hybrid
  halves the bank size. Whether other top/bottom pairings get distinct ids is uncaptured.
- On the hardware, BANK DOWN + TEMPO cycles modes.
- `transport.set_mode`, MCP `switch_mode` ('preset' / 'hybrid' / raw id).

---

## 9. Hardware I/O settings

`IOSettings`(3) → `PortSettings`:
```
InputPortSettings  { input_port_id, level, input_zmode (impedance),
                     input_type (0=instrument, 1=line/mic), ground_lift, plugged }
OutputPortSettings { output_port_id, level, ground_lift, mute, plugged }
HeadphonesSettings { level, hp_feed[], plugged }
USBPortSettings    { level, hp_select, dry_wet, plugged }
ExpPortSettings, MIDIPortSettings
IOSettingsMessage  { …, xlr1_2_linked, out3_4_linked }   // output/input pairing
```
Physical ports (observed ids): IN 1 = instrument, IN 2 = mic/line (Capture), IN 4/5 =
FX returns; OUT 1/2 = main XLR L/R, plus 3/4 and sends; HP; USB (8 in / 8 out); EXP 1/2.
MCP `get_io_settings`.

### Grid input/output blocks (per lane)
- **Input block** — `Input Gate Control` (#28000): `NOISE REDUCTION` (0–100),
  `INPUT GAIN` (±24 dB), `BYPASS`, `GAIN REDUCTION` (meter). In `Chain.input_control`;
  `Chain.in_portid` picks the physical input.
- **Output block** — `Lane Output Control` (#23000): `VOLUME` (dB), `PAN` (0–1),
  `MUTE`, `SOLO`. In `Chain.output_control`; `Chain.out_portid` picks the destination.
- **Splitters** #10000–10004 (AB / Crossover / Balance), **Mixer** #11000.

---

## 10. Device catalog — `ModelRepo`

- `ModelRepo`(51) READ returns a gzip+tar containing **`ModelRepo.xml`** — the full
  catalog: **651 devices on CorOS 4.2** (633 on 4.1, 533 on 4.0). Each `<Model>` has `id`,
  `name`, a `tm="Based on …®"` real-gear reference, and full `<Parameter>` schema.
- **A block's `Model.hash` equals the catalog `id`.** So any block resolves to name +
  emulated gear + parameter names/ranges.
- Bundled snapshot: `src/qc_mcp/ModelRepo.xml`. `catalog.py`: `lookup`, `name_of`,
  `find`, `categories`. MCP `find_devices`.
- **The catalog is firmware data, so refresh it after a CorOS update:**
  `tools/dump_model_repo.py [--diff]` reads it from the connected device and
  rewrites the snapshot. 4.1 added 100 models — the eight new native devices
  (Multivoicer, Glitch, Ring Modulator, Arpeggio Delay, Crystal Delay, Vintage
  Digital, Douglas Shining Comp, Plugin Parametric-4) plus the X-updated plugin
  device sets (Petrucci, John Mayer, Rabea, Misha Mansoor, Tim Henson) — and
  renamed several: `30001` Mono Synth → **Overlord Synth**, and the Darkglass®
  models to Douglas (`3000` B3K → Douglas MT 3K, `21001`/`33001` 210C → 210
  Douglas Ceramic, and so on). Plugin models appear in the catalog on every unit;
  using one still needs that plugin's licence.

---

## 11. Reverse-engineering tooling

- `interceptor/` — a **DYLD interposer** (`interpose.c`) injected into a re-signed copy
  of Cortex Control. It hooks `IOHIDDeviceSetReport` + the input-report callback and
  can log every HID frame (set `QC_VERBOSE=1`), so real host↔device traffic can be
  captured while operating the app. `build.sh` copies the app, adds
  `disable-library-validation` / `allow-dyld-environment-variables` entitlements, and
  re-signs ad-hoc without the hardened-runtime flag so `DYLD_INSERT_LIBRARIES` works.
- **Bridge mode** (share the session so the app + MCP run simultaneously): the
  interposer exposes two FIFOs — `QC_INJECT` (MCP → device: 129-byte reports) and
  `QC_OUT` (device → MCP: `[uint16 LE len][report]` mirror of every input report).
  Injected frames are **queued and flushed only at a message boundary**. The app
  and FIFO writer share a lock. Between app messages, a complete injection can
  go out immediately. During an app message it waits for the app's LAST report.
  Close and unregister discard pending frames. The interposer **ignores SIGPIPE** so an MCP
  disconnect can't kill the app. MCP side: `bridge.py` (`FifoBridge`, a drop-in for
  the IOKit transport) + `QuadCortex(bridge=True)` (no handshake/heartbeat — the app
  provides them). Launch with `interceptor/run-bridge.sh`; enable in the server with
  `QC_BRIDGE=1`.
- **Keep the app's session intact.** A second Version READ can break Downloads.
  Use the cached startup identity and check the connection with a preset position
  read. See the [macOS Downloads crash investigation](docs/BRIDGE-CRASHES.md).
- Use one reader for the macOS output FIFO. Additional clients should attach to
  the daemon. A second raw reader can take individual reports from the first.
  The bridge checks for an existing reader at open time. This check cannot
  arbitrate simultaneous starts. If the FIFO fills, the interposer logs
  `MIRROR dropped` and skips fragments until the next message start. The
  Python receive buffer also resumes at a message boundary after overflow.
  Neither measure retries an edit after a missed reply.
- `tools/` — `extract_protos.py` (recover protobuf descriptors from the binary),
  `build_descriptors.py` (`build`/`list`/`diff` the per-generation descriptor sets
  the MCP ships), `dump_model_repo.py` (refresh the device catalog from a
  connected unit, `--diff` to see what a firmware update added),
  `analyze_log.py` / `verify_frames.py` (reassemble + decode captured logs),
  `xref_dis.py` (Mach-O + capstone string-xref disassembler), `probe_usb.py`,
  `hid_capture.py`, `midi_monitor.py`.
- **After a CorOS update**, re-run `interceptor/build.sh` as well: the
  instrumented app is a *copy*, so updating Cortex Control leaves the bridge
  running the old binary against new firmware.

---

## 11a. Official-manual cross-check (neuraldsp.com/manual/quad-cortex)

Checked 2026-07-24 against this document; the manual **confirms** the grid model
(4×8, split→parallel→mix, outputs routable to rows), bypass≠CPU, Global EQ/Input
Gate auto-disable, 256/setlist · 10 setlists · 3072 presets, per-scene params+bypass,
and scene names/colors. Additions/corrections from the manual:

- **Path A/B law:** rows 1&3 = "Path A", rows 2&4 = "Path B"; **splitters only route
  Path A → Path B** — the reason branch rows reject their own splits (see the
  build-preset-routing skill).
- **Side-chaining** (unexplored by this protocol work): SOURCE/TRIGGER on capable
  blocks, up to **two side-chain devices per pair of rows**.
- **Global EQ** is assignable to one or both output pairs (1/2, 3/4).
- **Deleting a User Setlist permanently deletes all presets in it** — never automate
  setlist deletion.
- **Device variants:** Quad Cortex mini (own manual) differs in presentation, not
  on the wire (checked on a mini, CorOS 4.1.0, 2026-09): it has the same **8
  scenes** — protocol indices 0–7 — shown as `AI BI CI DI / AII BII CII DII`
  instead of A–H; setlist positions are shown in **banks of 4** (index 4 = 2A,
  index 30 = 8C), and **per-scene bypass works** (the bypass map takes
  `sceneMode` + eight `sceneBypass` flags and reads back). Every message in this
  document behaved identically on the mini. `VersionMessage.device_type`
  distinguishes them: `QC = 0`, `ATMA = 1` (the mini).

Re-checked against the **4.1.0** manual 2026-08-27, which confirms the reversed
4.1 behaviour: Virtual Device Presets cover "most virtual devices, I/O Settings,
and Global EQ" with **32 user presets each** and factory presets for most devices;
Favorites/Recent holds **64 items per category** (Presets, Neural Captures,
Impulse Responses), oldest evicted first. The manual does **not** document Dual
Footswitch Assignments or the eight new devices — those are release-notes only.

---

## 12. Protocol versioning — CorOS 4.0, 4.1 and 4.2

The wire schema is **not frozen across CorOS releases**, so the MCP ships one
descriptor set per generation in `src/qc_mcp/descriptors/qc_descriptors-<gen>.pb`
and picks one per connection:

1. `QuadCortex.open()` negotiates the schema from the session identity. An owned
   direct session reads Version(10). The macOS bridge reads sanitized identity
   observed during Cortex Control startup, and attached clients get identity
   from the daemon hello. A Windows shared handle can passively observe the
   app's Version reply before making a Windows HID read.
2. The human CorOS version is in **`zenos_git_hash`** ("4.1.0") — *not* in
   `app_fw_version`, which holds a build hash ("d14e"). `protocol.generation()`
   maps it to the newest generation ≤ that version (unknown-newer firmware falls
   through to the newest schema we ship, since changes are usually additive).
3. `protocol.pool(version)` caches a descriptor pool per generation, and
   `message_class(cmd, version)` encodes against the right one.
4. Version-gated capabilities live in `protocol.FEATURES`; a tool calls
   `P.require("model_presets")` and returns "needs CorOS 4.1" instead of sending
   a message an older device would ignore.

The handshake also **mirrors the device's own version back** as
`cortex_control_version` rather than announcing a hardcoded release.

Rebuild a generation with `tools/build_descriptors.py build <gen>` (extracts from
the installed Cortex Control), and see exactly what moved with
`tools/build_descriptors.py diff 4.0 4.1`.

### What 4.2 changed on the wire

`tools/build_descriptors.py diff 4.1 4.2` compares the two editor builds.
`Preset.proto` is unchanged. The following fields changed in `ProductionAutomation.proto`.

- `PortSettings` field 5 now holds repeated `exp_port` entries. On 4.0 and
  4.1 field 5 held `midi_port` and field 6 held the pedals.
- `GeneralSettingsMessage.midi_thru` (42) is an enum (off, on, merge).
  The 4.2 undo snapshot reads it with a matching request ID and returns
  `midi.midiThru` as the enum name. Older versions retain the numeric value.
  On a 4.2.0 Mini, writing Merge (2) twice produced two stalls lasting up to
  a minute after the echo. Block this write even when other fields change.
- `NewModels` (50) READ lists model IDs marked new. A Mini sent DELETE with
  the corresponding ID when a block was first used.
- On the Mini the editor sent 127 in `param3` for CC Relative (type 11).
  The full-size QC accepts 0. Encoder turns update `param2` on the full-size QC.
- `ModuleStatsItem.has_internal_sidechain` (14) and `RemoteControlMessage`
  stomp (6) and encoder (7) events were added. Those events remain unverified.

The full-size QC on 4.2.0 returned 651 models and both expression ports.
Direct and macOS bridge sessions both passed a read-only I/O snapshot.
The 633-model snapshot in `ModelRepo-4.1.xml` preserves the previous defaults
and names for 4.0 and 4.1. The four original Basslad variants remain in 4.2.

### What 4.1 changed on the wire

Mostly additive, with **one genuinely incompatible field**:

| change | detail |
|---|---|
| **`GlobalEQMessage` field 5** | `has_user_defaults` (bool) → `model_preset_to_load` (ModelPresetID); field 6 `default_parameter_action` removed. **The only field-number reuse** — a 4.0 pool talking to 4.1 would mis-encode it. |
| new commands | `71 ModelPreset`, `72 RemoteControl` |
| `StompModeAssignment.type` | `PRIMARY`/`SECONDARY` — the Dual Footswitch Assignments feature |
| `RecentsFavoritesMessage.type` | `PRESET`/`IMPULSE_RESPONSE`/`NEURAL_CAPTURE`, plus `RecentsFavoritesItem.product_key` |
| `GridMessage` | `+model_preset_to_load`, `+control_is_auditioning`, `UpdateType.MODEL_PRESET` |
| device-preset hooks | `IOSettingsMessage.preset_to_load`, `NeuralCaptureMessage.model_ab_preset`, `NeuralCapture2Message.cabsim_model_preset` |
| `FileMessage` | `+omit_factory_content`, `+user_content_estimate` (backup scoping) |
| `GeneralSettingsMessage` | `+external_midi_clock_tempo`, `+external_midi_clock_out_of_range`; `cloud_endpoint` moved to `VersionMessage` field 19 |
| `SOC2ARMCommsDiagnosticsMessage` | four USB-audio gap/reset counters |

## 12a. Device presets — `ModelPreset`(71), CorOS 4.1

*(For how to actually use these from the MCP, see [docs/COROS-4.1.md](docs/COROS-4.1.md).)*

Per-device saved settings ("save your favourite amp/drive/reverb settings and
recall them in any rig"). 4.1.0 ships **2751 factory presets across 602 models**;
the manual caps **user** presets at 32 per device. I/O Settings and Global EQ get
presets too — I/O Settings rides a pseudo-model, catalog hash **31000
"IOSettings"** (category `IOSettings Internal`, new in 4.1), and the message has
matching hooks (`IOSettingsMessage.preset_to_load`,
`GlobalEQMessage.model_preset_to_load`).

- **List:** `ModelPreset`(71) READ returns the *entire* index in one (gzipped)
  reply — `presets[] {id{value, is_factory, hash}, name, is_default}`, where
  `id.hash` is the **model hash the preset belongs to**, so filter by it for one
  block's presets. The device also broadcasts this index unprompted on connect.
- **Load — verified 2026-08-27:** this is *not* a `ModelPreset` write. The device
  takes a **`Grid`(1) UPDATE** with `update_type = MODEL_PRESET(1)`,
  `model_preset_to_load{value, is_factory, hash}`, and a one-block grid naming
  the target (`preset.chains[]{row}` + `models[]{hash, column}`). The block's
  parameters are replaced in place; read it back to confirm. Loading ids 1–4 onto
  a Myth Drive gave four distinct GAIN/TREBLE/LEVEL sets.
- **Select the slot first — this is the trick.** The device tracks exactly *one*
  active grid slot for device-preset writes; the app's own resource file says the
  loaded-preset field "is correct only for the open panel / selected grid slot".
  Cortex Control sends this the instant a block editor opens:

      ModelPreset { request_id, loaded_row, loaded_column }      # no action field

  Note **no `action`** — i.e. CREATE(0), which here means *subscribe*. The device
  answers with `loaded_preset_id`, the preset that block currently holds:
  `""` = its settings match no preset, `"SpecialFactoryModelPresetID"` = factory
  defaults. Skip this and every write below is silently ignored.
- **Save** a user device preset (32 max per device) — again with no action field,
  and note there is **no parameter payload and no `create_from_*`**: the device
  snapshots the selected block itself.

      ModelPreset { request_id,
                    presets[0] { id{ is_factory:false, hash:<model> },
                                 name, is_default } }

  The reply echoes the created preset with its assigned `id.value` ("1", "2", …),
  followed by a second message updating `loaded_preset_id` for the slot.
  **The device refuses a save whose parameters already match an existing preset
  for that model** — the app shows "Preset Conflict: … already stored in an
  existing Preset", and the menu item greys out. Change a parameter first.
- **Delete:** `ModelPreset{action=DELETE, presets[0].id{value, is_factory:false,
  hash}}`. Factory presets can't be removed.
- MCP: `list_device_presets`, `load_device_preset`, `save_device_preset`,
  `delete_device_preset`.

### Global EQ and I/O Settings presets

The manual's "most virtual devices, **I/O Settings, and Global EQ**" is literal:
both are ordinary entries in the same `ModelPreset` index, on pseudo-models —
**Global EQ = catalog hash `4004` "Output Equalizer"** (its 28 params line up 1:1
with `GlobalEQMessage.parameters` indices 0-27: five bands of
GAIN/FREQ/Q/TYPE/BYPASS, then OUTPUT and two ASSIGN_EQ slots; 23 factory presets)
and **I/O Settings = `31000`** (one factory preset, "Neural DSP® Default").

They are *applied* through their own message, not the Grid:

    GlobalEQ   { action=UPDATE, model_preset_to_load{value, is_factory, hash=4004} }
    IOSettings { action=UPDATE, preset_to_load     {value, is_factory, hash=31000} }

**Both overwrite global state that every preset sees.** Capture the current
values first — `GlobalEQ` READ returns all 28 parameters and they can be written
straight back, which makes a Global EQ load fully reversible. An I/O Settings
load is *not* reversible from the message alone: it resets input levels,
impedance and type, so snapshot them first (`load_settings_preset` returns the
previous values and requires `confirm=True`).

MCP: `list_settings_presets`, `load_settings_preset`, `set_io_port`.

### Writing hardware I/O settings

`IOSettings` UPDATE accepts `settings{in_port{…}}` / `out_port{…}` — but **only
with the fields you are changing set**. A full port record (every field, e.g. a
protobuf `CopyFrom` of one the device just sent) is *silently rejected*, which is
what makes I/O writes look impossible. Confirmed by writing the same port three
ways: `{port_id, level}` and `{port_id, level, plugged}` both landed; the full
record did nothing.

On the verified full-size combo inputs, `input_type` is `0.0` for Instrument
and `1.0` for Mic. The MCP reports other values as unknown. A correlated
IOSettings READ verifies the device state after a write.

## 12b. Footswitch (stomp) assignments — `Grid`(1)

Binding a block to a footswitch turned out to live on the **Grid** message, not a
message of its own — a Grid UPDATE whose preset carries *only* the assignment:

    Grid { action=UPDATE, request_id,
           preset { stomp_mode_assignments[0] { row, column, stomp_index, type } } }

`stomp_index` 0-7 = footswitches A-H; `type` is the CorOS 4.1 Dual Footswitch
field (`PRIMARY`=0 bypass, `SECONDARY`=1 the device's second function, on the
devices that have one). A block holds **one assignment per kind** — verified on a
Vintage Digital reverb holding E as PRIMARY and F as SECONDARY simultaneously;
assigning the same kind again moves it. **Unassign is the same message with
`action=DELETE`**, which also clears the switch's momentary flag.

The device does **not** guard SECONDARY: it accepts the assignment on any block,
including ones with no second function (tested on a Myth Drive), where the
footswitch is simply consumed and does nothing. Only assign it to devices that
have a second function.

**Latching vs momentary must be a separate message.** The preset's
`stomp_is_momentary` map (`{stomp_index: bool}`) is writable by Grid UPDATE, but
only on its own: the device answers an assignment with its own
`stomp_is_momentary` echo, which overwrites a flag sent in the same message.

MCP: `assign_stomp`, `unassign_stomp`; `get_current_preset` reports
`stomp_assignments`.

### Expression Bypass

Quad Cortex Mini, CorOS 4.1.1, 2026-11-05: captured from Cortex Control, then sent from our own code and read
back. A pedal that switches a block's bypass is two Grid UPDATEs of that block, each answered with the same:

    models[0] { column, bypass_expression { expression: 1, expression_max: 1 } }       # EXP 1 (2 = EXP 2)
    models[0] { column, expression_bypass_info { type: 2, delay_ms: 600 } }            # what Cortex Control starts with

- `type`: 0 Stop, 1 Switch, 2 Heel-Toe. `invert` goes with Switch and Heel-Toe, `delay_ms` with Stop and Heel-Toe,
  `latch_emulation` with Switch only (the field left out for off).
- `expression_bypass_info` is sent whole at each change. Changing the pedal puts it back to the values above.
- **Removing it is another message**: the block's bypass param (one past the last readable one) with
  `expression: 0, expression_min: 0, expression_max: 1`.

## 12c. Undo and redo — `UndoRedo`(21)

Quad Cortex Mini, CorOS 4.1.1 (2026-10-14 to 2026-11-05), from our own code. The history is the device's own.

- **READ** answers `undo_frames`, the last 20 actions, oldest first, and `redo_frames`, what can be redone. A frame
  is a code: **0 an edit** (a param, a block placed, routing, the grid cleared), **5 a preset loaded**.
- **UPDATE `{undo: true}`** takes the last action back, **`{redo: true}`** does it again. The device also sends an
  `UndoRedo` UPDATE after each edit.
- **Undo crosses preset changes.** After another slot is loaded, one undo brings back the slot that was left, with its
  unsaved edits, and `SetlistPosition` reads that slot again. Check the last frame before sending an undo: after a
  5 it changes the preset, not a value.
- Not in the history: scene names and colours, a param or a bypass assigned to scenes or taken off them, a footswitch
  assignment, `SceneCopy`. They still leave the preset unsaved, and an undo sent after one takes back the edit
  before it.
- **An edit that leaves no frame** (CorOS 4.2.0, 2026-12-16; not looked for on 4.1): the first param written after a
  preset is loaded, when it is on the same cell as the last param written before the load. The last frame stays 5, so
  an undo goes to the previous preset.

## 12d. Tuner — `ShowTuner`(27), `Tuner`(6)

Quad Cortex Mini, CorOS 4.1.1, 2026-11-04 and 2026-11-07: captured from Cortex Control, then sent from our own code.

- **Open**: `ShowTuner` UPDATE `{show: true}`, then `Tuner` UPDATE `{enable_meter: true}`. **Close**: the same with
  false. Left on, `enable_meter` keeps the pitch coming with the tuner closed.
- **The pitch** comes as `Tuner` UPDATEs with `meter`, in Hz; 0 when there is none.
- **Settings the device keeps**, one field per message (with two in one, the second was ignored):
  - `input_port_id`: 1 Input 1, 2 Input 2, 3 Input 1/2, 4 Return 1, 5 Return 2, 8 USB 5, 9 USB 6
  - `frequency`: the reference as Hz above or below A = 440 (442 is `2`). The device's tuner goes from 400 to 480 Hz,
    but the field keeps whatever is written: limit it to -40..+40
  - `mute`

## 12e. Backups — `LocalBackup`(40), `CloudBackup`(41)

**Captured only** (Cortex Control 4.1.0, two Minis on CorOS 4.1.1, 2026-11-07); nothing here was sent from our code.

- At the start the device locks itself, `GeneralSettings {lock_screen_and_volume_knob: true}` and
  `SuspendConnection {suspend: true, reason: BACKUP}`; the same with false at the end.
- **Local**: `LocalBackup` READ; the device answers with `backup_json` in chunks of 150,000 characters, the last one
  with `is_last_chunk`. The JSON's head is readable (`name`, `created` in UTC, `creator_version`, `compatibility`, and
  the author: **the account's e-mail address is in it**, so do not share one). Its `payload` is encrypted: no preset
  can be read out of it.
- **Cloud**: `CloudBackup`, `ProductForward`(29) and `BackupsForward`(30), all encrypted. Cortex Control carries the
  device's own traffic to the server.
- **Restoring** one from the cloud first deletes the user's content, file by file (`File` DELETE: setlists, the plugins'
  User folders, captures, favourites), then sends the backup. I/O settings, Global EQ and general settings are in it
  too; the device's name is not.

## 12f. Remote control and menu shortcuts

On 4.2 the `main_menu` tool reads `RemoteControl` (72) with an explicitly
present `graphics_tree` submessage. A bare READ drew no reply. The tool uses
the returned JSON bounds to send TAP or PRESS/RELEASE to the selected control.
It checks the current dialog before editing shortcuts. See [menu operations](docs/COROS-4.2.md).

---

## 13. Repo layout

```
src/qc_mcp/
  backend.py      picks the HID transport for the OS; platform capability flags
  iohid.py        macOS: ctypes IOKit HID transport (seize, reader thread, run loop)
  winhid.py       Windows: ctypes setupapi + hid.dll (seize, overlapped reader)
  bridge.py       macOS: share Cortex Control's session over the interposer FIFOs
  protocol.py     framing: descriptor pool, encode/decode, chunk/reassemble, gzip
  transport.py    session: handshake, heartbeat, reads/writes, grid edits
  catalog.py      ModelRepo.xml → hash↔name/gear/params
  server.py       MCP server (FastMCP tools)
  descriptors/    qc_descriptors-<gen>.pb — one wire schema per CorOS generation
  ModelRepo.xml   bundled device catalog snapshot
proto/            recovered Preset.proto + ProductionAutomation.proto + ModelRepo.xml
tools/            RE utilities (win_hid_check.py diagnoses a Windows setup)
interceptor/      DYLD interposer for live HID capture (macOS)
PROTOCOL.md       this file
```
