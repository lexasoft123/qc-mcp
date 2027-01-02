import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { saveWindowSize, windowSize } from '../src/main/window-size.ts'

test('Patchbay restores normal window dimensions without scaling them again', t => {
  const dir = mkdtempSync(join(tmpdir(), 'patchbay-window-'))
  t.after(() => rmSync(dir, { force: true, recursive: true }))
  const file = join(dir, 'window-size.json')
  const area = { width: 1920, height: 1080 }
  const limits = { minWidth: 720, minHeight: 520 }
  const defaults = { ...limits, width: 1078, height: 788 }
  assert.deepEqual(windowSize(file, area, 1.1), defaults)
  const normal = { width: 1420, height: 935 }
  saveWindowSize(file, { getNormalBounds: () => ({ ...normal, x: -1800, y: 70 }) })
  assert.deepEqual(windowSize(file, area, 1.1), { ...limits, ...normal })
  const smaller = { width: 1280, height: 700 }
  assert.deepEqual(windowSize(file, smaller, 1.1), { ...limits, ...smaller })
  writeFileSync(file, '{"width":650,"height":450}')
  assert.deepEqual(windowSize(file, area, 1.1), { ...limits, width: 720, height: 520 })
  for (const bad of ['{', 'null', '{"width":"1300","height":850}', '{"width":850}']) {
    writeFileSync(file, bad)
    assert.deepEqual(windowSize(file, area, 1.1), defaults)
  }
})
