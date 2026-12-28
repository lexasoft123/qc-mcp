# Downloads crashes after a macOS bridge connection

Cortex Control owns the device session in bridge mode. A second Version READ
can disrupt that session even if the client makes no preset edits. Use the
identity from the app's startup handshake.

## What the investigation found

On October 31, 2026, the macOS investigation used Cortex Control 4.1.0 and
CorOS 4.1.1. Downloads opened normally in a fresh bridge session. Connecting
and disconnecting the old MCP client sent two extra Version requests. The
next Downloads refresh produced a protobuf parsing error, a disconnect and
a main-thread crash.

The Version replies differed only in `comms_version`, which changed on each
read. When the client reused the startup identity, Downloads refreshed
successfully after reversible preset edits. Reopening the directory and
refreshing Downloads during editing also succeeded. The tester restored
the original preset without saving. Leaving Downloads idle would have
missed the failure.

## How to check the bridge

1. Let Cortex Control finish connecting. The [interposer](../interceptor/interpose.c)
   removes `comms_version` from the startup reply and writes the remaining
   identity to a private cache at `<QC_OUT>.identity` (default
   `/tmp/qc_in.identity`). The [bridge](../src/qc_mcp/bridge.py) checks the
   cache owner, permissions and producer process. Attached clients receive
   identity from the daemon.
2. If the cache is missing or stale, restart the bridge. After an editor
   update, rebuild the instrumented copy first. Never send another Version
   request to test the connection.
3. Use `current_preset_position()` to check that the device answers a live
   request. A cached firmware value alone cannot confirm this. Open Downloads
   in Cortex Control and refresh it while the client is connected.

These observations cover the macOS bridge. An exclusive direct connection
owns its own [handshake](../PROTOCOL.md#3-session-lifecycle--the-critical-part).
Keep raw HID traffic, session data and personal library snapshots out of
bug reports.

The offline [identity tests](../tests/test_bridge_identity.py) and
[interposer harness](../tests/test_interpose.py) cover cache handling,
request guards and message delivery. The Downloads refresh requires hardware.
