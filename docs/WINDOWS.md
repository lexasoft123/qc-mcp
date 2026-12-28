# Windows

qc-mcp supports exclusive direct HID and a non-exclusive handle alongside stock
Cortex Control on Windows. Preset and I/O verification uses the same wire reads
as on macOS. The bundled GUI automation requires macOS.

## Install

Use Python 3.12 x64 for prebuilt RtMidi support. Patchbay uses bundled uv
to select that interpreter. The standalone script uses `py -3.12` or the
executable specified by `PYTHON`. It checks MIDI imports before registration.

```powershell
git clone <your-repo-url> qc-mcp
cd qc-mcp
.\install.ps1
```

If PowerShell blocks the script ("running scripts is disabled on this system"),
run it once as:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

`install.ps1` mirrors `install.sh`: it creates `.venv`, installs the package
editable, and registers `quad-cortex` with Claude Code at user scope. It skips
the `[gui]` extra, which pulls in pyobjc.

For other MCP clients, point them at the venv binary (note the Windows path and
the escaped backslashes JSON requires):

```json
{ "mcpServers": { "quad-cortex": { "command": "C:\\path\\to\\qc-mcp\\.venv\\Scripts\\qc-mcp.exe" } } }
```

## Patchbay USB audio

For preset auditioning, Leveling and Phasing, install the
[Neural DSP Windows driver](https://neuraldsp.com/downloads) for your Quad Cortex
or Quad Cortex mini, connect it over USB and restart Patchbay. Patchbay uses
the eight-channel ASIO interface. The stereo pairs shown in Windows Sound
settings belong to the same unit and can stay enabled.

## Patchbay leveling

Open **Leveling** to preview the four Strat and Les Paul pairs and five synthetic
riffs without a QC or a Python install. For connected measurements, Setup installs
both audio and MIDI support. Run Setup again if upgrading from a MIDI-only environment.
Select a clip under **Source** and keep the same clip for all scenes.

## Patchbay MIDI

In **MIDI → Live monitor**, the DAW test ports and direct capture work independently.

* Patchbay reuses uniquely named **Patchbay In** and **Patchbay Out** loopbacks.
  Open the monitor before starting your DAW. If the ports are missing, the
  packaged C++ helper asks Windows MIDI Services for temporary pairs. The
  [native API](https://microsoft.github.io/MIDI/kb/minimum-requirements/)
  requires Windows 11 25H2 or newer with MIDI Services enabled. When the API
  is unavailable, Patchbay tries the installed [MIDI console](https://microsoft.github.io/MIDI/tools/console/)
  if it supports loopback creation. Pairs last until the service stops.
  Select the public names in your DAW and leave the **Link** endpoints for Patchbay.
  On Windows 10, create two loopbacks named **Patchbay In** and **Patchbay Out**
  in your preferred loopback utility and restart the monitor. Rescan MIDI devices
  in REAPER if you restarted the ports. Direct USB capture works independently.
* Windows may call the hardware port **Quad Cortex mini MIDI Control**.
  Patchbay recognizes that name with the numeric suffix added by WinMM.
  A green **QC →** means the input opened. Actual footswitch events depend
  on the preset’s MIDI Out assignments and USB MIDI settings.
* For passive USB MIDI monitoring install
  [USBPcap](https://github.com/desowin/usbpcap/releases) in its default location
  and follow its restart instructions. Connect one QC, choose **Capture QC over
  USB**, and approve USBPcap's Windows prompt. Keep REAPER sending directly to
  the hardware. This requires no virtual driver or copy of the track.
* **PC → QC** indicates a host submission from any app. It cannot confirm
  hardware acceptance or identify the sender. **In · QC** shows device replies.
  Both require a verified MIDI streaming interface. The temporary capture sees
  transfers from that USB device including non-MIDI data. Only MIDI events enter
  the monitor. Stop the monitor before unplugging or swapping devices.
* Legacy WinMM drivers can give one application exclusive access. Direct USB
  capture releases Patchbay's input handle. Reopen REAPER's MIDI devices if
  the QC input was busy. To use Patchbay's scene test on an exclusive output,
  first release REAPER's output. No captured events are forwarded.

## Connecting

For **several units**, quit Cortex Control. In Patchbay, use the device menu in
the header. For standalone MCP, get the IDs in PowerShell from the repo root.

```powershell
.\.venv\Scripts\qc-mcp.exe --list-devices
.\.venv\Scripts\qc-mcp.exe transfer-preset --help
```

Call `connect(device_id="<id>")`, then `device_info()`. Use separate socket
paths for [concurrent sessions](../README.md#multiple-quad-cortex-units).
For a [USB copy](../README.md#transfer-a-preset-directly-over-usb), release
both units first. In PowerShell, pass the two IDs as quoted strings directly
after `--source` and `--destination`.

### One unit without a saved selection

`connect()` joins a running Cortex Control by opening a shared HID handle.
When the app is down, select `mode='bridge'` to launch and join it, or
`mode='direct'` for exclusive access. Cold shared startup waits for live device
reports before riding the app's session. Exclusive access requires the app to
be closed; `quit_app=True` authorizes a normal close request.

## Checking the device is reachable

```powershell
.venv\Scripts\python.exe tools\win_hid_check.py
```

It separates the three ways this fails and tells you which one you hit:

| exit | meaning | fix |
|------|---------|-----|
| 0 | the device answered | nothing — you're set |
| 3 | not enumerated | power on the QC; use a **data** USB cable (charge-only cables enumerate nothing); check Device Manager → Human Interface Devices |
| 4 | enumerated but can't be opened exclusively | quit Cortex Control (or whatever else holds it) |
| 5 | opens, but no protocol reply | not a Windows problem — please open an issue with the output |

`--list` dumps every HID interface on the machine without opening anything, which
is what to attach to a bug report when the QC doesn't show up.

## Updating an editable install

`pip install -e .` rewrites `.venv\Scripts\qc-mcp.exe`, and Windows will not
let it while an MCP client still has a server running from that file: pip
uninstalls the old package, fails on the launcher ("Check the permissions"),
and leaves the environment with **no `qc_mcp` at all**. Every new session then
reports `quad-cortex: Connection closed`, while the offline tests still pass
(they add `src/` to the path themselves). Stop the servers first:

```powershell
Get-Process qc-mcp -ErrorAction SilentlyContinue | Stop-Process -Force
.\.venv\Scripts\python.exe -m pip install -e .
```

## Running alongside Cortex Control

This works on Windows, and needs **no interposer at all**.

macOS needs one because IOKit gives the device to a single owner: the only way in
is to inject a dylib into Cortex Control and share its session. Windows behaves
differently — the HID class driver **copies every input report to every open
handle**, and Cortex Control opens the device with `FILE_SHARE_READ|WRITE`. So
the MCP just opens its own non-exclusive handle next to the app:

```python
QuadCortex(share=True)      # open_hid(seize=False)
```

`connect(mode='bridge')` does this for you, starting the stock app first if it
isn't running. The daemon's `auto` takes the same non-exclusive handle **whether
or not Cortex Control is up**: a handle already held exclusively can never be
shared afterwards, so seizing first would lock the app out for the rest of the
session — start the daemon, and Cortex Control opens to "no device" until you
disconnect. Sharing costs nothing while the app is shut (our own reads and
writes are byte-identical either way), so `direct` is the explicit way to ask
for exclusivity, worth it for heavy multi-report work like building presets. Verified with the app running: `CorOS 4.1.0`, live
preset/position/mode reads, and a **write** — amp VOLUME 6.0 → 4.0, read back
4.0, then restored — with Cortex Control alive throughout. Control, not just
eavesdropping.

### ERROR_GEN_FAILURE(31) is noise here, not a failed write

`WriteFile` on this device returns `31` constantly on paths whose writes provably
land: the direct-mode session that wrote VOLUME and read the new value back
reported **60** of them. It is the Windows counterpart of IOKit's harmless
`0xe0005000`, and `WinHIDTransport.BENIGN_WRITE_CODES` lists it as such.

Do not use it to decide whether a write worked — **read the value back**. Chasing
it cost a long detour here, and twice led to the wrong conclusion that a second
handle could not send. `QuadCortex` counts non-benign codes in `write_errors` /
`last_write_error` if you need a signal, but a genuine lost write shows up as a
read-back mismatch, not as an error code.

One more trap from that detour: **pick a continuous parameter when testing
writes.** Param 0 of an amp is `INPUT`, a discrete selector that clamps — writing
2.0 reads back 1.0 and looks exactly like a dropped write, in direct mode too.

### The caveat: two writers on one endpoint

The app and the MCP are then independent writers on the same HID endpoint, with
nothing sequencing them. A single-report message is one `WriteFile` and is
atomic, but a message split across several reports can interleave with the
other side's and corrupt both.

Measured over one app session (`interceptor-win`'s log, flags byte of each
host→device report):

| flags | meaning | count |
|-------|---------|-------|
| `c0` | SINGLE (whole message in one report) | 76 |
| `40` | FIRST of a multi-report message | 1 |
| `80` | LAST of a multi-report message | 1 |

So ~97% of the app's traffic can't interleave at all, and the exposure is the
occasional multi-report message (startup here; preset saves and uploads are the
other case). State divergence is *not* a concern — the device pushes state to
every open handle, so the app's UI keeps up with changes the MCP makes.

**The shared handle must not run its own handshake while the app is connected.**
`ResetCommsBuffers{session_id}` + `Version` + `Connection` from a second handle
makes the device treat us as a *new* client: it drops the app's subscriptions
(its `CPULoad` stream stops within seconds) and Cortex Control shows
"Device connection lost" — reproducibly, on a QC Mini with CorOS 4.1.0, a few
seconds after every `connect(mode='bridge')`. So `QuadCortex.open()` first
**listens on the wire for 1.5 s**: the device streams (`GlobalTempo` ~3/s,
`CPULoad`) only while someone heartbeats it, and is silent otherwise. Traffic
means the app owns a live session — we **ride it**, no handshake and no
heartbeat of our own, exactly like the macOS bridge (`qc.riding == True`;
reads and writes work on the app's heartbeat). Silence means the session is
ours to make, and the handshake runs as before. If the sniff catches the tail
of a dying session (the app's lingers ~10 s after it quits) and the first read
gets nothing, `open()` falls back to its own handshake. One consequence: when
riding, quitting Cortex Control takes the heartbeat with it — `disconnect()`
then `connect()` again. And `close()` on a session we own now sends
`Connection{connected:false}`: without it the device keeps our session alive
~10 s after the last KeepAlive, and the next shared open would ride that corpse
(seen with back-to-back scripts). It is never sent on a ridden session — that
would knock the app off exactly like the handshake did.

Practical rule, which `connect()` returns as a `caution` when it shares:
**reads and light edits alongside the app are fine; for building or saving
presets, use `connect(mode='direct', quit_app=True)`** so nothing else is
writing.

## The interposer (`interceptor-win/`) — capture only

The Windows twin of `interceptor/`, for reverse-engineering rather than for
bridge mode. `qclaunch.exe` starts Cortex Control suspended, `LoadLibrary`s
`qcinject.dll` into it, and resumes; the DLL patches five KERNEL32 import slots.

It works because Cortex Control (x64, one static exe) imports **no `hid.dll`**
and has no delay-load table — it reaches the device purely through `CreateFileW`
/ `ReadFile` / `WriteFile` / `GetOverlappedResult`, all in the plain import
table. So IAT patching is enough; no Detours or MinHook.

```powershell
.\interceptor-winuild.ps1       # needs VS Build Tools (C++ workload)
.\interceptor-win
un-bridge.ps1  # launches the app with QC_LOG/QC_VERBOSE set
```

Verified capture on CorOS 4.1.0: 61 host→device and 1432 device→host frames in
one session, framing decoding exactly as PROTOCOL.md §2 describes.

Two things to know:

- **Enumeration opens the device with access 0** just to read its ids, then
  closes it. Latch onto one of those and you lose the real handle the moment it
  closes — filter on `access & (GENERIC_READ|GENERIC_WRITE)`.
- **Injection is unverified.** Frames queued from the pipe are written to the
  device, but a forced pipe-bridge session never got a reply to its own request,
  so something in the path is wrong. Note the diagnosis attempted at the time —
  "ERROR_GEN_FAILURE means a concurrent/second-handle write was refused" — is
  now known to be **false**: 31 is noise (above), so those runs proved nothing
  either way and the question is simply open. Nothing needs it: shared handles
  cover running alongside the app. It would matter only if a future CorOS
  started opening the device exclusively, which is also when
  `qc_mcp/winbridge.py` — the tested named-pipe client for this DLL — would
  become the transport.

## Still macOS-only

**The GUI harness** (`tools/gui/`) drives Cortex Control by window-id
`screencapture` and reads its JUCE accessibility tree through AppKit. Both are
macOS APIs. It is only used for reverse-engineering and on-screen verification,
never by the MCP server.

**The reverse-engineering tools** in `tools/` that shell out to `otool`, `codesign`
or the interposer are likewise macOS-only. `tools/build_descriptors.py` and the
offline tests are not.

## How the port is structured

```
transport.QuadCortex
      |
      +-- backend.open_hid(seize=)   picks by sys.platform
      |      |                       seize=False = the Windows "alongside" mode
      |      +-- iohid.IOHIDTransport    macOS   (IOKit HID via ctypes)
      |      +-- winhid.WinHIDTransport  Windows (setupapi + hid.dll via ctypes)
      |
      +-- backend.open_bridge()      chosen by connect(mode='bridge') on macOS
             |
             +-- bridge.FifoBridge      macOS, over the DYLD interposer's FIFOs
             +-- winbridge.WinBridge    Windows, over the DLL's named pipes
                                        (built + tested, not currently used)
```

All three implement `open()` / `set_report()` / `read_reports()` / `close()` and
nothing above them knows which one it holds; `tests/test_platform.py` asserts
that, including the signatures.

Windows-specific details worth knowing if you touch `winhid.py`:

- Windows **pads every input report** to `InputReportByteLength` (129 here), so a
  5-byte frame reads back as 129 bytes. Harmless — the frame carries its own
  `[chunkLen]` and `P.Reassembler` slices to it.
- The HID driver's per-handle input queue holds **32 reports** by default and
  silently drops the rest. A directory listing streams thousands back-to-back, so
  `HidD_SetNumInputBuffers` raises it to 512. This is the single most likely cause
  of "reads work until I list the directory".
- The handle is opened `FILE_FLAG_OVERLAPPED`, so **every** read and write must
  pass an `OVERLAPPED` — and `close()` can `CancelIoEx` a pending read instead of
  leaving a thread wedged on a device that stopped talking.
- Writes must be **exactly** `OutputReportByteLength` bytes including the report
  id; short or long buffers are rejected outright.
- The QC publishes several HID collections; the protocol one is the collection
  with 129-byte reports, which is how `open()` picks.
- **A device held exclusively refuses even a zero-access probe open.** So
  enumeration cannot read its VID/PID and it disappears from the list entirely —
  which once made "quit Cortex Control" report as "no device found, is it plugged
  in?". `enumerate_devices` now falls back to the ids Windows encodes in the
  interface path (`...hid#vid_152a&pid_880a&mi_05#...`) and marks the entry
  `busy`, so `open()` still reaches `CreateFile` and returns the honest error.

## Verified on hardware

Windows 10 22H2 (19045) x64, Python 3.12.10, against a Quad Cortex on CorOS 4.1.0:

```
Quad Cortex HID interface | in=129 out=129 | exclusive=True
CorOS 4.1.0 | schema 4.1 | type QC | name 'QC MAX'
```

- The device presents **one** HID collection with 129-byte reports,
  `HID\VID_152A&PID_880A&MI_05` — interface 5, matching PROTOCOL.md §1.
  A Quad Cortex Mini is `PID_892F` on the same interface with the same
  129-byte reports; `backend.QC_PIDS` holds the family and both transports
  match all of it.
- All four offline suites pass (6/6, 6/6, 5/5, 10/10).
- Reads verified identical to macOS: `get_current_preset` (4 chains, 11 blocks,
  stomp assignment), `get_mode`, `current_preset_position`, `get_tempo`,
  `get_io_settings`, `list_device_presets`, `search_directory`.
- **`directory_summary(refresh=True)`: 11.9 s, 3636 presets / 762 IRs / 8336
  captures, nothing dropped.** This is the input-queue test — thousands of reports
  streamed back to back. If you ever see it come back short, suspect
  `HidD_SetNumInputBuffers`.
- Five open/close cycles leave no lingering threads and no leaked handles.
- With the device already held, the second opener gets
  `CreateFile error 32` (ERROR_SHARING_VIOLATION) and the "quit Cortex Control"
  message; `win_hid_check.py` exits 4.

Writes verified end-to-end from Windows (into an empty slot, never a named
preset): `build_preset` (5 blocks), `set_parameter`, `set_parameter_scenes`,
per-scene `set_block_bypass`, `set_preset_meta` scene labels, `assign_stomp`,
`list_device_presets`, `save_preset_as`, `switch_scene`. The save was confirmed
committed by re-reading the device's own directory, which lists the new preset at
the target position — not just by the success string.

Running alongside the app verified too, reads *and* writes: with the stock Cortex
Control up, `connect(mode='bridge')` joined on a shared handle (`shared=True,
exclusive=False`), read firmware/preset/position/mode, wrote an amp VOLUME and
read the new value back, and left the app running.

Not verified: the interposer's **injection** path (open — see above), and Global
EQ / I/O writes, which are global and destructive and were left alone.

Console note: runtime messages are plain ASCII on purpose. A Windows console on a
legacy codepage (e.g. cp866) renders em-dashes as `?`, so the Windows-facing
strings avoid them. Keep it that way when editing `winhid.py` or
`win_hid_check.py`.
