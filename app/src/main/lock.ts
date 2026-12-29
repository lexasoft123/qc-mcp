import { readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { dirname, join } from 'node:path'
import type { SessionLock } from '../shared/types.js'
import { ps } from './util.js'

/**
 * Reading the one record that says who holds the device.
 *
 * The mirror of qc_mcp/lockfile.py — same file, same rules. Patchbay used to
 * assemble this out of `pgrep`, the existence of two FIFOs and a socket connect,
 * and those three could each be true while describing different worlds. This
 * asks the owner.
 *
 * A record whose process is gone is not an owner. That test is the whole reason
 * the file can be advisory: nothing has to be cleaned up for the truth to come
 * back, so a daemon that was SIGKILLed leaves no lasting lie.
 *
 * Windows reuses pids, so a live pid is not always the owner's. `readOwner`
 * settles that; use it wherever the answer is shown or acted on.
 */

export const lockPath = (socket: string, deviceId?: string | null): string =>
  join(dirname(socket), deviceId
    ? `session-${createHash('sha256').update(deviceId).digest('hex')}.json`
    : 'session.json')

function alive(pid: number): boolean {
  if (!pid || pid <= 0) return false
  try {
    process.kill(pid, 0)
    return true
  } catch (e) {
    // EPERM means it exists and belongs to somebody else
    return (e as NodeJS.ErrnoException).code === 'EPERM'
  }
}

/** The record, if its pid is alive. Never throws: an unreadable lock is no lock. */
export function read(socket: string, deviceId?: string | null): SessionLock | null {
  let raw: unknown
  try {
    raw = JSON.parse(readFileSync(lockPath(socket, deviceId), 'utf8'))
  } catch {
    return null
  }
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  if (deviceId && r.device_id !== deviceId) return null
  const pid = Number(r.pid)
  if (!alive(pid)) return null
  const owner = r.owner
  const mode = r.mode
  if (owner !== 'daemon' && owner !== 'mcp' && owner !== 'bench') return null
  if (mode !== 'bridge' && mode !== 'shared' && mode !== 'direct') return null
  return {
    pid,
    owner,
    mode,
    socket: typeof r.socket === 'string' ? r.socket : '',
    startedAt: typeof r.started_at === 'number' ? r.started_at * 1000 : null,
    firmware: typeof r.firmware === 'string' ? r.firmware : null,
    launchedBy: typeof r.launched_by === 'string' ? r.launched_by : null,
    appPid: typeof r.app_pid === 'number' ? r.app_pid : null
  }
}

/** Same number as REUSE_SLACK_S in qc_mcp/lockfile.py. */
const REUSE_SLACK_MS = 60_000

/** When a process was created, in epoch ms, or null if unknown. CIM rather than
 *  Get-Process, which leaves StartTime empty for services. */
export async function createdAt(pid: number): Promise<number | null> {
  const ms = Number(await ps(
    `([DateTimeOffset](Get-CimInstance Win32_Process -Filter 'ProcessId=${pid}').CreationDate)` +
    '.ToUnixTimeMilliseconds()'))
  return ms > 0 ? ms : null
}

let checked: { key: string; reused: boolean } | null = null

/**
 * The live owner, or null: `read`, minus a record whose pid has since gone to a
 * different process. An owner exists before it writes its record, so a process
 * created after `started_at` did not write it. An unknown time changes nothing.
 *
 * The state poll runs every two seconds and this starts a PowerShell, so the
 * answer is kept per record. Pass `fresh` before sending the pid a signal.
 */
export async function readOwner(
  socket: string, deviceId?: string | null, fresh = false, created = createdAt
): Promise<SessionLock | null> {
  const lock = read(socket, deviceId)
  if (!lock || lock.startedAt === null) return lock
  const key = `${lock.pid}:${lock.startedAt}`
  if (fresh || checked?.key !== key) {
    const born = await created(lock.pid)
    checked = { key, reused: born !== null && born > lock.startedAt + REUSE_SLACK_MS }
  }
  return checked.reused ? null : lock
}

/** Did WE start this one? Anything else is somebody else's to take over. */
export const isOurs = (lock: SessionLock | null): boolean =>
  lock?.launchedBy === 'patchbay'
