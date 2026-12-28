# Exercise the packaged payload with its own interpreter and dependencies.
param([string]$Resources = (Join-Path $PSScriptRoot '..\dist\win-unpacked\resources'))
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path $Resources).Path
$uv = Join-Path $root 'uv\uv.exe'
$python = Join-Path $root 'qc-mcp\.venv\Scripts\python.exe'
Push-Location (Join-Path $root 'qc-mcp')
try {
    & $uv venv --allow-existing --python 3.12 .venv
    if ($LASTEXITCODE) { throw 'Packaged uv failed to create the Windows venv' }
    & $uv pip install --python $python -e '.[audio,midi]'
    if ($LASTEXITCODE) { throw 'Packaged audio and MIDI dependencies failed' }
    @'
import json, pathlib, subprocess, sys
import mido, rtmidi
from qc_mcp import audio_io, leveling, riffs
sd = audio_io._sd()
assert sd._libname.lower().endswith("-asio.dll"), sd._libname
print("Windows ASIO enabled:", sd._libname)
ops = leveling.measure_ops(leveling.Bench(None), lambda event: None)
assert len(riffs.RECORDINGS) == 8
for name, (_, seconds) in riffs.RECORDINGS.items():
    info = ops["use_riff"]({"name": name})
    assert info["loaded"] == name and info["duration_s"] == seconds
    assert info["lufs"] is not None and info["true_peak_dbtp"] < 0
print("All eight packaged DIs load and meter")
from qc_mcp import midi_monitor, midi_windows, midi_usbpcap, server
assert sys.version_info[:2] == (3, 12)
assert pathlib.Path(midi_monitor.__file__).resolve().is_relative_to(pathlib.Path.cwd())
assert rtmidi.API_WINDOWS_MM in rtmidi.get_compiled_api()
helper = pathlib.Path.cwd() / "src/qc_mcp/patchbay-midi.exe"
assert helper.is_file() and helper == midi_windows.HELPER, helper
for args in ([], ["qcIn"], ["dawIn", "extra"], ["dawout"]):
    assert subprocess.run([helper, *args], timeout=5).returncode == 2, args
availability = subprocess.run([helper, "--check"], timeout=5).returncode
assert availability in (0, 3), availability
if availability == 3:
    for route in ("dawIn", "dawOut"):
        assert subprocess.run([helper, route], timeout=5).returncode == 3, route
print("Native Windows MIDI API available:", availability == 0)
requests = [{"id": 1, "op": "start"}, {"id": 2, "op": "read"}]
process = subprocess.run([sys.executable, "-m", "qc_mcp.midi_monitor"],
    input="".join(json.dumps(r)+"\n" for r in requests), text=True, capture_output=True,
    check=True, timeout=30)
start, read = map(json.loads, process.stdout.splitlines())
assert start["id"] == 1 and start["ok"] and isinstance(start["routes"], list), start
assert read["id"] == 2 and read["ok"] and not read["direct"], read
print("Windows packaged monitor started, read, and stopped", start)
'@ | & $python -
    if ($LASTEXITCODE) { throw 'Packaged Windows monitor failed' }
} finally {
    Pop-Location
}
