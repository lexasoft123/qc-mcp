# Running stock Cortex Control alongside qc-mcp on macOS

Research findings, 2026-12-15. The target is one physical Quad Cortex,
the original signed Cortex Control app, and a separate qc-mcp process.
Neither approach below is a shipping connection mode.

**For scene and preset control**, use macOS Accessibility to read the
editor and CoreMIDI to send supported commands. Both interfaces were visible
with the stock editor connected. No control changes were sent.

**For full protocol access**, the first experiment worth funding is a
virtual HID device that Cortex Control can open exclusively. The prototype
needs a virtual HID entitlement. App compatibility is still an open question.

## What happened on hardware

Tested on Apple silicon, macOS 27.2.1, Cortex Control 4.1.0 from
`/Applications/Neural DSP/Cortex Control.app`, and one full-size Quad
Cortex (`152a:880a`). The probes used no interposer. Only the stock app
sent its normal device traffic. The probes did not issue a handshake,
send MIDI, click controls or edit a preset.

| Test | Observation |
| --- | --- |
| Open [IOHIDTransport](../src/qc_mcp/iohid.py) with `seize=False` before launching the stock app | The listener opened. When the app connected, IORegistry showed `ClientOptions=1` for Cortex Control and `ClientSeized=Yes` for the listener. Over 33 seconds the device input count rose from 836,428 to 846,098. The listener received **0 of 9,670** reports. |
| Open another non-exclusive listener while the app is connected | `IOHIDDeviceOpen` failed with `0xe00002c5` (exclusive access). |
| Inspect the stock app through Accessibility while connected | The grid exposed 216 elements, including scenes A–H, previous/next preset, Grid, Directory and two sliders with readable values. Counts depend on the view. |
| Enumerate CoreMIDI destinations in the same session | A destination named `Quad Cortex` was present. Delivery and the device's MIDI settings were not tested. |
| Instantiate CoreHID's `HIDVirtualDevice` using the QC report descriptor and a dummy VID/PID | Creation returned `nil` even outside the sandbox. The kernel logged `IOHIDResourceDeviceUserClient:0x0 probe is not entitled`. No virtual QC was presented to the app. |

Apple documents that [seizing the HID device](https://developer.apple.com/documentation/kernel/1644502-anonymous/kiohidoptionstypeseizedevice)
excludes other clients from events. A successful early open or a visible
USB device therefore does not demonstrate sharing. The comment at the top
of [hid_capture.py](../tools/hid_capture.py) is misleading for this setup.
The [macOS bridge check](../src/qc_mcp/server.py) currently expects the
instrumented process and its FIFOs. Changing that check or setting
`QC_SHARE=1` cannot restore missing input reports.

## Limited control through the stock editor

1. Keep the editor as the only HID client. Reuse the approach in
   [ax_elements](../tools/gui/gui.py) with Accessibility permission.
   Read the current view and report unavailable fields explicitly. Do not
   infer the active scene from a button label alone.
2. With MIDI over USB enabled and the receive channel confirmed, use
   CC 43 for scenes and bank select plus Program Change for presets.
   See [Neural DSP's MIDI Support chapter](https://neuraldsp.com/manual/quad-cortex).
   Start with one connected unit. A MIDI port name alone cannot identify
   a particular unit when several are connected.
3. Before offering writes, test a reversible scene switch on a scratch
   preset and verify the selected state independently in the editor.
   Keep HID-only tools unavailable in this mode. Seeing controls does not
   provide a full preset dump, directory transfer or arbitrary block editing.

## Full protocol experiment

Use an out-of-process helper to own the physical HID interface. Expose one
virtual HID device to Cortex Control. The helper would forward the app's
output reports to the hardware, deliver hardware input to the virtual
device, and copy input to qc-mcp over local IPC. Leave USB audio and MIDI
on the physical device.

1. **Prove discovery first.** Obtain a helper provisioned for
   [virtual HID](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.developer.hid.virtual.device).
   Apple's [HID resource client](https://github.com/apple-oss-distributions/IOHIDFamily/blob/main/IOHIDFamily/IOHIDResourceUserClient.cpp)
   checks this entitlement. With the physical unit unplugged, publish its
   descriptor and VID/PID using [CoreHID](https://developer.apple.com/documentation/corehid/creatingvirtualdevices).
   Observe whether the original app opens it and sends an output report
   with ID 2. Stop here if the app requires a physical USB parent.
2. **Prove selection.** Reconnect the real unit and have the helper open
   it first. Seizing it does not hide it. Confirm the editor can select the
   virtual endpoint even when the real one is listed or busy.
   [Cortex Control 4.1 supports a device chooser](https://unity.neuraldsp.com/t/coros-and-cortex-control-4-1-0-are-now-available/23033),
   but its treatment of virtual devices and duplicate serials is unknown.
   Exclude the virtual endpoint from qc-mcp physical discovery to prevent
   loops and false multiple-device errors.
3. **Prove transparent forwarding before adding MCP writes.** Preserve
   report IDs, lengths and order per [the wire format](../PROTOCOL.md).
   Test normal startup, directory loading, Downloads and reconnects.
   The editor owns the handshake and heartbeat. Reuse the
   [bridge identity rules](../src/qc_mcp/bridge.py) and cache the sanitized
   startup Version reply. A second Version request can break Downloads.
4. **Add one read, then test contention.** Read the current preset while
   the editor is idle and compare the result. Serialize whole messages,
   including multi-report requests, and test simultaneous editor activity
   before enabling edits. Suspend MCP traffic during firmware updates and
   on loss of the selected device. Never fall back to an independent session
   while the editor is connected.
