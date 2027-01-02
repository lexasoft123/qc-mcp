import { type ChildProcess, spawn } from 'node:child_process'
import type {
  ApplyResult, AudioState, AutoResult, LevelEvent, Measurement, Paths, PresetFolder, PresetState,
  ReportResult, RiffList, SampleState, SceneRow, SceneRequest, SceneResult, InputLevel, ArmOptions
} from '../shared/types.js'
import { exists } from './util.js'
import { t } from '../shared/i18n/index.js'

/**
 * Supervises the preset-leveling bench — `qc-mcp --leveling`, one more client
 * attached to the running daemon.
 *
 * It is a child process rather than TypeScript talking HID because everything
 * the bench needs already exists in Python: the framing, the protobuf pool, the
 * preset model and the parameter tapers. Re-implementing those here to move a
 * single dB value would be a second, diverging copy of the hardest code in the
 * repo.
 *
 * The wire is newline-delimited JSON, the same shape the daemon speaks: every
 * reply carries the `id` of its request, and anything with an `event` key is
 * unsolicited (meters, or a fatal that means the bench could not attach).
 */
const toInputLevel = (r: Reply): InputLevel => ({
  port: r.port as number, db: r.db as number,
  minDb: r.min_db as number, maxDb: r.max_db as number,
  clamped: r.clamped as boolean | undefined
})

export class JsonService {
  private child: ChildProcess | null = null
  private buf = ''
  private seq = 0
  private pending = new Map<number, { ok: (v: Reply) => void; fail: (e: Error) => void }>()
  private listeners = new Set<(e: LevelEvent) => void>()
  private stderr = ''

  constructor(private paths: Paths, private readonly service: 'leveling' | 'monitor') {}

  setPaths(paths: Paths): void { this.paths = paths }

  get running(): boolean { return this.child !== null }
  get busy(): boolean { return this.pending.size > 0 }

  onEvent(cb: (e: LevelEvent) => void): () => void {
    this.listeners.add(cb)
    return () => { this.listeners.delete(cb) }
  }

  private emit(e: LevelEvent): void {
    this.listeners.forEach((f) => f(e))
  }

  /** Idempotent: a second start on a live bench is a no-op, not a second child. */
  start(): void {
    if (this.child) return
    const monitor = this.service === 'monitor'
    const bin = monitor ? this.paths.python : this.paths.bin
    if (!exists(bin)) {
      this.emit({ event: 'fatal', error: t('bench.notInstalled', { bin }) })
      return
    }
    this.stderr = ''
    this.buf = ''
    const child = spawn(bin, monitor ? ['-m', 'qc_mcp.midi_monitor'] : ['--leveling', '--socket', this.paths.socket], {
      cwd: this.paths.repo,
      // Node writes UTF-8 JSON. Windows otherwise decodes piped names in the local code page.
      env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
      stdio: ['pipe', 'pipe', 'pipe']
    })
    this.child = child
    child.stdout?.setEncoding('utf8')
    child.stdout?.on('data', (d: string) => this.feed(d))
    child.stderr?.on('data', (d) => { this.stderr += String(d) })
    child.on('error', (e) => { this.stderr += String(e) })
    child.on('close', () => {
      if (this.child !== child) return
      this.child = null
      // Fail every in-flight call, or a renderer await hangs for ever.
      const why = this.stderr.trim().split('\n').slice(-2).join(' ').slice(0, 300)
      this.pending.forEach((p) => p.fail(new Error(why || t('bench.exited'))))
      this.pending.clear()
      this.emit({ event: 'stopped', error: why || null })
    })
  }

  stop(): void {
    const child = this.child
    this.child = null
    this.pending.forEach((p) => p.fail(new Error(t('bench.stopped'))))
    this.pending.clear()
    if (child) {
      try { child.stdin?.end() } catch { /* already closed */ }
      setTimeout(() => { try { child.kill('SIGKILL') } catch { /* gone */ } }, 1500)
    }
  }

  private feed(chunk: string): void {
    // A stereo preview spans many chunks. Scan each byte for a newline only once.
    let from = 0
    let nl: number
    while ((nl = chunk.indexOf('\n', from)) >= 0) {
      const line = (this.buf + chunk.slice(from, nl)).trim()
      this.buf = ''
      from = nl + 1
      if (!line) continue
      let msg: Reply
      try { msg = JSON.parse(line) as Reply } catch { continue }
      if (typeof msg.event === 'string') { this.emit(msg as unknown as LevelEvent); continue }
      const waiter = this.pending.get(msg.id as number)
      if (!waiter) continue
      this.pending.delete(msg.id as number)
      waiter.ok(msg)
    }
    this.buf += chunk.slice(from)
  }

  /** One request/reply. Rejects on a bench-side error so the renderer can toast it. */
  call(op: string, args: Record<string, unknown> = {}, timeoutMs = 30000): Promise<Reply> {
    if (!this.child) this.start()
    const child = this.child
    if (!child) return Promise.reject(new Error(t('bench.notRunning')))
    const id = ++this.seq
    return new Promise<Reply>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id)
        reject(new Error(t('bench.timeout', { op, s: Math.round(timeoutMs / 1000) })))
      }, timeoutMs)
      this.pending.set(id, {
        ok: (v) => {
          clearTimeout(timer)
          if (v.ok === false) reject(new Error(String(v.error ?? t('bench.opFailed', { op }))))
          else resolve(v)
        },
        fail: (e) => { clearTimeout(timer); reject(e) }
      })
      try {
        child.stdin?.write(`${JSON.stringify({ ...args, op, id })}\n`)
      } catch (e) {
        clearTimeout(timer)
        this.pending.delete(id)
        reject(e as Error)
      }
    })
  }

}

export function diPayload(di: string | Float32Array[]) {
  return typeof di === 'string' ? { riff: di } : {
    channels: di.map(ch => Buffer.from(ch.buffer, ch.byteOffset, ch.byteLength).toString('base64'))
  }
}

export class Leveling extends JsonService {
  constructor(paths: Paths) { super(paths, 'leveling') }

  // ── typed calls ───────────────────────────────────────────────────────
  //
  // The bench speaks the repo's snake_case; the renderer is given camelCase, so
  // the rename happens once, here, instead of in every component.

  async cloudDIInfo(di: string | Float32Array[]): Promise<SampleState> {
    return await this.call('cloud_di_info', diPayload(di), 90000) as unknown as SampleState
  }

  async cloudReamp(productId: string | null, di: string | Float32Array[]) {
    const result = await this.call('cloud_reamp', { product_id: productId, monitor: true, ...diPayload(di) }, 180000)
    if (result.cancelled) return null
    if (typeof result.audio !== 'string' || !Array.isArray(result.grid) || result.grid.length !== 4) throw new Error(t('preview.unavailable'))
    const bytes = Buffer.from(result.audio, 'base64')
    return { audio: bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.length), grid: result.grid }
  }

  async state(): Promise<PresetState> {
    return toPreset((await this.call('state')).preset)
  }

  async folders(refresh = false): Promise<PresetFolder[]> {
    const r = await this.call('folders', { refresh }, refresh ? 90000 : 30000)
    return (r.folders as RawFolder[]).map((f) => ({
      key: f.key,
      name: f.name,
      isFactory: f.is_factory,
      isDownloads: f.is_downloads,
      presets: f.presets.map((p) => ({
        position: p.position, name: p.name, cloudId: p.cloud_id
      }))
    }))
  }

  async open(
    folderKey: string, position: number, isFactory: boolean, cloudId: string
  ): Promise<PresetState> {
    const r = await this.call('open', {
      folder_key: folderKey, position, is_factory: isFactory, cloud_id: cloudId
    })
    return toPreset(r.preset)
  }

  async level(row: number, db: number): Promise<number> {
    return (await this.call('level', { row, db }, 8000)).db as number
  }

  async toggle(row: number, which: 'mute' | 'solo', on: boolean): Promise<boolean> {
    return (await this.call('switch', { row, which, on }, 8000)).on as boolean
  }

  async scene(index: number): Promise<number> {
    return (await this.call('scene', { index }, 8000)).scene as number
  }

  async save(name = '', target?: { folderKey: string; position: number; name?: string }): Promise<{ name: string; position: number }> {
    if (!target) throw new Error('No verified preset slot to save')
    return (await this.call('save', {
      name, folder_key: target.folderKey, position: target.position, expected_name: target.name, overwrite: true
    }, 85000)).saved as { name: string; position: number }
  }

  async meter(on: boolean): Promise<boolean> {
    return (await this.call('meter', { on }, 8000)).metering as boolean
  }

  // ── the measured half ───────────────────────────────────────────────────
  // These need the optional audio extra. The service answers with a plain
  // `available: false` rather than failing, so the view can explain itself.

  async audio(): Promise<AudioState> {
    const r = await this.call('audio', {}, 10000)
    return {
      available: r.available === true,
      error: r.error as string | undefined,
      hint: r.hint as string | undefined,
      quadCortex: (r.quad_cortex ?? null) as AudioState['quadCortex'],
      sample: (r.sample ?? null) as string | null
    }
  }

  async sampleArm(opts: ArmOptions = {}) {
    return (await this.call('sample_arm', {
      gain_db: opts.gainDb, confirmed_db: opts.confirmedDb,
      threshold_dbfs: opts.thresholdDbfs ?? -40, max_seconds: opts.maxSeconds ?? 30, preview: opts.preview === true
    }, 30000)) as unknown as SampleState
  }

  async sampleStatus(): Promise<SampleState> {
    return (await this.call('sample_status', {}, 8000)) as unknown as SampleState
  }

  /** Facts and envelope for the riff on disk, whoever recorded it and whenever. */
  async sampleInfo(): Promise<SampleState> {
    return (await this.call('sample_info', {}, 20000)) as unknown as SampleState
  }

  async sampleStop(): Promise<SampleState> {
    return (await this.call('sample_stop', {}, 20000)) as unknown as SampleState
  }

  async sampleDiscard(): Promise<SampleState> {
    return (await this.call('sample_discard', {}, 30000)) as unknown as SampleState
  }

  /**
   * Play the riff through the preset and measure what comes back. Writes nothing.
   *
   * No row: the service finds the lane the signal enters on and the one it leaves
   * by, which are routinely different. Naming a row here would only get that wrong.
   */
  async measure(perceived = false): Promise<Measurement> {
    const r = await this.call('measure', { perceived }, 120000)
    return (r.measurement ?? r) as unknown as Measurement
  }

  /**
   * Measure, trim, verify — until the preset lands on target.
   *
   * Slow by nature: every iteration plays the whole riff. The service emits an
   * `autolevel` event per pass so the view can follow rather than freeze, which
   * is why the timeout here is generous.
   */
  /** Play the riff through the preset so it can be heard. Returns once started. */
  async samplePlay(): Promise<{ playing: boolean; seconds: number }> {
    return (await this.call('sample_play', {}, 20000)) as unknown as
      { playing: boolean; seconds: number }
  }

  async sampleStopPlay(): Promise<void> {
    await this.call('sample_stop_play', {}, 8000)
  }

  /** Put back every fader an applied trim moved. */
  async revertLevels(): Promise<{ reverted: { row: number; db: number }[] }> {
    return (await this.call('revert_levels', {}, 15000)) as unknown as
      { reverted: { row: number; db: number }[] }
  }

  /** Measure every preset given and report what each needs. Writes nothing. */
  async measureMany(
    presets: { folder_key: string; position: number; name: string; cloud_id?: string; is_factory?: boolean }[],
    o: { target?: number; metric?: string } = {}
  ): Promise<ReportResult> {
    const result = await this.call('measure_many', {
      presets, target: o.target ?? -18, metric: o.metric ?? 'lufs'
    }, 600000)
    if (result.error) throw new Error(String(result.error))
    return result as unknown as ReportResult
  }

  /** Measure every scene of the loaded preset. Writes nothing. */
  async measureScenes(o: SceneRequest): Promise<{ rows: SceneRow[] }> {
    const result = await this.call('measure_scenes', { target: o.target, scenes: o.scenes, preset: o.preset }, 600000)
    if (result.error) throw new Error(String(result.error))
    return { rows: result.rows as SceneRow[] }
  }

  async levelScenes(o: SceneRequest): Promise<SceneResult> {
    const result = await this.call('level_scenes', { target: o.target, scenes: o.scenes, preset: o.preset,
      trims: o.trims, dry_run: false }, 600000)
    if (result.error) throw new Error(String(result.error))
    return { written: result.written === true, scenes: result.scenes as SceneResult['scenes'] }
  }

  /**
   * Write one proposed correction, relative to where the fader is now.
   *
   * Separate from autolevel on purpose: the report shows a number, the user may
   * change it, and Apply has to write THAT. Re-measuring here would let the
   * table describe a change nobody is going to make.
   */
  /**
   * Stop the run after the preset it is on.
   *
   * Deliberately its own op rather than a flag on the request: a measurement of
   * a whole bench is ONE call that loops server-side, so there is nothing on
   * this side to interrupt — the Stop button used to set a local flag that the
   * loop never read, announce that it was stopping, and then measure every
   * remaining preset anyway.
   */
  /** The QC's IN n LEVEL trim, in dB. Global hardware state, not the preset's. */
  async inputLevel(port = 1): Promise<InputLevel> {
    return toInputLevel(await this.call('input_level', { port }, 10000))
  }

  async setInputLevel(db: number, port = 1): Promise<InputLevel> {
    // A baseline read, field-level update and correlated readback.
    return toInputLevel(await this.call('set_input_level', { db, port }, 15000))
  }

  async cancel(): Promise<{ cancelling: boolean }> {
    return (await this.call('cancel', {}, 10000)) as unknown as { cancelling: boolean }
  }

  /** The riffs the package ships, so nobody needs a guitar to start. */
  async riffs(includeLegacy = false): Promise<RiffList> {
    return (await this.call('riffs', { include_legacy: includeLegacy }, 30000)) as unknown as RiffList
  }

  async useRiff(name: string, path?: string): Promise<SampleState> {
    return (await this.call('use_riff', { name, path }, 60000)) as unknown as SampleState
  }

  async applyTrim(o: {
    folderKey?: string; position?: number; isFactory?: boolean; cloudId?: string; name?: string
    row?: number; db: number; absolute?: boolean
  }): Promise<ApplyResult> {
    return (await this.call('apply_trim', {
      folder_key: o.folderKey, position: o.position, name: o.name,
      is_factory: o.isFactory ?? false, cloud_id: o.cloudId ?? '',
      row: o.row, db: o.db, absolute: o.absolute
    }, 120000)) as unknown as ApplyResult
  }

  async autolevel(opts: {
    target?: number; metric?: string; tolerance?: number; dryRun?: boolean
  } = {}): Promise<AutoResult> {
    return (await this.call('autolevel', {
      target: opts.target ?? -18, metric: opts.metric ?? 'lufs',
      // Reports by default: moving the player's faders is a separate decision
      // from measuring, so it has to be asked for.
      tolerance: opts.tolerance ?? 0.5, dry_run: opts.dryRun ?? true
    }, 300000)) as unknown as AutoResult
  }
}

interface RawLane {
  row: number; db: number; pan: number; mute: boolean; solo: boolean
  out_portid: number; out: string; active: boolean; physical: boolean; blocks: number
}

interface RawFolder {
  key: string; name: string; is_factory: boolean; is_downloads: boolean
  presets: { position: number; name: string; cloud_id: string }[]
}

function toPreset(raw: unknown): PresetState {
  const p = raw as {
    name: string; folder_key: string; position: number | null; is_factory: boolean; cloud_id?: string
    scene: number; scene_labels: string[]; lanes: RawLane[]
  }
  return {
    name: p.name,
    folderKey: p.folder_key,
    position: p.position,
    isFactory: p.is_factory,
    cloudId: p.cloud_id,
    scene: p.scene,
    sceneLabels: p.scene_labels ?? [],
    lanes: (p.lanes ?? []).map((l) => ({
      row: l.row, db: l.db, pan: l.pan, mute: l.mute, solo: l.solo,
      outPortId: l.out_portid, out: l.out, active: l.active,
      physical: l.physical, blocks: l.blocks
    }))
  }
}

export interface Reply {
  id?: number
  ok?: boolean
  error?: string
  event?: string
  [k: string]: unknown
}
