# DIRECTORY view — protocol & catalog

Reverse-engineered the Cortex Control **DIRECTORY** view (preset catalog + neural
captures + IRs). Method: mine the interposer capture log (`interceptor/hid_log.txt`)
for the already-captured operations and decode them — fully non-destructive, nothing
sent to the device. Tools: `tools/gui/mine_log.py` (decode messages by command),
`tools/gui/dump_catalog.py` (build a catalog snapshot), `tools/gui/gui.py` (drive the
GUI when a live action is needed).

## Commands (from `qc_mcp.protocol.COMMANDS`)

| Command | id | Dir | Role |
|---|---|---|---|
| `File` | 4 | IN (stream) | **Directory listing.** A single `File{action:READ}` (empty) makes the device stream one `File{action:UPDATE}` **per folder** for presets, IRs, and captures. |
| `SetlistPosition` | 2 | OUT/IN | **Loaded-preset pointer.** READ → current `{folder_key, position, is_factory}`. **UPDATE {folder_key, position, is_factory} loads a preset.** |
| `RecallPreset` | 15 | OUT/IN | Full preset state stream (name, author, `chains{models}`). READ → current preset; pushed on change. |
| `RecentsFavorites` | 20 | OUT/IN | READ `{is_favorites}` → recents (false) or favorites (true): `items[{name, folder_key, folder_name, is_factory, is_plugin}]`. |
| `BulkOperation` | 57 | OUT/IN | Multi-select mode: `{is_multiselection_active}` (for batch export/delete/move). |
| `PresetDirty` | — | IN | The unsaved-changes `*` flag on the current preset. |
| `CloudProduct` / `ProcessDownloadsQueue` / `CloudLogin` | — | | Cloud presets / downloads queue / account (app↔Neural DSP servers; the device coordinates but the catalog fetch itself is HTTPS, not on the USB wire). |
| `PinnedModels` / `NewModels` / `DefaultParameters` / `CompilerInhibitedModules` | — | | Model-catalog metadata pushed on connect. |

## File message = the catalog

```
File{ action:UPDATE, type:<0|1|2>,
      folder{ key, name, is_factory, is_downloads, is_user_default,
              files[ { key, index, name, author, author_id,
                       coros_version, instrument, is_readonly, version,
                       date_ms_since_epoch } ] } }
```

A capture file's `version` (not `coros_version`) says which block plays it: `"1"` = Neural
Capture V1 (14000), `"2"` = V2 (14001) (CorOS 4.1.1). `structure_directory` keeps it as
`file_version`; `directory.capture_version()` turns it into `'v1'`/`'v2'`, and
`add_capture` uses it when no `version` is given.

`File.type` segments the three catalogs:

| type | catalog | notes |
|---|---|---|
| 0 | **Presets** | `My Presets`, `Factory Library`, cloud **Downloads**, and per-plugin banks (Archetype: Cory Wong X, Nolly, …). File keys are `*.pb` paths. |
| 1 | **IRs** (impulse responses) | `IRs Library`, `My IRs`, factory `impulse_responses` (588). File keys prefixed `CIR_`. |
| 2 | **Captures** (neural captures) | `Captures Library` (aggregate), `Factory Captures V1/V2`, `My Captures`, organised by amp/pedal folders. File keys are **64-hex content hashes**. |

**Folder key conventions:** user folders use short ids `"<n>_q"` / `"<n>_f"` or a path
under `/media/p4/Presets/...`; factory folders live under `/opt/neuraldsp/...`; cloud/
download folders are `cloud-<type>-<n>`. `files[].index` is the **position** used to
load a preset via `SetlistPosition`. `instrument`: 0 = guitar, 1 = bass (seen on both
presets and captures).

### Typical snapshot shape (orders of magnitude, from a test device)
- **Presets:** ~200+ folders / ~2000+ files (My Presets + Factory Library, each up to 256,
  plus cloud Downloads and per-plugin banks).
- **IRs:** a handful of folders / hundreds of files.
- **Captures:** ~150+ folders / thousands of file entries — a "Captures Library"
  aggregate plus Factory Captures V1/V2 and any user "My Captures".

A full snapshot of the connected device is written to `interceptor/catalog.json` by
`dump_catalog.py` (gitignored — it contains your library's names/ids).

For a known USB ID, `snapshot_path(device_id)` appends the SHA-256 digest
of the ID to the catalog path (including a `QC_CATALOG_JSON` override).
The same setlist key and position can hold different presets on two units.
Check `device_info()` and use `list_empty_slots` on the receiver before a
[USB copy](../README.md#transfer-a-preset-directly-over-usb). A saved snapshot
cannot establish that a slot is still empty.

## How operations map

- **List the catalog** — `File` READ → collect the `File` UPDATE stream until it goes
  quiet → `directory.structure_directory()`. See `transport.list_directory()`.
- **Search** — `directory.search(catalog, query, category)` (substring over file +
  folder names). MCP: `search_directory`.
- **Load a preset** — `SetlistPosition` UPDATE `{folder_key, position, is_factory}`.
  See `transport.recall()` / MCP `switch_preset` / `recall_preset`. A search hit gives
  `setlist_key`+`position` directly.
- **Current preset pointer** — `SetlistPosition` READ. `transport.get_setlist_position()`.
- **Recents / Favorites** — `RecentsFavorites` READ `{is_favorites}`.
  `transport.list_recents_favorites()` / MCP `list_favorites`.
- **Use a capture / IR** — reference its file `key` (content hash) as a block model in
  the grid (same mechanism as any device model hash; a Capture/NAM block loads the
  capture by hash). IRs load into a Cab/IR-loader block by their `CIR_` key.

## Neural Captures — kinds, V1 vs V2, and how they load into blocks

Captures are **not only amps.** A capture models whatever device sits between the QC's
Capture Out and Return — an amp, a combo, or a pedal — and is tagged so it loads into the
matching block category.

**Capture creation modes** (what you point the QC at when capturing):
- **Amp** — an amp head (through a load box).
- **Pedal** — a single pedal (drive / fuzz / comp / boost); models its full frequency
  response + saturation.
- **Full Chain / Full Rig** — an amp + pedal(s) captured as one unit.

**Stored kind** — each capture file (`File` type 2, `ProductData`) carries two ints that
place it in a block category (decoded from this device's library):

| `device` | kind | loads into block |
|---|---|---|
| 0 | (legacy / unspecified) | Amp |
| 1 | **Amp** (head) | Amp |
| 2 | **Combo Amp** | Amp (combo) |
| 3 | (rare; seen with bass) | Bass Amp |
| 5 | **Pedal** (generic drive) | Overdrive/Drive |
| 6 | **Fuzz** | Fuzz |
| 7 | **Compressor** | Compressor |
| 8 | **Overdrive** | Overdrive |

`instrument`: **1 = guitar, 2 = bass** (0 = unspecified/legacy). Also present: `tags`
(list, e.g. `["overdrive","boost"]`), `gain`, `author`, `cloud_id`,
`extraMetadata`. So in Cortex Control a capture appears **inline in the model list of
its matching block category** (e.g. an amp capture named "1959 …" sits near the top of
the AMP list, sorted with the models), not in a separate captures pane.

**V1 vs V2** (two distinct on-device capture engines *and* grid block types — the
"Neural Capture" catalog category holds `14000`, `14001 "Capture 2"`, plus the capture
tools `20000 NC_Recorder / 20001 NC_Trainer / 20002 NC_Refiner`):

| | **Neural Capture V1** | **Neural Capture V2** |
|---|---|---|
| Where it's computed | On the QC/Nano itself, **offline**, in a few minutes | Via **Cortex Control + Cortex Cloud** (needs internet), slower |
| Fidelity | Great for amps & transparent ODs | Higher-resolution; **better dynamics/touch** for fuzz, compressors, responsive tube amps |
| Cost | Small, low CPU | **Larger files**, more storage |
| Factory sets on this device | Factory Captures **V1** (1393) | Factory Captures **V2** (669) |

A capture must be loaded into the block type matching its version + kind.

### How a capture binds to a block (confirmed by loading real presets)

Loading Downloads presets that use captures (Sultans of Swing, Brothers In Arms, Money
for Nothing, ZW SEAL LIVE) revealed the full mechanism. It has **two parts**:

1. **The grid block carries the capture identity itself** — a Neural Capture block is
   `Model{ hash: 14000 (V1) | 14001 (V2), params[…] }`. `hash` is only the generic block
   type; the specific capture lives in a **string param**. The block's params (by array
   position, `.index` is 0 in reads) are:

   | pos | param | value in Sultans |
   |---|---|---|
   | 0 | GAIN | 0.59 |
   | 1 | BASS | 0.38 |
   | 2 | MID | 0.50 |
   | 3 | TREBLE | 0.53 |
   | 4 | VOLUME | 0.50 |
   | 5 | **`file_name`** (string) | `"<64-hex key>" + "<name>"` |
   | 6 | (aux, 0.0) | |

   So a capture block is effectively a mini-amp: a 3-band EQ + gain/volume **on top of**
   the capture, with **param[5] `file_name` = the capture's 64-hex key concatenated with
   its display name** (e.g. `"<64-hex key>" + "<capture name>"`). GAIN/BASS/MID/TREBLE/
   VOLUME are per-scene; `file_name` is not.

2. **The preset FILE also lists the capture as a dependency** (`ProductData`), so the
   device/cloud knows what must be present:
   - `factory_dependencies: [{ hash }]` — **factory** captures/IRs (already on device), by
     64-hex key only.
   - `product_dependencies: [{ hash, name, cloud_id, product_type: "neural_capture" }]` —
     **cloud/user** captures, with full metadata.
   - The `hash` == the `file_name` key == the capture's catalog `key` (type 2). Verified
     by loading community presets: a preset depending on a factory Amp capture lists it in
     `factory_dependencies` (hash only); one depending on a factory Pedal capture likewise;
     a preset depending on a **cloud** capture lists it in `product_dependencies` with the
     full `{hash, name, cloud_id}`. Every dependency hash resolved to a real catalog entry.

3. **On load** the app syncs the capture to the device via **`ProductForward`** (29 —
   encrypted/binary payload). A **factory** capture is already on-device so the preset
   loads instantly (Sultans → active immediately). A **cloud** capture that isn't present
   must be pulled from **Cortex Cloud** first — observed: double-clicking Brothers In Arms
   fired only `ProductForward` (capture sync) and did **not** switch the active preset,
   because its cloud capture had to be fetched.

To place a capture programmatically: add a Neural Capture block (14000 V1 / 14001 V2),
set param[5] `file_name = key+name`, and add the key to `factory_dependencies` (factory)
or `product_dependencies` (cloud). Multiple capture blocks map to their deps in order.
Same pattern applies to **IRs** (type-1 `CIR_…` keys).

## Testing — prompt→chain (e2e) and deep round-trip fidelity

- `tools/gui/e2e_test.py` — natural-language prompt → built chain → read back → assert
  block categories in order (catalog resolution + placement + capture load). 5/5.
- `tools/gui/roundtrip_test.py` — loads REAL corner-case presets (multi-lane, splits,
  mixers, stereo/dual cabs, FX loop, bass, captures) and deep-diffs golden vs rebuilt
  across **every** field: per-block per-scene param values, **expression-pedal
  assignments** (expr/min/max), routing (in/out portids), splitters/mixers, cab mic
  settings, reverb params, volume, pan, scenes, bypass map.
  - **Offline** (`describe`→`build`): **8/8 identical** — the model is fully faithful.
  - **`--device`** (rebuild onto device via `apply_spec` → read back): verifies the wire
    path. Blocks, routing, mixers, and **string params (cab mics, capture file_name, IR
    paths) all survive** (verified on Sultans: 5/5 string params exact). The **only**
    diffs are `scene_mode`/per-scene values — isolating **per-scene parameter writes** as
    the last gap. Confirmed root cause: a per-scene write (`set_param_scenes`, and even
    `set_scene`+`set_param` per scene) only sets the active/global value — the device
    needs a scene-enable trigger the MCP doesn't send yet (the "scenes frontier").

**Two fidelity bugs this round-trip caught + fixed:** `ParamValue` is a oneof
(int/float/string); the old `[float,int,string]` spec format couldn't distinguish
`string_value=""` from `float 0.0`, and `apply_spec` read only `v[0]` (float) — so
**string params (cab mic/IR names, capture file_name, IR paths) were silently dropped**
on rebuild. Fixed: `preset._pv` now records only the active oneof field (others `None`),
`build` sets exactly that field, and `transport.set_param_typed` preserves type in
`apply_spec`.

## Per-scene parameters — SOLVED (the "scenes frontier")

Reversed from Cortex Control's right-click **"Assign to Scenes"**. A param is made
scene-varying in two steps, both plain `Grid` UPDATEs:
1. **Assign**: `params{index, scene_mode:true}` with **no** `param_values` — enables
   scene mode on the param (`transport.assign_param_to_scenes`).
2. **Per-scene value**: set the active scene (`Scene` UPDATE), then write a plain
   `params{index, param_values{float}}` — once assigned, a plain write lands on the
   **active** scene. Repeat per scene A–H, then return to the scene that was
   active before (read it first; ending on a fixed scene A moved players off
   theirs).
3. **Unassign** (back to one value for every scene): the same message as step 1
   with `scene_mode:false` (`transport.unassign_param_from_scenes`; the bypass
   form is `set_block_bypass(shared=True)`). Captured from Cortex Control and
   verified on a full-size QC (CorOS 4.1.1): the unassign clears the block's
   `sceneMode`, and the plain write that follows sets one value for all eight
   scenes; nothing else in the preset changes.

`transport.set_param_scenes` now does this and is verified: 8 distinct values
`[0.1…0.8]` round-trip, and the Fender test shows VOLUME clean=2.0 / lead=8.5 across
scenes with the A|B|C|D scene badge. `apply_spec` routes scene-varying params here, so
the device round-trip now reproduces per-scene values too.

**Per-scene bypass.** Right-clicking the power button in Cortex Control and
selecting **Assign to Scenes** emits a `scene_mode:true` parameter assignment.
The bypass index is the number of parameter slots in the block's full grid read
(e.g. 7 for the tested amp and capture, 23 for the tested delay). The next step
sends a single `sceneBypass` flag for each confirmed active scene.
`set_block_bypass(..., scenes=[...])` reads the index and performs both steps.

## Block editing — captures, IRs, cabinet mics, bypass (verified live)

**Load a capture into a block** (`transport.set_capture` / MCP `add_capture`): ONE Grid
UPDATE carrying the Neural Capture model (14000 V1 / 14001 V2) and its param[5]
`file_name` (string) = the capture's 64-hex key, optionally followed by its name. This is
what Cortex Control sends (captured 2026-10-22, Cortex Control 4.1.0, CorOS 4.1.1): the
device adds the name (param[5] reads back key + name), lists the capture in the recents
and loads it within about a second. Changing a block's capture is the same message with
the other key.
**Two messages do not work** (CorOS 4.1.1): the model placed alone first stays bypassed
in every scene and passes the signal untouched; a param[5] written to it afterwards
reads back (key + name, so a read-back looks right) but nothing loads. `set_capture`
used to do exactly that. Side by side on a QC mini, 2026-11-22, empty cells of one
preset: two messages → bypassed in all 8 scenes, DSP load 29.5 → 29.8 %; one message →
active, 29.8 → 39.1 % (V1, "CA John's 2"), then 39.1 → 48.8 % (V2, "ENG Feral 120 12").

**Load an IR into a block** (`transport.set_ir` / MCP `add_ir`): place an IR-loader
block (29001 mono / 29002 stereo), then set param[2] `IR PATH` (string) = the `CIR_…`
key and param[22] `IR NAME` = display name (two separate string params).

**Cabinet parameters** — a Cab block (12xxx mono / 32xxx stereo) is a **dual-mic** model.
Params repeat for **Mic A** (positions 0–7) and **Mic B** (8–15), then shared (16–18):
`bypass, ir selector (mic/IR, string), LEVEL, PAN|BALANCE, DISTANCE, POSITION, phi
(angle), GRID MODE` ×2, then `HPF, LPF, OUTPUT VOLUME`.

- **Position** (5/13), **distance** (4/12) and **angle/phi** (6/14) use
  `set_parameter(row, column, param_index, display_value, device_hash=hash)`
  for display units. Omit the hash for wire values.
- **Mic type** (`ir selector` 1/9) is a string. The MCP tool `set_parameter`
  accepts only floats. Python callers can preserve the string with
  [`QuadCortex.set_param_typed`](../src/qc_mcp/transport.py), passing
  `valspecs=[[None, None, selector]]` for a single value. The separate
  `IR NAME` strings at 19/20 are distinct from these selectors.
- **Mic bypass** (0/8) controls each mic independently of the block bypass.
  A value of 0 enables the mic and 1 bypasses it.

Cabinet variants inherit the full schema
from model 12000 (mono) or 32000 (stereo). HPF (16, 20–500 Hz) and LPF
(17, 500–20000 Hz) inherit a skew of 0.3. See the [conversion
vectors](../PROTOCOL.md#parameter-values-and-display-conversion).

IR-loader block (29xxx) params:
`MUTE, INVERT, IR PATH, LEVEL, HI PASS, LOW PASS, PAN, DELAY` ×2, then `ROOM MIX, PRE
DELAY, REV HI/LOW PASS, SIZE, GLOBAL OUTPUT`.

**Block bypass** (`transport.set_block_bypass` / MCP `set_block_bypass`) — captured live
message: `Grid` UPDATE `preset.bypass[{ row, colBypass{ column, sceneBypass{bypass} } }]`.
`sceneBypass` is **per-scene** (A–H); the app sends one entry for the current scene, or
pass 8 bools for explicit per-scene bypass. Verified live (bypass + un-bypass an amp).

## Coverage sweep — all 43 Downloads presets (via `tools/gui/sweep_presets.py`)

Loaded every Downloads preset over the bridge and ran each grid through the MCP decoder
to check nothing is unhandled. Result:

- **43/43 loaded, 0 decode errors** — `server._preset_summary` handled every preset.
- **0 unknown model hashes** — the catalog resolves every block used across all 43
  community presets. Categories seen: Amp, Cabsim (M/ST), Overdrive, Compressor, EQ,
  Delay, Reverb, Modulation, Pitch, Filter, Wah, **FX Loop, Loopers, IRLoaders, Utility**,
  Neural Capture.
- **34/43 use captures** — far more than the 4 that the *File dependency listing*
  suggested. The dependency manifest in the listing is incomplete/short-form; the real
  capture usage is only visible in the loaded grid (the `file_name` param). **Trust the
  loaded grid, not the listing's dependency fields, for capture usage.**

### Gap found: preset **loading** addressing (now fixed)
Downloads/Plugin presets do **not** load by `folder_key`+`position` — the sweep proved
`recall("cloud-0-1", pos)` is silently ignored. They load by:
- Downloads: `is_downloads` + `key_in_downloads` = the preset's **`cloud_id`** (UUID).
- Plugins: `is_plugin` + `key_in_plugin_folder` (the file's key, as the catalog lists it)
  + `folder_key` (that folder). Without `folder_key` it is silently ignored too
  (CorOS 4.1.1, 2026-09-20).
  - **Take the key from the catalog; never build it from the name.** It is
    `<folder>/<name>.pb` for 3112 plugin presets of 3113 (CorOS 4.1.1, the whole
    catalog, 2026-11-22). The one exception: Archetype: John Mayer X, `Artists/Blues
    Saraceno`, the preset named `Strat - Clean (Amp 2`, whose file is `Strat - Clean.pb`.
    Recalled by its catalog key, the preset loads and carries the listed name. A key
    built from the name (`.../Strat - Clean (Amp 2.pb`) is **not refused**: the device
    answers with that key as its pointer and loads an **empty preset** (no name, no
    blocks), 2026-11-24. `recall_verified` therefore also checks that a plugin recall
    did not land on an empty preset (a stock plugin preset is never empty).
  - **While a plugin preset is playing, SetlistPosition reads its folder and its
    `key_in_plugin_folder`, and no position** (the pointer's `position` is `None`).
    Folder and position do not lead back to it: `recall(folder, 0)` loads an empty
    preset (2026-11-22 after John Mayer X's `Tele - Start`; again 2026-11-24 after
    `Strat - Clean (Amp 2`). Go back by the key: `recall(plugin_key=...)`, or
    `switch_preset` with the `plugin_key` that `current_preset_position` returns.
Fixed in `transport.recall(..., downloads_key=, plugin_key=)` and MCP `switch_preset`
(`downloads_cloud_id=`); `search_directory` now returns `downloads_cloud_id` per hit.
The tools confirm the requested identity and then request a fresh full grid.
A missing or uncorrelated readback fails the recall verification.

### Still-open (present in preset data, not yet exposed by MCP)
These fields appear in Downloads presets and decode fine, but no MCP tool reads/edits
them: **`bypass`** (per-block bypass map), **`midi_messages`/`midi_messages_general`**
(per-preset MIDI out), **`stomp_mode_assignments`** (footswitch/stomp assignments),
**`side_chain_follow_exists`**. Wire these up when needed.

## Not yet done / open
- **Cloud/Downloads** listing is HTTPS (not on the USB wire) — only the device-side
  download queue (`ProcessDownloadsQueue`) and resulting `File` entries are visible.
- **BulkOperation** payload for actual batch delete/move/export (only the mode toggle
  was captured; destructive, intentionally not exercised).
- **Create/rename/delete** a preset file: `File` CREATE exists (`write_preset_file`);
  rename/delete not yet reversed (destructive — capture live when needed).
- **Move** a preset between setlists: `MessageAction.MOVE`=4 exists, untested
  (copy + delete covers it, see below).

## File operations (captured from Cortex Control on Windows, 2026-09, QC Mini, CorOS 4.1.0)

All `File`(4) messages. **Every field has explicit presence** — the app sends
`type: 0` (0 = presets, 1 = IRs, 2 = captures) and `is_factory: false` on the
wire, and a `File` CREATE without `type` was silently ignored, so always set
`type` explicitly. Replies come as `File` UPDATEs carrying the affected folder
record (plus `UndoRedo` / `RecentsFavorites` echoes). Verified = replayed from
our own handle and confirmed by re-reading the directory.

**Reading only the user's content (what Cortex Control does on connect).** The
app's directory READ is `File{READ, omit_factory_content:true}`. The device then
streams ~28 folders instead of ~590 (user setlists, Downloads, the plugins'
User folders, user captures and IRs — no factory library), and it **opens the
stream with a bare `File{user_content_estimate:<n>}`** (request_id 0): the
number of named items that will follow. So the end of the listing is known —
stop when that many have arrived — instead of guessed from a quiet window.
Measured on a Mini with ~2100 user items: 1.7 s, against 6-12 s for the full
READ that `transport.list_directory()` sends (which is still what a search of
the factory captures/IRs needs).

- **Create a setlist** — verified 2026-09-20 from our own handle: `File{CREATE, type:0,
  folder{key:"/media/p4/Presets/<name>", parent_key:"", name:"<name>",
  is_factory:false, is_plugin:false}}` → reply: the same folder record, no
  files. Send every field explicitly — the three attempts without `type` were
  silently ignored. The device **caps user setlists at 12**; saving into a
  non-existent folder key does NOT create it.
- **Rename a setlist** — verified 2026-09-20: replayed from our own shared handle
  with Cortex Control open (34-preset setlist: same presets in the same slots
  under the new key; **the app's setlist view updated by itself at once**, since
  the device's `File` UPDATE reply is broadcast to every handle and the app sent
  nothing in response). The app's request:
  `File{UPDATE, type:0, folder{key:"/media/p4/Presets/<old>", name:"<new>",
  is_factory:false}}` → reply `File{UPDATE, folder{key:<old key>},
  to_folder{key:"/media/p4/Presets/<new>", name:"<new>", …}}`. **The key is the
  path, so it changes with the name**: every preset in it gets a new file key,
  and anything holding the old key (current `SetlistPosition`, favourites, a
  cached directory) must be re-read. The device then re-homes Recents on its
  own — per recent preset a `RecentsFavorites` DELETE of the old entry followed
  by a new one under the new folder key.
- **Delete a setlist** — verified 2026-09-20 from our own handle on a throw-away
  setlist (created, two presets copied in, deleted; every slot of the ten other
  setlists unchanged in the listing afterwards). The app's request:
  `File{DELETE, type:0, folder{key:"/media/p4/Presets/<name>",
  is_factory:false}, delete_from_library:false}` → reply `File{DELETE,
  folder{key, name, …}}`. **One message removes the folder and everything in
  it** (seen on setlists holding 32 and 36 presets — no per-file deletes, no
  confirmation on the wire; the app asks the user first). Treat as the most
  destructive op there is: copy out anything unique beforehand.
- **Copy a preset** between setlists — verified, keeps author/author_id/tags/date:
  `File{COPY, type:0, folder{key:<src setlist>, is_factory:false,
  is_downloads:false, files{key:"<src setlist>/<name>.pb"}},
  to_folder{key:<dst setlist>, files{index:<dst slot>}}}`.
  Reply: `UndoRedo`, then the destination folder with the new file (index, name,
  author…). ~0.25 s per preset. **Byte-identical**: the raw `BinaryPreset` of a
  copy equals its source minus `hash`/`date` (checked on several presets, MIDI
  out included) — the device copies the file, nothing is re-encoded.
- **Move a preset** — verified: the same message with `action: MOVE`
  (`MessageAction.MOVE` = 4). Works **inside one setlist** too (source slot
  freed, content byte-identical), which makes it the in-place reorder
  primitive: ~0.3 s per preset, so a full 30-preset reorder is a few seconds.
- **Name clashes are not destructive.** A preset file is
  `<setlist>/<name>.pb`, so a copy landing where that name already exists —
  another setlist that has an XYZ, or a duplicate inside the same setlist — is
  stored by the device as `XYZ_1`, then `_2`, `_3`…, content identical. The
  device picks the name itself: a `name` and/or `key` proposed in
  `to_folder.files` is ignored. A MOVE inside one setlist keeps its name.
- **Delete a preset** — verified: `File{DELETE, type:0, folder{key:<setlist>,
  files{key:"<setlist>/<name>.pb"}}}` (the shape the device itself echoes).
- **Rename** = re-save at the same index under the new name — verified:
  `write_preset_file(setlist, <same index>, "<new name>")`; the device deletes
  the old file and creates the new one, author preserved from the live preset.
- **Save over an existing slot** with its own name overwrites it (the app's
  Save) — verified; saving under a name that already exists in the folder at a
  DIFFERENT index auto-suffixes (`<name>_1`, `_2`…).
  To avoid an unexpected rename, `save_verified` rejects names held by another
  slot before writing. It compares names case-insensitively, matching preset
  transfers. The device's handling of case alone remains unverified.
- **Author**: stored in the file and in the live preset (`author_name` /
  `author_id`); a Grid UPDATE with those fields is a no-op and a `File` CREATE
  ignores `preset_payload`. An **Unsaved slot's live preset carries the device
  user as author**, so re-authoring = rebuild on an empty slot, then save over
  the original. **Not production-ready**: a block-by-block rebuild
  reproduced blocks, per-scene params/bypass, stomps, lane blocks, labels and
  colors (0-difference `describe()` diff) but **dropped the preset's MIDI out**
  (`midi_messages*`, not covered by `describe()`), found by the owner on the
  device. A faithful rebuild must cover every `BinaryPreset` field (see the
  descriptor: expression/bypass_expression per model, `midi_messages`,
  `midi_messages_general(_v2)`, `scene_tempo`, `stomp_labels`,
  `single_stomp_labels`, `stomp_is_momentary`, `volume`/`pan`, `tags`,
  `description`…) and be diffed on the raw message, not on a summary.
- **default_scene** = whichever scene is active when the save happens.

## IRs and captures: files and folders (Quad Cortex Mini, CorOS 4.1.1, 2026-11-28)

Captured from Cortex Control 4.1.0, then sent from our own code and confirmed by the device's answer, except where
noted. All `File`(4) messages with `type: 1` for IRs. Captures take the same folder, copy, move and
delete messages with `type: 2`; sending a capture from the computer was not tried.

The roots are `local_ir_root` (IRs Library) and `local_nc_root` (Captures Library); other folders have keys such as
`5_q`. The root holds every file; a folder lists some of them, and the same file can be in several.

- **Send an IR from the computer** — `CREATE, folder{key:"local_ir_root", files{name, date}}, ir_payload:<a WAV>`,
  one message. Cortex Control first makes the file 32-bit float, 48 kHz, mono, 1024 samples. The answer is the folder
  with the new file and its `CIR_...` key. Five IRs sent this way and measured through an IR loader were within 0.5 dB
  of their files, 100 Hz to 10 kHz.
  - **One sound is one IR**: a payload identical to one the device holds is not added; the one held takes the new name.
- **New folder** — `CREATE, folder{key:"", parent_key:"local_ir_root", name}`; the answer gives its key. With another
  folder's key as `parent_key` it is a subfolder.
- **Rename a folder** — `UPDATE, folder{key, name, is_factory:false}`.
- **Rename an IR** — `UPDATE, folder{key:"local_ir_root", files{key, name}}`. Its key stays, so presets keep it.
- **Copy into a folder** — `COPY, folder{key:<from>, files{key}}, to_folder{key:<to>, files{}}`. The same file in both:
  no space is taken. From the root use COPY, never MOVE (a MOVE out of the root was not tried).
- **Move** — `MOVE, folder{key:<from>, files{key}}, to_folder{key:<to>, files{index:0}}`.
- **Take out of a folder** — `DELETE, folder{key:<folder>, files{key}}`. The file stays in the library.
- **Delete from the device** — the same DELETE **on the root**. The file leaves every folder, and presets that use it
  lose it. The same message with another key: check which folder is in it before sending.
- **Delete a folder** — `DELETE, folder{key, is_factory:false}, delete_from_library:false`. Its subfolders go too;
  the files stay in the library and in their other folders.

**Reading one kind**: `File` READ with `type` 1 or 2 streams only those folders (2.7 s for IRs and 4.1 s for captures,
against about 12 s for everything). Folders below the Captures Library list captures by key alone: names, authors and
dates are in the root's entry with the same key.

**An IR of the Cortex Cloud account is not on the device** until it is downloaded there:
`CloudProduct`(46) `{action: DOWNLOAD, type: 1, to_folder: "2_q", product_keys:[<cloud id>]}`. Captured only: the
download itself is the device's own encrypted traffic, carried by Cortex Control.

**Do not reuse the IR request for Neural Captures.** On a Quad Cortex running
CorOS 4.2.0, a single type 2 request to the capture Downloads folder returned
`UPLOADING` for the requested ID. The log then shows a 136-second gap in USB replies.
The user reported a reboot and the next directory listing lacked the requested
file. The cause is unconfirmed. Keep this path disabled and verify the actual
Cortex Control capture flow passively before considering support.
