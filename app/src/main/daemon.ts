import { type ChildProcess, spawn } from 'node:child_process'
import { connect } from 'node:net'
import { readFileSync } from 'node:fs'
import type { DaemonInfo, Mode, Paths, SessionMode } from '../shared/types.js'
import { readOwner } from './lock.js'
import { IS_MAC } from './paths.js'
import { exists, lastErrorLine, ps, sleep } from './util.js'
import { t } from '../shared/i18n/index.js'

/**
 * Supervises the long-lived qc-mcp daemon — the process that owns the device
 * (directly, or through Cortex Control's session) and serves every MCP client
 * over one socket.
 *
 * The daemon opens either the selected USB unit or the legacy single-device
 * session. Both use the same endpoint for Patchbay and its registered clients:
 *
 *     qc-mcp --daemon --socket <path>     hold the device, serve clients
 *     qc-mcp --attach --socket <path>     stdio shim that proxies to the daemon
 *
 * Nothing here fakes a running daemon. If the binary rejects --daemon, `state`
 * stays 'stopped', `supported` goes false and `error` carries its stderr.
 */
/** Windows has no AF_UNIX everywhere, so the daemon writes its loopback port
 *  next to the endpoint file. */
function portFor(socketPath: string): number {
  try {
    return Number(readFileSync(`${socketPath}.port`, 'utf8').trim())
  } catch {
    return 0
  }
}

interface DaemonStatus {
  pid: number
  mode: SessionMode
  deviceId: string | null
}

/** On Windows the console script and venv Python can both be launchers.
 *  Follow the live parent chain, stopping at a missing or recycled PID. */
async function launchedBy(pid: number, childPid: number | undefined): Promise<boolean> {
  if (pid === childPid) return true
  if (process.platform !== 'win32' || !childPid) return false
  const chain = await ps(`
    $current = ${pid}
    $latest = [DateTime]::MaxValue
    $seen = @{}
    while ($current -and !$seen[$current]) {
      $seen[$current] = $true
      $p = Get-CimInstance Win32_Process -Filter "ProcessId=$current" -Property ParentProcessId,CreationDate
      if (!$p.CreationDate -or $p.CreationDate -gt $latest) { break }
      $current
      if ($current -eq ${childPid}) { break }
      $latest = $p.CreationDate
      $current = $p.ParentProcessId
    }`)
  return chain.split(/\s+/).includes(String(childPid))
}

export class Daemon {
  private child: ChildProcess | null = null
  /** Running, but not ours: adopted rather than spawned. */
  private external = false
  private deviceId: string | null = null
  private requestedDevice: string | null = null
  private daemonPid: number | null = null
  private startedAt: number | null = null
  private supported = true
  private error: string | null = null
  private mode: Mode = 'bridge'
  /** What the daemon said it actually opened — `auto` only resolves there. */
  private session: SessionMode | null = null
  private state: DaemonInfo['state'] = 'stopped'
  private clientNames: string[] = []
  /** One start at a time. Two overlapping presses used to have the second
   *  return instantly on `state !== 'stopped'`, so its caller reported a
   *  finished connect over a start that was still in flight. */
  private starting: Promise<void> | null = null
  private stopping: Promise<void> | null = null

  constructor(private paths: Paths) {}

  setPaths(paths: Paths): void { this.paths = paths }
  setDevice(id: string | null): void {
    if (id === this.requestedDevice) return
    this.requestedDevice = id
    this.error = null
  }
  setMode(mode: Mode): void { this.mode = mode }
  setClients(names: string[]): void { this.clientNames = names }

  info(): DaemonInfo {
    return {
      state: this.state,
      pid: this.daemonPid ?? this.child?.pid ?? null,
      startedAt: this.startedAt,
      socket: this.paths.socket,
      mode: this.mode,
      session: this.session,
      deviceId: this.deviceId,
      external: this.external,
      supported: this.supported,
      error: this.error,
      reportsPerSecond: 0,
      clients: this.clientNames
    }
  }

  /**
   * Actually connect. A socket file outlives a crashed daemon, so existence
   * alone lies — the same trap the repo already documents for the bridge FIFOs.
   */
  private endpointUp(): Promise<boolean> {
    if (!exists(this.paths.socket)) return Promise.resolve(false)
    return new Promise((resolve) => {
      const done = (v: boolean): void => { try { sock.destroy() } catch { /* gone */ } resolve(v) }
      const sock = IS_MAC
        ? connect(this.paths.socket)
        : connect(portFor(this.paths.socket), '127.0.0.1')
      sock.setTimeout(1000)
      sock.once('connect', () => done(true))
      sock.once('error', () => done(false))
      sock.once('timeout', () => done(false))
    })
  }

  /**
   * Is something already serving on our socket?
   *
   * A daemon started by hand — or left behind by a previous run of this app — is
   * a perfectly good daemon, and deleting its socket to start our own is both
   * rude and confusing: the UI said "stopped" while the device was plainly in
   * use. Connecting is the only honest test; the socket file existing is not.
   */
  private status(): Promise<DaemonStatus | null> {
    if (!exists(this.paths.socket)) return Promise.resolve(null)
    const port = IS_MAC ? 0 : portFor(this.paths.socket)
    if (!IS_MAC && !port) return Promise.resolve(null)
    return new Promise((resolve) => {
      const sock = IS_MAC ? connect(this.paths.socket) : connect(port, '127.0.0.1')
      let buffer = ''
      const done = (status: DaemonStatus | null): void => {
        sock.destroy()
        resolve(status)
      }
      sock.setEncoding('utf8')
      sock.setTimeout(1000, () => done(null))
      sock.once('connect', () => sock.write('{"id":1,"op":"status"}\n'))
      sock.once('error', () => done(null))
      sock.once('end', () => done(null))
      sock.on('data', (chunk) => {
        buffer += String(chunk)
        const line = buffer.indexOf('\n')
        if (line < 0 && buffer.length < 4096) return
        try {
          const s = JSON.parse(buffer.slice(0, line))
          if (s?.ok === true && s.id === 1 && Number.isInteger(s.pid) && s.pid > 0 &&
              (s.mode === 'bridge' || s.mode === 'shared' || s.mode === 'direct')) {
            done({ pid: s.pid, mode: s.mode, deviceId: typeof s.device_id === 'string' ? s.device_id : null })
            return
          }
        } catch { /* endpoint did not return a daemon status */ }
        done(null)
      })
    })
  }

  private matches(status: DaemonStatus): boolean {
    return this.requestedDevice === null ||
      (status.deviceId === this.requestedDevice && status.mode === 'direct')
  }

  /** Does the endpoint answer? The socket FILE existing proves nothing — it
   *  outlives the process that made it, and a process can outlive its socket. */
  async reachable(): Promise<boolean> {
    const status = await this.status()
    return status !== null && this.matches(status)
  }

  /** Take over reporting for a daemon we did not spawn. */
  private adopt(status: DaemonStatus, onChange: () => void): void {
    this.state = 'running'
    this.external = true
    this.error = null
    this.startedAt = this.startedAt ?? Date.now()
    this.daemonPid = status.pid
    this.session = status.mode
    this.deviceId = status.deviceId
    onChange()
  }

  start(onChange: () => void): Promise<void> {
    if (this.stopping) return this.stopping.then(() => this.start(onChange))
    if (this.starting) return this.starting
    if (this.state === 'running') return Promise.resolve()
    const run = this.begin(onChange).finally(() => { this.starting = null })
    this.starting = run
    return run
  }

  private async begin(onChange: () => void): Promise<void> {
    const existing = await this.status()
    if (existing) {
      if (this.matches(existing)) this.adopt(existing, onChange)
      else {
        this.error = t('device.endpointBusy')
        onChange()
      }
      return
    }
    if (!exists(this.paths.bin)) {
      this.error = t('daemon.notInstalled', { bin: this.paths.bin })
      onChange()
      return
    }
    this.state = 'starting'
    this.error = null
    this.session = null
    onChange()

    const socketPath = this.paths.socket
    const target = this.requestedDevice === null ? [] : ['--device', this.requestedDevice]
    let stderr = ''
    // --launched-by is what makes the lock able to say "ours": everything else
    // on this machine that opens the device is somebody's to take over, not
    // ours to stop.
    const child = spawn(this.paths.bin,
      ['--daemon', '--socket', socketPath, '--mode', this.mode, '--launched-by', 'patchbay', ...target], {
      cwd: this.paths.repo,
      stdio: ['ignore', 'pipe', 'pipe'],
      detached: false
    })
    this.child = child
    child.stdout?.resume()
    child.stderr?.on('data', (d) => { stderr += String(d) })
    child.on('error', (e) => { stderr += String(e) })
    child.on('close', () => {
      if (this.child !== child) return
      this.child = null
      this.daemonPid = null
      this.startedAt = null
      this.session = null
      this.deviceId = null
      if (this.state !== 'stopped') {
        this.state = 'stopped'
        this.error = (lastErrorLine(stderr) ?? '').slice(0, 400) || t('daemon.exited')
        // an immediate exit with an argument error means this build has no daemon
        if (/unrecognized arguments|no such option|--daemon/i.test(stderr)) this.supported = false
        onChange()
      }
    })

    // Wait generously: serve() opens the device, handshakes and detects the
    // firmware BEFORE it listens, so a busy device or a cold USB bus can push
    // first light well past a few seconds.
    const startupMs = process.platform === 'win32' ? 50000 : 30000
    const deadline = Date.now() + startupMs
    while (Date.now() < deadline) {
      if (this.child !== child) return
      const status = await this.status()
      if (status && this.matches(status) && await launchedBy(status.pid, child.pid)) {
        if (this.child !== child) return
        this.state = 'running'
        this.daemonPid = status.pid
        this.session = status.mode
        this.deviceId = status.deviceId
        this.startedAt = Date.now()
        onChange()
        return
      }
      await sleep(200)
    }
    // A timeout is not proof the entry point is missing — only an argument
    // error is (handled on 'exit'). Leave `supported` alone so one slow start
    // does not disable autoconnect for the rest of the session.
    if (this.child !== child) return
    this.error = t('daemon.timeout', { socket: socketPath, bin: this.paths.bin, seconds: startupMs / 1000 })
    await this.stop()
    onChange()
  }

  /**
   * End the session the lock names — somebody else's.
   *
   * By PID, from the record they wrote. The old code reached for
   * `pkill -f 'qc-mcp --daemon'`, which is both too broad (every daemon on the
   * machine) and too narrow (it never matched an MCP server that had opened the
   * device itself). Returns a sentence if it will not go.
   */
  async evict(owner: { pid: number; owner: string } | null): Promise<string | null> {
    if (!owner) return null
    if (owner.pid === process.pid) return null
    try {
      process.kill(owner.pid, 'SIGTERM')
    } catch (e) {
      const code = (e as NodeJS.ErrnoException).code
      if (code === 'ESRCH') return null                 // already gone
      if (code === 'EPERM') return t('lock.evictForeign', { owner: owner.owner })
      return t('lock.evictFailed', { owner: owner.owner, why: String(e) })
    }
    for (let i = 0; i < 40; i++) {
      try { process.kill(owner.pid, 0) } catch { return null }
      await sleep(250)
    }
    return t('lock.evictStuck', { owner: owner.owner, pid: String(owner.pid) })
  }

  /**
   * Stop it — including one we only adopted.
   *
   * This used to kill `child` and then unlink the socket unconditionally. For an
   * ADOPTED daemon there is no child, so the daemon kept running and holding the
   * device while its socket file was deleted out from under it: probe() could
   * never find it again, the UI said 'stopped' forever, and every later connect
   * failed on a device that was plainly in use. Now an adopted daemon is stopped
   * by pid, and a socket we did not create is never removed.
   */
  stop(): Promise<void> {
    if (this.stopping) return this.stopping
    const work = this.end().finally(() => { this.stopping = null })
    this.stopping = work
    return work
  }

  private async end(): Promise<void> {
    const wasExternal = this.external
    const child = this.child
    const pid = this.daemonPid
    this.daemonPid = null
    this.state = 'stopped'
    this.startedAt = null
    this.session = null
    this.deviceId = null
    this.child = null
    this.external = false

    if (child && child.pid) {
      if (child.exitCode !== null || child.signalCode !== null) return
      await new Promise<void>((resolve) => {
        const timeout = setTimeout(() => { child.kill('SIGKILL') }, 2000)
        child.once('exit', () => { clearTimeout(timeout); resolve() })
        child.kill('SIGTERM')
      })
    } else if (wasExternal) {
      // Adopted: no child to kill, so use the pid in the lock. `pkill -f
      // 'qc-mcp --daemon'` used to stand in for this — every daemon on the
      // machine, and never the MCP server that had opened the device itself.
      const owner = await readOwner(this.paths.socket, this.requestedDevice, true)
      if (owner?.pid !== pid || owner.owner !== 'daemon') return
      await this.evict(owner)
      // it owns the socket, so it cleans up after itself; wait for the endpoint
      // to actually close rather than deleting the file and calling it stopped
      for (let i = 0; i < 25 && (await this.endpointUp()); i++) await sleep(200)
    }
  }
}
