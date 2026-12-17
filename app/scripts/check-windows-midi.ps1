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
    & $uv pip install --python $python -e '.[midi]'
    if ($LASTEXITCODE) { throw 'Packaged MIDI dependencies failed' }
    @'
import json, pathlib, subprocess, sys
import mido, rtmidi
from qc_mcp import midi_monitor, midi_windows, midi_usbpcap, server
assert sys.version_info[:2] == (3, 12)
assert pathlib.Path(midi_monitor.__file__).resolve().is_relative_to(pathlib.Path.cwd())
assert rtmidi.API_WINDOWS_MM in rtmidi.get_compiled_api()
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
