"""MCP server exposing Quad Cortex control over its reverse-engineered USB-HID
protocol. See PROTOCOL.md for the full protocol.

Capabilities: read the live preset (fx blocks, grid positions, per-lane input/
output blocks, params) the way Cortex Control does on boot; read hardware I/O
settings and CPU load; switch presets, scenes (A-H), and performance modes
(Preset=0 / Hybrid=6); recall presets; set master volume; search the 533-device
catalog (name / emulated gear / parameters); and browse the on-device DIRECTORY —
presets, neural captures, and IRs — with search, favorites/recents, and load-by-
position (see qc_mcp/directory.py and docs/DIRECTORY.md).

The connection maintains the session + KeepAlive heartbeat the QC requires before
it will stream state and answer READs (see transport.QuadCortex).

Connection modes (auto-detected in _conn): **bridge** — the instrumented Cortex
Control is running (interceptor/run-bridge.sh) and we share its live session over
FIFOs, so the app and this server work at once (preferred); **direct** — no bridge
FIFOs, we seize the HID device ourselves, which requires Cortex Control to be quit
(exclusive access). QC_BRIDGE=0 forces direct mode.
"""
from __future__ import annotations
from functools import wraps
import math
import os
import sys
import threading
from google.protobuf.json_format import MessageToDict

try:                                    # mcp >= 2 renamed FastMCP -> MCPServer
    from mcp.server.mcpserver import MCPServer as _Server
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:                     # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server
    from mcp.server.fastmcp.exceptions import ToolError

from . import protocol as P
from . import catalog
from . import InputError, backend, lockfile, midi, resources, telemetry
from .cloud_tools import register_cloud_tools
from .transport import QuadCortex, QCError, bypass_pedal, UnconfirmedWrite

#: Why running alongside Cortex Control isn't on offer here. macOS shares the
#: app's session through a DYLD interposer, Windows opens a second non-exclusive
#: handle; other platforms have neither.
_NO_BRIDGE = (f"running alongside Cortex Control isn't supported on "
              f"{backend.platform_name()}. Use mode='direct' with the app closed.")


class _ToolServer(_Server):
    def add_tool(self, fn, *args, **kwargs):
        # MCP 2 hides non-ToolError messages. Wrap only the registered callable.
        @wraps(fn)
        def run(*a, **kw):
            try:
                return fn(*a, **kw)
            except ToolError:
                raise
            except (QCError, backend.BridgeError, lockfile.Held, InputError) as exc:
                raise ToolError(str(exc)) from exc
            except OSError as exc:
                raise ToolError("I/O failed. Check the device before retrying an edit.") from exc

        return super().add_tool(run, *args, **kwargs)


mcp = _ToolServer("quad-cortex", instructions="""Controls a Neural DSP Quad Cortex
(guitar amp modeler) over its internal USB protocol. Core workflow for building:

1. connect() — asks bridge vs direct when ambiguous; bridge self-launches the app.
   If several units are connected, call list_connected_devices() and pass the
   user's chosen device_id to connect(). Check device_info before editing.
2. SLOT SAFETY: never build over a named preset. If the currently open slot is
   empty ("Unsaved") use IT (the user chose it); else list_empty_slots + recall.
3. Build: find_devices for exact models and hashes -> predict_preset_resources -> build_preset -> verify
   with get_current_preset (routing, splits, parameters, scenes). Check cpu_load
   for individual core peaks and inhibited modules. Use model
   hashes to write and read cabinet HPF/LPF in Hz; their taper is model-specific.
   Voice the cuts for each cab and scene. For studio-style sounds, keep stereo
   time effects after mono cab blocks. If a reference amp or pedal is missing,
   name the substitute and the response or controls that make it a match.
   For an existing grid use move_block into empty cells to keep the block's
   scene values and bypass. Check routing again after a cross-row move.
4. Scenes A-H store per-block parameter and bypass values, including delays.
   Use set_block_bypass(scenes=[...]) and set_parameter_scenes. Supply device_hash
   with display-unit values; without it, pass wire values. Label scenes with
   set_preset_meta and read back the scene values and bypass state.
   Pitch in semitones (a transpose, a whammy's shift): set_semitones on a Gojira
   WOW — its PEDAL is a % whose span follows MODE; never guess the %.
5. Stereo multi-amp: when the branches merge (mix_col >= 0), pan them at
   the merge with set_mixer(row, pan_a=0.3, pan_b=0.7). Keep the final output
   centered. For independent lane outputs, pan each with set_lane_output.
   Check headroom while playing and trim levels if the sum clips.
   In a four-row serial path, use set_splitter_balance(balance=1) on the
   no-merge handoffs to rows 2 and 4. A centered split attenuates the B feed.
   Set the amp's response first. On US TWN Normal and US DLX Normal, VOLUME
   sets preamp drive. On Solo 100 Crunch Normal, GAIN and MASTER set the
   preamp and power-amp response. Amp OUTPUT sets the level into the cab.
   Cab mic LEVEL sets the mic blend. Cab OUTPUT VOLUME trims the entire cab
   before subsequent effects. Final lane
   VOLUME trims the finished sound. set_lane_output_scenes sets it in dB per
   scene. Higher-gain scenes often need less output. Compare the same DI in
   LUFS, check true peaks separately, and verify after trimming. Use
   level_scenes(trim='lane', peak_ceiling_dbtp=...) for a shared LUFS target
   under a requested peak ceiling on a single final output lane. Run
   dry_run=True for the first pass.
6. Save: save_preset / save_preset_as (File CREATE; guarded against clobbering).
   A success string is not proof — verify via current_preset_position + read.
7. CorOS 4.1+ only: load_device_preset(row, col, name) drops a whole dialled-in
   knob set onto a block (list_device_presets to see them) — a fast first pass
   before fine-tuning; save_device_preset stores one back. device_info reports
   firmware + which features this unit has; 4.1 tools say "needs CorOS 4.1" on
   older firmware instead of no-op'ing.
8. Footswitches: assign_stomp(row, col, 'A'-'H') binds a block to a stomp switch
   (unassign_stomp removes it). Pair stomps with scenes for players in Hybrid
   mode — scenes carry the tone, stomps toggle drives/boosts/delays.
9. GLOBAL settings (affect every preset, not just the open one):
   list_settings_presets / load_settings_preset cover Global EQ and I/O Settings;
   set_io_port sets input level/impedance/type and output level/mute. Treat as
   destructive — an I/O preset rewrites the user's hardware input setup and
   needs confirm=True; keep the `previous` snapshot it returns, since that is
   the only way back. get_tempo reads preset tempo + external MIDI-clock BPM.
   Ask before changing anything global; it is not undone by reloading a preset.
   On CorOS 4.2, read get_midi_settings before set_midi_settings and get_preset_midi_out
   before set_preset_midi_out. midi_control and midi_clip preview before sending.
   Use main_menu for shortcuts and device_parameters for model options.
   For DAW setup, use midi_guide for routing, sync and the 4.2 CC map.
   Use midi_daw_check to inspect a connected rig and midi_preset_address for
   exact bank/program events. Pass mini=True for ATMA. Never assume a DAW's
   displayed program numbering or send a command just to explain it.
10. Cortex Cloud tools work without a USB connection. On macOS and Windows, sign
    in privately through Patchbay or run `qc-mcp cloud login` in a terminal.
    Standalone MCP can reuse that session with Patchbay closed. Linux supports
    terminal sign-in with Secret Service. Without a credential store, use
    cloud_login(persist=False) with credentials supplied privately to the server
    or configure a Cortex Cloud access token. Use cloud_search_presets/captures/users
    to discover content, cloud_get_product for product metadata, and
    cloud_get_profile for profiles. cloud_queue_download queues an item for the
    account; it does not prove device download or load. After sync, refresh search_directory
    and use its local pointers with switch_preset/add_capture. cloud_my_captures
    and cloud_update_capture/publish_capture/delete_capture manage owned cloud
    captures. Read details before changing visibility or deleting content.

Deeper knowledge (routing recipes for shared-front multi-amp rigs, CPU model,
protocol docs, GUI verification harness) lives in the qc-mcp repo — sessions
opened in that repo load it automatically as skills/CLAUDE.md.""")

_qc = None
_lock = threading.RLock()
#: Set by `--attach`: every tool then rides the daemon's session instead of
#: opening the device itself, so many clients can share one connection.
_attach_socket = None
_configured_device_id = None  # fixed by --device for this server process
_selected_device_id = None    # selected via connect(), retained across disconnect


def _target_device_id():
    return _configured_device_id or _selected_device_id


def _audio_device_id():
    return getattr(_qc, "device_id", None) or _target_device_id()


def _conn():
    global _qc, _selected_device_id, _catalog_cache, _catalog_source
    with _lock:
        target = _target_device_id()
        if _qc is not None and (_qc.bridge or (_qc.attached and not _qc.device_id)):
            _require_single_bridge_device()
        if _qc is not None and _qc.direct_needs_check:
            return _recover_direct(_qc)
        if _attach_socket and (_qc is None or _qc.io.peer_closed()):
            from .daemon import attach
            # Retain the old session's save guard even if reattachment fails.
            retired = _qc
            if retired is not None:
                retired.close()
            _catalog_cache = _catalog_source = None
            _qc = attach(_attach_socket, device_id=target)
            if getattr(retired, "_reamp_incomplete", False):
                _qc._reamp_incomplete = True
            _selected_device_id = _qc.device_id or _selected_device_id
            return _qc
        if _qc is None:
            if target:
                _require_cortex_closed()
                return _open_connection(False, False, device_id=target)
            # Auto-detect: if the instrumented Cortex Control is running (bridge
            # FIFOs present), share its session so both run at once; otherwise
            # seize the device directly. QC_BRIDGE=0 forces direct mode.
            share = os.environ.get("QC_SHARE") == "1"
            bridge = (not share and _bridge_endpoints()
                      and os.environ.get("QC_BRIDGE") != "0")
            if bridge or share:
                _require_single_bridge_device()
            return _open_connection(bridge, share)
        return _qc


def _require_single_bridge_device():
    if len(backend.list_devices()) > 1:
        raise QCError("Multiple Quad Cortex units are connected. Use "
                      "list_connected_devices() and connect(device_id=...) in direct mode.")


def _editor_running():
    # On Windows the bridge check already looks for the stock editor.
    return (sys.platform != "win32" and _bridge_running()) or _cortex_running()


def _require_cortex_closed():
    from subprocess import TimeoutExpired
    try:
        app_running = _editor_running()
    except TimeoutExpired as exc:
        raise QCError("Could not check whether Cortex Control is running") from exc
    if app_running:
        raise QCError("Cortex Control is running. Quit it before opening direct USB-HID.")


def _open_connection(bridge, share, *, retired=None, device_id=None):
    # Called with _lock held. Publish a new handle only after negotiation, or
    # retain a failed direct handle solely to finish releasing it on the next call.
    global _qc, _catalog_cache, _catalog_source

    qc = None
    try:
        if device_id is not None:
            owner = lockfile.read(device_id=device_id)
            if owner and owner.get("pid") != os.getpid():
                raise lockfile.Held(owner)
        qc = QuadCortex(bridge=bridge, share=share, require_riding=share,
                        managed_direct=not (bridge or share), device_id=device_id)
        if getattr(retired, "_reamp_incomplete", False):
            qc._reamp_incomplete = True
        qc.open(handshake=True, verify_direct=retired is not None,
                expected_serial=retired.direct_serial if retired is not None else "")
    except Exception as exc:
        if bridge or share:
            raise
        _qc = qc if qc is not None and not qc.direct_released else retired
        raise QCError(f"Direct USB-HID connection failed: {exc}") from exc
    _qc = qc
    _catalog_cache = _catalog_source = None
    _claim(bridge, share)
    return qc


def _recover_direct(qc):
    global _qc
    # Check first: a single slow exchange can time out on an otherwise live unit.
    if qc.check_direct():
        return qc
    _drop_connection(stale=True)
    # Keep the retired session's write guard while the replacement is unavailable.
    _qc = qc
    _require_cortex_closed()
    target = _target_device_id()
    owner = lockfile.read(device_id=target)
    if owner and owner.get("pid") != os.getpid():
        raise QCError(str(lockfile.Held(owner)))
    return _open_connection(False, False, retired=qc, device_id=target or qc.device_id)


def _claim(bridge, share):
    """Say in the session lock that this MCP server holds the device.

    A stdio MCP server opening the device itself is the contender nothing could
    see: Patchbay reported "no daemon" while the device was plainly in use, and
    the daemon's own failure to start read as a mystery. It costs one small file
    to make it visible, and it must never be the reason a tool call fails —
    a lock that cannot be written is a lock that is merely absent.
    """
    try:
        lockfile.acquire("mcp", "bridge" if bridge else "shared" if share else "direct",
                         takeover=True, firmware=getattr(_qc, "firmware", None),
                         launched_by="mcp-client", device_id=_target_device_id())
    except Exception:
        pass


def _disconnect():
    with _lock:
        _drop_connection()


def _drop_connection(*, stale=False):
    global _qc, _catalog_cache, _catalog_source
    if _qc is not None:
        if stale:
            _qc.close(stale=True)
        else:
            _qc.close()
        _qc = None
        try:
            if not _attach_socket:
                lockfile.release(device_id=_target_device_id())
        except Exception:
            pass
    _catalog_cache = _catalog_source = None


def _repo_root():
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _app_running(pattern):
    """Is a process whose name/command line contains `pattern` alive?"""
    import subprocess
    if sys.platform == "win32":
        # No pgrep: match the pattern against tasklist's image names, loosely,
        # so "Cortex Control.exe" and "CortexControl.exe" both hit.
        try:
            result = subprocess.run(["tasklist", "/FO", "CSV", "/NH"],
                                    capture_output=True, text=True, timeout=10, errors="replace")
            result.check_returncode()
        except (OSError, subprocess.SubprocessError) as exc:
            raise QCError("Could not check whether Cortex Control is running. Retry the connection.") from exc
        needle = pattern.lower().replace(" ", "").removesuffix(".app")
        return any(needle in line.lower().replace(" ", "") for line in result.stdout.splitlines())
    import re
    # Concurrent launches must not mistake each other's pgrep for the app.
    needle = f"[{pattern[0]}]{re.escape(pattern[1:])}"
    return subprocess.run(["pgrep", "-f", needle], capture_output=True, timeout=2).returncode == 0


def _cortex_running():
    """Is the stock Cortex Control (which holds the HID device) running?"""
    if sys.platform == "darwin":
        from .daemon import _cortex_pid
        return _cortex_pid() is not None
    return _app_running("Cortex Control.app" if sys.platform != "win32"
                        else "Cortex Control.exe")


def _bridge_endpoints():
    """Has an interposer published its two endpoints? (False where bridge mode
    can't run at all.) FIFOs on macOS; named pipes on Windows, which don't answer
    os.path.exists reliably, so list the pipe filesystem instead."""
    if not backend.bridge_supported():
        return False
    inject, out = backend.BRIDGE_ENDPOINTS[sys.platform]
    if sys.platform == "win32":
        try:
            live = set(os.listdir(r"\\.\pipe"))
        except OSError:
            return False
        return {inject.rsplit("\\", 1)[-1], out.rsplit("\\", 1)[-1]} <= live
    return os.path.exists(inject) and os.path.exists(out)


def _bridge_running():
    """Bridge is usable = FIFOs exist AND the instrumented app is alive (the FIFOs
    are plain filesystem objects and outlive the app — existence alone lies)."""
    # Windows needs no interposer: the precondition is just that the app is up,
    # since we then open our own shared handle beside it.
    if sys.platform == "win32":
        return _cortex_running()
    return _bridge_endpoints() and _app_running("CortexControl-instrumented")


def _quit_cortex():
    """Ask Cortex Control to quit so direct mode can seize the device."""
    import subprocess, time
    if sys.platform == "win32":
        # /IM matches the image name; try both spellings the installer has used.
        for image in ("Quad Cortex Control.exe", "QuadCortexControl.exe", "Cortex Control.exe", "CortexControl.exe"):
            subprocess.run(["taskkill", "/IM", image], capture_output=True)
    else:
        from .daemon import _cortex_pid
        pid = _cortex_pid()
        if pid is not None:
            subprocess.run(["osascript", "-l", "JavaScript", "-e",
                            f"ObjC.import('AppKit'); $.NSRunningApplication.runningApplicationWithProcessIdentifier({pid}).terminate"],
                           capture_output=True)
    time.sleep(3)


def _launch_bridge(timeout_s=45):
    """Start interceptor/run-bridge.sh (instrumented Cortex Control with the FIFO
    bridge) detached, and wait until the bridge is up."""
    import subprocess, time
    if not backend.bridge_supported():
        return _NO_BRIDGE
    if sys.platform == "win32":
        # Nothing to instrument: start the stock app, then open our own handle.
        app = r"C:\Program Files\Neural DSP\Quad Cortex Control\Quad Cortex Control.exe"
        if not os.path.exists(app):
            app = r"C:\Program Files\Neural DSP\Cortex Control\Cortex Control.exe"
        if not os.path.exists(app):
            return f"Cortex Control not found at {app}"
        cmd = [app]
        kwargs = {"creationflags": 0x00000008}      # DETACHED_PROCESS
    else:
        script = os.path.join(_repo_root(), "interceptor", "run-bridge.sh")
        if not os.path.exists(script):
            return f"run-bridge.sh not found at {script}"
        cmd = [script]
        kwargs = {"start_new_session": True}
    subprocess.Popen(cmd, cwd=_repo_root(),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if _bridge_running():
            if sys.platform == "win32":
                return _wait_shared_handle(deadline)
            time.sleep(12)  # boot storm: the app pulls the whole catalog on start —
            # …and "the app is alive" is not the same as "the FIFO will open".
            # Returning on the process check alone hands the caller a bridge that
            # then fails with "could not open inject FIFO", which reads like a
            # missing app rather than a race. Prove it before saying yes.
            if _bridge_openable(deadline):
                return None
            continue
        time.sleep(1)
    return f"bridge did not come up within {timeout_s}s (device plugged in?)"


def _wait_shared_handle(deadline):
    import time
    while time.time() < deadline:
        if _shared_handle_ready():
            return None
        time.sleep(0.25)
    return "Cortex Control never established a shareable HID session"


def _shared_handle_ready():
    hid = None
    try:
        hid = backend.open_hid(seize=False)
        hid.open()
        stream = P.Reassembler()
        live = {P.NAME_TO_CMD[name] for name in ("GlobalTempo", "CPULoad", "IOMeter")}
        for _report_id, data in hid.read_reports(1):
            for raw in stream.feed(data, has_report_id=True):
                command, _pb, _hash = P.decode_message(raw)
                if command in live:
                    return True
        return False
    except Exception:
        return False
    finally:
        if hid is not None:
            hid.close()


def _bridge_openable(deadline, path="/tmp/qc_inject"):
    """Can the inject FIFO actually be opened? Retries until `deadline`."""
    import time
    while time.time() < deadline:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            time.sleep(0.5)           # ENXIO: nobody is reading it yet
            continue
        os.close(fd)
        return True
    return False


def _fields(msg):
    """Set fields of a protobuf message as a JSON-safe dict (bytes -> hex)."""
    out = {}
    for f, value in msg.ListFields():
        if isinstance(value, bytes):
            value = value.hex()
        out[f.name] = value
    return out


def _summary_params(model, info):
    cparams = info.get("params", [])
    params, scenes, expression, indices = {}, {}, {}, {}
    assigned = []
    raw_params = {}
    for pos, p in enumerate(model.params):
        name = (cparams[pos]["name"] if pos < len(cparams) else None) or f"param_{pos}"
        if name in indices:
            name = f"{name} ({pos})"
        indices[name] = pos
        if p.expression:
            expression[name] = {1: "Exp1 (CC#1)", 2: "Exp2 (CC#2)"}.get(
                p.expression, p.expression)
        vals = []
        for pv in p.param_values:
            member = pv.WhichOneof("value")
            value = getattr(pv, member) if member else None
            if member == "float_value" and pos < len(cparams):
                try:
                    value = round(catalog.to_display(model.hash, pos, value), 3)
                except catalog.ParameterConversionError as exc:
                    raw_params[name] = str(exc)
                    value = value if math.isfinite(value) else None
            vals.append(value)
        if vals:
            params[name] = vals[0]
        if p.scene_mode or len(vals) > 1:
            scenes[name] = vals
        if p.scene_mode:
            assigned.append(name)
    out = {"params": params, "param_indices": indices}
    if raw_params:
        out["raw_params"] = raw_params
    pitch = _semitones_of(model)
    if pitch:
        out["semitones"] = pitch
    if scenes:
        out["scene_params"] = scenes
        out["scene_assigned_parameters"] = assigned
    if expression:
        out["expression"] = expression
    return out


def _preset_summary(bp):
    bypass = {(row, col): value for row, r in enumerate(bp.bypass)
              for col, value in enumerate(r.colBypass)}
    chains = []
    for row, ch in enumerate(bp.chains):
        blocks = []
        for i, m in enumerate(ch.models):
            if m.hash == 0:
                continue
            info = catalog.lookup(m.hash) or {}
            b = {"slot": i, "model_hash": m.hash,
                 "name": telemetry.capture_name(m) or info.get("name", f"unknown#{m.hash}"),
                 "category": info.get("category"), "based_on": info.get("tm", ""),
                 **_summary_params(m, info)}
            flags = bypass.get((row, i))
            pedal = bypass_pedal(m)
            if pedal:
                b["bypass"] = "expression"
                b["bypass_pedal"] = pedal
            elif flags is not None:
                b["scene_bypass"] = [v.bypass for v in flags.sceneBypass]
                b["bypass_scene_mode"] = flags.sceneMode
            blocks.append(b)
        def lane_ctrl(models):
            for m in models:
                if not m.hash:
                    continue
                info = catalog.lookup(m.hash) or {}
                return {"name": info.get("name"), **_summary_params(m, info)}
            return None
        split_points = [[s.split, s.mix] for s in ch.split_control_points
                        if (s.split, s.mix) != (-1, -1)]
        chains.append({"row": row, "in_port": ch.in_portid,
                       "out_port": ch.out_portid,
                       "split_points": split_points, "blocks": blocks,
                       "input_block": lane_ctrl(ch.input_control),
                       "output_block": lane_ctrl(ch.output_control)})
    stomps = [{"footswitch": "ABCDEFGH"[a.stomp_index] if a.stomp_index < 8
                              else a.stomp_index,
               "row": a.row, "column": a.column,
               "momentary": bool(dict(bp.stomp_is_momentary).get(a.stomp_index))}
              for a in bp.stomp_mode_assignments]
    return {"name": bp.name, "tempo": bp.tempo, "default_scene": bp.default_scene,
            "scene_labels": list(bp.scene_labels), "scene_colors": list(bp.scene_colors),
            "stomp_assignments": stomps, "dsp_layout": resources.decode_layout(bp, chains),
            "num_chains": len(bp.chains), "chains": chains}


@mcp.tool()
def list_connected_devices() -> dict:
    """List physical Quad Cortex units connected over USB without opening a
    session. Pass a device_id from the result to connect(). Read-only."""
    with _lock:
        return {"devices": backend.list_devices(),
                "selected_device_id": getattr(_qc, "device_id", None) or _target_device_id()}


@mcp.tool()
def connect(mode: str = "auto", quit_app: bool = False, device_id: str | None = None) -> dict:
    """Connect to the Quad Cortex. mode:
      * 'auto' (default) — if the bridge (instrumented Cortex Control) is running,
        join it. Otherwise DON'T guess: returns the available modes as a question —
        relay the choice to the user, then call connect(mode=...) with their answer.
        This applies on macOS and Windows. On platforms without a shared mode,
        'auto' opens direct HID.
      * 'bridge' — run alongside Cortex Control, both controlling the device.
        Starts the app itself if it isn't up. Verified on both platforms; the
        mechanism differs:
          macOS   launches interceptor/run-bridge.sh (an instrumented copy) and
                  shares the app's own session through the DYLD interposer,
                  because IOKit gives the device to one owner. ~20s cold start.
          Windows opens a second NON-exclusive handle beside the stock app. The
                  HID stack copies input reports to every handle and takes output
                  reports from ours, so no interposer is involved.
      * 'direct' — exclusive USB-HID. If any Cortex
        Control is running it holds the device: refuses unless quit_app=True
        (then quits the app first). Checks an existing direct connection and
        reopens it once if it has stopped responding.

    With multiple physical units, use list_connected_devices() and pass its
    device_id. Selecting a unit uses direct USB-HID. Disconnect before
    selecting a different unit. A server started with --device or --attach
    has a fixed target for its connection.
    """
    with _lock:
        try:
            return _connect(mode, quit_app, device_id)
        except (QCError, backend.BridgeError, OSError) as exc:
            return {"error": f"Connect failed: {exc}"}


def _connect(mode, quit_app, device_id):
    global _selected_device_id, _catalog_cache, _catalog_source

    if mode not in ("auto", "bridge", "direct"):
        return {"error": f"unknown mode {mode!r} — use 'auto', 'bridge' or 'direct'."}
    if device_id is not None and not device_id:
        return {"error": "Select a nonempty device_id from list_connected_devices()."}
    if _configured_device_id and device_id not in (None, _configured_device_id):
        return {"error": "This MCP server is pinned by --device. Use the server for the requested unit."}
    if _qc is not None:
        existing = _qc
        if device_id is not None and device_id != existing.device_id:
            return {"error": "Disconnect before selecting a different Quad Cortex."}
        qc = _recover_direct(existing) if existing.managed_direct else _conn()
        mode = "attached" if qc.attached else "bridge" if qc.bridge else "direct"
        if qc is not existing:
            return _connected_status(qc, mode, reconnected=True)
        out = {"status": f"already connected ({mode} mode)"}
        if qc.device_id:
            out["device_id"] = qc.device_id
        return out
    if device_id is not None:
        if mode == "bridge" and not _attach_socket:
            return {"error": "Selecting a Quad Cortex requires direct USB-HID."}
        if device_id != _target_device_id():
            _catalog_cache = _catalog_source = None
        _selected_device_id = device_id
    if _attach_socket:
        return _connected_status(_conn(), "attached")

    target = _target_device_id()
    if target:
        if mode == "bridge":
            return {"error": "Selecting a Quad Cortex requires direct USB-HID."}
        if all(d["device_id"] != target for d in backend.list_devices()):
            return {"error": "The selected Quad Cortex is unavailable. Run list_connected_devices()."}
        mode = "direct"
    else:
        _require_single_bridge_device()

    bridge_running = mode == "auto" and _bridge_running()
    if mode == "auto":
        if bridge_running:
            mode = "bridge"
        elif not backend.bridge_supported():
            mode = "direct"               # only one mode here — nothing to ask
        else:
            return {"question": "How should I connect to the Quad Cortex?",
                    "options": {
                        "bridge": "I launch the instrumented Cortex Control myself; "
                                  "the app and MCP then share the device (recommended "
                                  "— GUI verification works too). ~20s cold start.",
                        "direct": "Exclusive USB-HID, no app running. Faster, but no "
                                  "Cortex Control GUI alongside."},
                    "next": "Ask the user, then call connect(mode='bridge') or "
                            "connect(mode='direct')."}
    if mode == "bridge":
        if not backend.bridge_supported():
            return {"error": _NO_BRIDGE}
        os.environ.pop("QC_BRIDGE", None)   # undo a prior direct-mode override
        if not bridge_running and not _bridge_running():
            err = _launch_bridge()
            if err:
                return {"error": err}
        elif sys.platform == "win32":
            import time
            err = _wait_shared_handle(time.time() + 12)
            if err:
                return {"error": err}
        if sys.platform == "win32":
            os.environ["QC_SHARE"] = "1"    # alongside the app = a shared handle
    elif mode == "direct":
        # A selected device is checked in _conn immediately before opening it.
        if (not target or quit_app) and _editor_running():
            if not quit_app:
                alt = (" or use mode='bridge' to share its session."
                       if backend.bridge_supported() else ".")
                return {"error": "Cortex Control is running and holds the device. "
                                 "Pass quit_app=True to quit it and connect direct"
                                 + alt}
            _quit_cortex()
            if not target:
                _require_cortex_closed()
        os.environ.pop("QC_SHARE", None)
        os.environ["QC_BRIDGE"] = "0"     # _conn() honors this: force direct
    return _connected_status(_conn(), mode)


def _connected_status(qc, mode, *, reconnected=False):
    name = f" [{qc.custom_name}]" if qc.custom_name else ""
    riding = qc.shared and getattr(qc, "riding", False)
    if qc.shared:
        # A shared handle either rides the app's live session or, with the app
        # shut, runs its own.
        how = ("shared handle, riding Cortex Control's session" if riding
               else "shared handle, own session (Cortex Control not connected)")
    else:
        how = "daemon" if qc.attached else "interposer" if qc.bridge else "exclusive"
    status = "Reconnected" if reconnected else "Connected"
    out = {"status": f"{status} ({mode}, {how}). CorOS {qc.firmware or '?'}"
                     f"{name}, protocol generation {qc.protocol_version}."}
    if qc.device_id:
        out["device_id"] = qc.device_id
    if riding:
        # Two independent writers on one HID endpoint can interleave reports.
        out["caution"] = (
            "Sharing the device with a running Cortex Control. Reads and "
            "writes both work, but the two of you are independent writers on "
            "one endpoint: a multi-report message from each side can "
            "interleave (~97% of the app's traffic is single-report, so this "
            "is narrow but real). For preset building/saving, prefer "
            "connect(mode='direct', quit_app=True). If Cortex Control quits, "
            "its heartbeat goes with it: disconnect() then connect() again.")
    return out


@mcp.tool()
def disconnect() -> str:
    """Disconnect from the Quad Cortex (releases the HID device so Cortex
    Control can use it again)."""
    _disconnect()
    return "Disconnected."


@mcp.tool()
def device_info() -> dict:
    """Firmware, device identity, and which protocol features this unit supports.

    `firmware` is the CorOS version (the device reports it in the oddly-named
    `zenos_git_hash`); `protocol_generation` is the wire schema the MCP picked
    for it, and `features` lists the version-gated capabilities. Read-only."""
    qc = _conn()
    v = qc.read_state("Version")
    info = _fields(v)
    info.update({
        "firmware": qc.firmware or info.get("zenos_git_hash", "?"),
        "device_name": qc.custom_name or "",
        "device_type": qc.device_type or "",
        "device_id": qc.device_id,
        "protocol_generation": qc.protocol_version,
        "protocol_generation_verified": getattr(qc, "protocol_version_verified", True),
        "features": {name: P.supports(name, qc.protocol_version) for name in sorted(P.FEATURES)},
    })
    return info


@mcp.tool()
def get_current_preset() -> dict:
    """Read the currently loaded preset and its full signal chain (blocks, grid
    positions, and tweaked parameters) directly from the device — the same full
    state Cortex Control loads on boot. dsp_layout decodes core assignments and
    includes the raw layout and recompile words. Use cpu_load for inhibition.
    A block's raw_params lists parameters
    returned as wire values when display conversion fails. scene_assigned_parameters
    gives the actual assignment flags, including for lane sub-blocks. Pedal-controlled
    blocks report bypass="expression" and bypass_pedal instead of live scene flags.
    Read-only."""
    qc = _conn()
    bp = qc.get_current_preset()
    if bp is None:
        return {"note": "no preset returned; device may be mid-load — retry."}
    return _preset_summary(bp)


@mcp.tool()
def get_preset_midi_out() -> dict:
    """Read Preset MIDI Out for the currently loaded preset. Read-only.

    Returns the preset-load slots and raw MIDI fields, including empty slots.
    Recognized footswitch groups use numeric wire sources. Unmapped slots and
    layouts are returned as raw lists.
    """
    from .preset import describe_midi_out

    qc = _conn()
    position = qc.get_setlist_position()
    bp = qc.get_current_preset()
    if bp is None:
        return {"note": "no preset returned; device may be mid-load — retry."}
    if qc.get_setlist_position() != position:
        return {"error": "The active preset changed during the MIDI Out read; retry."}
    result = {**describe_midi_out(bp), "preset_position": position}
    if qc.protocol_version == "4.2":
        result["message_types"] = midi.TYPES
    return result


@mcp.tool()
def set_preset_midi_out_value(preset_name: str, source: int, slot: int,
                              expected: dict[str, int], value: int,
                              preset_position: dict, confirm: bool = False) -> dict:
    """WRITE: change the value of one existing MIDI Out slot in the working preset.

    Pass preset_position and the expected raw fields from get_preset_midi_out. Source -1 is preset load,
    0–7 are footswitches, and 8–9 are expression pedals. Slot is zero-based.
    Changes the PC number, CC value or maximum of a toggle or expression message.
    Verifies by readback. Does not switch or save the preset.
    """
    if not confirm:
        return {"error": "Set confirm=True to apply the MIDI Out edit."}
    try:
        return _conn().set_preset_midi_out_value(
            preset_name, source, slot, expected, value, preset_position)
    except QCError as exc:
        return {"error": str(exc)}


@mcp.tool()
def midi_guide(topic: str = "all", mini: bool = False) -> dict:
    """Offline CorOS 4.2 MIDI reference for DAW integration. Choose all, setup,
    settings, presets, cc, grid, clock, out, daw (Ableton Live, Logic Pro, REAPER),
    troubleshooting or links. Set mini=True for Mini switch pages and banks.
    No connection or MIDI messages required."""
    from .midi_guide import guide
    return guide(topic, mini)


@mcp.tool()
def midi_preset_address(slot: str, setlist: int, channel: int = 1, mini: bool = False) -> dict:
    """Offline MIDI calculator for a display slot like 17B. Setlist 0 factory,
    1 My Presets, 2–12 user. Use mini=True for banks of four. Returns the
    ordered CC0, CC32 and PC messages and one-based DAW equivalents. Sends nothing."""
    from .midi_guide import address
    try:
        return address(slot, setlist, channel, mini)
    except ValueError as exc:
        return {"error": str(exc)}


@mcp.tool()
def midi_daw_check(channel: int = 1, clock_source: str = "none") -> dict:
    """Read-only 4.2 DAW checks. Inspect QC MIDI ports, channel, Thru and clock.
    Set clock_source to daw, qc or none. Cannot inspect DAW track routing.
    No MIDI messages are sent and no settings are changed."""
    if not 1 <= channel <= 16 or clock_source not in ("daw", "qc", "none"):
        return {"error": "Use channel 1–16 and clock_source daw, qc or none"}
    qc = _conn()
    try:
        cfg = midi.settings(qc)
    except QCError as exc:
        return {"error": str(exc)}
    issues = []
    ports = {}
    try:
        ports = midi.host_ports()
        for label, names in ports.items():
            if len(names) != 1:
                issues.append(f"Expected one QC port for {label}. Check USB and OS MIDI routing.")
    except (ImportError, RuntimeError, OSError) as exc:
        issues.append(f"Cannot inspect host ports. Check the midi extra and OS MIDI service. {exc}")
    if not cfg["midi_over_usb"]:
        issues.append("Enable MIDI over USB for a USB DAW connection.")
    if cfg["midi_channel"] not in (0, channel):
        issues.append(f"Route DAW output to QC channel {cfg['midi_channel']}.")
    if cfg["midi_thru"]:
        issues.append("Check Thru and DAW echo. MCP USB sends require Thru off.")
    incoming = cfg["midi_clock_in_enabled"]
    outgoing = cfg["midi_clock_out"] in (2, 3)
    tempo = get_tempo()
    if incoming and outgoing:
        issues.append("Both clock directions are enabled. Check for a feedback loop.")
    if clock_source == "daw":
        if not incoming:
            issues.append("Enable QC clock input and send MIDI Clock from the DAW.")
        if not tempo.get("external_clock_present"):
            issues.append("No incoming tempo detected. Start DAW transport and recheck.")
        if tempo.get("external_midi_clock_out_of_range"):
            issues.append("Incoming tempo is outside the QC range.")
    if clock_source == "qc" and (not outgoing or incoming):
        issues.append("Select USB clock output and disable clock input on the QC.")
    if clock_source == "qc" and not cfg["internal_midi_clock_enabled"]:
        issues.append("Enable the QC internal clock to supply tempo.")
    return {"device": qc.device_type, "firmware": qc.firmware, "settings": cfg,
            "ports": ports, "tempo": tempo, "issues": issues}


@mcp.tool()
def get_midi_settings() -> dict:
    """Read global CorOS 4.2 MIDI IN/OUT settings. Keep the result as expected
    for set_midi_settings. Channel 0 is Omni. Clock output 0/1/2/3 is off/DIN/USB/both.
    MIDI Thru 0/1/2 is off/on/merge. Merge is read-only on the Mini."""
    try:
        return midi.settings(_conn())
    except QCError as exc:
        return {"error": str(exc)}


@mcp.tool()
def set_midi_settings(expected: dict, changes: dict, confirm: bool = False) -> dict:
    """WRITE global CorOS 4.2 MIDI settings. Pass the entire get_midi_settings
    result as expected, and just changed keys in changes. midi_channel 0–16,
    midi_clock_out 0–3, midi_thru 0–2 (Mini accepts only 0 or 1), or booleans midi_over_usb,
    ignore_duplicate_pc, internal_midi_clock_enabled and midi_clock_in_enabled.
    These persist independently of preset saves. Keep previous for restoration."""
    if not confirm:
        return {"error": "Set confirm=True to change global MIDI settings"}
    try:
        return midi.update_settings(_conn(), expected, changes)
    except QCError as exc:
        return {"error": str(exc)}


@mcp.tool()
def set_preset_midi_out(preset_name: str, preset_position: dict, source: int, slot: int,
                        expected: dict[str, int], message: dict, confirm: bool = False) -> dict:
    """WRITE one working-preset MIDI Out slot on 4.2 without saving. Pass the
    identity and expected five raw slot fields from get_preset_midi_out. Source
    -1=load, 0–7=A–H, 8–9=EXP. Slots 0–11. message uses kind and channel 1–16.
    cc_absolute adds cc and value (EXP uses minimum, maximum instead of value).
    Footswitches also accept cc_toggle with cc, minimum, maximum or cc_relative
    with cc for encoder turns. pc uses bank_msb, bank_lsb and program (null=Off).
    Use {"kind":"none"} alone to clear. Readback verifies both message lists.
    For CC Relative only, param2 tracks the last encoder turn. Pass the original
    five fields even after turning the encoder. Other assignment changes abort."""
    if not confirm:
        return {"error": "Set confirm=True to edit a MIDI slot"}
    try:
        return _conn().edit_midi_slot(preset_name, source, slot, expected, preset_position,
                                      message=message)
    except QCError as exc:
        return {"error": str(exc)}


@mcp.tool()
def send_midi_cc(controller: int, value: int, channel: int = 1, confirm: bool = False) -> dict:
    """WRITE a MIDI Control Change to the connected 4.2 QC over USB.
    Controller and value are 0–127. Some CCs change global settings or presets.
    Returns transmission status only. Requires one QC with MIDI Thru off."""
    if not confirm or not (0 <= controller <= 127 and 0 <= value <= 127):
        return {"error": "Provide controller and value 0–127 and confirm=True"}
    try:
        return midi.send(_conn(), [(0, [0xB0, controller, value])], channel)
    except (QCError, RuntimeError) as exc:
        return {"error": str(exc)}


@mcp.tool()
def send_midi_pc(program: int, channel: int = 1, bank_msb: int | None = None,
                 bank_lsb: int | None = None, confirm: bool = False) -> dict:
    """WRITE a USB MIDI Program Change (0–127), optionally preceded by Bank
    Select CC 0 (group 0–1) and CC 32 (setlist 0–12). Switches the loaded preset."""
    if (not confirm or not 0 <= program <= 127 or bank_msb is not None and bank_msb not in range(2)
            or bank_lsb is not None and bank_lsb not in range(13)):
        return {"error": "Check program, bank numbers and confirm=True"}
    events = [(0, [0xB0, cc, v]) for cc, v in ((0, bank_msb), (32, bank_lsb)) if v is not None]
    try:
        return midi.send(_conn(), events + [(0, [0xC0, program])], channel)
    except (QCError, RuntimeError) as exc:
        return {"error": str(exc)}


@mcp.tool()
def midi_control(action: str, row: int | None = None, column: int | None = None,
                 enabled: bool | None = None, channel: int = 1, confirm: bool = False) -> dict:
    """WRITE via USB MIDI on 4.2. Actions previous/next step through a setlist
    (CC63). looper_editor opens/closes Looper X (CC48). gate, block, mute and
    solo use CC65–68 and zero-based row 0–3, column 0–7 for block. enabled=True
    turns on the gate, block, mute, solo or editor. False bypasses or disables.
    Without confirmation, preview the CC only. Sending does not prove a state change."""
    try:
        cc, value = midi.control(action, row, column, enabled)
    except QCError as exc:
        return {"error": str(exc)}
    if not confirm:
        return {"controller": cc, "value": value, "sent": 0}
    return send_midi_cc(cc, value, channel, confirm=True)


@mcp.tool()
def midi_clip(data_base64: str, channel: int | None = None, confirm: bool = False) -> dict:
    """Preview a base64-encoded .mid command clip (CC/PC only). WRITE with
    confirm=True to play to the QC using file timing. Optionally remap channels.
    Inspect before sending. Clips can change presets and global settings."""
    try:
        events = midi.clip_events(data_base64)
        if not confirm:
            return {"sent": 0, "events": events, "duration": events[-1][0]}
        return midi.send(_conn(), events, channel)
    except (QCError, RuntimeError) as exc:
        return {"error": str(exc)}


@mcp.tool()
def main_menu(category: str | None = None, item: str | None = None, pinned: bool | None = None,
              remember: bool = False, confirm: bool = False) -> dict:
    """Inspect the 4.2 QC main menu from the grid or menu. Temporarily navigates
    the touchscreen and restores the original category. WRITE with confirm=True
    and remember=True to keep a category, or specify an exact item and pinned=True
    in its source category to pin. Use category=Pinned and pinned=False to remove."""
    from .qc_menu import main_menu as operate
    if (item or pinned is not None or remember) and not confirm:
        return {"error": "Set confirm=True to edit shortcuts or the remembered category"}
    try:
        return operate(_conn(), category, item, pinned, remember)
    except (QCError, ValueError, KeyError, StopIteration) as exc:
        return {"error": str(exc) or "Unrecognized QC menu layout"}


@mcp.tool()
def recall_preset(position: int, setlist_key: str = "", is_factory: bool = False,
                  capture_seconds: float = 3.0) -> dict:
    """WRITE: load a preset by setlist position (0-based). Changes the active
    preset on the device. setlist_key defaults to the CURRENT folder — the device
    REQUIRES folder_key on SetlistPosition UPDATE (a folderless recall is silently
    refused: it answers with the unchanged position). Verifies the recall landed."""
    qc = _conn()
    try:
        bp, _ = qc.recall_verified(setlist_key, position, is_factory,
                                   timeout_s=capture_seconds)
    except UnconfirmedWrite as exc:
        return {"status": "unconfirmed", "error": str(exc), "requested": position}
    except QCError as exc:
        return {"error": str(exc), "requested": position}
    return {"recalled_position": position, "preset": _preset_summary(bp)}


@mcp.tool()
def set_master_volume(volume: float, engaged: bool = True) -> str:
    """WRITE: set the device's master output volume, 0.0-1.0.

    This is the physical big knob, not a preset value — it is global, survives
    preset changes, and is not saved into a preset. `engaged=False` releases the
    knob without changing the level."""
    volume = float(volume)
    if not 0.0 <= volume <= 1.0:
        raise ToolError("Master volume must be between 0.0 and 1.0 (use 0.5 for 50%).")
    qc = _conn()
    m = P.message_class("MasterVolume")(action=P.ACTION["UPDATE"],
                                        request_id=qc.next_request_id(),
                                        volume=volume, engaged=engaged)
    qc.send("MasterVolume", m)
    return f"Master volume set to {volume}."


@mcp.tool()
def predict_preset_resources(spec: dict) -> dict:
    """Offline CorOS 4.2 estimate for a full build_preset spec or get_current_preset result.
    Reports CPU, memory and DMA pressure, lower-row routing costs on Core 2,
    sidechain and link limits, unknown models and risk to the gate or Global EQ.
    Reuses matching dsp_layout masks when available. Does not connect or change
    the device. Placement is an estimate.
    Verify with cpu_load after a build, especially for splits and sidechains."""
    return resources.predict(spec)


@mcp.tool()
def cpu_load(detail: bool = True) -> dict:
    """READ DSP load. The headline is a four-core average on CorOS 4.2.
    Detail includes per-core CPU, peak CPU, DMA, heap use and error flags,
    plus inhibited Global EQ and input gate flags (null if unavailable).
    Rows 0-1 use cores 1-2, rows 2-3 use 3-4. Block costs are resource weights,
    not percentages. Compare total_percent before and after each edit.
    Delete redundant blocks to reduce DSP use. Bypass retains them."""
    return telemetry.sample(_conn(), detail=detail)


@mcp.tool()
def block_meter(hold_s: float = 1.5) -> dict:
    """READ peak and last gain reduction in dB for metered blocks on the grid.
    Play during the window (0.1 to 10 seconds). Missing samples, e.g. on bypassed
    blocks, have null readings. With shared_meter_stream=true the existing stream
    may omit cells or repeat cached values. Close the other meter and measure again
    for a full reading. Includes four-core diagnostics. See docs/METERS.md."""
    return telemetry.sample(_conn(), meters=True, hold_s=hold_s)


# IOMeter port fields, grouped as the hardware presents them. Each entry is
# (label, level field, limiter field or None). The headphones carry a SINGLE
# `hp_limiter_active` flag for both channels, not one per channel.
_METER_PORTS = [
    ("input_1", "input_1", None), ("input_2", "input_2", None),
    ("return_1", "return_1", None), ("return_2", "return_2", None),
    ("xlr_1", "xlr_1", "xlr_1_limiter"), ("xlr_2", "xlr_2", "xlr_2_limiter"),
    ("out_3", "out_3", "out_3_limiter"), ("out_4", "out_4", "out_4_limiter"),
    ("send_1", "send_1", None), ("send_2", "send_2", None),
    ("hp_l", "hp_l", None), ("hp_r", "hp_r", None),
]
# The grid-side taps, i.e. what the preset feeds each output before the output stage.
_METER_GRID = ["grid_xlr_1", "grid_xlr_2", "grid_out_3", "grid_out_4",
               "grid_send_1", "grid_send_2"]
_METER_USB_OUT = ["usb_output_%d%s" % (n, s) for n in (1, 2, 3, 4) for s in ("l", "r")]
_METER_USB_IN = ["usb_input_%d%s" % (n, s) for n in (1, 2, 3, 4) for s in ("l", "r")]

# IOMeter levels are already on a dB scale: value = 1 + dB/40, 0 at -40 dBFS and below,
# 1.0 at full scale (measured with a tone over USB, CorOS 4.1.1, docs/METERS.md). Jack
# and grid_* fields go past 1.0 when the output is over full scale; USB fields stop at 1.0.
METER_FLOOR_DB = -40.0
METER_CEIL_DB = 12.0


def _meter_db(level):
    """IOMeter value -> dB of full scale (1 + dB/40). None for 0: at or below -40."""
    if level is None or level <= 0:
        return None
    return round(METER_FLOOR_DB * (1.0 - float(level)), 1)


@mcp.tool()
def output_meter(hold_s: float = 1.0, detail: bool = False) -> dict:
    """READ the device's live output meters (IOMeter telemetry) over a hold window.

    Returns per-port {peak, last} — the way to answer "is signal reaching the outputs?"
    and "is this preset clipping?" without guessing from the grid. Ports: input_1/2,
    return_1/2, xlr_1/2, out_3/4, send_1/2, hp_l/hp_r; detail=True adds the grid-side
    taps and all USB channels.

    `hold_s` is a peak-hold window: frames come only while sound moves (about 11 a
    second), so a longer hold catches transients a single frame would miss. Play while
    it runs.

    Levels come back as the raw value the device sends and as dB of full scale: the raw
    value is already a dB scale, 1 + dB/40 (0 = -40 dB or below, 1.0 = full scale).
    `over_full_scale` lists the ports whose peak went past 1.0 (jack and grid fields do;
    USB fields stop at 1.0). Limiter reduction is estimated separately from the four
    analog output bars (1.0 at rest). The raw headphone flag is true even at rest
    and cannot establish limiting. See docs/METERS.md."""
    qc = _conn()
    msgs = qc.latest_broadcast("IOMeter", hold_s=hold_s)
    if not msgs:
        # IOMeter is not in the handshake's subscribe list, so a session that never
        # asked gets nothing. Cortex Control sends this CREATE on connect; do the
        # same and listen again rather than reporting a dead meter.
        try:
            m = P.message_class("IOMeter")()
            m.action = P.ACTION["CREATE"]
            m.request_id = qc.next_request_id()
            qc.send("IOMeter", m)
        except Exception as e:                                # noqa: BLE001
            return {"note": "no IOMeter update captured",
                    "hint": "could not subscribe to the meter stream: %s" % e}
        msgs = qc.latest_broadcast("IOMeter", hold_s=max(hold_s, 1.5))
    if not msgs:
        return {"note": "no IOMeter update captured",
                "subscribed": True,
                "hint": ("Subscribed and still nothing. The QC only sends meter frames "
                         "while audio is actually moving — a silent rig produces none, "
                         "so treat this as a resting state and play something. If it "
                         "persists while playing, the session may be stale: "
                         "disconnect() then connect().")}

    def fold(field):
        vals = [float(getattr(m, field, 0.0) or 0.0) for m in msgs]
        pk = max(vals)
        return {"peak": round(pk, 5), "last": round(vals[-1], 5),
                "peak_db": _meter_db(pk), "last_db": _meter_db(vals[-1])}

    ports = {label: fold(lvl) for label, lvl, _lim in _METER_PORTS}
    reduction = {}
    for label, _, lim in _METER_PORTS:
        if lim:
            values = (telemetry.limiter_reduction(m, lim) for m in msgs)
            reduction[label] = max((v for v in values if v is not None), default=None)
    limiters = {k: v is not None and v > 0 for k, v in reduction.items()}
    out = {"samples": len(msgs), "hold_s": hold_s, "ports": ports,
           "limiters": {**limiters, "hp": None}, "any_limiting": any(limiters.values()),
           "limiter_reduction_db": reduction, "hp_limiter_active_raw": msgs[-1].hp_limiter_active,
           "scale": {"raw": "dB scale: 1 + dB/40, 0 at -40 dB and below",
                     "db_floor": METER_FLOOR_DB, "db_ceiling": METER_CEIL_DB}}
    if detail:
        out["grid"] = {f: fold(f) for f in _METER_GRID}
        out["usb_out"] = {f: fold(f) for f in _METER_USB_OUT}
        out["usb_in"] = {f: fold(f) for f in _METER_USB_IN}
    over = [k for k, v in ports.items() if v["peak"] > 1.0]
    over += [k for k, v in out.get("grid", {}).items() if v["peak"] > 1.0]
    out["over_full_scale"] = over
    return out


# ---------------------------------------------------------------- audio tools ----
# All of these need the optional audio extra: pip install -e '.[audio]'
def _audio_err(e):
    return {"error": str(e),
            "hint": "install the audio extra:  pip install -e '.[audio]'"}


@mcp.tool()
def audio_devices() -> dict:
    """LIST audio devices and flag the Quad Cortex USB audio interface.

    The QC enumerates as 8 in / 8 out at a fixed 48 kHz. Device indices move as other
    interfaces come and go, so everything else here resolves the device BY NAME."""
    try:
        from . import audio_io
        devs = audio_io.list_devices()
    except Exception as e:
        return _audio_err(e)
    qc = [d for d in devs if d["is_quad_cortex"]]
    out = {"devices": devs, "quad_cortex": qc[0] if len(qc) == 1 else None}
    if not qc:
        out["hint"] = (audio_io.WINDOWS_AUDIO_HINT if sys.platform == "win32"
                       else "No Quad Cortex found — connect it over USB.")
    else:
        try:
            audio_io.require_unambiguous(_audio_device_id())
        except RuntimeError as exc:
            out["quad_cortex"] = None
            out["hint"] = str(exc)
    return out


@mcp.tool()
def sample_arm(threshold_dbfs: float = -40.0, max_seconds: float = 30.0,
               silence_seconds: float = 1.5) -> dict:
    """ARM the reference-riff recorder — a looper pedal for the measurement stimulus.

    Records the DRY DI (host USB inputs 1/2), so the riff is the raw instrument, not
    something already coloured by a preset. Recording AUTO-STARTS on the first note
    above `threshold_dbfs` and AUTO-STOPS after `silence_seconds` of quiet (or at
    `max_seconds`, or on sample_stop). Returns immediately; poll sample_status.

    Record once per guitar/pickup setting — the sample is reused for every preset, and
    that is what makes the loudness comparisons between presets valid."""
    try:
        from . import audio_io
        return audio_io.sampler().arm(threshold_dbfs=threshold_dbfs,
                                      max_seconds=max_seconds,
                                      silence_seconds=silence_seconds,
                                      device_id=_audio_device_id())
    except Exception as e:
        return _audio_err(e)


@mcp.tool()
def sample_status() -> dict:
    """POLL the reference recorder: state (idle/armed/recording/done), seconds captured
    and a live input level in dBFS. Use it to tell the player when to start."""
    try:
        from . import audio_io
        return audio_io.sampler().status()
    except Exception as e:
        return _audio_err(e)


@mcp.tool()
def sample_stop(path: str = "") -> dict:
    """STOP the reference recording (the pedal's second press), trim the silence off
    both ends with short fades, save 24-bit/48 kHz WAV, and report duration, peak and
    LUFS. Defaults to ~/.qc-mcp/reference_di.wav."""
    try:
        from . import audio_io
        return audio_io.sampler().stop(path=path or None)
    except Exception as e:
        return _audio_err(e)


@mcp.tool()
def sample_discard() -> dict:
    """DISCARD the current take and return to idle (the recorder's undo)."""
    try:
        from . import audio_io
        return audio_io.sampler().discard()
    except Exception as e:
        return _audio_err(e)


@mcp.tool()
def measure_loudness(seconds: float = 6.0, channels: list | None = None,
                     perceived: bool = False) -> dict:
    """MEASURE what the device is putting out: integrated LUFS (BS.1770), short-term
    LUFS, true peak (dBTP), RMS and sample peak. `perceived=True` adds ISO 532-1
    Zwicker N5/N50 in relative sones — closer to the ear for dense high-gain tones, but
    it costs roughly 0.9x realtime, so leave it off for routine measurements.

    Captures host USB inputs 5/6 by default: those come from dedicated Grid USB output
    blocks, so the reading is free of the analog output stage and master volume. Host
    inputs 3/4 follow the analog outputs and would fold master volume into the number.
    Route the lane you want to measure to USB 5/6 (out_portid=14) first.

    A capture that is digital silence is reported as such with an error — on macOS a
    DENIED microphone permission returns silence rather than failing, and that must
    never be mistaken for a quiet preset."""
    try:
        from . import audio_io, loudness
        chans = tuple(channels) if channels else audio_io.DEFAULT_MEASURE_CHANNELS
        data, rate = audio_io.record(seconds, channels=chans, device_id=_audio_device_id())
        out = loudness.analyze(data, rate, perceived=perceived)
        out["channels_recorded"] = list(chans)
        if out.get("silent") and all(c >= 5 for c in chans):
            # 5-8 carry ONLY what a grid output block is routed to, so silence here
            # usually means no lane targets them — not a permission problem. Say the
            # likely cause first; chasing the wrong one costs an afternoon.
            out["error"] = (
                "digital silence on USB %s. These channels carry only what a Grid USB "
                "output block feeds them, so the usual cause is that no lane is routed "
                "there — set the measured lane's out_portid to 14 (USB 5/6), which "
                "measure_preset and the leveling tools do for you. If a lane IS routed "
                "and it is still silent, then suspect microphone permission: on macOS a "
                "denied grant returns silence rather than failing."
                % "/".join(str(c) for c in chans))
        return out
    except Exception as e:
        return _audio_err(e)


@mcp.tool()
def measure_preset(perceived: bool = False, di_path: str = "",
                   in_channels: list | None = None, out_channels: list | None = None) -> dict:
    """PLAY the reference riff into the current preset and measure what comes back.

    Sends the sample to host USB outputs 5/6, which land on The Grid's USB Input 5/6 —
    so the lane you want to measure must take USB 5/6 as its input (in_portid=12) and
    send its output to USB 5/6 (out_portid=14). Set both routes for this measurement
    and put the routing back afterwards.

    Host outputs 1-4 are REFUSED: they bypass The Grid and go straight to the analog
    jacks, i.e. full-level audio into whatever the player is monitoring on."""
    try:
        from . import audio_io, loudness
        path = di_path or audio_io.DEFAULT_SAMPLE_PATH
        import os as _os
        if not _os.path.exists(path):
            return {"error": "no reference sample at %s" % path,
                    "hint": "record one first: sample_arm(), play a riff, sample_stop()"}
        stim, rate = audio_io.load_wav(path)
        rec, rate = audio_io.play_and_record(
            stim, rate=rate,
            out_channels=tuple(out_channels) if out_channels
            else audio_io.DEFAULT_REAMP_CHANNELS,
            in_channels=tuple(in_channels) if in_channels
            else audio_io.DEFAULT_MEASURE_CHANNELS,
            device_id=_audio_device_id())
        out = loudness.analyze(rec, rate, perceived=perceived)
        out["stimulus"] = path
        out["stimulus_s"] = round(stim.shape[0] / float(rate), 2)
        return out
    except Exception as e:
        return _audio_err(e)


def _batch_setlist(qc, setlist_key):
    from . import audio_io
    audio_io.require_unambiguous(getattr(qc, "device_id", None))
    if setlist_key:
        return setlist_key, setlist_key.startswith("/opt/neuraldsp/")
    pointer = qc.require_setlist_position()
    return pointer["folder_key"], pointer["is_factory"]


@mcp.tool()
def compare_presets(reference_position: int = -1, positions: list | None = None,
                    setlist_key: str = "", di_path: str = "", row: int = 0,
                    perceived: bool = False) -> dict:
    """COMPARE presets against a reference — is the difference LEVEL or TONE?

    Plays the same riff through each preset and reports, per preset: the loudness gap in
    dB, a 9-band spectral balance difference, crest factor, and a verdict saying whether
    trimming would fix it. A tone difference is not fixable by leveling, and trying is
    how a preset ends up both wrong and quiet.

    `reference_position=-1` uses the current preset as the reference. Measurements
    switch presets and temporarily change routing. They do not apply or save trims."""
    try:
        from . import autolevel as leveling, loudness as L, audio_io  # noqa: F401
    except Exception as e:
        return _audio_err(e)
    qc = _conn()

    def _measure_here(expected):
        in_row, out_row = leveling.measurement_rows(qc)
        with leveling.reamp_routing(qc, in_row=in_row, out_row=out_row, expected=expected):
            from . import audio_io as A
            import os as _os
            path = di_path or A.DEFAULT_SAMPLE_PATH
            if not _os.path.exists(path):
                raise RuntimeError("no reference sample at %s — record one with "
                                   "sample_arm()" % path)
            stim, rate = A.load_wav(path)
            rec, rate = A.play_and_record(stim, rate=rate, device_id=getattr(qc, "device_id", None))
            return L.analyze(rec, rate, perceived=perceived, spectrum=True)

    try:
        audio_io.require_unambiguous(getattr(qc, "device_id", None))
        if reference_position >= 0 or positions:
            setlist_key, factory = _batch_setlist(qc, setlist_key)
        expected = leveling.require_active(qc)
        if reference_position >= 0:
            _, expected = qc.recall_verified(setlist_key, int(reference_position), factory)
        ref = _measure_here(expected)
        if ref.get("error"):
            return {"error": ref["error"]}
        rows = []
        for pos in (positions or []):
            _, expected = qc.recall_verified(setlist_key, int(pos), factory)
            got = _measure_here(expected)
            if got.get("error"):
                rows.append({"position": int(pos), "error": got["error"]})
                continue
            delta = None
            if ref.get("lufs_integrated") is not None and got.get("lufs_integrated") is not None:
                delta = round(got["lufs_integrated"] - ref["lufs_integrated"], 2)
            spec = L.compare_spectra(ref.get("spectral_balance") or {},
                                     got.get("spectral_balance") or {})
            rows.append({
                "position": int(pos),
                "lufs": got.get("lufs_integrated"),
                "level_delta_db": delta,
                "crest_db": got.get("crest_db"),
                "spectral_diff": spec["bands"],
                "verdict": L.verdict(delta, spec),
            })
    except Exception as e:
        return {"error": str(e)}
    return {"reference": {"position": (reference_position if reference_position >= 0
                                       else "current"),
                          "lufs": ref.get("lufs_integrated"),
                          "crest_db": ref.get("crest_db"),
                          "spectral_balance": ref.get("spectral_balance")},
            "presets": rows,
            "note": "report only — no trim or save was applied"}


@mcp.tool()
def suggest_levels(positions: list | None = None, target_lufs: float = -18.0,
                   metric: str = "lufs", setlist_key: str = "",
                   di_path: str = "", row: int = 0) -> dict:
    """REPORT-ONLY: measure presets and report the correction each needs, in dB.

    Recalls each preset and temporarily changes routing to play and measure the riff.
    Restores routing after measuring. Use level_preset / level_setlist to
    apply. `metric="perceived"` levels by Zwicker loudness instead of LUFS, which suits
    a setlist mixing dense high-gain presets with cleans (slower: ~0.9x realtime).

    `positions` defaults to the current preset only. Record a reference riff first."""
    try:
        from . import autolevel as leveling
    except Exception as e:
        return _audio_err(e)
    qc = _conn()
    rows = []
    try:
        if not positions:
            res = leveling.level_current(qc, target=target_lufs, metric=metric,
                                         row=row, di_path=di_path or None,
                                         dry_run=True)
            rows.append({"position": "current", **_level_row(res)})
        else:
            setlist_key, factory = _batch_setlist(qc, setlist_key)
            for pos in positions:
                _, expected = qc.recall_verified(setlist_key, int(pos), factory)
                res = leveling.level_current(qc, target=target_lufs, metric=metric,
                                             row=row, di_path=di_path or None,
                                             dry_run=True, expected=expected)
                rows.append({"position": int(pos), **_level_row(res)})
    except Exception as e:
        return {"error": str(e), "measured": rows}
    vals = [r["measured"] for r in rows if r.get("measured") is not None]
    return {"target": target_lufs, "metric": metric, "presets": rows,
            "spread": (round(max(vals) - min(vals), 2) if len(vals) > 1 else None),
            "note": "report only — no trim or save was applied"}


def _level_row(res):
    return {"measured": (res.get("iterations") or [{}])[0].get("measured"),
            "correction_db": res.get("suggested_db"),
            "true_peak_dbtp": (res.get("iterations") or [{}])[0].get("true_peak_dbtp"),
            "error": res.get("error")}


@mcp.tool()
def level_preset(target_lufs: float = -18.0, metric: str = "lufs",
                 tolerance: float = 0.5, max_iterations: int = 4, row: int = 0,
                 di_path: str = "", save: bool = False, apply: bool = False) -> dict:
    """LEVEL the current preset: measure, trim, re-measure until it lands on target.

    REPORTS ONLY unless apply=True. Moving somebody's faders is a separate decision
    from telling them what a preset needs, so it has to be asked for. Even with
    apply=True nothing reaches the preset FILE until save=True.

    The correction goes to a Gain block at the end of the measured lane (added if
    absent) — amp master, cab and drive are never touched. A true-peak guard backs the
    trim off rather than pushing the preset into the output limiter.

    Leaves the preset DIRTY unless save=True. Returns every iteration so you can see the
    convergence. The reamp routing is restored even if the run fails."""
    try:
        from . import autolevel as leveling
    except Exception as e:
        return _audio_err(e)
    qc = _conn()
    try:
        expected = leveling.require_active(qc)
        out = leveling.level_current(qc, target=target_lufs, metric=metric,
                                     tolerance=tolerance, max_iterations=max_iterations,
                                     row=row, di_path=di_path or None,
                                     dry_run=not apply, expected=expected)
    except Exception as e:
        return {"error": str(e)}
    if save and out.get("written") and not out.get("error"):
        try:
            out["saved"] = _saved_message(qc.save_verified(overwrite=True, expected=expected))
        except Exception as e:
            out["save_error"] = str(e)
    return out


@mcp.tool()
def level_scenes(target_lufs: float = -18.0, scenes: list | None = None,
                 metric: str = "lufs", tolerance: float = 0.5, row: int = 0,
                 di_path: str = "", save: bool = False, dry_run: bool = False,
                 trim: str = "gain", peak_ceiling_dbtp: float | None = None) -> dict:
    """LEVEL each SCENE of the current preset independently.

    WRITE unless dry_run=True. Measures selected scenes (default: all eight). trim='lane'
    writes the final lane's scene Volume without using a grid cell; trim='gain' keeps the
    trailing Gain block workflow. Lane trim requires one final output lane.
    Unmeasurable scenes are skipped. A failed scene switch
    stops the write. peak_ceiling_dbtp (LUFS only, at most -1) lowers the shared target
    as needed for the most dynamic measured scene. Measure again to check the result.

    Per-scene values require the parameter to be assigned to scenes first; that is done
    for you. Returns to the original scene if the same preset is still active."""
    try:
        from . import autolevel as leveling
    except Exception as e:
        return _audio_err(e)
    qc = _conn()
    try:
        expected = leveling.require_active(qc)
        out = leveling.level_scenes(qc, scenes=scenes, target=target_lufs,
                                    metric=metric, tolerance=tolerance, row=row,
                                    di_path=di_path or None, dry_run=dry_run, expected=expected,
                                    trim=trim, peak_ceiling_dbtp=peak_ceiling_dbtp)
    except Exception as e:
        return {"error": str(e)}
    if save and out.get("written") and not out.get("error"):
        try:
            out["saved"] = _saved_message(qc.save_verified(overwrite=True, expected=expected))
        except Exception as e:
            out["save_error"] = str(e)
    return out


@mcp.tool()
def level_setlist(positions: list, setlist_key: str = "", target_lufs: float = -18.0,
                  metric: str = "lufs", tolerance: float = 0.5, row: int = 0,
                  di_path: str = "", per_scene: bool = False,
                  save: bool = False) -> dict:
    """LEVEL several presets in sequence — the unattended pass over a setlist.

    Recalls each position, levels it (per preset, or per scene when per_scene=True),
    optionally saves, and moves on. Stops at the first device error and reports what was
    done up to that point rather than carrying on blindly.

    Measure first with suggest_levels to see the corrections before anything is written."""
    try:
        from . import autolevel as leveling
    except Exception as e:
        return _audio_err(e)
    qc = _conn()
    done, failed = [], None
    try:
        setlist_key, factory = _batch_setlist(qc, setlist_key)
    except (QCError, RuntimeError) as exc:
        return {"presets": [], "aborted_at": str(exc)}
    for pos in positions:
        try:
            _, expected = qc.recall_verified(setlist_key, int(pos), factory)
            if per_scene:
                res = leveling.level_scenes(qc, target=target_lufs, metric=metric,
                                            tolerance=tolerance, row=row,
                                            di_path=di_path or None, expected=expected)
            else:
                res = leveling.level_current(qc, target=target_lufs, metric=metric,
                                             tolerance=tolerance, row=row,
                                             di_path=di_path or None, expected=expected)
            entry = {"position": int(pos), "converged": res.get("converged"),
                     "final_delta_db": res.get("final_delta_db"),
                     "final_trim_db": res.get("final_trim_db"),
                     "limited": res.get("limited", False), "error": res.get("error")}
            if save and res.get("written") and not res.get("error"):
                entry["saved"] = _saved_message(qc.save_verified(overwrite=True, expected=expected))
            done.append(entry)
            if res.get("error"):
                failed = "preset %s: %s" % (pos, res["error"])
                break
        except Exception as e:
            failed = "preset %s: %s" % (pos, e)
            break
    return {"target": target_lufs, "metric": metric, "per_scene": per_scene,
            "presets": done, "aborted_at": failed,
            "note": ("routing is restored after every preset; presets not listed were "
                     "not touched")}


@mcp.tool()
def switch_scene(scene: int) -> str:
    """WRITE: switch the active scene (0–7 = A–H) within the current preset.
    Scenes store per-block parameter values and bypass states."""
    _conn().confirm_scene(scene)
    return f"Switched to scene {'ABCDEFGH'[scene] if 0 <= scene < 8 else scene}."


@mcp.tool()
def switch_preset(position: int = 0, setlist_key: str = "/media/p4/Presets/My Presets",
                  is_factory: bool = False, downloads_cloud_id: str = "",
                  plugin_key: str = "") -> dict:
    """WRITE: switch the active preset. Addressing depends on the source:
      * My Presets / Factory: setlist_key + position (0-based) [+ is_factory].
      * Downloads (cloud):     downloads_cloud_id = the preset's cloud_id (from
                               search_directory's 'key'/list). folder+position do NOT
                               work for Downloads.
      * Plugin banks:          plugin_key = the preset's 'key' from search_directory
                               or current_preset_position, as given (usually
                               "<folder>/<name>.pb", not always: never build it
                               from the name).
    Returns the signal chain from a fresh grid read after confirming the preset identity."""
    qc = _conn()
    try:
        bp, _ = qc.recall_verified("" if plugin_key else setlist_key, position,
                                   is_factory, downloads_cloud_id, plugin_key)
    except QCError as exc:
        return {"loaded": False, "error": str(exc)}
    return {"loaded": True, "preset": _preset_summary(bp)}


# Performance-mode id map (Mode(14)) — FULLY captured live, ids 0-8.
#   BASE:   0=Preset, 1=Scene, 2=Stomp.
#   HYBRID: 3-8 = a "top row A-D / bottom row E-H" pairing of two base modes. The row
#           order is part of the id, following id = 3 + 2*top + bottom_rank (bottom_rank
#           = 0/1 = which of the two OTHER base modes sits on the bottom, lower id first):
#             3=Preset/Scene 4=Preset/Stomp | 5=Scene/Preset 6=Scene/Stomp |
#             7=Stomp/Preset 8=Stomp/Scene.  A hybrid always combines exactly 2 modes
#           (one per footswitch row). All nine ids verified on-device.
_BASE = {"preset": 0, "scene": 1, "stomp": 2}
MODES = dict(_BASE, hybrid=6,
             **{f"{a}+{b}": v for a, b, v in (
                 ("preset", "scene", 3), ("preset", "stomp", 4),
                 ("scene", "preset", 5), ("scene", "stomp", 6),
                 ("stomp", "preset", 7), ("stomp", "scene", 8))},
             **{f"{a}/{b}": v for a, b, v in (
                 ("preset", "scene", 3), ("preset", "stomp", 4),
                 ("scene", "preset", 5), ("scene", "stomp", 6),
                 ("stomp", "preset", 7), ("stomp", "scene", 8))})
MODE_NAMES = {0: "Preset", 1: "Scene", 2: "Stomp",
              3: "Preset+Scene Hybrid (Preset top A-D / Scene bottom E-H)",
              4: "Preset+Stomp Hybrid (Preset top A-D / Stomp bottom E-H)",
              5: "Scene+Preset Hybrid (Scene top A-D / Preset bottom E-H)",
              6: "Scene+Stomp Hybrid (Scene top A-D / Stomp bottom E-H)",
              7: "Stomp+Preset Hybrid (Stomp top A-D / Preset bottom E-H)",
              8: "Stomp+Scene Hybrid (Stomp top A-D / Scene bottom E-H)"}


@mcp.tool()
def get_mode() -> dict:
    """Read the current performance mode (footswitch behavior) and the mode cycle.
    Mode(14) READ. Returns {mode, mode_name, available_modes:[ids], cycle:[names]} —
    `available_modes` is the Preset/Scene/Stomp/Hybrid cycle the device steps through
    (BANK DOWN+TEMPO on the unit). Read-only. Ids: 0=Preset, 6=Scene+Stomp Hybrid."""
    m = _conn().read_state("Mode", timeout_ms=3000)
    if m is None:
        return {"note": "no Mode reply"}
    avail = [int(x) for x in m.available_modes.modes] if m.HasField("available_modes") else []
    return {"mode": int(m.mode), "mode_name": MODE_NAMES.get(int(m.mode), f"#{m.mode}"),
            "available_modes": avail,
            "cycle": [MODE_NAMES.get(i, f"#{i}") for i in avail]}


@mcp.tool()
def switch_mode(mode) -> dict:
    """WRITE: set the active performance mode (footswitch behavior). Accepts a name
    ('preset', 'hybrid'/'scene+stomp') or a raw numeric id. Mode(14) UPDATE {mode};
    the device echoes it. The target must be in the preset's available_modes cycle
    (see get_mode) — switching to an unavailable mode is refused. Confirmed ids:
    0=Preset, 6=Scene+Stomp Hybrid."""
    mid = MODES.get(str(mode).lower()) if not isinstance(mode, int) else mode
    if mid is None:
        return {"error": f"unknown mode {mode!r}. Known: {sorted(set(MODES))} or an id."}
    qc = _conn()
    avail = []
    cur = qc.read_state("Mode", timeout_ms=2000)
    if cur is not None and cur.HasField("available_modes"):
        avail = [int(x) for x in cur.available_modes.modes]
    if avail and mid not in avail:
        return {"error": f"mode {mid} not in this preset's cycle {avail} — set the "
                         "cycle first with set_mode_cycle(...)."}
    qc.set_mode(mid)
    return {"mode": mid, "mode_name": MODE_NAMES.get(mid, f"#{mid}")}


@mcp.tool()
def set_mode_cycle(modes: list) -> dict:
    """WRITE: set which performance modes the footswitch cycle steps through
    (Modes Configuration). Mode(14) UPDATE {available_modes{modes:[...]}}; e.g.
    [0, 6] = Preset <-> Scene+Stomp Hybrid. Accepts names or ids. NOTE: if the
    currently-active mode is dropped from the cycle, the device falls back to Preset
    (0) — confirmed live. Ids: 0=Preset, 6=Scene/Stomp hybrid, 8=Stomp/Scene (swapped
    rows). Does not itself change the active mode (call switch_mode after)."""
    ids = []
    for x in modes:
        v = MODES.get(str(x).lower()) if not isinstance(x, int) else x
        if v is None:
            return {"error": f"unknown mode {x!r} in {modes}."}
        ids.append(v)
    _conn().set_mode_cycle(ids)
    return {"available_modes": ids,
            "cycle": [MODE_NAMES.get(i, f"#{i}") for i in ids]}


# Measured 2026-09-09 on a QC (CorOS 4.1.0), reading the device against Cortex
# Control's own I/O panel: input 1 stored 0.0 with the app showing Instrument,
# input 2 stored 1.0 with the app showing Mic (a condenser, 48V on, +25 dB trim).
# This was a 3-position guess before — {0: instrument, 0.5: mic, 1.0: line} —
# which reported that mic input as a LINE input. 0.5 has never been observed;
# anything that is not one of the two measured values says so rather than being
# rounded into a name.
#
# Measured on a FULL Quad Cortex. The Quad Cortex Mini has no input-type switch
# at all, so on an ATMA the field is not a user-facing control and these names
# should not be trusted — report what is stored, do not act on it.
INPUT_TYPES = {0.0: "instrument", 1.0: "mic"}


def _input_type_name(value):
    """The port's input type, or `unknown(v)` for a value nobody has measured."""
    v = float(value)
    for known, name in INPUT_TYPES.items():
        if abs(v - known) < 0.01:
            return name
    return f"unknown({v:.3f})"


@mcp.tool()
def get_io_settings() -> dict:
    """Read the hardware I/O port settings: inputs (level, type, impedance/Z-mode,
    ground lift, plugged), outputs (level, mute, ground lift), headphones, USB,
    input/output pairing and MIDI settings on 4.2.

    Input type is 0.0=Instrument or 1.0=Mic on the full-size Quad Cortex combo
    inputs. Other devices report the raw value when present."""
    qc = _conn()
    io = qc.read_message("IOSettings")
    if io is None or not io.HasField("settings"):
        return {"note": "no IO settings returned"}
    s = io.settings
    def ins(p):
        input_type = p.input_type if p.HasField("input_type") and math.isfinite(p.input_type) else None
        if input_type is not None and qc.device_type == "QC" and p.input_port_id in (1, 2):
            input_type = _input_type_name(input_type)
        return {"port": p.input_port_id, "plugged": p.plugged,
                "level": round(p.level, 3),
                "type": input_type,
                "impedance": round(p.input_zmode, 3) if p.HasField("input_zmode") else None,
                "ground_lift": bool(p.ground_lift)}
    def outs(p):
        return {"port": p.output_port_id, "plugged": p.plugged,
                "level": round(p.level, 3), "mute": p.mute,
                "ground_lift": bool(p.ground_lift)}
    result = {
        "input_pairing_xlr1_2": io.xlr1_2_linked,
        "output_pairing_3_4": io.out3_4_linked,
        "inputs": [ins(p) for p in s.in_port],
        "outputs": [outs(p) for p in s.out_port],
        "headphones": ({"level": round(s.hp_port.level, 3),
                        "plugged": s.hp_port.plugged} if s.HasField("hp_port") else None),
        "usb": ({"level": round(s.usb_port.level, 3),
                 "dry_wet": round(s.usb_port.dry_wet, 3)} if s.HasField("usb_port") else None),
    }
    if qc.protocol_version == "4.2" and qc.protocol_version_verified:
        try:
            result["midi"] = midi.settings(qc)
        except QCError as exc:
            result["midi_error"] = str(exc)
    return result


def _norm(model_hash, param_index, display_value, warnings=None):
    """Convert a display value to the catalog-defined wire representation."""
    wire = catalog.to_norm(model_hash, param_index, display_value)
    if warnings is not None:
        limits = catalog.display_range(model_hash, param_index)
        if limits and not limits[0] <= float(display_value) <= limits[1]:
            sent = catalog.to_display(model_hash, param_index, wire)
            warnings.append(f"Model {model_hash} param {param_index}: {display_value} limited to {sent:g}.")
    return wire


def _wire_parameters(model_hash, params, warnings):
    wire = []
    for key, value in (params or {}).items():
        index = int(key)
        wire.append((index, _norm(model_hash, index, value, warnings)))
    return wire


class _GridError(QCError, ToolError):
    """Preserve QCError for Python callers and expose expected grid errors to MCP."""


def _check_block(row, column, device_hash):
    if not (0 <= row < 4 and 0 <= column < 8 and int(device_hash) > 0):
        raise _GridError("expected a positive device hash and a cell in the 4×8 grid")
    catalog.require_model(device_hash)


def _add_verified(qc, row, column, device_hash):
    qc.add_block(device_hash, row=row, column=column)
    _verify_block(qc, row, column, device_hash)


def _verify_block(qc, row, column, device_hash, file_key=None):
    # Grid echoes can match the same model elsewhere. Check before writing parameters.
    bp = qc.get_current_preset()
    cell = f"row {row}, column {column}"
    if bp is None or row >= len(bp.chains):
        raise _GridError(f"could not verify block at {cell}; inspect the grid before retrying")
    models = bp.chains[row].models
    if column >= len(models) or not models[column].hash:
        raise _GridError(f"device did not place the block at {cell} (possibly not enough DSP)")
    if models[column].hash != int(device_hash):
        raise _GridError(f"unexpected block at {cell}: expected {device_hash}, found {models[column].hash}")
    if file_key is not None:
        capture = device_hash in (qc.CAPTURE_V1, qc.CAPTURE_V2)
        index = qc.CAPTURE_FILE_NAME_PARAM if capture else qc.IR_PATH_PARAM
        params = models[column].params
        values = params[index].param_values if index < len(params) else ()
        stored = values[0].string_value if values else ""
        # Only captures append a display name to their 64-character key.
        if (stored[:64] if capture else stored) != file_key:
            raise _GridError(f"the block at {cell} did not load the requested file")


@mcp.tool()
def build_preset(spec: dict, clear: bool = True) -> dict:
    """Build a whole preset from a spec (the way to create multiamp-class presets
    from a prompt). Clears the grid then lays out chains/blocks/routing/splitters
    and sets params. Grid is 4 rows x 8 columns; rows 1&3 = Path A, 2&4 = Path B.

    spec = {
      "name": "My Rig",
      "chains": [
        { "row": 0, "in_port": 1, "out_port": 16,
          "splitter": {"split_col": -1, "mix_col": 6},   # optional (parallel)
          "mixer": true,                                  # optional
          "blocks": [
            {"col": 1, "hash": 27, "params": {"0": 5.0}}, # params are DISPLAY values,
            {"col": 3, "hash": 1166}                       #   keyed by param index
          ] } ] }

    Find device hashes with find_devices. Returns the resulting topology.
    WRITE. Does not persist until you save; spec `name` is NOT applied to the live
    grid (preset names live on the preset FILE) — pass it to save_preset /
    save_preset_as, which is what actually names the preset."""
    # Resolve display values before clearing the grid or adding any blocks.
    chains = []
    warnings = []
    for chain in spec.get("chains", []):
        blocks = [(block, _wire_parameters(block["hash"], block.get("params"), warnings))
                  for block in chain.get("blocks", [])]
        chains.append((chain, blocks))
    qc = _conn()
    for chain, blocks in chains:
        for block, _ in blocks:
            _check_block(chain.get("row", 0), block["col"], block["hash"])
    if clear:
        qc.clear_grid()
        import time
        time.sleep(0.3)
    import time
    for ch, blocks in chains:
        row = ch.get("row", 0)
        if ch.get("in_port") is not None or ch.get("out_port") is not None:
            qc.set_routing(row, ch.get("in_port"), ch.get("out_port")); time.sleep(0.06)
        sp = ch.get("splitter")
        if sp:
            qc.set_split_points(row, sp.get("split_col", -1),
                                sp.get("mix_col", -1)); time.sleep(0.06)
        for blk, params in blocks:
            _add_verified(qc, row, blk["col"], blk["hash"])
            time.sleep(0.06)
            for index, value in params:
                qc.set_param(row, blk["col"], index, value)
                time.sleep(0.03)
    time.sleep(0.5)
    bp = qc.get_current_preset()
    result = _preset_summary(bp) if bp else {"note": "built; read-back pending"}
    if warnings:
        result["warnings"] = warnings
    return result


@mcp.tool()
def add_block(row: int, column: int, device_hash: int, params: dict | None = None) -> str:
    """WRITE: place and verify a device block at grid (row 0-3, column 0-7). params = {param
    index: DISPLAY value}. Use find_devices for hashes."""
    warnings = []
    wire = _wire_parameters(device_hash, params, warnings)
    qc = _conn()
    _check_block(row, column, device_hash)
    _add_verified(qc, row, column, device_hash)
    import time
    for index, value in wire:
        time.sleep(0.05)
        qc.set_param(row, column, index, value)
    return " ".join([f"Added {catalog.name_of(device_hash)} at row{row} col{column}.", *warnings])


@mcp.tool()
def add_capture(row: int, column: int, capture_key: str = "", capture_name: str = "",
                version: str = "", query: str = "") -> dict:
    """WRITE: place a Neural Capture block at grid (row, column) and load a capture
    into it. Provide either capture_key (+capture_name) from search_directory, OR a
    `query` to look one up by name in the on-device captures. version 'v1'|'v2' picks
    the V1/V2 capture block; blank = the capture's own (its catalog entry says which,
    search_directory's 'capture_version'), else 'v1'. The capture must already be on
    the device (factory, or downloaded via Cortex Cloud)."""
    from . import directory
    hit = None
    if query and not capture_key:
        hits = directory.search(_catalog(), query, category="captures", limit=1)
        if not hits:
            return {"error": f"no on-device capture matches {query!r}"}
        hit = hits[0]
        capture_key = hit["key"]; capture_name = hit["name"]
    if not capture_key:
        return {"error": "provide capture_key (from search_directory) or query"}
    if not version:
        hit = hit or directory.find_capture(_catalog(), capture_key)
        version = directory.capture_version(hit) if hit else "v1"
    qc = _conn()
    block = qc.CAPTURE_V2 if str(version).lower() in ("v2", "2") else qc.CAPTURE_V1
    _check_block(row, column, block)
    qc.set_capture(row, column, capture_key, capture_name, version=version)
    _verify_block(qc, row, column, block, capture_key)
    return {"placed": "Neural Capture", "version": version, "row": row, "column": column,
            "capture": capture_name or capture_key[:12]}


@mcp.tool()
def add_ir(row: int, column: int, ir_key: str = "", ir_name: str = "",
           stereo: bool = False, query: str = "") -> dict:
    """WRITE: place an IR-loader block at grid (row, column) and load an impulse
    response. Provide ir_key (a `CIR_…` key from search_directory category='irs')
    +ir_name, OR a `query` to look one up by name. stereo picks the mono/stereo loader.
    The IR must already be on the device."""
    from . import directory
    if query and not ir_key:
        hits = directory.search(_catalog(), query, category="irs", limit=1)
        if not hits:
            return {"error": f"no on-device IR matches {query!r}"}
        ir_key = hits[0]["key"]; ir_name = hits[0]["name"]
    if not ir_key:
        return {"error": "provide ir_key (from search_directory category='irs') or query"}
    qc = _conn()
    block = qc.IR_SINGLE_ST if stereo else qc.IR_SINGLE_M
    _check_block(row, column, block)
    qc.set_ir(row, column, ir_key, ir_name, stereo=stereo)
    _verify_block(qc, row, column, block, ir_key)
    return {"placed": "IR loader", "stereo": stereo, "row": row, "column": column,
            "ir": ir_name or ir_key}


@mcp.tool()
def add_split(row: int, split_col: int = 0, mix_col: int = -1) -> str:
    """WRITE: set a lane's split/mix points — COLUMN indices, not percentages.
    split_col = the column the signal branches BEFORE (put it after the shared blocks);
    mix_col = the column the branch merges back at, or -1 for a no-merge tap (feeds the
    row below without polluting this lane — the shared-front trick). (-1, -1) removes
    the split. See build_preset's `splitter` and the build-preset-routing skill."""
    qc = _conn()
    qc.set_split_points(row, int(split_col), int(mix_col))
    return f"Lane {row} split at col {split_col}, mix at col {mix_col}."


@mcp.tool()
def set_splitter_balance(row: int, balance: float) -> dict:
    """WRITE and verify an existing Balance splitter on grid row 0 or 2.
    0 sends to A, 0.5 centers, and 1 sends to B. Use 1 for a serial handoff
    to the next row; center attenuates the branch. Does not change the routing,
    splitter type, or other controls. Save separately to persist the edit."""
    try:
        value = _conn().set_splitter_balance(row, balance)
    except QCError as exc:
        return {"error": str(exc)}
    return {"row": row, "balance": value}


@mcp.tool()
def set_lane_routing(row: int, in_portid: int | None = None, out_portid: int | None = None) -> str:
    """WRITE: set a grid lane's input/output routing (portids). in=1 main input, out=19
    main output; 0 = idle. Mirrors clear_grid's clean routing."""
    _conn().set_routing(row, in_portid=in_portid, out_portid=out_portid)
    return f"Routed lane {row}: in={in_portid} out={out_portid}."


@mcp.tool()
def set_input_gate(row: int, enabled: bool | None = None,
                   noise_reduction: float | None = None) -> dict:
    """WRITE and verify the input gate of a grid lane (row 0–3).
    Set noise_reduction in percent (0–100), enabled, or both. Omitted controls
    are unchanged. Scene-assigned controls apply to the active scene. Does not save."""
    import time
    if not 0 <= row < 4:
        raise ToolError("row must be 0 to 3")
    if enabled is None and noise_reduction is None:
        raise ToolError("pass enabled, noise_reduction or both")
    changes = {}
    if noise_reduction is not None:
        if not 0 <= noise_reduction <= 100:
            raise ToolError("noise_reduction must be between 0 and 100 percent")
        changes[0] = noise_reduction / 100
    if enabled is not None:
        changes[1] = 0.0 if enabled else 1.0  # BYPASS
    qc = _conn()

    def read():
        bp = qc.get_current_preset()
        controls = bp.chains[row].input_control if bp is not None and row < len(bp.chains) else ()
        if not controls or controls[0].hash != 28000 or len(controls[0].params) < 2:
            raise _GridError(f"could not read an input gate on row {row}")
        params = controls[0].params[:2]
        scene = qc._active_scene() if any(p.scene_mode for p in params) else None
        values = []
        for param in params:
            i = scene if param.scene_mode else 0
            if (i >= len(param.param_values) or not param.param_values[i].HasField("float_value")
                    or not 0 <= param.param_values[i].float_value <= 1):
                raise _GridError(f"could not read input gate values on row {row}")
            values.append(param.param_values[i].float_value)
        return scene, values

    scene, before = read()
    try:
        for step, (index, value) in enumerate(changes.items()):
            if step and scene is not None and qc._active_scene() != scene:
                raise QCError("the scene changed")
            qc.set_lane_param(row, "input_control", index, value)
            time.sleep(0.05)
        current, after = read()
        if current != scene:
            raise QCError("the scene changed")
        if any(not math.isclose(value, changes.get(i, before[i]), abs_tol=1e-5)
               for i, value in enumerate(after)):
            raise QCError("values differ from the requested settings")
    except QCError as exc:
        raise _GridError(f"Input gate edit unconfirmed on row {row}: {exc}. Check before retrying.") from exc
    return {"row": row, "enabled": after[1] < 0.5, "noise_reduction": round(after[0] * 100, 1)}


@mcp.tool()
def set_lane_output(row: int, pan: float | None = None, volume: float | None = None,
                    mute: bool | None = None, solo: bool | None = None) -> str:
    """WRITE: set a grid lane's output (Lane Output Control): pan (0.0=hard L, 0.5=
    center, 1.0=hard R), volume (0.0-1.0), mute, solo. Pan independent lane
    outputs here. If the branches merge, use set_mixer for their individual
    pans. Panning the output row moves the whole mix.
    A scene-assigned control takes the value on the active scene. For explicit scene
    Volume edits in dB, use set_lane_output_scenes."""
    qc = _conn()
    import time
    # LaneOutputControl param order: VOLUME=0, PAN=1, MUTE=2, SOLO=3
    updates = [(0, volume), (1, pan)]
    if mute is not None:
        updates.append((2, 1.0 if mute else 0.0))
    if solo is not None:
        updates.append((3, 1.0 if solo else 0.0))
    done = {}
    for idx, val in updates:
        if val is not None:
            qc.set_lane_param(row, "output_control", idx, float(val))
            done[{0: "volume", 1: "pan", 2: "mute", 3: "solo"}[idx]] = float(val)
            time.sleep(0.05)
    return f"Set lane {row} output {done}."


@mcp.tool()
def set_lane_output_scenes(row: int, values_db: list[float | None]) -> dict:
    """WRITE and verify a final lane Volume in dB for scenes A–H.
    Pass one to eight values in order, within -40 to +12 dB. Use null to skip
    a scene. Assigns Volume to scenes if needed and restores the active scene.
    This trims the finished signal after the effects and does not save the preset."""
    lo, hi = catalog.SYMBOLIC["MIN_MIXER_DB"], catalog.SYMBOLIC["MAX_MIXER_DB"]
    changes = {i: v for i, v in enumerate(values_db) if v is not None}
    if not changes or len(values_db) > 8 or any(not lo <= v <= hi for v in changes.values()):
        return {"error": f"specify up to eight scene values in {lo:g} to {hi:g} dB"}
    try:
        wire = {i: catalog.to_norm(23000, 0, v) for i, v in changes.items()}
        result = _conn().set_lane_volume_scenes(row, wire)
    except QCError as exc:
        return {"error": str(exc)}
    return {"row": row, "volume_db": [round(catalog.to_display(23000, 0, v), 3) for v in result]}


@mcp.tool()
def set_mixer(row: int, level_a: float | None = None, pan_a: float | None = None,
              level_b: float | None = None, pan_b: float | None = None, phase: bool | None = None,
              mixer_level: float | None = None, column: int = 0) -> str:
    """WRITE: set the MIXER at a lane's merge point (the magenta 'M' node created by
    a split whose mix_col >= 0). pan_a/pan_b: 0.0=hard L, 0.5=center, 1.0=hard R —
    this is how you get STEREO WIDTH from a merged multi-amp rig (pan A left, B right).
    A = the main lane, B = the branch that merges in. Levels are 0.0-1.0.
    PAN SCALE (verified on-device): the QC displays pan as 0-50 per side, so the
    reading is (0.5 - value) * 100 — pan_a=0.25 shows "25 L", 0.375 shows "13 L",
    and 0.0/1.0 are hard L/R shown as "50". For 20 L and 20 R, use 0.3 and 0.7.
    The mixer belongs to the lane and has no grid cell in get_current_preset's
    `blocks`. Use the row containing the split. set_parameter targets grid cells."""
    qc = _conn()
    import time
    # Mixer param order: LEVEL A=0, PAN A=1, LEVEL B=2, PAN B=3, PHASE=4, MIXER LEVEL=5
    names = {0: "level_a", 1: "pan_a", 2: "level_b", 3: "pan_b",
             4: "phase", 5: "mixer_level"}
    updates = [(0, level_a), (1, pan_a), (2, level_b), (3, pan_b),
               (4, None if phase is None else (1.0 if phase else 0.0)),
               (5, mixer_level)]
    done = {}
    for idx, val in updates:
        if val is not None:
            qc.set_lane_param(row, "mixer", idx, float(val), column=column)
            done[names[idx]] = float(val)
            time.sleep(0.05)
    if not done:
        return "No mixer values given (nothing sent)."
    return f"Set lane {row} mixer {done}."


@mcp.tool()
def set_preset_meta(name: str | None = None, tempo: int | None = None, default_scene: int | None = None,
                    scene_labels: list | None = None, scene_colors: list | None = None) -> str:
    """WRITE: set preset metadata on the LIVE preset. scene_labels / scene_colors (up
    to 8 entries for scenes A-H; None entries skipped, "" clears) use the VERIFIED
    SceneLabel/SceneColor ops. `name` cannot be set live — preset names live on the
    preset file; pass it to save_preset / save_preset_as instead (ignored here with a
    warning). tempo/default_scene are best-effort (unverified op). Unlabeled scenes
    that hold scene data show as "Undefined" on the device — label the ones you use."""
    _conn().set_preset_meta(tempo=tempo, default_scene=default_scene,
                            scene_labels=scene_labels, scene_colors=scene_colors)
    out = f"Set preset meta: scene_labels={scene_labels} scene_colors={scene_colors}"
    if tempo is not None or default_scene is not None:
        out += f" tempo={tempo} default_scene={default_scene} (best-effort/unverified)"
    if name is not None:
        out += (f". NOTE: name={name!r} NOT applied — names are set by the save op; "
                "pass it to save_preset/save_preset_as.")
    return out + "."


def _bank_label(position: int, device_type: str | None = None) -> str:
    """Human bank/slot label for a 0-based setlist position. The Quad Cortex Mini
    (device_type 'ATMA') banks presets in 4s (slots A-D) to match its 4 footswitches,
    so position 9 is 3B; the full Quad Cortex banks in 8s (A-H), making 9 = 2B. Recall
    positions are the same 0-based index either way — only the displayed label differs."""
    per_bank = 4 if (device_type or "").upper() == "ATMA" else 8
    return f"{position // per_bank + 1}{'ABCDEFGH'[position % per_bank]}"


@mcp.tool()
def list_empty_slots(setlist_key: str = "/media/p4/Presets/My Presets",
                     limit: int = 8) -> dict:
    """Free ("Unsaved") preset positions in a setlist folder — the SAFE build targets
    (never build over a named preset). A setlist is a fixed 256-slot table; free slots
    are listed with an EMPTY name. Positions map to banks per device: the full QC banks
    in 8s (0-7 = 1A-1H, 8-15 = 2A-2H, …); the Quad Cortex Mini banks in 4s (0-3 = 1A-1D,
    8-11 = 3A-3D, so position 9 = 3B). Recall positions are identical — only labels differ.
    Read-only. NOTE `source`: 'snapshot' can be stale — a slot saved since the snapshot
    may still show empty; verify the target with current_preset_position/read if unsure."""
    cur = None    # the slot the user has OPEN — if it's empty, it's the intended target
    dev_type = None
    try:
        conn = _conn()
        dev_type = conn.device_type
        p = conn.get_setlist_position() or {}
        if p.get("folder_key") == setlist_key and not p.get("is_factory"):
            cur = int(p.get("position"))
    except Exception:
        pass
    cat = _catalog()
    for fo in (cat or {}).get("presets", []):
        if fo.get("key") == setlist_key:
            files = fo.get("files", [])
            free = sorted(f["index"] for f in files if not (f.get("name") or f.get("key")))
            def label(i):
                return _bank_label(i, dev_type)
            out = {"setlist": setlist_key, "source": _catalog_source}
            if cur is not None and cur in free:
                free.remove(cur)
                free.insert(0, cur)
                out["recommended"] = {"position": cur, "slot": label(cur),
                                      "why": "currently OPEN on the device and empty — "
                                             "the user likely selected it on purpose; "
                                             "build here (no recall needed)."}
            out["empty_positions"] = [{"position": i, "slot": label(i)}
                                      for i in free[:limit]]
            return out
    out = {"error": f"folder {setlist_key!r} not in the directory catalog",
           "source": _catalog_source}
    if _catalog_source == "empty":
        out["bootstrap"] = _BOOTSTRAP_HINT
    return out


@mcp.tool()
def save_preset_as(name: str, setlist_key: str = "", position: int = -1,
                   overwrite: bool = False) -> dict:
    """WRITE: persist the working grid in a local user setlist position.
    Defaults to the active folder and slot. For a Downloads or plugin preset,
    pass both destination fields. A fresh directory read confirms the destination. Any occupied slot, including one with the requested name,
    requires overwrite=True. Choose a name unused in other slots of the same
    setlist, ignoring case. Reports success after verifying the saved entry."""
    qc = _conn()
    try:
        saved = qc.save_verified(name, setlist_key,
                                 None if position == -1 else position, overwrite)
    except UnconfirmedWrite as exc:
        return {"status": "unconfirmed", "error": str(exc)}
    except QCError as exc:
        return {"error": str(exc)}
    return {"saved_as": saved["name"], "setlist": saved["folder_key"],
            "position": saved["position"], "replaced": saved["replaced"]}


@mcp.tool()
def remove_block(row: int, column: int) -> str:
    """WRITE: remove the block at grid (row, column)."""
    _conn().delete_block(row, column)
    return f"Removed block at row{row} col{column}."


@mcp.tool()
def move_block(from_row: int, from_column: int, to_row: int, to_column: int) -> dict:
    """WRITE: move a block to an empty grid cell using native GridMove.
    Rows 0–3 and columns 0–7 are zero-based. Verifies the block, parameters,
    scene bypass and stomp assignment at the destination. Recheck routing
    after cross-row moves and save separately to persist the edit."""
    try:
        model = _conn().move_block(from_row, from_column, to_row, to_column)
    except QCError as exc:
        return {"error": str(exc)}
    return {"model_hash": model, "name": catalog.name_of(model), "row": to_row, "column": to_column}


@mcp.tool()
def set_parameter(row: int, column: int, param_index: int, display_value: float,
                  device_hash: int = 0) -> str:
    """WRITE and verify a block parameter on the active scene. Supply device_hash for a display value
    such as Hz or ms; the catalog applies the model's unit and taper mapping.
    Without the hash, pass the wire value directly, usually normalized 0–1.
    Only float values are supported. Cabinet mic selectors (1 and 9) require strings.
    Reports the stored value and any limiting applied by the catalog."""
    import time
    from ctypes import c_float

    wire = _norm(device_hash, param_index, display_value) if device_hash else display_value
    if not math.isfinite(c_float(wire).value):
        raise ToolError("the parameter value must be finite")
    qc = _conn()
    where = f"param {param_index} at row{row} col{column}"

    def read():
        model = _model_at(qc, row, column)
        if model is None:
            raise _GridError(f"no readable block for {where}")
        if device_hash and model.hash != device_hash:
            raise _GridError(f"{where} belongs to {catalog.name_of(model.hash)} ({model.hash}), expected {device_hash}")
        if not 0 <= param_index < len(model.params):
            raise _GridError(f"invalid {where}: {catalog.name_of(model.hash)} has {len(model.params)} parameters")
        param = model.params[param_index]
        scene = qc._active_scene() if param.scene_mode else None
        index = scene or 0
        if index >= len(param.param_values) or not param.param_values[index].HasField("float_value"):
            raise _GridError(f"no readable float for {where}")
        return model.hash, scene, param.param_values[index].float_value

    model_hash, scene, _ = read()
    qc.set_param(row, column, param_index, wire)
    time.sleep(0.05)
    try:
        current_hash, current_scene, stored = read()
    except QCError as exc:
        raise _GridError(f"Write unconfirmed: {exc}. Check the grid before retrying.") from exc
    if (model_hash, scene) != (current_hash, current_scene):
        raise _GridError(f"Write unconfirmed: block or scene changed for {where}")
    expected = wire
    if device_hash:
        expected = catalog.to_display(device_hash, param_index, wire)
        stored = catalog.to_display(device_hash, param_index, stored)
    if not math.isclose(stored, expected, rel_tol=1e-5, abs_tol=1e-6):
        raise _GridError(f"Write unconfirmed: {where} reads {stored:g}, expected {expected:g}. Check before retrying.")
    text = f"Set param {param_index} = {stored:g} at row{row} col{column}"
    if device_hash and not math.isclose(expected, display_value, rel_tol=1e-9, abs_tol=1e-9):
        limits = catalog.display_range(device_hash, param_index)
        detail = f"; range {limits[0]:g} to {limits[1]:g}" if limits else ""
        text += f" (requested {display_value:g}{detail})"
    return text + "."


@mcp.tool()
def set_parameter_scenes(row: int, column: int, param_index: int, values: list,
                         device_hash: int = 0) -> str:
    """WRITE: set up to eight scene values A–H and mark the parameter scene-varying.
    Pass device_hash for display units. Without the hash, send wire values directly,
    usually normalized 0–1."""
    warnings = []
    vals = [_norm(device_hash, param_index, v, warnings) if device_hash else v for v in values]
    home = _conn().set_param_scenes(row, column, param_index, vals)
    message = (f"Set param {param_index} across {len(vals)} scenes at row{row} col{column}"
               f"{_scene_note(home)}.")
    return " ".join([message, *warnings])


def _scene_note(scene):
    return f" (active scene: {_switch_name(scene)})" if isinstance(scene, int) else ""


@mcp.tool()
def set_semitones(row: int, column: int, semitones: float = 0.0, mode: str = "",
                  scenes: list | None = None) -> str:
    """WRITE: set a pitch pedal block by semitones — a transpose or a whammy's shift,
    e.g. "transpose down a whole step with the Gojira WOW" is set_semitones(r, c, -2).
    Today the Gojira WOW (hash 18009): its PEDAL is 0-100 % and the shift it gives
    follows MODE — FATSO -12..+12 (the note at 50 %), Blade 1 0..+12, Blade 2 0..+24
    (measured on CorOS 4.1.1, every semitone within 1 cent). `mode` ("FATSO",
    "Blade 1", "Blade 2") picks one; omitted, the block keeps its MODE when the shift
    fits it, else takes the first that fits. `scenes`: up to 8 shifts for scenes A-H
    instead of one (one MODE for all). In FATSO, FATSO MIX 100 % plays the shifted note
    alone (a transpose) and 50 % the note with it: left as it is, its value is reported.
    Requires MODE to be shared across scenes. Verify with get_current_preset.
    """
    if row < 0 or column < 0:
        return "Row and column must be non-negative."
    qc = _conn()
    bp = qc.get_current_preset()
    model = None
    if bp is not None and row < len(bp.chains) and column < len(bp.chains[row].models):
        model = bp.chains[row].models[column]
    sp = catalog.semitone_pedal(model.hash) if model is not None else None
    if not sp:
        what = catalog.name_of(model.hash) if model is not None else "(empty)"
        return (f"row{row} col{column} holds {what}: set_semitones knows the PEDAL of "
                f"{', '.join(catalog.name_of(h) for h in catalog.PEDAL_SEMITONES)} only.")
    mode_index = sp["mode"]
    if mode_index < len(model.params):
        mode_param = model.params[mode_index]
        if mode_param.scene_mode or len(mode_param.param_values) > 1:
            return "MODE is assigned to scenes. Set a shared MODE before using set_semitones."
    shifts = [float(s) for s in (list(scenes)[:8] if scenes else [semitones])]
    modes = sp["modes"]
    fits = lambda k: all(catalog.pedal_from_semitones(model.hash, k, s) is not None for s in shifts)
    spans = _spans(sp)
    now = _mode_step(model, sp)
    if mode:
        step = next((k for k, (n, _lo, _hi) in modes.items() if n.lower() == mode.strip().lower()), None)
        if step is None:
            return f"mode must be one of {', '.join(n for n, _lo, _hi in modes.values())}."
        if not fits(step):
            return f"{modes[step][0]} does not reach {shifts}: {spans} semitones."
    elif now in modes and fits(now):
        step = now
    else:
        step = next((k for k in modes if fits(k)), None)
        if step is None:
            return f"No MODE reaches {shifts}: {spans} semitones."
    if step != now:
        qc.set_param(row, column, sp["mode"], _norm(model.hash, sp["mode"], step))
    pct = [catalog.pedal_from_semitones(model.hash, step, s) for s in shifts]
    wire = [_norm(model.hash, sp["pedal"], p) for p in pct]
    if scenes:
        qc.set_param_scenes(row, column, sp["pedal"], wire)
    else:
        qc.set_param(row, column, sp["pedal"], wire[0])
    said = ", ".join(f"{s:+g} st = {p:.2f} %" for s, p in zip(shifts, pct))
    was = "" if step == now else f" (was {modes.get(now, ('?',))[0]})"
    text = (f"{catalog.name_of(model.hash)} at row{row} col{column}: "
            f"MODE {modes[step][0]}{was}, PEDAL {said}.")
    mix = sp.get("mix")
    if mix is not None and step == sp["mix_mode"]:
        name = catalog.lookup(model.hash)["params"][mix]["name"]
        held = ""
        if mix < len(model.params) and model.params[mix].param_values:
            pct_mix = catalog.to_display(model.hash, mix, model.params[mix].param_values[0].float_value)
            held = f" is {pct_mix:.0f} %"
        text += (f" {name} (param {mix}){held}: 100 % for the shifted note alone, "
                 f"50 % for the note and the shifted one.")
    return text


@mcp.tool()
def assign_expression(row: int, column: int, param_index: int, expression: int,
                      expr_min: float = 0.0, expr_max: float = 1.0) -> str:
    """WRITE: assign a block parameter to an expression pedal — the Quad Cortex's
    per-parameter MIDI handle (the QC has no direct per-parameter MIDI CC mapping;
    expression pedals are the equivalent, driven over MIDI). `expression`: 0 = none
    (clears the assignment), 1 = Expression Pedal 1 (driven by MIDI CC#1), 2 =
    Expression Pedal 2 (MIDI CC#2 — no physical jack, MIDI-only). `expr_min`/`expr_max`
    bound the swept range in NORMALIZED units (0.0-1.0 = full range); the param's value
    then tracks the pedal/CC, so an unfed pedal rests it within that range. Discrete
    dropdown params (e.g. Pitch Correction ROOT/MODE) can be assigned too, not just
    knobs. Verify with get_current_preset — each block reports an `expression` map."""
    if expression not in (0, 1, 2):
        return "expression must be 0 (none), 1 (Exp 1 / CC#1), or 2 (Exp 2 / CC#2)."
    _conn().assign_expression(row, column, param_index, expression, expr_min, expr_max)
    pedal = {0: "cleared", 1: "Exp 1 (CC#1)", 2: "Exp 2 (CC#2)"}[expression]
    return f"Assigned param {param_index} at row{row} col{column} -> {pedal}."


@mcp.tool()
def set_block_bypass(row: int, column: int, bypassed: bool = True,
                     scenes: list | None = None, shared: bool = False) -> str:
    """WRITE: bypass (bypassed=True) or re-enable a block at grid (row, column).
    scenes: omit to apply to the current scene, or pass up to 8 booleans for explicit
    per-scene (A-H) bypass states. Per-scene bypass reads the block's bypass param
    index off the device (it is one past the block's last readable param), assigns it
    to scenes, then writes each scene — verified on amps, captures, reverbs AND delays.
    It walks all 8 scenes (a few seconds) and returns to the scene that was active.
    Per-scene bypass makes the block's footswitch scene-local: a stomp then changes
    only the scene it is pressed in. shared=True undoes that: on/off is shared by
    every scene again, set to `bypassed`. Refuses expression-controlled bypass
    and verifies the requested states against the device before reporting success."""
    try:
        home = _conn().set_block_bypass(row, column, bypassed=bypassed, scenes=scenes,
                                        shared=shared)
    except QCError as exc:
        raise _GridError(str(exc)) from exc
    if shared:
        state = "bypassed in every scene" if bypassed else "enabled in every scene"
    else:
        state = ("bypassed" if (bypassed and scenes is None)
                 else ("per-scene" if scenes else "enabled"))
    return f"Block at row{row} col{column} -> {state}{_scene_note(home)}."


@mcp.tool()
def clear_grid() -> str:
    """WRITE: delete all blocks in the current preset (start from empty)."""
    n = _conn().clear_grid()
    return f"Cleared {n} blocks."


@mcp.tool()
def save_preset(name: str = "", overwrite: bool = False) -> str:
    """WRITE: persist and verify the working grid at the active local slot.
    Pass a name for an empty slot. Saving to an occupied slot requires
    overwrite=True, even when reusing its current name. Other slots in the
    setlist must have different names, ignoring case."""
    return _saved_message(_conn().save_verified(name, overwrite=overwrite))


def _saved_message(saved):
    return f"Saved preset as {saved['name']!r} (pos {saved['position']})."


@mcp.tool()
def find_devices(query: str = "", category: str = "", limit: int = 25) -> list:
    """Search the device catalog (amps, cabs, pedals, …) by name, emulated gear,
    or category. Returns hash/id, name, category, and the real gear it's based on.
    Read-only. Examples: find_devices(category='Guitar Amplifier'),
    find_devices(query='Marshall'), find_devices(query='DLX', category='Amp')."""
    res = catalog.find(query or None, category or None)[:limit]
    out = []
    for m in res:
        row = {"hash": m["id"], "name": m["name"], "category": m["category"],
               "based_on": m["tm"]}
        hint = _semitone_hint(m["id"])
        if hint:
            row["semitones"] = hint
        out.append(row)
    return out


@mcp.tool()
def device_parameters(device_hash: int) -> dict:
    """List a model's zero-based parameter indices, units, ranges and named
    options. Use the hash from find_devices. Dynamic choices depend on routing.
    Hidden slots, meters and placeholders are not ordinary editable controls."""
    model = catalog.lookup(device_hash)
    if not model:
        return {"error": "No such model in the active firmware catalog"}
    params = []
    for i, p in enumerate(model["params"]):
        entry = {k: v for k, v in p.items() if v and k != "step_names"}
        if p["step_names"]:
            entry["options"] = p["step_names"].split(",")
        params.append({"index": i, **entry})
    return {"hash": device_hash, "name": model["name"], "parameters": params}


def _semitone_hint(block_hash):
    """How a measured pitch pedal reads in semitones, for find_devices."""
    sp = catalog.semitone_pedal(block_hash)
    if not sp:
        return None
    names = [p["name"] for p in (catalog.lookup(block_hash) or {}).get("params", [])]
    spans = _spans(sp)
    text = (f"{names[sp['pedal']]} (param {sp['pedal']}) shifts the pitch; {names[sp['mode']]} "
            f"(param {sp['mode']}) sets how far: {spans} semitones. Use set_semitones.")
    if sp.get("mix") is not None:
        text += (f" {names[sp['mix']]} (param {sp['mix']}, {sp['modes'][sp['mix_mode']][0]} only): "
                 f"100 % the shifted note alone (a transpose), 50 % the note and the shifted one.")
    return text


def _spans(sp):
    """ "Blade 2 0..+24, Blade 1 0..+12, FATSO -12..+12" """
    st = lambda v: f"{v:+d}" if v else "0"
    return ", ".join(f"{n} {st(lo)}..{st(hi)}" for n, lo, hi in sp["modes"].values())


def _mode_step(model, sp, scene=0):
    """The MODE step a pitch pedal block holds (in `scene` when it varies by scene)."""
    idx = sp["mode"]
    if idx < len(model.params) and model.params[idx].param_values:
        vals = model.params[idx].param_values
        v = vals[scene].float_value if scene < len(vals) else vals[0].float_value
        return int(round(catalog.to_display(model.hash, idx, v)))
    try:
        return int(float(catalog.lookup(model.hash)["params"][idx]["default"]))
    except (TypeError, ValueError, KeyError, IndexError):
        return None


def _semitones_of(model):
    """{mode, semitones[, scene_semitones]} of a measured pitch pedal block, else None."""
    sp = catalog.semitone_pedal(model.hash)
    if not sp or sp["pedal"] >= len(model.params):
        return None
    vals = model.params[sp["pedal"]].param_values
    if not vals:
        return None

    def shift(scene):
        step = _mode_step(model, sp, scene)
        value = vals[scene] if scene < len(vals) else vals[0]
        pct = catalog.to_display(model.hash, sp["pedal"], value.float_value)
        st = catalog.semitones_from_pedal(model.hash, step, pct)
        return step, (None if st is None else round(st, 2))
    step, st = shift(0)
    out = {"mode": sp["modes"].get(step, ("?",))[0], "semitones": st}
    mode_count = (len(model.params[sp["mode"]].param_values)
                  if sp["mode"] < len(model.params) else 0)
    scene_count = max(len(vals), mode_count)
    if scene_count > 1:
        out["scene_semitones"] = [shift(s)[1] for s in range(scene_count)]
    return out


_catalog_cache = None
_catalog_source = None       # 'device' | 'snapshot' | 'empty' — where the cache came from


def _catalog_file_count(cat):
    from . import directory
    return sum(v["files"] for v in directory.counts(cat).values())


def _load_snapshot(device_id=None):
    import json
    from . import directory
    try:
        with open(directory.snapshot_path(device_id)) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _save_snapshot(cat, device_id=None):
    import json
    from . import directory
    try:
        out = dict(cat)
        out.setdefault("_counts", directory.counts(cat))
        with open(directory.snapshot_path(device_id), "w") as fh:
            json.dump(out, fh, indent=1)
    except (OSError, TypeError):
        pass


def _catalog(refresh=False):
    """Cached device DIRECTORY (presets / IRs / captures). Prefers a live read — which
    works in BOTH bridge and direct mode (one File READ; the device streams the whole
    catalog in ~12s). Falls back to the on-disk snapshot if the live read is worse than
    the snapshot (e.g. interrupted stream). A good live read refreshes the snapshot,
    keeping it warm. Cached per session; refresh=True re-pulls."""
    with _lock:
        return _read_catalog(refresh)


def _read_catalog(refresh):
    global _catalog_cache, _catalog_source
    if _catalog_cache is not None and not refresh:
        if _qc is None and _target_device_id() is None:
            _require_single_bridge_device()
        elif _qc is not None and (_qc.bridge or (_qc.attached and not _qc.device_id)):
            _require_single_bridge_device()
        return _catalog_cache
    device_id = _target_device_id()
    live = None
    try:
        qc = _conn()
    except Exception:
        if device_id is None:
            _require_single_bridge_device()
    else:
        device_id = qc.device_id
        try:
            live = qc.list_directory()
        except Exception:
            pass
    live_n = _catalog_file_count(live) if live else 0
    snap = _load_snapshot(device_id)
    snap_n = _catalog_file_count(snap) if snap else 0
    # Bridge reads often return only a partial trickle (e.g. 0 presets, a few
    # captures), so a nonzero count isn't enough — trust the live read only when it's
    # at least as complete as the snapshot; otherwise use the snapshot. A good live
    # read refreshes the snapshot, keeping it warm for later bridge sessions.
    if live and live_n >= snap_n and live_n > 0:
        _catalog_cache, _catalog_source = live, "device"
        _save_snapshot(live, device_id)
    elif snap and snap_n > 0:
        _catalog_cache, _catalog_source = snap, "snapshot"
    else:
        _catalog_cache = live or {"presets": [], "irs": [], "captures": []}
        _catalog_source = "empty"
    return _catalog_cache


_BOOTSTRAP_HINT = (
    "No directory snapshot yet (interceptor/catalog.json is gitignored — it holds "
    "personal library names). Call directory_summary(refresh=True): the live listing "
    "works in BOTH bridge and direct mode (takes ~15s — the device streams the whole "
    "catalog) and auto-saves the snapshot. Fallback if the live read fails: "
    "tools/gui/dump_catalog.py mines the app's own listing from the interposer log.")


@mcp.tool()
def directory_summary(refresh: bool = False) -> dict:
    """Counts of the on-device DIRECTORY: presets, IRs (impulse responses), and neural
    captures, each as {folders, files}. Read-only. Cached per session. If source is
    'empty', the returned bootstrap hint explains how to (re)generate the snapshot."""
    from . import directory
    with _lock:
        cat = _read_catalog(refresh)
        source = _catalog_source
    out = directory.counts(cat)
    out["source"] = source
    if source == "empty":
        out["bootstrap"] = _BOOTSTRAP_HINT
    return out


@mcp.tool()
def search_directory(query: str = "", category: str = "", limit: int = 30,
                     refresh: bool = False) -> list:
    """Search the on-device DIRECTORY by name. category = 'presets' | 'captures' |
    'irs' (blank = all). Returns items with folder_key + position so a preset hit can
    be loaded via switch_preset(position, setlist_key=folder_key, is_factory=...).
    Capture/IR hits include their content 'key' (hash) used to reference them in a
    block; capture hits also 'capture_version' ('v1'|'v2', the block it goes in).
    Read-only. Examples: search_directory('SRV','presets'),
    search_directory('Laney','captures')."""
    from . import directory
    cat = category or None
    hits = directory.search(_catalog(refresh), query, category=cat, limit=limit)
    out = []
    for h in hits:
        d = {"name": h["name"], "category": h["category"],
             "folder_name": h["folder_name"], "setlist_key": h["folder_key"],
             "position": h["index"], "is_factory": h["is_factory"],
             "is_downloads": h["folder_key"].startswith("cloud-0"),
             "downloads_cloud_id": h.get("cloud_id", ""),
             "author": h["author"], "key": h["key"]}
        if h["category"] == "captures":
            d["capture_version"] = directory.capture_version(h)
        out.append(d)
    return out


@mcp.tool()
def list_favorites(favorites: bool = True, kind: str = "preset") -> list:
    """The device's Favorites (favorites=True) or Recents (favorites=False):
    [{name, folder_name, setlist_key, is_factory, is_plugin}]. Load a preset one
    via switch_preset. CorOS 4.1 keeps three separate lists — `kind` is
    'preset', 'ir' or 'capture' (64 entries each); on 4.0 the device ignores it
    and answers with its single combined list. Read-only."""
    qc = _conn()
    items = qc.list_recents_favorites(favorites=favorites, kind=kind)
    if not items and kind == "preset":
        # bridge read empty -> fall back to the snapshot's captured favorites/recents
        snap = _load_snapshot(qc.device_id) or {}
        items = (snap.get("_favorites") or {}).get(
            "favorites" if favorites else "recents", [])
    return [{"name": it["name"], "folder_name": it["folder_name"],
             "setlist_key": it["folder_key"], "is_factory": it["is_factory"],
             "is_plugin": it["is_plugin"],
             "product_key": it.get("product_key", "")} for it in items]


@mcp.tool()
def list_device_presets(model: str = "", limit: int = 40) -> dict:
    """Device presets (CorOS 4.1+): saved settings for a single device — amp,
    drive, reverb, utility — that can be recalled into any rig. `model` is a
    block name or numeric hash (empty = summarise every model that has presets).
    Read-only; load one with load_device_preset."""
    qc = _conn()
    gate = P.require("model_presets", "Device presets")
    if gate:
        return {"error": gate}
    model_hash = _resolve_model(model) if model else None
    if model and model_hash is None:
        return {"error": f"no device matches {model!r} — try find_devices."}
    presets = qc.list_model_presets(model_hash)
    if model_hash is not None:
        info = catalog.lookup(model_hash) or {}
        return {"model": info.get("name", model), "model_hash": model_hash,
                "count": len(presets),
                "presets": [{"id": p["id"], "name": p["name"],
                             "is_factory": p["is_factory"],
                             "is_default": p["is_default"]}
                            for p in presets[:limit]]}
    by_model = {}
    for p in presets:
        by_model.setdefault(p["model_hash"], []).append(p["name"])
    rows = sorted(by_model.items(), key=lambda kv: -len(kv[1]))[:limit]
    return {"total_presets": len(presets), "models_with_presets": len(by_model),
            "top": [{"model_hash": h,
                     "model": (catalog.lookup(h) or {}).get("name", f"#{h}"),
                     "count": len(names), "examples": names[:5]}
                    for h, names in rows]}


@mcp.tool()
def load_device_preset(row: int, column: int, preset: str,
                       model: str = "", is_factory: bool = True) -> dict:
    """WRITE (CorOS 4.1+): load a device preset onto the block at (row, column),
    replacing that block's parameter settings. `preset` is an id or name from
    list_device_presets; `model` defaults to whatever block currently sits there.
    Sent as a Grid UPDATE with update_type=MODEL_PRESET. Verifies by reading the
    block back."""
    qc = _conn()
    gate = P.require("model_presets", "Device presets")
    if gate:
        return {"error": gate}
    block = _block_at(qc, row, column)
    if block is None:
        return {"error": f"no block at row {row}, column {column}."}
    model_hash = _resolve_model(model) if model else block["hash"]
    if model_hash is None:
        return {"error": f"no device matches {model!r}."}
    choices = qc.list_model_presets(model_hash)
    match = next((p for p in choices
                  if p["id"] == str(preset)
                  or p["name"].lower() == str(preset).lower()), None)
    if match is None:
        return {"error": f"{(catalog.lookup(model_hash) or {}).get('name', model_hash)} "
                         f"has no device preset {preset!r}.",
                "available": [p["name"] for p in choices[:20]]}
    before = block["params"]
    qc.load_model_preset(row, column, model_hash, match["id"],
                         is_factory=match["is_factory"])
    after = _block_at(qc, row, column) or {"params": {}}
    result = {"loaded": match["name"], "id": match["id"],
              "block": (catalog.lookup(model_hash) or {}).get("name"),
              "row": row, "column": column,
              "params_changed": before != after["params"], "params": after["params"]}
    if "raw_params" in after:
        result["raw_params"] = after["raw_params"]
    return result


@mcp.tool()
def list_settings_presets(target: str = "global_eq") -> dict:
    """Global EQ / I/O Settings presets (CorOS 4.1+). `target` is 'global_eq' or
    'io_settings'. These ride pseudo-models in the same device-preset index —
    Global EQ is catalog hash 4004, I/O Settings 31000. Read-only."""
    qc = _conn()
    gate = P.require("model_presets", "Settings presets")
    if gate:
        return {"error": gate}
    model_hash = qc.SETTINGS_MODELS.get(target)
    if model_hash is None:
        return {"error": f"target must be 'global_eq' or 'io_settings', not {target!r}."}
    presets = qc.list_model_presets(model_hash)
    return {"target": target, "model_hash": model_hash, "count": len(presets),
            "presets": [{"id": p["id"], "name": p["name"],
                         "is_factory": p["is_factory"], "is_default": p["is_default"]}
                        for p in presets]}


@mcp.tool()
def load_settings_preset(target: str, preset: str, confirm: bool = False) -> dict:
    """WRITE (CorOS 4.1+): apply a Global EQ or I/O Settings preset.

    **This overwrites global device settings, not preset content** — it affects
    every preset on the unit. `target='io_settings'` in particular rewrites the
    hardware input levels, impedance and types, so it needs `confirm=True`.
    The previous snapshot includes the port fields that `set_io_port` can restore
    and the remaining I/O state for reference. For Global EQ, use `set_global_eq`
    with the returned values."""
    qc = _conn()
    gate = P.require("model_presets", "Settings presets")
    if gate:
        return {"error": gate}
    if target not in qc.SETTINGS_MODELS:
        return {"error": f"target must be 'global_eq' or 'io_settings', not {target!r}."}
    choices = qc.list_model_presets(qc.SETTINGS_MODELS[target])
    match = next((c for c in choices
                  if c["id"] == str(preset)
                  or c["name"].lower() == str(preset).lower()), None)
    if match is None:
        return {"error": f"no {target} preset {preset!r}.",
                "available": [c["name"] for c in choices[:20]]}
    if target == "io_settings" and not confirm:
        return {"error": "loading an I/O Settings preset rewrites the hardware "
                         "input levels/impedance/type for every preset. Pass "
                         "confirm=True if that is what you want.",
                "would_load": match["name"]}
    def snapshot():
        if target == "io_settings":
            return _io_snapshot(qc)
        params, bypassed = qc.read_global_eq()
        return {"global_eq": [[i, round(v, 6)] for i, v in params],
                "bypassed": bypassed}

    try:
        before = snapshot()
    except QCError as exc:
        return {"error": f"could not read a valid undo snapshot: {exc}"}
    if "error" in before:
        return before
    try:
        qc.load_settings_preset(target, match["id"], is_factory=match["is_factory"])
        after = snapshot()
    except (QCError, backend.BridgeError) as exc:
        after = {"error": str(exc)}
    if "error" in after:
        return {"error": f"could not verify the applied settings: {after['error']}",
                "previous": before}
    note = ("Restore with set_global_eq(previous['global_eq'], previous['bypassed'])."
            if target == "global_eq" else
            "Restore input and output port fields with set_io_port. Pairing, headphones, "
            "USB, MIDI and expression state are included for reference; use the device "
            "or Cortex Control to restore those settings as needed.")
    return {"loaded": match["name"], "target": target,
            "changed": before != after, "previous": before,
            "note": note}


@mcp.tool()
def set_global_eq(parameters: list, bypassed: bool | None = None) -> dict:
    """WRITE: set the Global EQ parameters — the undo for load_settings_preset.

    Global EQ is a **global** 5-band output EQ applied to every preset, not preset
    content. `parameters` is a list of [index, value] pairs in the 0-27 layout
    load_settings_preset returns as `previous['global_eq']` (five bands of
    GAIN/FREQ/Q/TYPE/BYPASS, then OUTPUT and two EQ assignments), values
    in the same wire units returned by load_settings_preset."""
    qc = _conn()
    try:
        pairs = [(int(i), float(v)) for i, v in parameters]
    except (TypeError, ValueError):
        return {"error": "parameters must be a list of [index, value] pairs."}
    if not pairs:
        return {"error": "nothing to set — pass at least one [index, value] pair."}
    if any(not 0 <= i < 28 or not math.isfinite(v) for i, v in pairs):
        return {"error": "Global EQ indexes must be 0–27 and values must be finite."}
    before, before_bypassed = qc.read_global_eq()
    previous = {"global_eq": before, "bypassed": before_bypassed}
    try:
        qc.write_global_eq(pairs, bypassed)
        now, now_bypassed = qc.read_global_eq()
    except (QCError, backend.BridgeError) as exc:
        return {"error": f"could not verify Global EQ: {exc}", "previous": previous}
    applied = dict(now)
    return {"set": len(pairs), "bypassed": now_bypassed, "previous": previous,
            "matches_request": (all(i in applied and abs(applied[i] - v) < 1e-4
                                    for i, v in pairs)
                                and (bypassed is None or now_bypassed == bypassed)),
            "global_eq": [[i, round(v, 6)] for i, v in now]}


def _io_snapshot(qc):
    """Validate a complete Quad Cortex or Mini I/O read before a global change."""
    io = qc.read_message("IOSettings")
    if io is None or not io.HasField("settings"):
        return {"error": "could not read a full I/O snapshot for undo"}
    settings = io.settings

    def has_values(message, fields):
        return all(message.HasField(field) and math.isfinite(getattr(message, field))
                   for field in fields)

    def ports(entries, id_field, required, aliases):
        if len(entries) != len(required) or {getattr(p, id_field) for p in entries} != required.keys():
            return None
        if any(not has_values(p, required[getattr(p, id_field)])
               or any(p.HasField(field) and not math.isfinite(getattr(p, field)) for field in aliases)
               for p in entries):
            return None
        return [{"port": getattr(p, id_field),
                 **{key: getattr(p, field) for field, key in aliases.items()
                    if p.HasField(field)}} for p in entries]

    combo = ("level", "ground_lift", "input_type", "input_zmode")
    returns = ("level", "ground_lift")
    inputs = ports(settings.in_port, "input_port_id", {1: combo, 2: combo, 4: returns, 5: returns},
                   {"level": "level", "ground_lift": "ground_lift",
                    "input_type": "type", "input_zmode": "impedance"})
    outputs = ports(settings.out_port, "output_port_id", {
        1: ("level", "ground_lift", "mute"), 2: ("level", "mute"),
        4: ("level", "ground_lift", "mute"), 5: ("level", "ground_lift", "mute"),
        6: ("level", "mute"), 7: ("level", "mute"), 8: ("level",), 9: ("level",),
    }, {"level": "level", "ground_lift": "ground_lift", "mute": "mute"})
    if (inputs is None or outputs is None
            or not has_values(io, ("xlr1_2_linked", "out3_4_linked"))
            or not has_values(settings.hp_port, ("level",))
            or not settings.hp_port.hp_feed
            or any(not feed.output_port_id or not math.isfinite(feed.level) for feed in settings.hp_port.hp_feed)
            or not has_values(settings.usb_port, ("level", "hp_select", "dry_wet"))
            or len(settings.exp_port) != 2 or {p.exp_port_id for p in settings.exp_port} != {1, 2}
            or any(not has_values(p, ("level", "calibrating")) for p in settings.exp_port)):
        return {"error": "incomplete or invalid I/O snapshot for undo"}
    # 4.2 moved MIDI Thru to GeneralSettings and reused port field 5 for pedals.
    if "midi_port" in settings.DESCRIPTOR.fields_by_name:
        if not has_values(settings.midi_port, ("midi_thru",)):
            return {"error": "incomplete or invalid MIDI snapshot for undo"}
        midi = MessageToDict(settings.midi_port)
    else:
        general = qc.read_message("GeneralSettings", strict=True)
        if (general is None or not general.HasField("midi_thru")
                or general.midi_thru not in general.MidiThruMode.values()):
            return {"error": "incomplete or invalid MIDI snapshot for undo"}
        midi = {"midiThru": general.MidiThruMode.Name(general.midi_thru)}
    return {"in_ports": inputs, "out_ports": outputs,
            "headphones": MessageToDict(settings.hp_port), "usb": MessageToDict(settings.usb_port),
            "midi": midi, "exp_ports": [MessageToDict(p) for p in settings.exp_port],
            "xlr1_2_linked": io.xlr1_2_linked, "out3_4_linked": io.out3_4_linked}


@mcp.tool()
def set_io_port(kind: str, port: int, level: float | None = None, impedance: float | None = None,
                input_type: float | None = None, ground_lift: float | None = None,
                mute: bool | None = None) -> dict:
    """WRITE: set hardware I/O port fields (`kind` 'in' or 'out'), normalized 0-1.

    Only the arguments you pass are sent — and that matters: the device
    silently rejects a full port record. An I/O preset's `previous` snapshot can
    restore input level, impedance, type and ground lift, or output level, ground
    lift and mute, on ports reporting those fields. `input_type` is 0=Instrument
    and 1.0=Mic on the verified full-size combo inputs."""
    if kind not in ("in", "out"):
        return {"error": "kind must be 'in' or 'out'"}
    fields = {k: v for k, v in (("level", level), ("input_zmode", impedance),
                                ("input_type", input_type),
                                ("ground_lift", ground_lift), ("mute", mute))
              if v is not None}
    if not fields or any(not math.isfinite(v) for v in fields.values()):
        return {"error": "pass at least one finite field value"}
    qc = _conn()
    before = _io_snapshot(qc)
    if "error" in before:
        return before
    aliases = {"input_zmode": "impedance", "input_type": "type"}
    group = f"{kind}_ports"

    def lookup(snapshot):
        return next((p for p in snapshot[group] if p["port"] == port), {})

    prior_port = lookup(before)
    if any(aliases.get(k, k) not in prior_port
           or not math.isfinite(prior_port[aliases.get(k, k)]) for k in fields):
        return {"error": f"could not capture an undo value for every field on {kind} port {port}"}
    try:
        qc.set_io_port(kind, port, **fields)
        after = _io_snapshot(qc)
    except (QCError, backend.BridgeError, AttributeError) as exc:
        return {"error": str(exc), "previous": before}
    if "error" in after:
        return {**after, "previous": before}
    entry = lookup(after)
    verified = all(aliases.get(k, k) in entry
                   and abs(entry[aliases.get(k, k)] - v) < 1e-4 for k, v in fields.items())
    return {"set": fields, "kind": kind, "port": port, "now": after,
            "previous": before, "matches_request": verified}


@mcp.tool()
def get_tempo() -> dict:
    """Preset tempo and MIDI-clock status. CorOS 4.1 reports an incoming external
    MIDI clock's tempo and whether it is out of the device's usable range —
    useful when the QC is slaved to a DAW or drum machine. Read-only."""
    qc = _conn()
    out = {}
    try:
        _, values, bpm, mode, source = _tempo_state(qc)
        out["tempo_params"] = [round(v, 4) for v in values if v is not None]
        out.update(tempo_bpm=bpm, tempo_mode=mode, tempo_source=source)
    except QCError:
        out["tempo_params"] = None
    settings = qc.read_state("GeneralSettings")
    if P.supports("midi_clock_readout"):
        out["external_midi_clock_bpm"] = round(
            getattr(settings, "external_midi_clock_tempo", 0.0), 3)
        out["external_midi_clock_out_of_range"] = bool(
            getattr(settings, "external_midi_clock_out_of_range", False))
        out["external_clock_present"] = out["external_midi_clock_bpm"] > 0
    else:
        out["note"] = P.require("midi_clock_readout", "External MIDI clock readout")
    return out


# TempoControl (model 25000) parameters as streamed by GlobalTempo, normalized 0..1.
# TEMPO has steps=201 in ModelRepo; 40..240 BPM maps a stock 120 BPM to 0.4, which
# matches what units report. TYPE is 0=Preset, 1=Global.
_TEMPO_MIN_BPM, _TEMPO_MAX_BPM = 40, 240


def _tempo_state(qc):
    # CorOS 4.2 READ can stay at the connect-time tempo. Prefer fresh broadcasts.
    pushed = [m for m in qc.latest_broadcast("GlobalTempo", hold_s=1.2)
              if not m.request_id and m.params and not m.params[0].index
              and m.params[0].param_values]
    msg = pushed[-1] if pushed else qc.read_state("GlobalTempo")
    source = "stream" if pushed else "read"
    values = [p.param_values[0].float_value if p.param_values else None for p in msg.params]
    bpm = mode = None
    if values and values[0] is not None and not msg.params[0].index:
        bpm = _norm_to_bpm(values[0])
    if len(values) > 1 and values[1] is not None and msg.params[1].index in (0, 1):
        mode = "Global" if values[1] >= 0.5 else "Preset"
    if not pushed and mode == "Preset":
        bp = qc.get_current_preset()
        for model in getattr(bp, "tempoProgramData", ()):
            if model.hash == 25000 and model.params and len(model.params[0].param_values) == 1:
                raw = model.params[0].param_values[0].float_value
                bpm = round(raw, 1) if raw > 1.5 else _norm_to_bpm(raw)
                source = "preset"
                break
    return msg, values, bpm, mode, source


def _norm_to_bpm(v):
    return round(_TEMPO_MIN_BPM + v * (_TEMPO_MAX_BPM - _TEMPO_MIN_BPM), 1)


@mcp.tool()
def set_tempo(bpm: int, confirm: bool = False) -> dict:
    """WRITE (experimental): set the live tempo through a GlobalTempo UPDATE, the
    TempoControl (model 25000) block Cortex Control edits. Without confirm, only
    previews. Reads GlobalTempo back and reports the BPM it now holds. In the unit's
    Preset tempo mode the value belongs to the loaded preset and persists only after
    save_preset; in Global mode it is the shared tempo. Assumes a 40-240 BPM range."""
    bpm = int(bpm)
    if not _TEMPO_MIN_BPM <= bpm <= _TEMPO_MAX_BPM:
        return {"error": f"bpm must be {_TEMPO_MIN_BPM}-{_TEMPO_MAX_BPM}"}
    qc = _conn()
    before_msg, _, current, mode, before_src = _tempo_state(qc)
    if current is None or len(before_msg.params[0].param_values) != 1:
        return {"error": "No single live TEMPO parameter available; nothing sent"}
    target = (bpm - _TEMPO_MIN_BPM) / (_TEMPO_MAX_BPM - _TEMPO_MIN_BPM)
    preview = {"current_bpm": current, "target_bpm": bpm,
               "target_wire": round(target, 4), "tempo_mode": mode, "source": before_src}
    if not confirm:
        return {"preview": preview, "note": "Pass confirm=True to send."}
    import time
    m = P.message_class("GlobalTempo")()
    m.action = P.ACTION["UPDATE"]
    m.request_id = qc.next_request_id()
    p = m.params.add()
    p.CopyFrom(before_msg.params[0])
    p.param_values[0].float_value = target
    qc.send("GlobalTempo", m)
    time.sleep(0.4)
    try:
        _, _, got, _, source = _tempo_state(qc)
    except QCError:
        got = source = None
    ok = source in ("stream", "preset") and got == bpm
    result = {**preview, "read_back_bpm": got, "read_back_source": source, "verified": ok}
    if not ok:
        result["next"] = "Sent but unconfirmed. Check the unit’s display."
    elif mode == "Preset":
        result["next"] = "Use save_preset to store the tempo in the preset."
    return result


@mcp.tool()
def save_device_preset(row: int, column: int, name: str,
                       is_default: bool = False) -> dict:
    """WRITE (CorOS 4.1+): save the block at (row, column)'s current settings as
    a reusable **user device preset** (max 32 per device), so the same dialled-in
    amp/drive/reverb can be recalled into any rig.

    The device REFUSES a save whose parameters already match an existing preset
    for that model ("Preset Conflict" in the app) — change something first, or
    just load the existing preset instead."""
    qc = _conn()
    gate = P.require("model_presets", "Device presets")
    if gate:
        return {"error": gate}
    block = _block_at(qc, row, column)
    if block is None:
        return {"error": f"no block at row {row}, column {column}."}
    before = {p["id"] for p in qc.list_model_presets(block["hash"])}
    created = qc.save_model_preset(row, column, name, block["hash"],
                                   is_default=is_default)
    if created is None:
        after = [p for p in qc.list_model_presets(block["hash"])
                 if p["id"] not in before]
        if not after:
            return {"error": "device refused the save — its parameters are "
                             "already stored in an existing preset for this "
                             "device. Tweak a parameter, or load that preset.",
                    "block": (catalog.lookup(block["hash"]) or {}).get("name")}
        created = after[0]
    return {"saved": created["name"], "id": created["id"],
            "block": (catalog.lookup(block["hash"]) or {}).get("name"),
            "row": row, "column": column, "is_default": is_default}


@mcp.tool()
def delete_device_preset(preset: str, model: str) -> dict:
    """WRITE (CorOS 4.1+): delete one of YOUR device presets. Factory presets
    cannot be removed. `preset` is an id or name from list_device_presets."""
    qc = _conn()
    gate = P.require("model_presets", "Device presets")
    if gate:
        return {"error": gate}
    model_hash = _resolve_model(model)
    if model_hash is None:
        return {"error": f"no device matches {model!r}."}
    choices = qc.list_model_presets(model_hash)
    match = next((p for p in choices if not p["is_factory"]
                  and (p["id"] == str(preset)
                       or p["name"].lower() == str(preset).lower())), None)
    if match is None:
        return {"error": f"no user preset {preset!r} on that device.",
                "your_presets": [p["name"] for p in choices if not p["is_factory"]]}
    qc.delete_model_preset(match["id"], model_hash)
    left = [p["name"] for p in qc.list_model_presets(model_hash)
            if not p["is_factory"]]
    return {"deleted": match["name"], "gone": match["name"] not in left,
            "your_presets_left": left}


@mcp.tool()
def assign_stomp(row: int, column: int, footswitch: str,
                 kind: str = "primary", momentary: bool = False) -> dict:
    """WRITE: bind a footswitch to a block, so it can be stomped live in Stomp
    (or Hybrid) mode. `footswitch` is 'A'-'H' or 0-7.

    A block holds ONE assignment per kind — assigning again moves it. `kind`
    'secondary' is the CorOS 4.1 Dual Footswitch feature: a second function on
    its own switch, for devices that have one (Vintage Digital, Aeons Reverb) —
    such a block can hold PRIMARY and SECONDARY at once, on two switches. The
    device does NOT check: it accepts 'secondary' on any block, and on one with
    no second function the switch is simply consumed and does nothing, so only
    use it where you know the device has one. `momentary=True` = active only
    while held, otherwise latching. Verifies by reading the preset back."""
    index = _stomp_index(footswitch)
    if index is None:
        return {"error": f"footswitch must be A-H or 0-7, not {footswitch!r}."}
    qc = _conn()
    if kind == "secondary" and not P.supports("dual_footswitch"):
        return {"error": P.require("dual_footswitch", "Secondary footswitch assignments")}
    if _block_at(qc, row, column) is None:
        return {"error": f"no block at row {row}, column {column}."}
    qc.assign_stomp(row, column, index, kind=kind, momentary=momentary)
    return {"assigned": _switch_name(index), **_stomp_state(qc, row, column, index)}


@mcp.tool()
def unassign_stomp(row: int, column: int, footswitch: str) -> dict:
    """WRITE: unbind a footswitch from a block. 'A'-'H' or 0-7."""
    index = _stomp_index(footswitch)
    if index is None:
        return {"error": f"footswitch must be A-H or 0-7, not {footswitch!r}."}
    qc = _conn()
    qc.unassign_stomp(row, column, index)
    return {"unassigned": _switch_name(index), **_stomp_state(qc, row, column, index)}


def _switch_name(index):
    return "ABCDEFGH"[index] if 0 <= index < 8 else index


def _stomp_index(footswitch):
    text = str(footswitch).strip().upper()
    if text.isdigit() and 0 <= int(text) <= 7:
        return int(text)
    return "ABCDEFGH".index(text) if text in "ABCDEFGH" and len(text) == 1 else None


def _stomp_state(qc, row, column, index):
    """Assignments + momentary flags as the device now reports them."""
    bp = qc.get_current_preset()
    if bp is None:
        return {"note": "could not read the preset back to verify"}
    from . import preset as _preset
    assignments = _preset.describe(bp)["stomp_assignments"]
    momentary = dict(bp.stomp_is_momentary)
    return {"assignments": [{**a, "footswitch": _switch_name(a["stomp_index"]),
                             "momentary": bool(momentary.get(a["stomp_index"]))}
                            for a in assignments],
            "still_bound": any(a["row"] == row and a["column"] == column
                               and a["stomp_index"] == index
                               for a in assignments)}


def _resolve_model(model):
    """A block name or numeric hash -> model hash, or None if ambiguous."""
    text = str(model).strip()
    if text.isdigit():
        return int(text)
    hits = catalog.find(text)
    exact = [m for m in hits if m["name"].lower() == text.lower()]
    if exact:
        return exact[0]["id"]
    return hits[0]["id"] if len(hits) == 1 else None


def _model_at(qc, row, column):
    bp = qc.get_current_preset()
    if bp is None or not 0 <= row < len(bp.chains):
        return None
    models = bp.chains[row].models
    if not 0 <= column < len(models) or not models[column].hash:
        return None
    return models[column]


def _block_at(qc, row, column):
    """{hash, params} for the block at a grid position, or None."""
    m = _model_at(qc, row, column)
    if m is None:
        return None
    info = catalog.lookup(m.hash) or {}
    summary = _summary_params(m, info)
    block = {"hash": m.hash, "params": summary["params"]}
    if "raw_params" in summary:
        block["raw_params"] = summary["raw_params"]
    return block


@mcp.tool()
def current_preset_position() -> dict:
    """The currently loaded preset's pointer: {folder_key, position, is_factory}.
    A plugin preset gives {is_plugin, folder_key, plugin_key}: to load it again, pass
    that plugin_key to switch_preset (it has no position; its folder at position 0 is
    an empty preset).
    Read-only (SetlistPosition READ)."""
    pointer = _conn().get_setlist_position()
    if pointer is None:
        return {"note": "no position reported"}
    if pointer.get("is_downloads"):
        return {"is_downloads": True, "downloads_key": pointer["downloads_key"]}
    if pointer.get("is_plugin"):
        return {"is_plugin": True, "folder_key": pointer["folder_key"],
                "plugin_key": pointer["plugin_key"]}
    return {field: pointer[field] for field in ("folder_key", "position", "is_factory")}


register_cloud_tools(mcp)


def _transfer_preset_main(argv):
    import argparse
    import json

    parser = argparse.ArgumentParser(
        prog="qc-mcp transfer-preset",
        description="Copy the active preset between two USB devices into an empty slot.",
    )
    parser.add_argument("--source", required=True, metavar="ID",
                        help="source device ID from qc-mcp --list-devices")
    parser.add_argument("--destination", required=True, metavar="ID",
                        help="destination device ID from qc-mcp --list-devices")
    parser.add_argument("--destination-setlist", required=True, metavar="KEY",
                        help="destination user setlist key, such as '/media/p4/Presets/My Presets'")
    parser.add_argument("--destination-position", required=True, metavar="SLOT", type=int,
                        help="zero-based empty destination slot, 0 to 255")
    parser.add_argument("--name", help="name for the copy (defaults to the source name)")
    args = parser.parse_args(argv)

    if not args.source.strip() or not args.destination.strip():
        parser.error("--source and --destination require nonempty device IDs")
    if args.source == args.destination:
        parser.error("--source and --destination must be different devices")
    if not args.destination_setlist.strip():
        parser.error("--destination-setlist requires a nonempty key")
    if not 0 <= args.destination_position < 256:
        parser.error("--destination-position must be from 0 to 255")
    if args.name is not None and not args.name.strip():
        parser.error("--name requires a nonempty preset name")

    from .transfer import transfer_preset

    try:
        result = transfer_preset(source_id=args.source, destination_id=args.destination,
                                 destination_setlist=args.destination_setlist,
                                 destination_position=args.destination_position, name=args.name)
    except KeyboardInterrupt as exc:
        print(f"qc-mcp transfer-preset: {str(exc) or 'Transfer interrupted.'}", file=sys.stderr)
        return 130
    except (QCError, backend.BridgeError, OSError, RuntimeError) as exc:
        print(f"qc-mcp transfer-preset: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


def main(argv=None):
    """Quad Cortex server and command-line operations.

        qc-mcp                                 stdio MCP server (the default;
                                               opens the device itself)
        qc-mcp --daemon --socket PATH          hold the device, serve clients
        qc-mcp --attach --socket PATH          stdio MCP server that rides the
                                               daemon's session
        qc-mcp --leveling --socket PATH        preset-leveling bench on stdio,
                                               riding the daemon's session
        qc-mcp --list-devices                  list USB units and IDs
        qc-mcp --device ID                     target one unit directly
        qc-mcp cloud --help                    sign in and search Cortex Cloud
        qc-mcp transfer-preset --help          copy a preset between two USB devices

    The default is unchanged and takes no arguments, so every existing client
    registration keeps working exactly as before.
    """
    import argparse

    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "cloud":
        from .cloud_auth import main as cloud_main
        return cloud_main(argv[1:])
    if argv and argv[0] == "transfer-preset":
        return _transfer_preset_main(argv[1:])

    ap = argparse.ArgumentParser(prog="qc-mcp", description=__doc__,
                                 epilog="Use 'qc-mcp transfer-preset --help' to copy between USB devices "
                                        "or 'qc-mcp cloud --help' for Cortex Cloud sign-in and search.")
    ap.add_argument("--daemon", action="store_true",
                    help="run as the long-lived daemon that owns the device")
    ap.add_argument("--attach", action="store_true",
                    help="serve MCP over stdio, using a running daemon's session")
    ap.add_argument("--leveling", action="store_true",
                    help="serve the preset-leveling bench over stdio (Patchbay)")
    ap.add_argument("--list-devices", action="store_true",
                    help="list connected USB units as JSON and exit")
    ap.add_argument("--device", metavar="ID",
                    help="select a USB device ID from --list-devices (direct mode)")
    ap.add_argument("--socket", default=default_socket(),
                    help="daemon endpoint (default: %(default)s)")
    ap.add_argument("--mode", default="auto", choices=("auto", "bridge", "direct"),
                    help="how the daemon opens the device (--daemon only)")
    ap.add_argument("--takeover", action="store_true",
                    help="claim the device even though the session lock names "
                         "somebody else (--daemon only; stop them first)")
    ap.add_argument("--launched-by", default=None, metavar="WHO",
                    help="recorded in the session lock, so a reader can tell a "
                         "daemon Patchbay started from one started by hand")
    args = ap.parse_args(argv)

    if sum((args.daemon, args.attach, args.leveling, args.list_devices)) > 1:
        ap.error("--daemon, --attach, --leveling and --list-devices are alternatives")
    if args.device is not None and not args.device.strip():
        ap.error("--device requires a nonempty ID from --list-devices")
    if args.device and (args.list_devices or args.leveling):
        ap.error("use --device with stdio, --daemon or --attach")
    if args.daemon and args.device and args.mode == "bridge":
        ap.error("--device requires direct USB-HID")

    if args.list_devices:
        import json
        print(json.dumps(backend.list_devices(), indent=2))
        return 0

    if args.daemon:
        from .daemon import serve
        return serve(args.socket, mode=args.mode, takeover=args.takeover,
                     launched_by=args.launched_by, device_id=args.device)

    if args.leveling:
        from .leveling import serve as serve_leveling
        return serve_leveling(args.socket)

    global _attach_socket, _configured_device_id
    _attach_socket = args.socket if args.attach else None
    _configured_device_id = args.device

    mcp.run()
    return 0


def default_socket():
    """Where the daemon listens unless told otherwise."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "qc-mcp", "daemon.sock")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/qc-mcp/daemon.sock")
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "qc-mcp.sock")


if __name__ == "__main__":
    sys.exit(main())
