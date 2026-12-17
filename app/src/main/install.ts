import { spawn } from 'node:child_process'
import { join } from 'node:path'
import type { CheckId, Paths, Progress } from '../shared/types.js'
import { IS_MAC, UV_PYTHON, buildScript } from './paths.js'
import { backendReady, type PythonInfo } from './system.js'
import { exists, run } from './util.js'
import { t } from '../shared/i18n/index.js'

export type Emit = (p: Progress) => void

function stream(
  cmd: string, args: string[], cwd: string, label: string, emit: Emit,
  env?: NodeJS.ProcessEnv
): Promise<number> {
  return new Promise((resolve) => {
    const child = spawn(cmd, args, { cwd, env, stdio: ['ignore', 'pipe', 'pipe'] })
    const tail = (d: unknown): void => {
      const line = String(d).trim().split('\n').filter(Boolean).pop()
      if (line) emit({ label: `${label} — ${line.slice(0, 90)}`, done: 0, total: 0 })
    }
    child.stdout?.on('data', tail)
    child.stderr?.on('data', tail)
    child.on('error', () => resolve(-1))
    child.on('close', (code) => resolve(code ?? -1))
  })
}

/**
 * Build `<repo>/.venv` and install qc-mcp into it editable.
 *
 * Two routes to the same layout, so nothing downstream has to care which ran:
 * bundled uv (fetches its own CPython, ~8s from nothing on a machine with no
 * usable Python), or a system interpreter that already satisfies >=3.10.
 *
 * Only macOS permits a fallback without MIDI when RtMidi needs a compiler.
 */
export async function createVenv(paths: Paths, python: PythonInfo, emit: Emit): Promise<string | null> {
  const venv = join(paths.repo, '.venv')
  // The macOS package stages its own CoreAudio backend. Keep the audio
  // dependencies even if RtMidi can't be built on a particular Python.
  const audio = !IS_MAC || exists(join(paths.repo, 'src', 'qc_mcp', '_coreaudio'))
  const extras = audio ? '.[audio,midi]' : '.[midi]'
  const fallback = audio ? '.[audio]' : '.'
  if (python.uv) {
    // VIRTUAL_ENV so `uv pip` cannot pick some other environment, and
    // UV_PYTHON_DOWNLOADS so an interpreter is fetched when none matches —
    // that fetch is the entire reason uv is bundled.
    const env = { ...process.env, VIRTUAL_ENV: venv, UV_PYTHON_DOWNLOADS: 'automatic' }
    const mk = await stream(
      python.path, ['venv', '--allow-existing', '--python', UV_PYTHON, venv],
      paths.repo, t('install.python', { version: UV_PYTHON }), emit, env
    )
    if (mk !== 0) return t('install.uvVenvFail', { version: UV_PYTHON })
    const midi = await stream(
      python.path, ['pip', 'install', '--python', paths.python, '-e', extras],
      paths.repo, t('midi.install'), emit, env
    )
    if (!IS_MAC && midi) return t('midi.installFailed')
    const code = midi || !exists(paths.bin) ? await stream(
      python.path, ['pip', 'install', '--python', paths.python, '-e', fallback],
      paths.repo, t('install.qcmcp'), emit, env
    ) : 0
    if (code !== 0) return t('install.uvPipFail')
  } else {
    const [cmd, ...pre] = python.path.split(' ')
    const mk = await stream(cmd, [...pre, '-m', 'venv', venv], paths.repo, t('install.venv'), emit)
    if (mk !== 0) return t('install.venvFail')
    const pip = IS_MAC ? join(venv, 'bin', 'pip') : join(venv, 'Scripts', 'pip.exe')
    const midi = await stream(pip, ['install', '-e', extras], paths.repo, t('midi.install'), emit)
    if (!IS_MAC && midi) return t('midi.installFailed')
    const code = midi ? await stream(pip, ['install', '-e', fallback], paths.repo, t('install.qcmcp'), emit) : 0
    if (code !== 0) return t('install.pipFail')
  }
  if (!IS_MAC && !await backendReady(paths)) return t('midi.installFailed')
  return exists(paths.bin) ? null : t('install.binMissing', { bin: paths.bin })
}

/**
 * The Xcode command line tools cannot be installed silently — this opens
 * Apple's own installer and returns immediately, so the check stays 'missing'
 * until the user finishes it and re-checks.
 */
export async function installClang(): Promise<string | null> {
  if (!IS_MAC) return null
  await run('xcode-select', ['--install'], { timeout: 5000 })
  return t('install.clang')
}

/** interceptor/build.sh — compile the dylib, copy the app, re-sign, verify. */
export async function buildInstrumented(paths: Paths, emit: Emit): Promise<string | null> {
  if (!IS_MAC) return null
  const script = buildScript(paths.repo)
  if (!exists(script)) return t('install.scriptMissing', { script })
  const code = await stream(script, [], paths.repo, t('install.building'), emit,
    { ...process.env, SRC_APP: paths.cortex })
  return code === 0 ? null : t('install.buildFail')
}

export const FIXABLE: CheckId[] = ['venv', 'clang', 'instrumented', 'register']
