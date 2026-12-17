"""Bundle the same dry audio used for reamping, before users install Python."""
import shutil
import sys
from pathlib import Path

app = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(app.parent / "src"))
from qc_mcp import audio_io, riffs

out = app / "src/renderer/src/generated-riffs"
out.mkdir(parents=True, exist_ok=True)
for name, _, _ in riffs.catalogue():
    target = out / f"{name}.wav"
    if name in riffs.RECORDINGS:
        shutil.copyfile(riffs.path_for(name), target)
    else:
        audio_io.save_wav(str(target), riffs.render(name), riffs.RATE)
