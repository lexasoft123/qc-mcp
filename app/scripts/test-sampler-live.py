"""Opt-in macOS QC test. Run with the installed backend's Python and a synced product ID."""
import argparse
import base64
import io
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import soundfile as sf

from qc_mcp import audio_io, riffs, transfer
from qc_mcp.daemon import attach


def call(bench, rid, op, **args):
    print(json.dumps(dict(id=rid, op=op, **args)), file=bench.stdin, flush=True)
    phases = []
    chunks = []
    for line in bench.stdout:
        reply = json.loads(line)
        if reply.get("event") == "reampAudio":
            assert reply["request"] == rid and phases == ["recall", "record"]
            chunks.append(base64.b64decode(reply["pcm"], validate=True))
            if reply["last"]:
                print(json.dumps(dict(id=rid + 1, op="cloud_played", request=rid)), file=bench.stdin, flush=True)
                phases.append("played")
        if reply.get("event") == "reamp":
            phases.append(reply["phase"])
            print(reply["phase"], flush=True)
        if reply.get("id") == rid or reply.get("event") == "fatal":
            if not reply.get("ok"):
                raise RuntimeError(reply["error"])
            if args.get("monitor"):
                assert len(chunks) > 1
                reply["streamed"] = np.frombuffer(b"".join(chunks), "<f4").reshape(-1, 2)
            return reply, phases
    raise RuntimeError("Leveling exited without replying")


def state(socket):
    qc = attach(socket)
    try:
        transfer._require_clean_destination(qc)
        pointer = qc.get_setlist_position()
        scene = qc._active_scene()
        grid = qc.get_current_preset()
        if not pointer or scene is None or grid is None or qc.get_setlist_position() != pointer:
            raise RuntimeError("No stable starting selection")
        return pointer, scene, grid
    finally:
        qc.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product-id", required=True, help="QC Downloads UUID to recall temporarily")
    parser.add_argument("--socket", default=str(Path.home() / "Library/Application Support/qc-mcp/daemon.sock"))
    args = parser.parse_args()
    if not __debug__:
        parser.error("Enable Python assertions for this test")
    launcher = Path(sys.executable).with_name("qc-mcp")
    with subprocess.Popen([launcher, "--leveling", "--socket", args.socket], text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as bench:
        try:
            rows, _ = call(bench, 1, "cloud_downloads", refresh=True)
            print(len(rows["products"]), "synced presets", flush=True)
            assert any(row["productId"] == args.product_id for row in rows["products"])
            di = (riffs.render("Chug · Strat")[:120000] * .08).astype("<f4")
            original = state(args.socket)
            try:
                reply, phases = call(bench, 2, "cloud_reamp", product_id=args.product_id, monitor=True,
                                     channels=[base64.b64encode(di.tobytes()).decode()])
            finally:
                assert state(args.socket) == original, "Check the active preset, scene and routing on the QC"
            assert phases == ["recall", "record", "played", "restore"] and len(reply["grid"]) == 4
            wet, rate = sf.read(io.BytesIO(base64.b64decode(reply["audio"], validate=True)))
            assert rate == audio_io.QC_RATE and wet.shape == (len(di) + rate, 2)
            assert np.isfinite(wet).all() and np.any(wet)
            np.testing.assert_allclose(reply["streamed"].clip(-1, 1), wet, rtol=0, atol=2**-22)
            print("PASS", wet.shape, rate, "Hz, four rows, original clean preset, grid and scene restored")
        finally:
            bench.stdin.close()


if __name__ == "__main__":
    main()
