// Run after npm run build. Exercise the bundled renderer without a device or daemon.
const { join } = require('node:path')
const { pathToFileURL } = require('node:url')
const { mkdtempSync, rmSync } = require('node:fs')
const assert = require('node:assert/strict')

if (process.versions.electron) {
  const { app, BrowserWindow } = require('electron')
  app.whenReady().then(() => {
    app.dock?.hide()
    new BrowserWindow({ show: false, frame: false, width: 655, height: 473 }).loadURL('about:blank')
  })
} else {
  const profile = mkdtempSync(join(require('node:os').tmpdir(), 'patchbay-home-'))
  require('playwright-core')._electron.launch({
    executablePath: require('electron'), args: [__filename, '--user-data-dir=' + profile]
  }).then(async app => {
    try { await check(await app.firstWindow()) } finally { await app.close() }
  }).finally(() => rmSync(profile, { recursive: true, force: true }))
}

async function check(page) {
  page.setDefaultTimeout(5000)
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  await page.addInitScript(() => {
    const snap = {
      platform: 'mac', locale: 'en', version: '0.5.0',
      unseenReleases: [{ version: '0.5.0', highlights: ['coros42', 'liveMidi', 'scenes', 'devices'] }],
      prefs: { mode: 'bridge', bench: [], language: 'system' }, device: { present: true }, checks: [], clients: [],
      paths: { show: { repo: '/tmp/qc-mcp', cortex: '/Applications/Cortex Control.app' } },
      daemon: { state: 'running', session: 'direct', external: true, clients: [] },
      cortex: { installed: true, running: false, instrumented: { built: true } }
    }
    window.patchbay = {
      midiRead: async () => ({
        mini: true, firmware: '4.2.0',
        settings: { midi_thru: 2, midi_over_usb: true, midi_channel: 1, midi_clock_out: 0,
          midi_clock_in_enabled: false, internal_midi_clock_enabled: true, ignore_duplicate_pc: false }
      }),
      snapshot: async () => snap, onProgress() {}, cloudStatus: async () => ({}),
      onSnapshot(fn) {
        window.stopSession = () => fn({ ...snap, daemon: { state: 'stopped' } })
      },
      setMode: async mode => ({ ...snap, prefs: { mode }, daemon: { state: 'stopped' },
        cortex: { ...snap.cortex, running: true } }),
      update: { state: async () => ({ state: 'none' }), onState() {}, dismissNotes() {} }
    }
  })
  await page.goto(pathToFileURL(join(__dirname, '../out/renderer/index.html')).href)
  const focused = selector => page.waitForFunction(s => document.activeElement.matches(s), selector)
  await focused('.notes-card .modal-actions button:last-child')
  await page.keyboard.press('Tab')
  await focused('.notes-card header button')
  await page.keyboard.press('Shift+Tab')
  await focused('.notes-card .modal-actions button:last-child')
  await page.click('.notes-card h2')
  await page.keyboard.press('/')
  assert.equal(await page.getByRole('dialog').count(), 1)
  await page.keyboard.press('Escape')
  await focused('.ver')
  await page.keyboard.press('Enter')
  await focused('.notes-card .modal-actions button:last-child')
  await page.keyboard.press('Enter')
  await focused('.ver')
  const settings = '.titlebar > button:last-child'
  await page.click(settings)
  await focused('.prefs-card .dialog-body')
  assert.ok(await page.evaluate(() => {
    const body = document.querySelector('.prefs-card .dialog-body')
    const card = body.parentElement
    return document.querySelector('.app-content').inert && body.scrollHeight > body.clientHeight &&
      card.scrollHeight === card.clientHeight && card.scrollWidth === card.clientWidth
  }), 'Only the preferences body should scroll at minimum size')
  await page.keyboard.press('Shift+Tab')
  await focused('.prefs-card .modal-actions button:last-child')
  await page.keyboard.press('Tab')
  await focused('.prefs-card header button')
  await page.keyboard.press('Escape')
  await focused(settings)
  assert.equal(await page.locator('.app-content[inert]').count(), 0)
  await page.getByRole('button', { name: 'MIDI', exact: true }).click()
  const thru = page.getByRole('group', { name: 'MIDI Thru', exact: true })
  const merge = thru.getByRole('button', { name: 'Merge' })
  assert.ok(await merge.isDisabled())
  assert.equal(await merge.getAttribute('aria-pressed'), 'true')
  await thru.getByRole('button', { name: 'Off' }).click()
  assert.equal(await merge.getAttribute('aria-pressed'), 'false')
  assert.ok(await merge.isDisabled())
  await page.click('.m-actions button:last-child')
  await focused('.m-review .dialog-body')
  await page.keyboard.press('Shift+Tab')
  await focused('.m-review .modal-actions button:last-child')
  await page.keyboard.press('Tab')
  await focused('.m-review header button')
  await page.keyboard.press('Escape')
  await focused('.m-actions button:last-child')
  await page.getByRole('button', { name: 'Home', exact: true }).click()
  const checkSignalPath = async () => {
    await page.evaluate(() => document.fonts.ready)
    const offsets = await page.evaluate(() => {
      const rect = el => el.getBoundingClientRect()
      const center = el => (rect(el).top + rect(el).bottom) / 2
      const axis = center(document.querySelector('.flow .glyph'))
      return [...document.querySelectorAll('.flow .glyph, .flow .link i')].map(el => center(el) - axis)
    })
    assert.ok(offsets.length >= 5 && offsets.every(d => Math.abs(d) < 0.1),
      `Signal path offsets from icon center (px): ${offsets}`)
  }
  assert.equal(await page.locator('.m-direct input:checked:disabled').count(), 1)
  await checkSignalPath()
  await page.evaluate(() => window.stopSession())
  await page.focus('.m-bridge input:checked:enabled')
  await checkSignalPath()
  await page.keyboard.press('ArrowRight')
  await page.waitForSelector('.home-mode.warn .m-direct input:checked')
  await page.evaluate(() => document.fonts.ready)
  assert.ok(await page.evaluate(() => {
    const rect = s => document.querySelector(s).getBoundingClientRect()
    const tiles = rect('.hm-tiles'), plan = rect('.hm-plan'), actions = rect('.home-actions')
    return Math.abs(tiles.left + tiles.right - innerWidth) < 2 && tiles.bottom <= plan.top &&
      plan.bottom <= actions.top && actions.bottom <= rect('.rail').top
  }), 'Keep the centered mode, warning and action visible at minimum window size')
  assert.deepEqual(errors, [])
  console.log('PASS changelog and preferences focus, Mini MIDI Thru guard, adopted session and compact layout')
}
