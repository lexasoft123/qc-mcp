# CorOS 4.2.0 MCP coverage

On 17 December 2026, the installed Patchbay MCP server found **all 18 new
devices and 110 associated device presets** on a full-size Quad Cortex over
USB. This guide covers the features in
[Neural DSP’s release notes](https://neuraldsp.com/quad-cortex-updates/coros-and-quad-cortex-control-4-2-0-are-now-available).

## Device lookup

Use `find_devices(query="Corn Vixen")` for the model hash and
`list_device_presets(model="1198")` for its presets. The live catalog, the
workspace and the installed server agreed on all 651 parsed models. The
following 18 hashes account for the difference from the 4.1 catalog.

| Model | Hash | Parameter slots | Presets on this QC |
|---|---:|---:|---:|
| Corn Vixen | 1198 | 8 | 6 |
| US DLX Tweed 57 | 1199 | 7 | 6 |
| US Tweed Basslad Reissue | 1195 | 8 | 6 |
| Rocklad 100 | 1200 | 5 | 7 |
| Poly Octaver Ensemble | 18021 | 12 | 6 |
| Drawbar Organ Synth | 30002 | 28 | 6 |
| Harmony Reverb | 8043 | 26 | 7 |
| Cielo (ST) | 8042 | 9 | 6 |
| Timefall | 7049 | 10 | 6 |
| Bass Graphic-9 | 4009 | 13 | 6 |
| Soviet Fuzz (Mod) | 3009 | 4 | 6 |
| Chief CE2 (Bass Mod) | 7048 | 8 | 6 |
| Bass Auto Wah | 9023 | 4 | 6 |
| Legendary 87 (ST S/C) | 5032 | 8 | 6 |
| VCA Comp (ST S/C) | 5033 | 8 | 6 |
| Opto Comp (ST S/C) | 5034 | 8 | 6 |
| Solid State Comp (ST S/C) | 5031 | 8 | 6 |
| Adaptive Gate (ST S/C) | 16015 | 2 | 6 |

The existing **Transparent Blend** (16013) has a `StereoInput` field at
index 2 and nine device presets. The five stereo sidechain models each have
a `SOURCE` parameter. **US Tweed Basslad Reissue** exposes four modes at
index 7. The four older Basslad models (1123–1126) still have 13 presets each.

Use `device_parameters(device_hash=1195)` for names and choices. The
[catalog](../src/qc_mcp/ModelRepo.xml) supplies the indices and ranges used
by `set_parameter` and `set_parameter_scenes`. Offline conversion checks passed
for all 176 new parameter slots at both bounds and the midpoint. Slots can
include meters and placeholders. These checks do not establish that every
slot is writable or that sidechain routing works on hardware.

## MIDI and workflow controls

The [Quad Cortex manual](https://neuraldsp.com/manual/quad-cortex) describes
the incoming MIDI commands and the footswitch encoder convention. Connect to
the QC before using the tools. New writes require a verified 4.2 session.
The original 4.1.1 Mini value editor and 4.0/4.1 read paths remain available.

### DAW integration

Ask MCP “How can I recall 17B in My Presets and then select scene C in
Ableton Live?” The first two tools work offline.

1. Use `midi_guide(topic="daw")` for track setup in Live, Logic Pro or REAPER.
   The other topics cover setup, settings, presets, CC numbers, grid values,
   clock, MIDI Out, troubleshooting and links. Use `mini=true` on both offline
   tools for four-slot banks and footswitch pages.
2. On the full-size QC, `midi_preset_address(slot="17B", setlist=1)` gives
   CC 0 value 1, CC 32 value 1, then Program Change 1 on channel 1.
   If all three fields start at 1, enter Bank 2, Sub-Bank 2 and Program 2.
   Check the slot exists and the working preset is clean. Allow time for
   recall, then send CC 43 value 2 for scene C. Use stepped automation.
3. With the QC connected, run `midi_daw_check(channel=1, clock_source="daw")`
   while transport is playing. Use `"qc"` if the QC leads, or `"none"`
   for program and CC control alone. This checks host ports and QC settings
   without sending MIDI. It cannot see track routing inside a DAW.

For the reverse direction, route QC input to a software instrument or MIDI
Learn. Disable echo back to the QC. Match the encoder mapping to 64-centered
relative CC. Record audio separately from MIDI.

See [Live program changes](https://help.ableton.com/hc/en-us/articles/209070489-Sending-Program-Change-messages-from-Ableton-Live),
[Logic clock sync](https://support.apple.com/en-us/102005) and the
[REAPER guide](https://www.reaper.fm/userguide.php).

### Preset MIDI Out

Use `get_preset_midi_out` and copy the preset name, position and the five raw
fields of the target slot. Pass them to `set_preset_midi_out` as `preset_name`,
`preset_position` and `expected`. Set `confirm=true` to apply the edit. A
slot is zero-based (0–11). Source −1 selects preset load, 0–7 select A–H and
8–9 select expression pedals. Edits affect the working grid without saving.
The tool checks the original identity, slot contents and both MIDI lists.

| Message | Example value for `message` | Sources |
|---|---|---|
| CC Absolute | `{"kind":"cc_absolute","channel":1,"cc":22,"value":95}` | Load or switch |
| Expression | `{"kind":"cc_absolute","channel":1,"cc":22,"minimum":0,"maximum":127}` | EXP |
| CC Toggle | `{"kind":"cc_toggle","channel":1,"cc":22,"minimum":0,"maximum":127}` | Switch |
| CC Relative | `{"kind":"cc_relative","channel":1,"cc":22}` | Rotary switch |
| Program Change | `{"kind":"pc","channel":2,"bank_msb":null,"bank_lsb":null,"program":0}` | Load or switch |
| Clear | `{"kind":"none"}` | Any |

The QC encodes a disabled bank or program as 4294967295. Program 0 is valid.
CC Relative is wire type 11. The QC generates increments above 64 and
decrements below 64 as the switch turns. On A–H, CorOS writes the most recent
relative value to `param2`. Keep the original five raw fields as `expected` when
editing or clearing the assignment. The editor allows that byte to change
during comparison and readback. For all other message types it remains strict.

### Global MIDI and USB commands

On the Quad Cortex Mini use MIDI Thru Off (0) or On (1). Writing Merge (2)
can leave a Mini on 4.2.0 unresponsive even after a successful echo. Patchbay
and qc-mcp can display an existing Merge setting and switch away from it.
They block switching back to Merge on a Mini.

`get_midi_settings()` returns the complete writable snapshot. Pass it as
`expected` to `set_midi_settings` along with a small `changes` object such as
`{"ignore_duplicate_pc":true}` and `confirm=true`. Restore with the returned
`current` as the expected state and the original values for the changed keys.
Global changes can persist even without a preset save.

USB MIDI and file playback require the optional `midi` extra in the Python
environment running the server. Use `uv pip install -e '.[midi]'` in that
checkout. RtMidi may require a compiler. Use one physical QC, MIDI over USB
enabled, Thru off and a matching channel. The server refuses ambiguous ports.

| Tool | Use |
|---|---|
| `midi_control` | Preview a CC or set `confirm=true` to send. Actions `next` and `previous` use CC 63. `looper_editor` uses CC 48 with a Looper X on the grid. |
| `midi_control` row actions | `gate`, `block`, `mute`, `solo` use CC 65–68. Supply `enabled`, row 0–3 and, for a block, column 0–7. Enabling a gate or block clears bypass. Mute and solo require an active final output. |
| `send_midi_cc`, `send_midi_pc` | Send a numeric control or program, optionally with bank select for a program. Use a channel from 1 to 16. |
| `midi_clip` | Pass the base64 data from a single .mid file. Preview first. Confirm to play CC and PC messages with their original timing. Optional channel override. Limit of 30 seconds and 1,024 events. |

A send reports transmission. Check the resulting state separately. MIDI can
change global settings, recall presets and trigger external gear. Preset
navigation checks the dirty flag before sending. Clip playback cannot undo a
partially transmitted sequence.

### Main menu

Start on the grid or main menu. `main_menu()` lists the current category,
categories and item labels. Inspect `category="General"` to find MIDI Settings.
To pin it, pass `category="General", item="MIDI Settings", pinned=true,
confirm=true`. Remove it with `category="Pinned"` and `pinned=false`.
The tool restores the previous category unless `remember=true` is confirmed.
It uses the live touchscreen tree. Leave the screen alone during the operation.

## Verification

In REAPER 7.76 on macOS, a channel 1 hardware output track recalled
Factory 6E and My Presets 1G, selected all eight scenes with CC 43 and
muted and unmuted row 2 with CC 66. Twenty clock readings matched 120 BPM.
An armed, monitored input track with no hardware output received channel 16
CC 22 values 85 and 42 from switch B. On the full-size 4.2.0 unit, a
footswitch CC Absolute transmits `param2`. CC Toggle alternates `param2`
and `param3`. Both values were checked at the receiving port.

A full-size QC on 4.2.0 confirmed slot changes, global duplicate-PC handling,
a temporary shortcut, gate and block bypass, mute, solo, Looper X open/close,
previous and next preset and Program Change. The test restored the original
working preset byte-for-byte, the scene, position, shortcut list and MIDI settings.
No preset save was issued. The Mini and earlier firmware were checked offline.
