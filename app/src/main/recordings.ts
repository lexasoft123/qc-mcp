import { randomUUID } from 'node:crypto'
import { lstat, mkdir, readFile, readdir, rename, unlink, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import type { RecordedDI } from '../shared/types.js'
import { t } from '../shared/i18n/index.js'

// Keep the name and audio in one atomic file. A name like "Tele / bridge" is never a path.
const file = (id: string, name: string): string => id + '.' + Buffer.from(name).toString('base64url') + '.wav'
const audio = (bytes: Buffer): ArrayBuffer => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.length) as ArrayBuffer
const limit = 8

export function recordings(dir: string) {
  async function entries() {
    await mkdir(dir, { recursive: true, mode: 0o700 })
    if (!(await lstat(dir)).isDirectory()) throw Error(t('cs.readTakes'))
    const items = []
    for (const entry of await readdir(dir, { withFileTypes: true })) {
      const match = /^([a-f0-9-]{36})\.([A-Za-z0-9_-]{1,192})\.wav$/.exec(entry.name)
      if (!entry.isFile() || !match) continue
      const id = match[1], name = Buffer.from(match[2], 'base64url').toString('utf8')
      if (file(id, name) === entry.name) items.push({ id, name, path: join(dir, entry.name) })
    }
    return items
  }

  async function checkedPath(path: string) {
    const stat = await lstat(path)
    if (!stat.isFile() || stat.size > 24 * 1024 * 1024) throw Error(t('cs.readTakes'))
    return path
  }

  return {
    async names() {
      return (await entries()).slice(0, limit).map(({ id, name }) => ({ id, name }))
    },

    async pathFor(id: string) {
      const take = (await entries()).find(item => item.id === id)
      if (!take) throw Error(t('cs.readTakes'))
      return checkedPath(take.path)
    },

    async list(): Promise<RecordedDI[]> {
      const takes = (await entries()).slice(0, limit)
      return Promise.all(takes.map(async ({ id, name, path }) =>
        ({ id, name, audio: audio(await readFile(await checkedPath(path))) })))
    },

    async save(bytes: Buffer): Promise<RecordedDI> {
      const takes = await entries()
      if (takes.length >= limit) throw Error(t('cs.full'))
      let n = 1, name = t('cs.take', { n })
      while (takes.some(item => item.name.toLowerCase() === name.toLowerCase())) name = t('cs.take', { n: ++n })
      const id = randomUUID()
      const tmp = join(dir, id + '.tmp')
      try {
        await writeFile(tmp, bytes, { flag: 'wx', mode: 0o600 })
        await rename(tmp, join(dir, file(id, name)))
      } catch (err) {
        await unlink(tmp).catch(() => {})
        throw err
      }
      return { id, name, audio: audio(bytes) }
    },

    async edit(id: unknown, value: unknown): Promise<string | null> {
      const takes = await entries()
      const old = takes.find(item => item.id === id)
      if (!old) throw Error(t('cs.editFailed'))
      if (value === null) {
        await unlink(old.path)
        return null
      }
      const name = typeof value === 'string' ? value.trim().normalize('NFC') : ''
      if (!name || name.length > 48 || /[\x00-\x1f\x7f]/.test(name)) throw Error(t('cs.invalidTake'))
      if (takes.some(item => item.id !== id && item.name.toLowerCase() === name.toLowerCase())) {
        throw Error(t('cs.duplicateTake'))
      }
      if (name !== old.name) await rename(old.path, join(dir, file(old.id, name)))
      return name
    }
  }
}
