import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, readdir, readFile, rm, stat, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { recordings } from '../src/main/recordings.ts'

test('recorded DIs survive a new library instance and can be renamed and deleted by ID only', async t => {
  const root = await mkdtemp(join(tmpdir(), 'patchbay-dis-'))
  t.after(() => rm(root, { force: true, recursive: true }))
  const dir = join(root, 'recorded-dis')
  const outside = join(root, 'reference_di.wav')
  await writeFile(outside, 'Leveling')
  const data = Buffer.from([1, 2, 3])
  const library = recordings(dir)
  const first = await library.save(data)
  assert.ok(first.id)
  const firstPath = await library.pathFor(first.id)
  assert.deepEqual(await library.names(), [{ id: first.id, name: first.name }])
  await assert.rejects(library.pathFor(outside))
  const next = await library.save(Buffer.from([4, 5]))
  assert.equal(first.name, 'Take 1')
  assert.equal(next.name, 'Take 2')
  await assert.rejects(library.edit(first.id, ' take 2 '), /already/)
  await assert.rejects(library.edit(first.id, '  '), /name/)
  await assert.rejects(library.edit(first.id, 'a'.repeat(49)), /name/)
  await assert.rejects(library.edit('../reference_di.wav', null))
  await assert.rejects(library.edit(outside, 'rename'))
  await library.edit(first.id, '  Tele / 电吉他  ')
  const reopened = recordings(dir)
  const newPath = await reopened.pathFor(first.id)
  assert.notEqual(newPath, firstPath)
  assert.deepEqual(await readFile(newPath), data)
  const take = (await reopened.list()).find(item => item.id === first.id)!
  assert.equal(take.name, 'Tele / 电吉他')
  assert.deepEqual(Buffer.from(take.audio), data)
  await reopened.edit(first.id, null)
  await assert.rejects(reopened.pathFor(first.id))
  await assert.rejects(reopened.edit(first.id, null))
  assert.deepEqual(await library.list(), [next])
  assert.equal(await readFile(outside, 'utf8'), 'Leveling')
  const files = await readdir(dir)
  assert.equal(files.length, 1)
  if (process.platform !== 'win32') assert.equal((await stat(join(dir, files[0]))).mode & 0o077, 0)
})

test('the eight-take limit never evicts an existing recording', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'patchbay-dis-'))
  t.after(() => rm(dir, { force: true, recursive: true }))
  const library = recordings(dir)
  for (let i = 0; i < 8; i++) await library.save(Buffer.from([i]))
  const before = await library.list()
  await assert.rejects(library.save(Buffer.from([9])), /slots/)
  assert.deepEqual(await library.list(), before)
  const first = before.find(item => item.name === 'Take 1')!
  await library.edit(first.id, null)
  assert.equal((await library.save(Buffer.from([10]))).name, 'Take 1')
})
