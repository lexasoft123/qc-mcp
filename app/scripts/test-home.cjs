// Run after npm run build. Exercise the bundled renderer without a device or daemon.
const { join } = require('node:path')
const { pathToFileURL } = require('node:url')
const { mkdtempSync, rmSync } = require('node:fs')
const assert = require('node:assert/strict')

if (process.versions.electron) {
  require('./test-background.cjs')
  const { app, BrowserWindow } = require('electron')
  app.whenReady().then(() => {
    new BrowserWindow({
      show: false, frame: false, width: 655, height: 473
    }).loadURL('about:blank')
  })
} else {
  const profile = mkdtempSync(join(require('node:os').tmpdir(), 'patchbay-home-'))
  require('playwright-core')._electron.launch({
    executablePath: require('electron'), args: [__filename, '--mute-audio', '--user-data-dir=' + profile]
  }).then(async app => {
    try { await check(await app.firstWindow(), app) } finally { await app.close() }
  }).finally(() => rmSync(profile, { recursive: true, force: true }))
}

async function check(page, app) {
  const resize = async (width, height) => {
    await app.evaluate(({ BrowserWindow }, size) => BrowserWindow.getAllWindows()[0].setContentSize(...size), [width, height])
    await page.waitForFunction(([w, h]) =>
      innerWidth === w && innerHeight === h, [width, height])
  }
  page.setDefaultTimeout(5000)
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  await page.addInitScript(() => {
    const snap = {
      platform: 'mac', locale: 'en', version: '0.6.0',
      unseenReleases: [{ version: '0.6.0', highlights: ['realRiffs', 'offlinePlayer', 'benchEdits', 'macAudio'] }],
      prefs: { mode: 'bridge', bench: [], language: 'system', verbose: true, logSessions: 3 }, device: { present: true }, checks: [], clients: [],
      paths: { show: { logPath: '~/Library/Application Support/patchbay/qc-mcp/interceptor/hid_log.txt', repo: '/tmp/qc-mcp', cortex: '/Applications/Cortex Control.app' } },
      daemon: { state: 'running', session: 'direct', external: true, clients: [] },
      cortex: { installed: true, running: false, instrumented: { built: true } }
    }
    window.patchbay = {
      window: { isMaximized: async () => false, onMaximized: () => () => {} },
      setPrefs: async patch => ({ ...snap, prefs: Object.assign(snap.prefs, patch) }),
      readLog: async () => [
        { t: '14:34:28.552', dir: 'tx', source: 'Patchbay', text: 'Read Version · 10 B' },
        { t: '14:34:28.553', dir: 'rx', source: 'Quad Cortex', text: 'Update Scene C · 12 B' }
      ],
      logSize: async () => 5242880,
      cloudCleanup: async () => {},
      leveling: { stop: async () => {} },
      midiRead: async () => ({
        mini: true, firmware: '4.2.0',
        settings: { midi_thru: 2, midi_over_usb: true, midi_channel: 16, midi_clock_out: 0,
          midi_clock_in_enabled: false, internal_midi_clock_enabled: true, ignore_duplicate_pc: false }
      }),
      snapshot: async () => snap, onProgress() {}, cloudStatus: async () => ({}),
      onSnapshot(fn) {
        window.reconnect = () => fn(snap)
        window.unplug = () => fn({ ...snap, device: { present: false }, daemon: { state: 'stopped' } })
        window.stopSession = () => fn({ ...snap, daemon: { state: 'stopped' } })
      },
      setMode: async mode => ({ ...snap, prefs: { mode }, daemon: { state: 'stopped' },
        cortex: { ...snap.cortex, running: true } }),
      update: { state: async () => ({ state: 'none' }), onState() {}, dismissNotes() {} }
    }
  })
  const root = process.argv[2] || join(__dirname, '..')
  await page.goto(pathToFileURL(join(root, 'out/renderer/index.html')).href)
  const focused = selector => page.waitForFunction(s => document.activeElement.matches(s), selector)
  await focused('.notes-card .modal-actions button:last-child')
  if (process.platform === 'win32') {
    // Playwright clicks bypass native hit testing. Check the order of the
    // overlapping regions Electron receives, with the dialog still open.
    assert.ok(await page.evaluate(() => {
      const bar = document.querySelector('.titlebar')
      const controls = document.querySelector('.win-controls')
      return controls && controls.querySelectorAll('button').length === 3 && !controls.closest('[inert]') &&
        getComputedStyle(bar).webkitAppRegion === 'drag' && getComputedStyle(controls).webkitAppRegion === 'no-drag' &&
        (bar.compareDocumentPosition(controls) & Node.DOCUMENT_POSITION_FOLLOWING)
    }), 'Windows controls must exclude their area after the title bar declares its drag region')
  }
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
  const retention = page.getByRole('group', { name: 'Sessions to keep' })
  await retention.getByRole('button', { name: '5' }).click()
  assert.equal(await retention.locator('[aria-pressed=true]').innerText(), '5')
  assert.equal(await page.evaluate(async () => (await window.patchbay.snapshot()).prefs.logSessions), 5)
  await page.keyboard.press('Escape')
  await focused(settings)
  assert.equal(await page.locator('.app-content[inert]').count(), 0)
  await page.getByRole('button', { name: 'Logs', exact: true }).click()
  await page.waitForSelector('.log-line.rx')
  assert.ok(await page.locator('.log-bar').evaluate(el => el.scrollWidth <= el.clientWidth))
  await page.locator('.log-bar').getByRole('button', { name: 'Sent' }).click()
  assert.equal(await page.locator('.log-line').count(), 1)
  assert.equal(await page.locator('.log-line.tx .log-source').innerText(), 'Patchbay')
  assert.equal(await page.locator('.log-line.tx span:last-child').innerText(), 'Read Version · 10 B')
  await page.getByRole('button', { name: 'MIDI', exact: true }).click()
  await resize(980, 716)
  await page.getByRole('button', { name: 'Input channel · 16' }).click()
  await focused('.m-options [aria-pressed=true]')
  await resize(655, 473)
  assert.ok(await page.evaluate(() => {
    const tabs = document.querySelector('.titlebar > .mode-seg')
    return tabs.children.length === 9 && tabs.scrollWidth <= tabs.clientWidth &&
      [...tabs.children].every(tab => tab.scrollWidth <= tab.clientWidth)
  }), 'All nine navigation labels should fit at minimum width')
  await page.waitForFunction(() => {
    const item = document.activeElement
    return item.closest('.m-options') && item.getBoundingClientRect().bottom <= item.closest('.view').getBoundingClientRect().bottom
  })
  await page.keyboard.press('ArrowUp')
  assert.equal(await page.locator('.m-options :focus').innerText(), '12')
  await page.keyboard.press('Escape')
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
  const button = name => page.getByRole('button', { name, exact: true })
  // Only stop() exists on the bench stub. Reading the guide needs no QC session.
  await page.evaluate(() => window.unplug())
  await page.evaluate(async () => {
    const snap = await window.patchbay.snapshot()
    window.patchbay.setPrefs = async patch => {
      Object.assign(snap.prefs, patch)
      return { ...snap, device: { present: false }, daemon: { state: 'stopped' } }
    }
  })
  await button('Phasing').click()
  const guide = page.getByRole('dialog', { name: 'Your first phase check' })
  await guide.waitFor()
  await focused('#tour-title')
  await page.keyboard.press('Shift+Tab')
  await focused('.tour-actions button:last-child')
  await page.keyboard.press('Enter')
  await button('Back').click()
  await guide.waitFor()
  const tourStep = async selector => {
    await page.waitForFunction(selector => {
      const bounds = s => document.querySelector(s)?.getBoundingClientRect()
      const target = bounds(selector)
      const ring = bounds('.tour-spotlight'), card = bounds('.tour-card')
      return target && ring && card && ring.width > 0 && ring.height > 0 &&
        ring.top <= target.top && ring.bottom >= target.bottom &&
        ring.left <= target.left && ring.right >= target.right &&
        (ring.bottom <= card.top || ring.top >= card.bottom || ring.right <= card.left || ring.left >= card.right)
    }, selector)
    const next = page.locator('.tour-actions').getByRole('button', { name: 'Next', exact: true })
    if (await next.count()) await next.click()
  }
  for (const selector of ['.ph-scope', '.cs-reference .xport', 'header button', '.ph-report', '.ph-field',
    '.ph-plan button', '.ph-summary', '.ph-plan button']) {
    await tourStep('.ph-demo ' + selector)
  }
  assert.ok(await page.locator('.ph-demo').evaluate(demo => demo.inert))
  await button('Got it').click()
  await page.getByText('Connect your Quad Cortex', { exact: true }).waitFor()
  assert.equal(await page.evaluate(async () => (await window.patchbay.snapshot()).prefs.phasingGuideSeen), true)
  await button('Guide').click()
  await button('Skip tour').click()
  await focused('.phasing header button[aria-haspopup=dialog]')
  await page.evaluate(() => {
    window.patchbay.recordedDIs = async () => []
    window.patchbay.leveling.onEvent = () => () => {}
  })
  await button('Presets').click()
  await page.getByRole('dialog', { name: 'Find a preset' }).waitFor()
  await focused('#tour-title')
  for (const selector of ['.cs-tools .mode-seg', '.cloud-form', '.cs-details-toggle', '.cs-live',
    '.cs-reference .xport-facts', '.cs-reference .rec', '.cs-reference .play', '.riff-head .mode-seg',
    '.cs-previews']) {
    if (selector === '.cs-live' && process.env.PATCHBAY_TEST_SHOTS) {
      await page.screenshot({path:join(process.env.PATCHBAY_TEST_SHOTS, 'tour-live.png')})
    }
    await tourStep('.cs-view ' + selector)
  }
  await button('Got it').click()
  await focused('.cs-guide')
  assert.equal(await page.evaluate(async () => (await window.patchbay.snapshot()).prefs.presetsGuideSeen), true)
  await button('Guide').click()
  await focused('#tour-title')
  await page.keyboard.press('Escape')
  await focused('.cs-guide')
  console.log('PASS offline Presets tour, control highlights, replay and keyboard dismissal')
  await button('Leveling').click()
  const rows = page.locator('.rp-row')
  await rows.nth(12).waitFor()
  assert.equal(await rows.count(), 13)
  assert.ok(await rows.first().locator('.wave-base').isVisible())
  for (const [name, seconds] of [
    ['Chords · Strat', 10.5],
    ['Chords · Les Paul', 11.5],
    ['Chug · Strat', 10.5],
    ['Chug · Les Paul', 10.9],
    ['Dynamics · Strat', 10.0],
    ['Dynamics · Les Paul', 10.4],
    ['Lead · Strat', 11.6],
    ['Lead · Les Paul', 11.6],
  ]) {
    assert.equal(await page.getByLabel('Seek in ' + name, { exact: true }).getAttribute('max'), String(seconds))
    await button('Play ' + name).click()
    await button('Pause ' + name).click()
  }
  await button('Play Chords · Strat').click()
  await page.waitForFunction(() => Number(document.querySelector('.rp-seek input').value) > 0)
  await button('Pause Chords · Strat').click()
  await button('Play all').click()
  const seek = page.getByLabel('Seek in Chords · Strat')
  await seek.press('End')
  await button('Pause Chords · Les Paul').waitFor()
  await button('Stop all').click()
  const firstRiff = await rows.first().boundingBox()
  const input = page.locator('.riff-preview input[type=file]')
  await input.setInputFiles({ name: 'bad.wav', mimeType: 'audio/wav', buffer: Buffer.from('not audio') })
  await page.locator('.riff-preview [role=alert]').waitFor()
  assert.deepEqual(await rows.first().boundingBox(), firstRiff, 'A WAV error must not move playback controls')
  await input.setInputFiles(join(__dirname, '../src/renderer/src/generated-riffs/lead.wav'))
  await button('Play lead.wav').click()
  await button('Remove lead.wav from preview').click()
  assert.equal(await rows.count(), 13)
  await button('Play Lead').click()
  await button('Home').click()
  assert.equal(await rows.count(), 0)
  console.log('PASS offline riffs, pause, seek, play all, WAV validation, preview and removal')

  await page.evaluate(async () => {
    let loaded = null
    const recordings = [
      { name: 'Chords · Strat', seconds: 10.5, peak: -19.71, lufs: -37 },
      { name: 'Dynamics · Les Paul', seconds: 10.4, peak: -5.13, lufs: -28 }
    ]
    const snap = await window.patchbay.snapshot()
    snap.daemon.startedAt = Date.now()
    snap.devices = [{ id: 'alternate', model: 'QC Mini' }]
    window.patchbay.selectDevice = async () => snap
    snap.prefs.bench = Array.from({ length: 5 }, (_, position) => ({
      folderKey: 'f', position, name: 'Preset ' + position, cloudId: '', scene: null
    }))
    window.trims = []
    const active = snap.prefs.bench[2]
    let level = 0
    window.patchbay.setPrefs = async changes => {
      Object.assign(snap.prefs, changes)
      return snap
    }
    const listeners = new Set()
    const emit = event => listeners.forEach(fn => fn(event))
    Object.assign(window.patchbay.leveling, {
      start: async () => {}, meter: async () => {}, onEvent: fn => { listeners.add(fn); return () => listeners.delete(fn) },
      dsp: () => new Promise(resolve => { window.finishDsp = resolve }),
      measureMany: async slots => slots.forEach(({ position, name }) => {
        const result = position === 1 || window.failAll
          ? { error: 'silent' } : { measured: -16, correction_db: -2 }
        emit({ event: 'measured', row: { position, name, ...result } })
      }),
      applyTrim: async ({ position, db }) => {
        window.trims.push([position, db])
        return { row: 0, from_db: 0, db, applied_db: db }
      },
      inputLevel: async () => ({ db: 0, minDb: -12, maxDb: 60 }),
      state: async () => ({ ...active, isFactory: false, scene: 0, sceneLabels: ['Clean', 'Crunch', 'Lead'],
        lanes: [{ out: 'Multi Out', row: 0, physical: true, active: true, db: level }] }),
      level: async (_, db) => { level = db },
      save: async () => ({ name: active.name }),
      measureScenes: async ({ scenes }) => {
        for (const scene of scenes) emit({ event: 'scene_measured', row: {
          scene, measured: -22, true_peak: -3, correction_db: 4
        } })
      },
      levelScenes: async ({ preset, scenes, trims }) => {
        window.sceneRequest = { preset, scenes, trims }
        return { written: true, scenes: scenes.map(scene => ({
          scene, measured: -22, true_peak_dbtp: -3, applied_db: trims[scene]
        })) }
      },
      sampleArm: async () => { throw Error('Cannot record. ' + 'Check the audio input. '.repeat(10)) },
      measure: async () => ({ error: 'No signal. '.repeat(20) }),
      samplePlay: async () => {},
      sampleStopPlay: async () => emit({ event: 'play' }),
      riffs: async () => ({ riffs: recordings, loaded }),
      audio: async () => ({ available: true, sample: loaded }),
      useRiff: async name => {
        const r = recordings.find(item => item.name === name)
        loaded = r.name
        return { state: 'done', path: name, duration_s: r.seconds, peak_dbfs: r.peak, lufs: r.lufs }
      }
    })
    window.reconnect()
  })
  await page.evaluate(() => {
    window.patchbay.cloudDownloads = async () => []
    window.patchbay.recordedDIs = async () => []
    window.patchbay.cloudDIInfo = async () => ({ duration_s: 2, lufs: -24, peak_dbfs: -19.7, peaks: [0.1, 0.05, 0.09] })
  })
  await resize(980, 716)
  const transport = async view => {
    await button(view).click()
    assert.equal(await page.locator('.startup-tour').count(), 0)
    await page.locator('.xport-btn.rec:enabled').waitFor()
    if (view === 'Phasing') await page.locator('.phasing .xport-facts').filter({ hasText: '-19.7 dBFS' }).waitFor()
    const panel = page.locator(view === 'Leveling' ? '.lvl-reference' : '.cs-reference')
    for (const selector of ['.xport-facts', '.xport-gain', '.cs-picker', '.xport-btn.rec', '.xport-btn.play', '.xport-tape', '.wave', '.inmeter', '.playhead']) {
      assert.equal(await panel.locator(selector).count(), 1, view + ' missing ' + selector)
    }
    assert.equal(await panel.locator('.xport-foot, .xport-error').count(), 0)
    assert.equal(await panel.locator('.xport-gain [role=slider]').getAttribute('aria-valuenow'), '0')
    assert.doesNotMatch(await panel.innerText(), /Original DI level|Recorded at 0 dB/i)
    if (process.env.PATCHBAY_TEST_SHOTS) {
      await panel.screenshot({ path: join(process.env.PATCHBAY_TEST_SHOTS, view + '.png'), animations: 'disabled' })
    }
    return panel.evaluate(async el => {
      const rec = el.querySelector('.rec'), knob = el.querySelector('.knob')
      await Promise.all(rec.getAnimations().map(animation => animation.finished))
      const a = rec.getBoundingClientRect(), b = knob.getBoundingClientRect()
      const style = getComputedStyle(rec)
      return {
        label: knob.getAttribute('aria-label'),
        dot: getComputedStyle(rec.querySelector('.g')).color, text: style.color,
        border: style.borderColor, glow: style.boxShadow, background: style.backgroundColor,
        geometry: [a.width, a.height, b.width, b.height]
      }
    })
  }
  const presets = await transport('Presets')
  const leveling = await transport('Leveling')
  await page.locator('.bt-row.on').filter({ hasText: 'Preset 2' }).waitFor()
  assert.notEqual(leveling.glow, 'none')
  assert.deepEqual(presets, leveling, 'Match the idle Leveling transport in Presets')
  // A message can move a button inside a band whose own height never changes.
  const targets = selectors => page.locator(selectors).evaluateAll(els => els.map(el => {
    const { x, y, width, height } = el.getBoundingClientRect()
    return [x, y, width, height, el.contains(document.elementFromPoint(x + width / 2, y + height / 2))]
  }))
  for (const [w, h] of [[1454, 896], [980, 716], [655, 473]]) {
    await resize(w, h)
    const buttons = '.bt-add, .lvl-target button, .bt-row.on .bt-remove, .bt-foot button:last-child'
    const before = await targets(buttons)
    assert.equal(before.length, 4)
    await page.locator('.xport-btn.rec').click()
    await page.locator('.bt-foot-text').filter({ hasText: 'Cannot record' }).waitFor()
    assert.deepEqual(await targets(buttons), before, 'Recording error at ' + w)
    await button('Dismiss').click()
    assert.deepEqual(await targets(buttons), before, 'Dismiss at ' + w)
  }
  await button('DSP').click()
  const dsp = page.locator('.modal-card:has(.dsp-readings)')
  await dsp.evaluate(el => Promise.all(el.getAnimations().map(a => a.finished)))
  const dspActions = '.modal-card button'
  const pending = await targets(dspActions)
  await page.waitForFunction(() => typeof window.finishDsp === 'function')
  await page.evaluate(() => window.finishDsp({ cores: [], meters: [] }))
  await dsp.locator('.modal-actions button:enabled').waitFor()
  assert.deepEqual(await targets(dspActions), pending, 'DSP readings must not move Close or Measure again')
  await page.keyboard.press('Escape')
  const source = page.locator('.xport').getByRole('button', { name: 'Source' })
  for (const [name, peak] of [['Chords · Strat', '-19.7'], ['Dynamics · Les Paul', '-5.1']]) {
    await source.click()
    await page.getByRole('option').filter({ hasText: name }).click()
    await page.locator('.xport-facts').filter({ hasText: peak + ' dBFS' }).waitFor()
    assert.ok((await source.innerText()).includes(name))
  }
  await page.keyboard.press('p')
  await page.locator('.xport.is-playing').waitFor()
  await page.keyboard.press('p')
  await page.locator('.xport.is-recorded').waitFor()
  await button('Manual').click()
  await page.waitForSelector('.drw')
  const captureLeveling = async name => {
    if (process.env.PATCHBAY_TEST_SHOTS) {
      await page.screenshot({ path: join(process.env.PATCHBAY_TEST_SHOTS, name + '.png'), animations: 'disabled' })
    }
  }
  await captureLeveling('manual-minimum')
  await page.locator('.drw').evaluate(el => { el.scrollTop = el.scrollHeight })
  const manualTools = await targets('.drw-tools button')
  await button('Measure').click()
  await page.locator('.drw-out.bad').waitFor()
  assert.deepEqual(await targets('.drw-tools button'), manualTools, 'Keep manual tools under the cursor')
  await page.locator('.drw-link .chip').last().click()
  await button('Load Preset 1').click()
  await page.getByRole('dialog', { name: 'Save before switching?' }).waitFor()
  await page.keyboard.press('Escape')
  await button('Home').click()
  await page.getByRole('dialog', { name: 'Save before switching?' }).waitFor()
  await page.keyboard.press('Escape')
  await button('Save preset').click()
  await button('Remove Preset 0 from Leveling only').click()
  await button('Undo removal').waitFor()
  assert.equal(await page.locator('.bt-row').count(), 4)
  assert.match(await page.locator('.lvl-live').innerText(), /Preset 2/)
  await button('Undo removal').click()
  await page.locator('.bt-row').nth(4).waitFor()
  await page.locator('.device-trigger').press('Enter')
  await page.locator('.device-list button').press('Enter')
  await page.waitForSelector('.device-list', { state: 'detached' })
  assert.equal(await page.locator('.drw').count(), 1)
  const preview = button('Preview riffs')
  await preview.press('Enter')
  await page.waitForSelector('.riff-preview')
  await page.keyboard.press('Escape')
  await page.waitForSelector('.riff-preview', { state: 'detached' })
  await preview.press('Space')
  await button('Play Chug').click()
  await button('Pause Chug').waitFor()
  await page.keyboard.press('Escape')
  await page.waitForSelector('.riff-preview', { state: 'detached' })
  assert.ok((await source.innerText()).includes('Dynamics · Les Paul'))
  console.log('PASS linked bench preview and dismissal')
  await button('Auto').click()
  await button('Scenes · 8').click()
  await button('Measure 8').click()
  await page.locator('.prop input').first().waitFor()
  assert.equal(await page.locator('.prop input').first().inputValue(), '2.0', 'Peak limit')
  await page.locator('.prop input').first().press('ArrowDown')
  await button('Apply 8').click()
  await button('Apply trims').click()
  await button('Save preset').waitFor()
  const request = await page.evaluate(() => window.sceneRequest)
  assert.equal(request.preset.name, 'Preset 2')
  assert.equal(request.trims[0], 1.5)
  await button('Save preset').click()
  await button('Verify 8').click()
  await page.locator('.bt-copy strong').filter({ hasText: 'Verified' }).waitFor()
  await button('Presets · 5').click()
  const tableHeight = async h => {
    await resize(655, h)
    return page.locator('.bt-body').evaluate(el => el.getBoundingClientRect().height)
  }
  const compact = await tableHeight(550)
  assert.ok(await page.locator('.xport-tape').evaluate(tape => {
    const wave = tape.querySelector('.wave svg').getBoundingClientRect()
    const box = tape.getBoundingClientRect()
    return wave.height > 0 && wave.width > 0 && wave.top >= box.top && wave.bottom <= box.bottom &&
      wave.left >= box.left && wave.right <= box.right
  }), 'The compact waveform should fit its track')
  assert.ok(await tableHeight(551) >= compact, 'Taller windows should keep the same preset rows visible')
  await resize(980, 716)
  const measure = button('Measure 5')
  await measure.click()
  const apply = page.locator('.bt-foot button').filter({ hasText: 'Apply' })
  await apply.filter({ hasText: 'Apply 4' }).waitFor()
  await captureLeveling('auto-default')
  assert.match(await page.locator('.bt-foot-text').innerText(), /Preset 1.*silent/)
  const trim = page.locator('.prop input').nth(1)
  await trim.focus()
  await resize(655, 473)
  await page.waitForFunction(() => {
    const field = document.activeElement.getBoundingClientRect()
    return document.activeElement.matches('.prop input') &&
      field.top >= document.querySelector('.bt-colhead').getBoundingClientRect().bottom + 4 &&
      field.bottom <= document.querySelector('.bt-body').getBoundingClientRect().bottom - 4
  })
  await page.keyboard.press('ArrowUp')
  assert.equal(await trim.inputValue(), '-1.5')
  await captureLeveling('auto-minimum')
  await apply.click()
  await button('Apply trims').waitFor()
  assert.equal(await page.evaluate(() => window.trims.length), 0)
  await button('Apply trims').click()
  await page.waitForFunction(() => window.trims.length === 4)
  assert.deepEqual(await page.evaluate(() => window.trims), [[0, -2], [2, -1.5], [3, -2], [4, -2]])
  await button('Save 4').waitFor()
  assert.equal(await apply.count(), 0, 'Do not apply a measured delta twice')
  await button('Undo').click()
  await page.evaluate(() => { window.failAll = true })
  await measure.click()
  await button('Retry').first().waitFor()
  assert.equal(await apply.count(), 0)
  console.log('PASS focused controls, MIDI and trim resize, partial and failed measurements')
  await page.evaluate(audio => {
    const take = {
      layoutChanged: true, measurementOnly: false, stereoLevels: [-21,-21,-21], testSlots: [{row: 1, column: 5}], token: 'before', preset: 'Parallel', scene: 1, audio,
      amps: [0, 1].map(row => ({ row, name: 'Amp ' + row, cab: 'Cab', db: -20 })),
      bands: [80, 150, 350, 800, 2500, 6000], interaction: [-1, -2, 0, 1, 0],
      phaseSpectrum: Array(85).fill(-1), predictedSpectrum: Array(85).fill(1),
      stereoSpectrum: Array(85).fill(-30),
      predicted: [1, 2, 0, -1, 0], proposed: [{ row: 1, column: 5 }], gain: 2,
      pairs: [{ a: 0, b: 1, correlation: -0.5, degrees: [170, 95, null, 30, -15] }]
    }
    Object.assign(window.patchbay.leveling, {
      phaseScan: di => new Promise(resolve => {
        window.scanFrames = di[0]?.length
        window.finishScan = () => {
          window.patchbay.leveling.phaseScan = async () => take
          resolve(take)
        }
      }),
      phaseApply: async token => {
        if (token !== 'before') throw Error('Wrong measurement')
        return { ...take, token: 'after', kept: true, channelGain: [1.4,1.6],
          trials: [{ inverted: [1], gain: -3.2, channels: [-3.1, -3.3] }, { inverted: [], gain: 1.5, channels: [1.4, 1.6] }],
          stereoSpectrum: Array(85).fill(-27), normalRows: [1], measuredGain: 1.5 }
      },
      phaseUndo: async token => {
        if (token !== 'after') throw Error('Wrong adjustment')
        return { layoutChanged: false }
      }
    })
  }, require('node:fs').readFileSync(join(__dirname, '../src/renderer/src/generated-riffs/lead.wav')).toString('base64'))
  await resize(980, 716)
  assert.deepEqual(await transport('Phasing'), presets, 'Match the Presets transport in Phasing')
  assert.equal(await guide.count(), 0, 'Reconnecting should not repeat the guide')
  assert.match(await source.innerText(), /Dynamics · Les Paul/)
  await resize(655, 473)
  await source.click()
  await page.getByRole('option').filter({ hasText: 'Chords · Strat' }).click()
  await page.locator('.riff-head').getByText('Dry DI').click()
  await page.keyboard.press('p')
  await page.locator('.xport.is-playing').waitFor()
  assert.ok(await button('Measure phase').isDisabled())
  await page.keyboard.press('p')
  await page.locator('.phasing input[type=file]').setInputFiles(join(__dirname, '../src/renderer/src/generated-riffs/lead.wav'))
  await source.filter({ hasText: 'lead.wav' }).waitFor()
  assert.ok(await page.locator('.phasing .xport').evaluate(el => el.scrollWidth <= el.clientWidth))
  if (process.env.PATCHBAY_TEST_SHOTS) {
    await page.screenshot({ path: join(process.env.PATCHBAY_TEST_SHOTS, 'phasing-compact.png') })
  }
  await button('Measure phase').click()
  await page.locator('.titlebar[inert]').waitFor()
  assert.ok(await button('Guide').isDisabled())
  await page.keyboard.press(process.platform === 'darwin' ? 'Meta+1' : 'Control+1')
  assert.ok(await page.locator('.ph-process').isVisible())
  assert.ok(await source.isDisabled())
  assert.ok(await page.locator('.phasing .rec').isDisabled())
  assert.ok(await page.evaluate(() => window.scanFrames > 48000), 'Scan receives the decoded WAV')
  await page.evaluate(() => window.finishScan())
  await page.getByText('Post-cab phase').waitFor()
  await page.getByText(/Temporary taps removed/).waitFor()
  await page.getByText(/USB 7\/8 · Before the mixer/).waitFor()
  await button('Test & apply').click()
  await page.getByText('Normal L + R', { exact: false }).waitFor()
  assert.equal(await page.locator('.phasing .xport').count(), 0)
  await page.getByText('Stereo change').waitFor()
  await page.getByText('Stereo tests vs original').click()
  await page.getByText('-3.20 dB').waitFor()
  await page.getByText('L -3.10 dB · R -3.30 dB').waitFor()
  await page.getByText(/USB 5\/6 · Final stereo output/).waitFor()
  const cursor = page.locator('.ph-field input')
  await cursor.press('Home')
  assert.match(await cursor.getAttribute('aria-valuetext'), /62.5 Hz.*Δ \+3.0 dB/)
  await cursor.press('End')
  assert.match(await cursor.getAttribute('aria-valuetext'), /8000 Hz/)
  await button('Bands').click()
  await cursor.press('Home')
  assert.match(await cursor.getAttribute('aria-valuetext'), /80–150 Hz/)
  await button('Phase effect').click()
  await button('Play Before').click()
  await button('Play After').click()
  await button('Pause After').waitFor()
  await button('Guide').click()
  await guide.waitFor()
  await page.keyboard.press('Escape')
  await button('Play After').waitFor()
  await focused('.phasing header button[aria-haspopup=dialog]')
  await button('Home').click()
  await button('Phasing').click()
  await button('Undo changes').click()
  await button('Measure phase').waitFor()
  await page.evaluate(() => {
    const scan = window.patchbay.leveling.phaseScan
    const apply = window.patchbay.leveling.phaseApply
    window.patchbay.leveling.phaseScan = async () => ({ ...await scan(), proposed: [] })
    window.patchbay.leveling.phaseApply = async token => ({ ...await apply(token), kept: false,
      channelGain: [-3.1,-3.3], measuredGain: -3.2, token: '' })
  })
  await button('Measure phase').click()
  await button('Test & apply').click()
  await page.getByText('Original retained').waitFor()
  await button('Play Trial').waitFor()
  assert.equal(await button('Undo changes').count(), 0)
  await button('Finish comparison').click()
  await page.evaluate(() => {
    const scan = window.patchbay.leveling.phaseScan
    window.patchbay.leveling.phaseScan = async () => ({ ...await scan(), proposed: [], measurementOnly: true })
  })
  await button('Measure phase').click()
  await page.getByText(/Measurement only/).waitFor()
  assert.equal(await button('Test & apply').count(), 0)
  await source.click()
  await page.getByRole('option').filter({ hasText: 'Chords · Strat' }).click()
  await button('Measure phase').waitFor()
  assert.equal(await page.locator('.ph-report').count(), 0, 'Changing reference invalidates the previous scan')
  console.log('PASS Phasing scan, verified polarity, stereo A/B and undo after navigation')
  assert.deepEqual(errors, [])
  console.log('PASS changelog and preferences focus, Mini MIDI Thru guard, adopted session and compact layout')
}
