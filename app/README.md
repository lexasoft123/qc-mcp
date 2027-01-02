# Patchbay

**中文用户：**[简体中文上手指南 → README.zh-CN.md](README.zh-CN.md)

Ask Claude for a tone and it builds it on your Quad Cortex. Patchbay is the
launcher that makes that true: it installs [qc-mcp](../README.md), registers the
server with your MCP clients, runs the daemon that owns the device, and can share a unit with
Cortex Control in bridge mode — so nobody has to remember `install.sh`,
`interceptor/build.sh` and `run-bridge.sh` in the right order.

![Patchbay connected — the signal path from Claude through Patchbay to a Quad Cortex, all three hops lit, sharing Cortex Control's live session over the bridge](../docs/patchbay/home.png)

Electron + React + TypeScript, built on
[@singz/ui](https://github.com/lexasoft123/singz-ui) — the night-studio design
language, in amber. Every colour is a `--sz-*` token and every control is a kit
component, so the class names (`pill`, `dot`, `mode-seg`, `modal-card`) are the
same contract SingZ uses.

**A fresh machine needs nothing pre-installed.** Not even Python: Patchbay
ships `uv`, which fetches CPython 3.12 x64 on Windows or 3.15 on macOS and builds the environment in
about eight seconds. That gap is the whole reason — macOS's `/usr/bin/python3`
is 3.9.6, under the 3.10 the package needs, and Windows has none at all.

## First connection

1. Plug in one Quad Cortex or Mini over USB. Open **Home** and click **Set up
   and connect** or **Connect**. Use **Setup** to inspect or rerun a failed check.
2. Register your [AI client](#connecting-an-ai-client) and restart it if needed.
3. Ask “Which Quad Cortex am I connected to? Show its current preset and scene.”
   Check the answer against the unit before asking for edits.

### Which unit will receive my edits?

With one unit and no saved choice, Patchbay uses that unit automatically.
For multiple units, quit Cortex Control and open **Devices** (or the current
model name) in the header. Check the model icon and serial number if shown.
Pick a unit, then click **Connect** if disconnected. A checkmark marks the
selection. Ask your client to run `device_info()` if the models look alike.

- **Switch units** in the same menu. Patchbay reconnects a session it started.
  Clients sharing that session follow the switch. Finish active operations
  first and disconnect an externally started daemon before switching.
- **Reconnect** the saved unit or choose another if it is missing. Patchbay
  remembers your choice and uses direct USB even if you normally use bridge.
  Some IDs can change when a cable moves.
- **Use Cortex Control again** by leaving just one unit connected, opening
  **Preferences → Connection → Forget saved device**, then reconnecting in
  bridge mode. This clears the saved choice and leaves presets untouched.
- **Return to a unit** to see its own saved Bench list. Save pending preset edits before switching.
- **Record or level** with only one QC plugged in. The header selects the
  control connection and cannot select a USB audio stream.
- **Copy a preset to another unit** with the [USB transfer command](../README.md#transfer-a-preset-directly-over-usb).
  Disconnect Patchbay first. The command copies the loaded preset to an empty
  slot and verifies the saved copy. Switching devices alone copies nothing.

### Cortex Cloud

Open **Presets** to browse the QC’s Downloads. Select **Cloud** to browse
online presets or open **Captures** to search Neural Captures without USB.
Use **Sign in** or **Account** in the top bar to manage Cortex Cloud access.
Use ⌘1 through ⌘9 on macOS, or Ctrl+1 through Ctrl+9 on Windows, to switch
between Home, Presets, Captures, Leveling, Phasing, MIDI, Console, Setup and Logs.
Ask your AI client to inspect a product or queue a download for your account.
Choosing a unit in the header does not send queued content to it.
See [Cloud account and capture management](../docs/CORTEX-CLOUD.md) and
the [MCP tool list](../README.md#mcp-tools).

## What it does

- **One button** — Home shows the signal path, Claude → Patchbay → Quad Cortex,
  with each hop lit only when it is really live. **Connect** runs whatever is
  missing for the selected mode and starts the daemon. Press it again to disconnect.
- **Bridge mode** — on macOS a DYLD interposer
  rides Cortex Control's own HID session, so the app and Claude both talk to the
  Quad Cortex at once. On Windows the daemon opens a second, non-exclusive
  handle beside the app. Either way you keep using Cortex Control while Claude
  edits presets.
- **One daemon, every client** — the daemon owns the device and fans
  device→host reports out to every attached MCP client, each with a disjoint
  `request_id` range so two can never mistake each other's replies. Claude Code,
  Claude Desktop, Cursor, VS Code, Zed and Codex can all be attached at the
  same time — see [Connecting an AI client](#connecting-an-ai-client).
- **Speaks your language** — English and Simplified Chinese, following the
  system language on first launch; Preferences has the switcher. Everything
  switches at once: the views, the checklist, the progress lines, the update
  messages. See [Language](#language).
- **Setup that actually checks** — seven probes on macOS, five on Windows, each
  one a real measurement rather than a stored flag, with a fix for the ones
  Patchbay can perform. It never asks for your password.
- **Live device messages** — Logs groups HID reports by command and lets you
  filter sent messages, replies and errors.
- **Your installed Cortex Control is never touched.** The instrumented build is
  a *local copy*, re-signed ad-hoc with the app's own entitlements carried over.

### Phasing

Use **Phasing** to check whether parallel amps cancel in the mix. Open it
with **⌘5** on macOS or **Ctrl+5** on Windows. On your first visit, a guided
demo highlights each control using a **Squid Vs Vixen** measurement. It works
offline and plays no audio. Click **Guide** to replay it.

1. Connect one Quad Cortex over USB. Try **Squid Vs Vixen**, scene **H**,
   or use a preset with two parallel amp and cab paths from Input 1.
   Keep Send 1 and row 4, column 8 free. Turn down your monitors.
2. Choose a **Source**, record with **Rec** or add a WAV with **＋**.
   Preview it dry or through your preset. Click **Measure phase** and leave
   the preset and scene untouched until the dials appear.
3. If there’s room, **Test & apply** compares Phase Doctor settings through
   the final stereo mix. Listen to **Before** and **After**. A setting that
   passes stays on the device unsaved and affects all scenes.
4. To remove the change, click **Undo changes** before editing the grid or
   closing the comparison. **Finish comparison** closes the results and
   gives up Undo. Phasing never saves the preset.

[Read the illustrated Phasing guide](../docs/PHASING.md) for grid requirements,
spectrum controls, stereo thresholds and troubleshooting.

### MIDI setup and help

Open **MIDI** with ⌘6 on macOS or Ctrl+6 on Windows. The DAW guide covers
REAPER, Ableton Live and Logic Pro. The preset calculator and searchable
CorOS 4.2 CC reference also work offline. Select Mini for four-slot banks.
Copying events does not transmit MIDI.

On a connected 4.2 unit, check both USB ports and refresh during playback
to read incoming BPM. Edit the global MIDI settings, choose **Review changes**,
then **Apply to device**. Patchbay verifies the changes. They persist without
saving a preset. If another client changes the settings, refresh and review
the new values first. Port detection requires the Python MIDI extra, which
Setup installs and verifies on Windows. On macOS hardware settings remain available if RtMidi cannot build.

### Live MIDI monitor

Open **MIDI → Live monitor**. On macOS, use **Install QC monitor driver**
under DAW routing once, then sign out and back in. With one hardware QC
connected, look for **Mac → QC ✓**. Keep the DAW's hardware output on
**Quad Cortex**. The driver reports sends to that destination from all apps,
including Patchbay. CoreMIDI does not identify the sending app. **In · QC**
shows messages coming back from the device. Nothing is automatically forwarded.

The per-user driver is `~/Library/Audio/MIDI Drivers/PatchbayQC.plugin`.
Stopping the monitor disables capture. A watchdog also disables capture if
Patchbay exits unexpectedly. To uninstall, quit Patchbay, remove just this
plugin and sign out and back in. Restart the monitor after changing devices.

For manual routing, macOS creates virtual ports while the monitor runs.
On supported Windows 11 systems, Patchbay creates **Patchbay In** and
**Patchbay Out** using Windows MIDI Services. Open the monitor before the DAW.
Leave the **Link** endpoints for Patchbay. Pairs last until the service restarts.
On Windows 10, create named loopbacks with those public names first. See the
[Windows instructions](../docs/WINDOWS.md#patchbay-midi).

To monitor **REAPER → Quad Cortex** directly on Windows, install
[USBPcap](https://github.com/desowin/usbpcap/releases), restart Windows and
connect one QC. Select **Capture QC over USB** and approve the Windows prompt.
Wait for **PC → QC ✓**. Keep REAPER’s hardware output set to **Quad Cortex**.
All apps sending to the device appear together. The driver reads USB transfers
for that device. Patchbay parses only its MIDI endpoints in memory. It never
saves a USB trace. Stop the monitor to end capture. See the
[Windows instructions](../docs/WINDOWS.md#patchbay-midi) for troubleshooting.

- Send a copy of your DAW track to **Patchbay In** to inspect its messages.
- To test the other direction, arm a separate track with **Patchbay Out** as
  its input, enable monitoring and leave the hardware output unassigned.
  Choose channel 1–16 and send a CC or program change (values 0–127).
- **Scene** sends CC 43 directly to a connected 4.2 QC. It changes the live
  scene without saving. Select the original scene again to return.

Freeze holds the display while capture continues. Clear resets the 500-event
history. Enable **Show clock** to capture clock and active sensing.

### Footswitches and QC activity

On a connected 4.2 unit, **QC activity** samples the active scene and block
bypass state. Rows without MIDI bytes show state changes. Rapid changes
between reads, repeat presses with no state change and secondary functions
may not appear. A block label identifies its current binding, not what
triggered the change. A scene change is logged once.

Open **MIDI → Footswitches** to check the current mode, USB MIDI status and
assignments. Choose A–H and a slot (1–12), then select CC Absolute, CC Toggle,
CC Relative or Program Change. CC Relative uses encoder turns. Blank program
or bank fields mean off. **Apply to working preset** verifies the current
device session, preset and original slot before writing and checks the result.
To remove a message, select **None → Clear this slot**. Patchbay never saves
these edits. Save on the QC only if you want to keep them.

### Leveling — balance a setlist without walking the rig

Open **Leveling** to audition the built-in riffs through the computer’s default
output. In a live session, choose **Preview riffs** to listen, then select a
**Source** to measure. Each part comes in a **Strat** (take 2) and a **Les Paul**
version. Choose **Chords** for open strums, **Chug** for palm mutes,
**Dynamics** for soft and hard power chords or **Lead** for single notes.
Each clip retains its original bridge-pickup level at 0 dB input gain. Use the
same clip across scenes. The five synthetic riffs are still available.

**Reference riff** in **Leveling** and **Presets** shares up to eight saved
recordings on this computer. Press **Space** to arm, play, then press **Space**
again or let silence end the recording. Select a saved take under **Source**
to use it for playback and measurements. The pencil renames it and the trash
can asks for confirmation before deleting it from both views. New recordings
leave the original Leveling reference under **Your take** intact.

The **IN 1 gain** knob sets the recording target and starts at 0 dB. The QC
readout shows the last known hardware level. Double-click the knob to reset
the target. If the two values differ, **Rec** lets you keep the current gain
or temporarily change Input 1. This affects all presets while recording.
Stopping or cancelling restores the previous trim unless you changed it on
the device. Check the trim manually if the QC disconnects. Input 2 stays as
configured. The knob has no effect on existing recordings or reamp levels.

Select **Add DI WAVs** to compare up to eight local mono
or stereo recordings (24 MiB and 60 seconds each). The player keeps each
take at its original relative level and has a separate listening volume.
Closing the player clears the list of added files. Previewing a file leaves
the leveling reference and QC settings untouched.

Park the presets you want to balance on one strip. Patchbay loads them on the
device one at a time, so the arrow keys A/B them without touching the hardware,
and it remembers the scene each preset was left on.

The knob moves the **lane output** block — the level stored *in the preset*, so a
save makes the balance permanent. A preset with several output lanes moves as a
unit and keeps their relative balance; an internal merge bus is listed but left
alone, since trimming it as well would apply the same change twice. Each lane
also has its own ±0.5 dB trim.

The meters are the device's own `IOMeter` stream, converted from the linear
amplitude the QC sends onto the -40…+12 dB scale Cortex Control uses, with a
per-preset peak hold so you can compare a column you are not standing on.
Levels are written as you turn and read back afterwards, so the number on screen
is the device's, never an optimistic guess.

`⌘S` saves; **Auto-save** writes every change straight into the preset file (off
by default — this edits real presets).

### Console — every module, measured

![The Console view: the connected Quad Cortex, which MCP clients hold the server entry, and the running daemon with its mode, socket, session and live reports-per-second](../docs/patchbay/console.png)

Three independent modules: which client configs hold the server entry, the
daemon (mode, pid, socket, measured reports/s), and Cortex Control. The mode
selector switches auto / bridge / direct on a running daemon.

### Setup — seven real probes

![The Setup view with all seven checks green: bundled Python, the virtual environment, command line tools, Cortex Control 4.1.0, the instrumented copy, client registration and the Quad Cortex on USB](../docs/patchbay/setup.png)

### Logs — device messages

On macOS, each launch of the instrumented Cortex Control starts a session.
In **Preferences → Diagnostics → Sessions to keep**, choose 1, 3 (default), 5
or 10, including the current session. The next launch with logging enabled
removes older sessions beyond that count.

Logs shows the newest messages first. **Sent** identifies **MCP**, **Patchbay**
and **Cortex Control** commands. Incoming messages show **Quad Cortex**.
The bridge records full injected reports for decoding. Older injections
without a source show **Bridge**, and header-only records have no payload to decode.
**Reveal in Finder** opens the folder
with the raw reports. The active file, `hid_log.txt`, rolls over to
`hid_log.txt.1` at 8 MiB, keeping up to 16 MiB for the session. At the next
launch those parts become one archive, `hid_log.txt.session-1`. Higher
numbers are older. A legacy oversized file contributes its last 8 MiB.
**Clear all logs** clears the current session and removes the archives.
Review raw logs before sharing them, as they can contain account and preset data.

![The Logs view streaming HID reports with timestamps, direction, byte counts and hex, with failed writes highlighted](../docs/patchbay/logs.png)

## Connecting an AI client

Patchbay registers `quad-cortex` with every client it finds on the machine
the first time setup runs, and **Console → Manage clients…** is where you
change that later. Every entry is the same three words — the `qc-mcp` binary,
`--attach`, and the daemon's socket — written into each client's own file, and
the sheet shows what each client does with it once you press **Apply**.

| client | config file | written how | then |
|---|---|---|---|
| Claude Code | `~/.claude.json` | `claude mcp add --scope user` when the CLI is on PATH, else a JSON merge | new sessions see it; `claude mcp list` confirms |
| Claude Desktop | `~/Library/Application Support/Claude/claude_desktop_config.json` · `%APPDATA%\Claude\…` | JSON merge under `mcpServers` | quit and reopen the app; it reads the file at launch |
| Cursor | `~/.cursor/mcp.json` | JSON merge under `mcpServers` | Settings → MCP lists it; switch it on if it is off |
| VS Code | `~/Library/Application Support/Code/User/mcp.json` · `%APPDATA%\Code\User\…` | JSON merge under `servers` | **MCP: List Servers** from the Command Palette, and start it |
| Zed | `~/.config/zed/settings.json` · `%APPDATA%\Zed\…` | JSON merge under `context_servers` | restart Zed; the Agent panel's settings list it |
| Codex | `~/.codex/config.toml` | its own `[mcp_servers.quad-cortex]` table, the rest of the file untouched | new sessions see it; `codex mcp list` confirms |

A client that is not on this list gets the same entry by hand. JSON clients:

```json
{ "mcpServers": { "quad-cortex": {
    "command": "/absolute/path/to/.venv/bin/qc-mcp",
    "args": ["--attach", "--socket", "/absolute/path/to/daemon.sock"] } } }
```

and the TOML twin for Codex (or anything else that reads TOML):

```toml
[mcp_servers.quad-cortex]
command = "/absolute/path/to/.venv/bin/qc-mcp"
args = ["--attach", "--socket", "/absolute/path/to/daemon.sock"]
```

The real paths are in the sheet, filled in for your machine — Preferences →
Locations shows where the repo is, and the socket lives under
`~/Library/Application Support/qc-mcp/` on macOS and `%LOCALAPPDATA%\qc-mcp\`
on Windows. `--attach` is what makes several clients share one device: an
entry without it (the shape `install.sh` used to write) opens the device for
itself and fails while the daemon holds it, which is what the amber
**opens the device itself** in Console means. **Re-point** rewrites it.

## Language

Patchbay follows the system language: a Mac or PC set to Simplified Chinese
gets a Chinese Patchbay on first launch, nothing to find first. Preferences
has the switcher — the first group in the dialog, on purpose — with a
*System* entry that says which language it currently resolves to, and each
language listed by its own name.

Both processes translate: the renderer for the views, and the main process
for what it originates — the Setup checklist, the progress lines during an
install, the daemon's errors — so a toast reads in the same language as the
button that caused it. The dictionaries live in
[`src/shared/i18n/`](src/shared/i18n/), typed against English, so a string
missing from a translation is a compile error rather than an English line on a
Chinese screen. `npm test` checks the placeholders and markup match too.

Traditional Chinese (`zh-TW`, `zh-HK`) is deliberately not mapped onto the
Simplified translation: it is one click away in the switcher, but nobody is
handed it.

The choice is stored in `prefs.json` and survives a restart. The default is
`system`, resolved when Patchbay starts — change the machine's language and
Patchbay follows it the next time it opens. To see the other language on a
machine set to English:

```bash
PATCHBAY_FAKE_LANGUAGES=zh-Hans-CN,en-US npm run dev
```

That stands in for the machine's own list, the way `PATCHBAY_FAKE_VERSION`
stands in for the running version.

## Install

Download the installer for your platform from
[Releases](https://github.com/lexasoft123/qc-mcp/releases) — `.dmg` on macOS 13 or later
(Apple silicon and Intel), `.exe` on Windows.

The macOS `.dmg` is signed with a Developer ID certificate and notarized by
Apple, so it opens by double-clicking with no warning and no right-click
dance. Windows is **not** signed yet, so the `.exe` still needs
**More info** → **Run anyway** past SmartScreen.

Then press **Connect**. First run takes a couple of minutes, mostly building the
instrumented copy; after that it is a few seconds.

## What is real

Everything the main process reports is measured, not mocked:

| check | how |
|---|---|
| Python | the bundled `uv --version`, or a system `python3` / `py -3.12`, parsed and version-gated |
| venv | the entry point and Python exist, and device discovery and Cloud dependencies load |
| clang | `clang --version` (macOS only) |
| Cortex Control | `Info.plist` via `defaults read`, or the exe's `ProductVersion` |
| instrumented copy | `codesign -dvvv` flags **and** the entitlements — both, because injection needs the hardened runtime off *and* library validation disabled |
| registration | each client's own config file is read for the `quad-cortex` key — JSON, or Codex's `[mcp_servers.quad-cortex]` table |
| device | Backend `list_devices()` for USB identities, with `ioreg` or `Get-PnpDevice` for basic presence checks |
| reports/s | counted from the interposer's own millisecond stamps in the last 2 s |

Installs are real too: `uv venv` + `uv pip install -e .` (or `python -m venv` +
`pip` when there is no bundled uv), `interceptor/build.sh` streamed line by
line, `claude mcp add` when the CLI is present (and a careful JSON merge into
the other clients when it is not — the server entry is the only key Patchbay
ever touches).

What ships in the installer and what gets built on your machine, and why:
**[docs/PACKAGING.md](../docs/PACKAGING.md)**.

## The daemon

`qc-mcp` grew a daemon so this launcher's model is real: **one process owns the
device, every client shares it.**

```
qc-mcp --list-devices                  list physical USB units
qc-mcp [--device ID]                   standalone stdio MCP server
qc-mcp --daemon --socket PATH [--mode auto|bridge|direct] [--device ID]
qc-mcp --attach --socket PATH [--device ID]
qc-mcp transfer-preset --help          standalone USB copy
qc-mcp cloud status                    check the account session
```

The split sits as low as it can: the daemon moves *HID reports*, and framing,
gzip, protobuf, the catalog and the preset model still run inside each client.
Device→host reports are broadcast to every attached client — the same fan-out
the interposer's FIFO already does — and each client is handed a disjoint
request_id range at hello so two of them can never mistake each other's replies
for their own.

Patchbay spawns it, waits for the endpoint to actually accept a connection (a
socket file outlives a crashed daemon, so existence alone lies), and reports the
real stderr if it refuses to start.

**Bridge startup on macOS.** Start the instrumented Cortex Control before
starting a daemon in auto mode. Patchbay waits for both FIFOs and the process
when launching the bridge. With a saved USB selection it uses direct mode.

## Platform differences

They are not cosmetic, and they are not a runtime toggle — the main process
reports its own platform and the UI follows.

|  | macOS | Windows |
|---|---|---|
| sharing the device | DYLD interposer in a re-signed copy of Cortex Control | a second, non-exclusive HID handle |
| setup checks | 7 | 5 — no compiler, no instrumented copy |
| Cortex Control module | maintained (build, verify, rebuild on drift) | observed; the daemon works with the app closed |
| endpoint | unix socket | loopback port + a `.port` file |
| backdrop blur | yes | **no** — a Windows iGPU pays a full-window re-raster per blurred surface, which is why the kit's own `chrome.css` already drops it from the scrim |
| updates | checked, then you are handed the release page | downloaded in the background, installed on quit |

Both paths are exercised on real hardware: the daemon, its tests and two
concurrent attached clients have been run against a Quad Cortex on macOS and on
Windows 10, and the device probe, the loopback endpoint and the `.port` file are
verified there rather than inferred.

Windows **shared mode** is verified too — with Cortex Control running, the
daemon picks the second non-exclusive handle and serves attached clients while
the app keeps its own session. That is the case the "independent writers"
caution in the Console describes.

## Develop

```bash
# The build renders the five offline previews using the repo venv or system Python.
python3 -m pip install numpy soundfile  # use python on Windows or activate the repo venv
npm ci          # use Node.js 24 as in CI
npm run dev     # fetches Electron on first launch, then starts the app with HMR
npm run build   # typecheck + bundle into out/
npm test        # unit tests and backend interface checks
npm run test:e2e # macOS, with ../.venv set up with the audio and MIDI extras
npm run icons   # redraw build/icon.icns + .ico from build/icon/forge.html
```

The Electron suite runs in hidden, muted windows and checks that no test
window appears or takes native focus. It uses isolated user data, a fixture
account and a simulated QC. It uses the real preload, IPC
handlers, Python Cloud CLI, Leveling process and WAV decoding. No network
account or hardware is needed.

For a separate **live macOS reamp test**, save any edits, connect one QC in
Patchbay and choose a synced preset with one output. From `app/`, run

```sh
"$HOME/Library/Application Support/Patchbay/qc-mcp/.venv/bin/python" \
  scripts/test-sampler-live.py --product-id "<synced preset UUID>"
```

This background test temporarily recalls the preset and sends 2.5 seconds of
attenuated guitar DI over USB 5/6. It collects the processed stream without
playing it through the speakers. Leave the QC connected until the test checks
the streamed audio against the recorded WAV and verifies that the original
grid, preset and scene were restored. It does not queue, save or delete presets.

The icon is drawn on canvas and cut with the same Chromium the app runs, so what
`forge.html` draws is what ships — a signal chain across the Quad Cortex Grid,
spiking. The full mark holds down to 48 px; 16 and 32 get a simplified one.

## Build & releases

```bash
npm run dist:mac     # -> dist/*.dmg  (arm64 and x64, one arch per invocation)
npm run dist:win     # -> dist/*.exe  (nsis)
```

`dist:*` fetches the pinned `uv` first. Tagging `v*` and pushing runs
[.github/workflows/release.yml](../.github/workflows/release.yml), which gates on
the offline Python suite, packages both platforms, and attaches the artifacts.

## Updates

Patchbay asks GitHub for the newest `v*` release every six hours (and three
seconds after launch), compares it with its own version, and shows a chip in the
rail when there is a newer one. Preferences has the switch that turns the
automatic check off, a **Check now** button that ignores it, and the last
result in words.

What happens when you press the chip differs by platform, and the reason is
packaging rather than trust:

- **Windows** gets the real thing. `electron-updater` reads `latest.yml` off the
  release, downloads the nsis installer in the background, and installs it the
  next time Patchbay quits — or immediately, from *Restart to update*.
- **macOS** gets a link to the release page. Squirrel.Mac installs from a `zip`
  feed and this app builds `dmg` only; electron-builder does not even write a
  `latest-mac.yml` for a dmg-only build. Giving macOS an in-place update means
  adding a zip target and putting a third artifact through Apple's notary queue
  on every release — worth doing, but its own piece of work.

Nothing is ever installed without a press, on either platform. An unpackaged
build never checks at all, since `app.getVersion()` there is whatever
`package.json` says.

Three environment variables exist for testing it:

| variable | effect |
|---|---|
| `PATCHBAY_TEST_UPDATER` | check even when unpackaged, and take the GitHub path on Windows too |
| `PATCHBAY_FAKE_VERSION` | the version to compare against, and what the rail shows |
| `PATCHBAY_UPDATE_URL` | point `electron-updater` at a generic feed directory instead of GitHub |

```bash
PATCHBAY_TEST_UPDATER=1 PATCHBAY_FAKE_VERSION=0.0.1 npm run dev   # "Get <latest>"
PATCHBAY_TEST_UPDATER=1 PATCHBAY_FAKE_VERSION=9.9.9 npm run dev   # "up to date"
```

`electron-updater` is the app's only runtime dependency, and it is a real one:
it must stay unbundled so it can read the `app-update.yml` electron-builder
packages beside it, which is why it sits in `dependencies` rather than
`devDependencies` like everything else here.

## One caveat worth knowing

A GUI-launched app on macOS does not inherit your shell's `PATH` — `launchctl
getenv PATH` is usually unset, so `~/.local/bin` is invisible and the `claude`
CLI cannot be found. Registration then falls back to editing each client's JSON
directly. That fallback is correct, but it means Claude Code's own config file
is rewritten by us rather than by its CLI, so prefer launching Patchbay from a
shell (or install `claude` somewhere on the default path) if you can.
