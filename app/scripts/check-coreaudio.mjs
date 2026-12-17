// Run with node --import ./tests/hooks.mjs scripts/check-coreaudio.mjs [Patchbay.app].
// Exercise the actual staging and setup code, substituting only Electron's paths.
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { registerHooks } from 'node:module'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

assert.equal(process.platform, 'darwin')
const root = mkdtempSync(join(tmpdir(), 'Patchbay test '))
process.resourcesPath = resolve(process.argv[2] || 'dist/mac-arm64/Patchbay.app', 'Contents/Resources')
const electron = `export const app = { isPackaged: true, getPath: () => ${JSON.stringify(root)}, getVersion: () => '0.5.0' }`
registerHooks({
  resolve(id, context, next) {
    return id === 'electron' ? { url: 'data:text/javascript,' + encodeURIComponent(electron), shortCircuit: true }
      : next(id, context)
  }
})

try {
  const { findRepo, pathsFor } = await import('../src/main/paths.ts')
  const { createVenv } = await import('../src/main/install.ts')
  const { backendReady, findPython } = await import('../src/main/system.ts')
  const paths = pathsFor(findRepo())
  assert.equal(paths.repo, join(root, 'qc-mcp'))
  const python = await findPython()
  assert.ok(python.uv)
  const venv = join(paths.repo, '.venv')
  async function setup() {
    assert.equal(await backendReady(paths), false)
    const error = await createVenv(paths, python, ({ label }) => console.log(label))
    assert.equal(error, null)
  }
  async function check(stage) {
    assert.ok(await backendReady(paths))
    const result = spawnSync(paths.python, ['-B', '-c', `
from pathlib import Path
from qc_mcp import audio_io, loudness, riffs
import soundfile
sd = audio_io._sd()
assert Path(sd._libname).samefile("src/qc_mcp/_coreaudio/libportaudio.dylib")
assert loudness.analyze(riffs.render("chords"), 48000)["lufs_integrated"] is not None
for d in audio_io.list_devices():
    if d["name"] == "LoopZ: mix1":
        assert d["default_rate"] > 0, d
        print("LoopZ rate", d["default_rate"])
    if d["is_quad_cortex"]:
        for probe, count in [(sd.check_input_settings, d["inputs"]), (sd.check_output_settings, d["outputs"])]:
            probe(device=d["index"], channels=count, samplerate=48000, dtype="float32")
        print("QC", d["inputs"], d["outputs"], d["default_rate"])
`], { cwd: paths.repo, encoding: 'utf8' })
    assert.equal(result.status, 0, result.stderr)
    assert.doesNotMatch(result.stderr, /PaMacCore|Unknown Property/)
    console.log('PASS', stage, result.stdout)
  }
  await setup()
  await check('clean install')
  // An older payload has no private binding and keeps its existing venv.
  renameSync(join(paths.repo, 'src/qc_mcp/_coreaudio'), join(root, 'old-audio'))
  writeFileSync(join(paths.repo, '.staged'), '0.5.0-cloud-ca1\n')
  const upgrade = await import('../src/main/paths.ts?upgrade')
  assert.equal(upgrade.findRepo(), paths.repo)
  await check('same-version update')
  renameSync(venv, join(root, 'old-venv'))
  await setup()
  await check('rebuilt environment')
} finally {
  rmSync(root, { recursive: true, force: true })
}
