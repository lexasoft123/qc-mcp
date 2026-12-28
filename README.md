# qc-mcp — control a Neural DSP Quad Cortex from Claude (or any MCP client)

An MCP server that reads and controls a **Neural DSP Quad Cortex** — inspect the
current preset and signal chain, **build presets from a prompt**, switch presets /
scenes / modes, edit blocks and parameters, and read hardware I/O — by speaking
Cortex Control's internal **USB‑HID protocol**, reverse‑engineered from scratch.

> There is no public API for the Quad Cortex. This was built by inspecting the
> device and the Cortex Control app. **Unofficial; not affiliated with Neural DSP.**
> Full protocol write‑up in [PROTOCOL.md](PROTOCOL.md).

https://github.com/lexasoft123/qc-mcp

---

## Patchbay — the app

There is a launcher, so none of the setup below has to be done by hand. It
installs qc-mcp (bringing its own Python), registers the server with your MCP
clients, runs the daemon that owns the device, and can share a single unit with Cortex Control in bridge mode.

[![Patchbay connected — the signal path from Claude through Patchbay to a Quad Cortex, all three hops lit, sharing Cortex Control's live session](docs/patchbay/home.png)](app/README.md)

Download it from [Releases](https://github.com/lexasoft123/qc-mcp/releases)
(`.dmg` / `.exe`), or read **[app/README.md](app/README.md)**. It speaks
English and Simplified Chinese — 中文用户请看
**[app/README.zh-CN.md](app/README.zh-CN.md)**.

**Do your parallel amps sound thinner together?** Open **Phasing** in
Patchbay (⌘5 on macOS or Ctrl+5 on Windows). The first visit opens an
offline tour that highlights the controls and walks through a real measurement.
Connect a QC over USB to check each cab, hear Phase Doctor in the final
stereo mix and undo the change before saving.
[Phasing walkthrough](docs/PHASING.md) · [相位图文指南](docs/PHASING.zh-CN.md)

The MCP server also works standalone. Setup and tools are covered below.

---

## What it can do

- **Choose a Quad Cortex or Mini** in the Patchbay header. With several units
  connected, quit Cortex Control first. [Set up separate sessions](#multiple-quad-cortex-units)
  to control both at once.
- **[Copy the loaded preset over USB](#transfer-a-preset-directly-over-usb)** to an empty
  slot on a second unit from the terminal. No Cortex Cloud account is needed.
- **Read** the full live preset the way Cortex Control does on boot — every block,
  grid position, routing, splitters/mixers, and parameter (in real display units).
- **Build presets from natural language** — pick devices from the 651‑device
  catalog, lay out parallel/multiamp topologies with splitters + routing, set
  parameters, and save. (Reproduces complex multi-amp presets faithfully.)
- **Live control** — switch presets, scenes (A–H), performance modes, master volume.
- **Cortex Cloud** — sign in, search presets/captures and users, queue downloads,
  follow profiles, and edit, publish or delete your own captures.
- **Device presets** (CorOS 4.1) — list, recall and save a device's settings, so a
  dialled-in amp or drive can be reused in any rig instead of rebuilt.
- **Footswitch assignments** — bind blocks to stomp switches A–H (latching or
  momentary), including 4.1's secondary/dual assignments.
- **Two connection modes** — seize the device directly, or on macOS and Windows run
  **alongside a live Cortex Control** via a shared session (bridge mode).
- **Works across firmware** — CorOS 4.0, 4.1 and 4.2 are supported. The wire schema is
  chosen per connection from the device's version, and newer‑only tools say so
  rather than failing silently.

**[CorOS 4.2](docs/COROS-4.2.md)** adds 18 devices, MIDI controls and menu
shortcuts. For USB MIDI and command clips install `uv pip install -e '.[midi]'`
in the server environment. After updating to Quad Cortex Control, rebuild
the macOS bridge in Patchbay or run `./interceptor/build.sh`. With older
firmware, qc-mcp selects the previous catalog when you connect. See the
[protocol changes](PROTOCOL.md#what-42-changed-on-the-wire).

New in CorOS 4.1 — device presets, dual footswitch assignments, Global EQ / I/O
Settings presets, and 100 new devices: see **[docs/COROS-4.1.md](docs/COROS-4.1.md)**.

## Requirements

- **macOS** (IOKit HID via ctypes), **Windows** (setupapi + hid.dll via ctypes) or
  **Linux** (hidraw, direct mode only)
- A Quad Cortex on USB, and **Quad Cortex Control** (4.2) or **Cortex Control** (4.0 or 4.1) installed (not
  needed on Linux, where it doesn't exist)
- Python 3.10+ — *unless* you use the Patchbay launcher, which brings its own
  (see [docs/PACKAGING.md](docs/PACKAGING.md))

All three platforms support direct mode. For bridge mode, macOS connects
through the DYLD interposer and Windows opens a second, non‑exclusive
HID handle (Windows copies input reports to every handle, so no injection is
needed). Only the GUI verification harness is macOS‑specific. Verified on
Windows 10 22H2 x64 against a QC on CorOS 4.1.0: preset building and saving, the
full 8336‑capture directory stream, and concurrent operation with the app. See
**[docs/WINDOWS.md](docs/WINDOWS.md)** — including the one caveat, that two
independent writers can interleave multi‑report messages.

Linux runs **direct mode** over hidraw: every device tool works, but there is no
Cortex Control to run alongside. It needs one udev rule so the logged‑in user can
open the device. Tested on a Quad Cortex Mini (CorOS 4.1.0, Arch Linux): reading
state and the full directory, recalling presets, saving presets, switching modes.
See **[docs/LINUX.md](docs/LINUX.md)**.

## Install

```bash
git clone <your-repo-url> qc-mcp && cd qc-mcp
./install.sh
```

On Windows, use the PowerShell twin instead — same behaviour, no `[gui]` extra:

```powershell
git clone <your-repo-url> qc-mcp
cd qc-mcp
.\install.ps1
```

`install.sh` is idempotent and does everything: creates the venv, installs the
package (with the GUI verification extras), and registers `quad-cortex` with
Claude Code at **user scope** — the server is then available in *every* Claude
session, from any folder, without opening Claude in this repo. Re-run it after
moving the repo to re-register the new path. Use `./install.sh --local` if you
prefer the registration confined to this folder.

Two notes:
- The repo also ships a project-scope `.mcp.json`, so even without running
  `install.sh`, opening Claude Code inside the repo offers the server (it just
  expects `.venv` to exist — so run the installer once anyway).
- The repo's **skills and CLAUDE.md knowledge** (routing recipes, gotchas, CPU
  model) only load for sessions opened **inside the repo** — from other folders
  you get raw device control without that expertise.

Other MCP clients — point them at the venv binary:

```json
{ "mcpServers": { "quad-cortex": { "command": "/absolute/path/qc-mcp/.venv/bin/qc-mcp" } } }
```

(on Windows: `C:\path\to\qc-mcp\.venv\Scripts\qc-mcp.exe`)

Codex reads TOML rather than JSON — the same entry, in `~/.codex/config.toml`:

```toml
[mcp_servers.quad-cortex]
command = "/absolute/path/qc-mcp/.venv/bin/qc-mcp"
```

Patchbay writes all of these for you, Codex included; the per-client table is
in [app/README.md](app/README.md#connecting-an-ai-client).

## Cortex Cloud

[Search from the terminal](docs/CORTEX-CLOUD.md#terminal-search) or use
**Presets** and **Captures** in Patchbay to browse the library.

Cloud tools work over HTTPS without connecting the Quad Cortex. On macOS and
Windows, click **Sign in** in Patchbay or run `qc-mcp cloud login` for a hidden
password prompt. Linux supports terminal login with Secret Service. The encrypted
session is available to MCP clients **even with Patchbay closed**. Patchbay can
optionally save a password for [automatic sign-in](docs/CORTEX-CLOUD.md#sign-in).
Use `qc-mcp cloud status` and `qc-mcp cloud logout` to inspect or remove the session.

Use `cloud_search_presets`, `cloud_search_captures`, and `cloud_search_users` for
discovery; `cloud_get_profile` and `cloud_get_product` for details.
`cloud_home`, `cloud_feed`, and `cloud_people` read the website's Home, the users
you follow, and your friends.
`cloud_queue_download` adds a product to the account's download queue. After the
device synchronizes, refresh `search_directory` and use `switch_preset` or
`add_capture` to load it. Queue success alone does not verify a hardware download.

`cloud_my_captures`, `cloud_update_capture`, `cloud_publish_capture`, and
`cloud_delete_capture` manage your own captures; `cloud_my_presets`,
`cloud_publish_preset`, `cloud_my_irs`, and `cloud_upload_ir` your presets and IRs. See
[docs/CORTEX-CLOUD.md](docs/CORTEX-CLOUD.md) for examples, authentication,
profile following, and verification limits.

## Two ways to connect

For several units or a saved device selection, use **Direct**. To share one
unit with Cortex Control again, unplug the others and choose **Preferences →
Connection → Forget saved device** in Patchbay. Then reconnect in bridge mode.

**Direct (default).** The MCP seizes the QC's HID interface. Each unit can have
one direct owner at a time. **Quit Cortex Control first**, and disconnect the
MCP before reopening it.

**Bridge (simultaneous).** Run the MCP *alongside* a running Cortex Control, so
the app's UI stays in sync. On **Windows** this needs no setup at all — the MCP
opens its own shared handle (`docs/WINDOWS.md`). On **macOS** IOKit gives the
device to one owner, so it requires building an instrumented copy of Cortex
Control once (it injects a small logging/bridge dylib):

```bash
interceptor/build.sh          # one-time: build the instrumented app (re-signs a local copy)
interceptor/run-bridge.sh &   # launch it
# the MCP auto-detects the bridge and runs alongside the app
```

See [interceptor/](interceptor/) and PROTOCOL.md §11. The Windows twin,
[interceptor-win/](interceptor-win/), exists for traffic **capture** only (it
IAT-hooks the app's kernel32 calls); bridge mode there doesn't use it.

## One daemon, many clients

A stdio server is spawned per client, and the Quad Cortex only has one session
to give. The daemon holds it once and lends it out:

```bash
qc-mcp --daemon --socket ~/Library/Application\ Support/qc-mcp/daemon.sock
```

Clients then point at the same binary with `--attach`, and several can read and
edit the same live device at once:

```json
{ "mcpServers": { "quad-cortex": {
    "command": "/absolute/path/qc-mcp/.venv/bin/qc-mcp",
    "args": ["--attach"] } } }
```

`--mode auto|bridge|direct` chooses how the daemon opens the device (bridge when
the instrumented Cortex Control is up, direct otherwise). With one unit, plain
`qc-mcp` with no arguments keeps existing registrations working, though a client
registered that way opens the device for itself and will fail while a daemon
holds it, so re-register it with `--attach`.

Verified on real hardware on **both platforms**: two concurrent clients reading
the same live preset through one daemon, on macOS (unix socket) and on Windows
(loopback endpoint plus a `.port` file, since AF_UNIX is not dependable there).

On Windows, `--mode auto` was also verified **beside a running Cortex Control**:
the daemon selects the shared, non-exclusive handle, and both the app and two
attached MCP clients read the same device at once with the app unaffected.

**Patchbay**, the launcher in [app/](app/), does all of this from a window:
the preflight checks, the venv, the instrumented build, the client configs, and
starting and stopping the daemon.

## Multiple Quad Cortex units

Use the executable in your installation if `qc-mcp` is outside your PATH
(`.venv/bin/qc-mcp` on macOS/Linux or `.venv\Scripts\qc-mcp.exe` on Windows).

Run `qc-mcp --list-devices` or call `list_connected_devices()` in MCP to see the
connected units and their device IDs. With multiple units connected, quit Cortex
Control and call `connect(device_id="<id>")`. Subsequent tools target that unit.
To switch, call `disconnect()` and then `connect(device_id="<other-id>")`. Use
`device_info()` to verify the selected unit.

Try asking your MCP client, “List the connected Quad Cortex units. Connect
to the Mini, confirm its identity and show its current preset without changing
anything.” If two units have the same model, specify the ID. `find_devices`
searches the gear catalog. Use `list_connected_devices` for physical hardware.

For simultaneous control, register two MCP servers with distinct names and
`--device <id>` in each server's arguments. To share either unit with multiple
clients, run one daemon per unit on separate sockets and attach clients to the
corresponding socket:

~~~bash
qc-mcp --daemon --device "$FIRST_ID" --socket /tmp/qc-first.sock
qc-mcp --daemon --device "$SECOND_ID" --socket /tmp/qc-second.sock
# MCP server arguments for the second unit:
qc-mcp --attach --device "$SECOND_ID" --socket /tmp/qc-second.sock
~~~

The paths above are suitable for macOS and Linux. On Windows, use separate
socket paths in a writable directory. Device IDs based on USB attachment may
change after replugging. List the units again if an ID becomes unavailable.
In Patchbay, use the device menu in the header to choose a connected unit.
Switching devices reconnects a session started by Patchbay to the new target.
Choose Preferences → Connection → **Forget saved device** to let Patchbay use
the only connected Quad Cortex automatically with your usual connection mode.
If you connect a second unit, choose one in the header.
USB audio capture and leveling require a single connected unit.

### Transfer a preset directly over USB

Select the preset to copy on the source unit. Both units must use the
same CorOS protocol generation. Referenced Neural Captures and IRs must already
be present on the destination.

1. Run `qc-mcp --list-devices`. Set `FIRST_ID` to the source ID and `SECOND_ID`
   to the receiving ID. Check both again if you reconnect a cable.
2. On the receiver, save pending edits and select a different preset from the
   target slot. Check the user setlist for an empty position and a unique name.
   You can use `list_empty_slots` on the receiver before disconnecting MCP.
3. Quit Cortex Control and release both units from Patchbay, standalone MCP
   sessions and daemons. Replace the IDs, path, position and name in the shell
   example below. Leave both units alone until verification finishes.

~~~bash
FIRST_ID='source ID from --list-devices'
SECOND_ID='receiver ID from --list-devices'
qc-mcp transfer-preset --source "$FIRST_ID" --destination "$SECOND_ID" \
  --destination-setlist '/media/p4/Presets/My Presets' \
  --destination-position 20 --name 'My preset copy'
~~~

Positions run from 0 to 255. Position 20 is the 21st slot. The receiver must
have no unsaved edits. Omit `--name` to use the source name. The
command stages the full preset, saves it, and reloads the destination from its
setlist to verify the copy. It restores the destination's previous selection
after verification.

**Check the result.** `"verified": true` means the saved copy was reloaded and
compared with the source. If `restore_warning` appears, reselect the previous
preset manually. The copy has already been verified.

**If interrupted**, reconnect to the receiver and inspect the target slot
before retrying. A save may have completed even if verification stopped. If
occupied, recall the copy and compare it with the source. If empty, check for
unsaved edits and confirm both IDs before running the command again.

## MCP tools

Use `qc-mcp transfer-preset --help` for the separate USB copy command.
See [Cortex Cloud](docs/CORTEX-CLOUD.md) for account permissions and examples.

| tool | type | description |
|------|------|-------------|
| `get_current_preset` | read | full preset: blocks, positions, routing, params (display units) |
| `list_connected_devices` | read | connected physical Quad Cortex units and their device IDs |
| `get_preset_midi_out` | read | preset-load, footswitch and expression MIDI Out slots |
| `set_preset_midi_out_value` | write | edit and verify an existing slot value on 4.2 or Mini 4.1.1 |
| `set_preset_midi_out` | write | create, replace or clear a 4.2 load, footswitch or EXP slot |
| `get_io_settings` | read | hardware inputs/outputs, headphones, USB and 4.2 MIDI settings |
| `get_midi_settings` / `set_midi_settings` | read / write | inspect and selectively change global MIDI IN, OUT, USB, clock and Thru on 4.2 |
| `midi_guide` | offline | [DAW setup](docs/COROS-4.2.md#daw-integration), full 4.2 CC map, clock, preset MIDI Out and troubleshooting for QC and Mini |
| `midi_preset_address` | offline | convert a preset slot and setlist to bank, sub-bank and program in MIDI and one-based DAW notation |
| `midi_daw_check` | read | check USB MIDI ports, channel, Thru, clock direction and incoming tempo on 4.2 |
| `midi_control` | preview / write | previous, next, Looper X editor, row gates, blocks, mute and solo |
| `send_midi_cc` / `send_midi_pc` | write | USB Control Change and Program Change with optional bank selection |
| `midi_clip` | preview / write | inspect or play a MIDI command clip supplied as base64 |
| `main_menu` | navigate / write | inspect categories, pin and remove shortcuts, remember the last category |
| `output_meter` | read | live peak meters, over-full-scale indicators and estimated limiter reduction |
| `block_meter` | read | [gain reduction](docs/METERS.md) by grid block over a sample window |
| `predict_preset_resources` | offline | [estimate DSP budgets](docs/CPU.md) for a build spec or reuse the current preset’s decoded core assignments and estimate gate/EQ inhibition on 4.2 |
| `audio_devices` | read | CoreAudio devices, flagging the Quad Cortex |
| `sample_arm` / `sample_status` / `sample_stop` / `sample_discard` | **audio** | looper‑style reference‑riff recorder |
| `measure_loudness` | **audio** | LUFS / true peak / RMS (+ optional Zwicker) of the live output |
| `measure_preset` | **audio** | play the riff into the current preset and measure |
| `suggest_levels` | **audio** | report‑only table of per‑preset corrections in dB |
| `level_preset` / `level_scenes` / `level_setlist` | **audio** | close the loop: measure → trim → verify |
| `find_devices` | read | search the catalog by name / emulated gear / category |
| `device_parameters` | read | parameter indices, units, ranges, flags and named choices for a device hash |
| `build_preset` | **write** | build a whole preset from a spec (chains, routing, splitters, blocks, params) |
| `add_block` / `remove_block` | **write** | place / delete a block at (row, col) |
| `move_block` | **write** | move a block to an empty cell with native GridMove and verify its scene state |
| `set_splitter_balance` | **write** | set the A/B distribution of an existing Balance splitter |
| `set_lane_output_scenes` | **write** | assign and verify final lane Volume in dB per scene without a Gain block |
| `set_parameter` | **write** | check the target and read back the stored value. Pass the block's `model_hash` as `device_hash` for display units, or `device_hash=0` for wire values |
| `clear_grid` | **write** | reset the grid to a clean single chain |
| `switch_preset` / `switch_scene` / `switch_mode` | **write** | navigate presets, scenes A–H, modes |
| `list_device_presets` / `load_device_preset` | read / **write** | a device's saved settings (CorOS 4.1+), recalled onto a block |
| `save_device_preset` / `delete_device_preset` | **write** | store a block's current knobs as a reusable user device preset |
| `assign_stomp` / `unassign_stomp` | **write** | bind a block to a footswitch (A–H), latching or momentary |
| `list_settings_presets` / `load_settings_preset` | read / **write** | Global EQ and I/O Settings presets (CorOS 4.1+) |
| `set_global_eq` | **write** | write Global EQ parameters back — the exact undo for a preset load |
| `set_io_port` | **write** | hardware input/output level, impedance, type, ground lift, mute |
| `get_tempo` | read | live tempo, source and external MIDI-clock BPM and out-of-range flag |
| `set_tempo` | write | preview a tempo change (40–240 BPM), then use `confirm=True` to apply and check it. Global mode affects all presets. |
| `connect` / `disconnect` | session | open or release a connection to a unit |
| `device_info` / `cpu_load` | read | identify the unit, read four DSP cores and check gate / Global EQ inhibition |
| `directory_summary` / `search_directory` | read | count or find presets, captures and IRs on the selected unit |
| `list_favorites` / `current_preset_position` | read | inspect favorites or recents and the active setlist position |
| `list_empty_slots` / `recall_preset` | read / **write** | find free slots or load a setlist position |
| `save_preset` / `save_preset_as` | **write** | save the working preset. Names must be unique across slots in the setlist, ignoring case |
| `compare_presets` | **audio** | compare level and tone against a reference |
| `get_mode` / `set_mode_cycle` | read / **write** | inspect performance mode or choose the modes to cycle through |
| `set_master_volume` | **write** | change the hardware master volume |
| `add_capture` / `add_ir` | **write** | place a capture or IR from the unit’s directory |
| `add_split` / `set_mixer` | **write** | set split and merge points or adjust the merge mixer |
| `set_lane_routing` / `set_lane_output` | **write** | route a lane or adjust its output level and pan |
| `set_input_gate` | **write** | enable or bypass a lane’s input gate and verify noise reduction (0–100%) on the active scene |
| `set_preset_meta` / `set_parameter_scenes` | **write** | edit preset metadata or assign parameter values across scenes A–H |
| `set_semitones` / `assign_expression` / `set_block_bypass` | **write** | change pitch, map a pedal or bypass a block |
| `cloud_login` / `cloud_status` / `cloud_logout` | account | manage the session. Use Patchbay or the terminal to enter credentials privately |
| `cloud_search_presets` / `cloud_search_captures` / `cloud_get_product` | read | search content and inspect an item by ID |
| `cloud_search_users` / `cloud_get_profile` / `cloud_my_captures` | read | find creators, inspect a profile or list your captures |
| `cloud_home` / `cloud_feed` / `cloud_people` | read | the website's Home, the latest from users you follow, friends and followers |
| `cloud_my_presets` / `cloud_my_irs` | read | list your own presets and impulse responses, private ones included |
| `cloud_publish_preset` / `cloud_upload_ir` | **write** | make your own preset public or private, or upload a .wav IR |
| `cloud_queue_download` / `cloud_follow_user` | **write** | queue content for the account or follow/unfollow a creator |
| `cloud_update_capture` / `cloud_publish_capture` / `cloud_delete_capture` | **write** | edit, publish, unpublish or permanently delete your own capture |

For Parametric-8 band gain, `display_value=9` with `device_hash=4000` sends
the same wire value (`0.875`) as `display_value=0.875` with `device_hash=0`.
`get_current_preset` uses the block's model to convert the stored value, so
both writes read back as +9 dB. A wire Q value of `0.25` reads back as `1.082`.

The Python API (`qc_mcp.transport.QuadCortex`, `qc_mcp.preset.PresetBuilder`) exposes
lower‑level building blocks (splitters, per‑lane params, routing, etc.).

### Preset MIDI Out

`get_preset_midi_out` reads the working preset and returns raw slot fields in
order. Sources 0–7 are footswitch groups and sources 8 and 9 are EXP 1 and EXP 2
on the Quad Cortex Mini. In write requests, source -1 selects the preset-load
group and slots are numbered from 0 to 11.

`set_preset_midi_out_value` takes the preset name, `preset_position`, source, slot, the five raw
fields from the previous read as `expected`, and the new `value`. Set
`confirm=true` to apply the edit. The write updates the working preset and
verifies both MIDI lists by reading them back. Use the existing save tool
separately to persist changes.

| Wire type | Message | Field changed by the tool |
|-----------|---------|---------------------------|
| 1 | CC Absolute | Value, or maximum for an expression pedal |
| 2 | CC Toggle | Maximum |
| 3 | PC | Program number |
| 11 | CC Relative (4.2) | Assign the encoder CC with `set_preset_midi_out` |

Verified on a Quad Cortex Mini running CorOS 4.1.1 over a direct USB-HID
session. The hardware tests changed and restored a footswitch CC, a CC
Toggle, a preset-load CC and PC, and the maximum for both expression pedals.
USB MIDI was observed for preset load, footswitch CC and CC Toggle, and
EXP 1. Saving and reloading the test preset preserved all six assignments.

## Example: build a preset from a prompt

> "Make a clean Vox‑style tone for The Shadows — AC15 Top Boost, a tape echo around
> 220 ms with a few repeats, and a touch of spring reverb."

The model uses `find_devices` to pick the amp/cab/delay/reverb, then `build_preset`
to lay out `Comp → AC15 → cab → Tape Echo (220 ms) → Spring` with the right params.

## How it works (short version)

Cortex Control talks to the QC over USB‑HID using protobuf messages wrapped in
chunked 128‑byte reports. This project:

- speaks the HID framing directly — IOKit on macOS (`src/qc_mcp/iohid.py`),
  setupapi/hid.dll on Windows (`src/qc_mcp/winhid.py`), hidraw on Linux
  (`src/qc_mcp/linuxhid.py`), picked by
  `src/qc_mcp/backend.py`,
- encodes/decodes the message layer incl. gzip, and negotiates the wire schema
  against the device's CorOS version (`src/qc_mcp/protocol.py`),
- maintains the session + heartbeat the QC needs to stream state
  (`src/qc_mcp/transport.py`),
- resolves every block to its real gear + parameters, with a calibrated value taper
  (`src/qc_mcp/catalog.py`),
- models/builds whole presets (`src/qc_mcp/preset.py`),
- exposes it all as MCP tools (`src/qc_mcp/server.py`).

## Status

Working: reading, live control, and **accurate preset building** (topology, routing,
splitters/mixers, and parameters in real units). See [PLAN.md](PLAN.md). Measured loudness + automatic leveling: [docs/LEVELING.md](docs/LEVELING.md), [docs/METERS.md](docs/METERS.md).
Also working: per‑scene parameter/bypass values, footswitch (stomp) assignments,
and device presets. Not yet reversed: `RemoteControl`(72), the 4.1 command for
driving the QC's own screen.

## Layout

```
src/qc_mcp/   protocol.py transport.py catalog.py preset.py server.py
              backend.py    picks the HID backend for the OS
              iohid.py      macOS  (IOKit)      winhid.py  Windows (hid.dll)
              linuxhid.py   Linux  (hidraw)
              bridge.py     share Cortex Control's session (macOS)
              descriptors/  one protobuf schema per CorOS generation
proto/        recovered Preset.proto, ProductionAutomation.proto, ModelRepo.xml
tools/        reverse-engineering utilities; win_hid_check.py diagnoses Windows
interceptor/     DYLD interposer: capture + bridge mode  (macOS)
interceptor-win/ IAT-hooking DLL + injector: capture     (Windows)
PROTOCOL.md   full protocol writeup   PLAN.md   preset-building plan
docs/         COROS-4.1.md  DIRECTORY.md  CPU.md  WINDOWS.md  LINUX.md
udev/         70-quad-cortex.rules  (Linux device access)
```

## DISCLAIMER

This is unofficial software that controls audio hardware over a reverse‑engineered
protocol. It can change and overwrite presets on your device. **Use at your own
risk**; there is no warranty (see LICENSE). Not affiliated with or endorsed by
Neural DSP. Device/model names belong to their respective owners; the emulated‑gear
catalog is Neural DSP's public device list: https://neuraldsp.com/device-list

Please don't commit capture logs (`interceptor/*.log`, `interceptor/msgs/`) — they
can contain your session id and cloud auth token. They are gitignored by default.
