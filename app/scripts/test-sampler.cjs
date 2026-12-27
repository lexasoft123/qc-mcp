// macOS. Run after npm run build with the repository's audio + MIDI venv.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const { join, resolve } = require('node:path')
const { _electron } = require('playwright-core')
const { build } = require('vite')

const appDir = resolve(__dirname, '..')
const local = '10000000-0000-0000-0000-000000000001'
const remote = '10000000-0000-0000-0000-000000000002'

// Bundle the production IPC handlers with a fixed session, never the user's
// daemon manager. The normal preload, renderer and Python pipes stay intact.
async function bundle(root) {
  const snapshot = {
    platform: 'mac', locale: 'en', version: '0.7.0', unseenReleases: [],
    prefs: { mode: 'direct', language: 'en', updates: false, bench: [], presetsGuideSeen: true },
    device: { model: 'Quad Cortex', present: true }, checks: [], clients: [],
    daemon: { state: 'running', session: 'direct', clients: [] }, cortex: { running: false }
  }
  const fixture = join(root, 'state.js')
  const bin = join(root, 'python')
  const paths = { repo: root, bin, python: bin, socket: 'fixture' }
  fs.writeFileSync(join(root, 'fixture-only'), '')
  fs.writeFileSync(bin, '#!/bin/sh\nexec "$TEST_PYTHON" "$TEST_FIXTURE" "$@"\n', { mode: 0o700 })
  fs.writeFileSync(fixture, `
    export * from ${JSON.stringify(join(appDir, 'src/main/state.ts'))}
    const snap = ${JSON.stringify(snapshot)}
    export function init() {}
    export const current = () => snap, refresh = async () => snap, push = refresh
    export const getPaths = () => (${JSON.stringify(paths)})
    export const getPrefs = () => snap.prefs
    export const getDaemon = () => ({ info: () => snap.daemon, stop() {} })
  `)
  for (const dir of ['preload', 'renderer']) fs.symlinkSync(join(appDir, 'out', dir), join(root, dir))
  await build({
    configFile: false, logLevel: 'error',
    resolve: { alias: [{ find: /^\.\/state\.js$/, replacement: fixture }] },
    build: { ssr: join(appDir, 'src/main/index.ts'), outDir: join(root, 'main'),
      rolldownOptions: { external: ['electron', 'electron-updater'], output: { format: 'cjs', entryFileNames: 'index.cjs' } } }
  })
}

async function check(app, root) {
  const page = await app.firstWindow()
  page.setDefaultTimeout(7500)
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  const events = () => fs.existsSync(join(root, 'events')) ? fs.readFileSync(join(root, 'events'), 'utf8') : ''
  const button = name => page.getByRole('button', { name, exact: true })
  const row = name => page.locator('.cs-row:not(.cs-head)').filter({ hasText: name })
  const play = name => row(name).locator('button').first().click()
  const checkPlayback = async (name, action) => {
    const control = row(name).getByRole('button', { name: action + ' ' + name, exact: true })
    await control.waitFor()
    assert.ok(await control.evaluate(button => {
      const a = button.getBoundingClientRect()
      const icon = button.querySelector('svg').getBoundingClientRect()
      return Math.abs(a.width - a.height) < 0.1 && a.width >= 31 &&
        Math.abs(a.left + a.right - icon.left - icon.right) < 1 &&
        Math.abs(a.top + a.bottom - icon.top - icon.bottom) < 1
    }), 'Playback button is round and the icon is centered')
  }
  const live = page.getByText('Playing live from QC · USB 5/6', { exact: true })
  const finishReamp = async name => {
    await live.waitFor()
    await row(name).getByRole('button', { name: 'Cancel', exact: true }).waitFor()
    await page.locator('.cs-phase').waitFor({ state: 'hidden' })
    await checkPlayback(name, 'Play')
    assert.equal(await page.locator('.riff-head strong').textContent(), name)
    await page.locator('.xport-btn.play[title="Replay"]').waitFor()
  }
  const sampler = async () => {
    await button('Presets').click()
    await row('Studio clean').waitFor()
  }
  const review = async () => page.locator('.cs-tools [aria-label="Preview downloads"]').click()
  try {
    await button('Presets').waitFor()
    await page.keyboard.press('Meta+2')
    await row('Studio clean').waitFor()
    await button('Studio clean').click()
    await page.locator('.cs-tools').getByText('Cloud', { exact: true }).click()
    await page.locator('#cloud-email').waitFor()
    assert.equal(await page.getByText('Open preset sampler').count(), 0)
    await button('Cancel').click()
    await page.locator('.cs-panel h3').filter({ hasText: 'Studio clean' }).waitFor()
    await page.locator('.cs-tools').getByText('Cloud', { exact: true }).click()
    const remember = page.locator('#cloud-login input[type=checkbox]')
    assert.equal(await remember.isChecked(), false)
    // Inspect the native popup request without accessing the tester's Passwords.
    await app.evaluate(({ Menu }) => {
      const popup = Menu.prototype.popup
      Menu.prototype.popup = function (opts) {
        Menu.prototype.popup = popup
        globalThis.autoFillFrame = opts.frame === opts.window.webContents.mainFrame
      }
    })
    await button('AutoFill…').click()
    assert.equal(await page.evaluate(() => document.activeElement?.id), 'cloud-password')
    assert.equal(await app.evaluate(() => globalThis.autoFillFrame), true)
    assert.equal(await page.locator('#cloud-password').getAttribute('type'), 'password')
    await remember.check()
    await page.fill('#cloud-email', 'player@example.test')
    await page.fill('#cloud-password', 'fixture')
    await page.click('[form=cloud-login]')
    await row('Stage drive').waitFor()
    const checkActions = async () => {
      const buttons = row('Stage drive').locator('.cs-actions > button.round-ghost')
      assert.equal(await buttons.count(), 2)
      const sizes = await buttons.evaluateAll(items => items.map(el => {
        const b = el.getBoundingClientRect()
        const icon = el.querySelector('svg').getBoundingClientRect()
        return [Math.round(b.width), Math.round(b.height), Math.round(b.top), Math.round(icon.width), Math.round(icon.height),
          Math.round(Math.abs(icon.x + icon.width / 2 - b.x - b.width / 2)),
          Math.round(Math.abs(icon.y + icon.height / 2 - b.y - b.height / 2))]
      }))
      assert.deepEqual(sizes[0], sizes[1])
      assert.deepEqual(sizes[0], [34, 34, sizes[0][2], 16, 16, 0, 0])
      const play = await row('Stage drive').locator(':scope > button.round-ghost').boundingBox()
      assert.equal(Math.round(play.width), 34)
      assert.equal(Math.round(play.height), 34)
    }
    await checkActions()
    const reads = () => fs.readFileSync(join(root, 'detail-reads'), 'utf8').trim().split('\n')
    for (const name of ['Studio clean', 'Stage drive']) {
      const lanes = row(name).locator('.cs-grid > g')
      await lanes.nth(2).locator('svg[x="163"]').waitFor()
      assert.equal(await lanes.count(), 4)
    }
    assert.deepEqual(reads().sort(), [local, remote])
    assert.equal(events(), '')
    console.log('PASS background Cloud diagrams with four rows and no recall, playback or queue')
    assert.equal(await page.locator('.cloud-card').count(), 0)
    await button('Captures').click()
    await page.fill('#cloud-capture-query', 'amp')
    await page.press('#cloud-capture-query', 'Enter')
    await page.locator('.cloud-capture summary').click()
    await page.getByText('Bright clean').waitFor()
    console.log('PASS signed-out QC browser, cancel preserves selection, login returns to Cloud and Captures search')
    const saved = join(root, 'cloud-login.enc')
    assert.ok(!fs.readFileSync(saved, 'utf8').includes('fixture'))
    fs.unlinkSync(join(root, 'signed-in'))
    await page.reload()
    await page.click('button:has(.cloud-status-dot)')
    await button('Forget password').waitFor()
    await page.locator('.cloud-account').waitFor()
    assert.ok(fs.existsSync(join(root, 'signed-in')))
    console.log('PASS opt-in encrypted password and automatic login after session loss')
    await button('Done').click()
    await sampler()
    assert.equal(await page.locator('.cs-row:not(.cs-head)').count(), 1)
    await row('Studio clean').locator('.cs-grid > g').nth(2).locator('svg[x="163"]').waitFor()
    assert.equal(reads().length, 2)
    await button('Studio clean').click()
    await row('Studio clean').getByText('Cloud updated').waitFor()
    assert.equal(events(), '')
    console.log('PASS sign-in, discovery, selection and update date')

    fs.writeFileSync(join(root, 'dirty'), '')
    await page.locator('.xport-btn.play:enabled').waitFor()
    await checkPlayback('Studio clean', 'Play')
    await button('Studio clean').dblclick()
    await page.locator('.cloud-error').filter({ hasText: 'unsaved' }).waitFor()
    assert.doesNotMatch(await page.locator('.cloud-error').innerText(), /remote method|QCError|Error:/)
    await play('Studio clean')
    await page.locator('.cloud-error').filter({ hasText: 'unsaved' }).waitFor()
    assert.equal(events(), '')
    fs.unlinkSync(join(root, 'dirty'))
    await page.evaluate(() => {
      const start = AudioBufferSourceNode.prototype.start
      window.usbPlayback = []
      AudioBufferSourceNode.prototype.start = function (...args) {
        window.usbPlayback.push('start')
        this.addEventListener('ended', () => window.usbPlayback.push('end'))
        return start.apply(this, args)
      }
      window.restoreStart = () => { AudioBufferSourceNode.prototype.start = start }
    })
    const mainPlay = page.locator('.cs-reference .xport-btn.play')
    const timeline = page.locator('.cs-reference .xport-tape input')
    assert.equal(await timeline.count(), 0)
    assert.equal(await mainPlay.getAttribute('title'), 'Play through QC')
    const waveform = page.locator('.cs-reference .wave.on svg')
    const original = await waveform.innerHTML()
    assert.ok(original.includes('<rect'))
    await mainPlay.click()
    await live.waitFor()
    assert.equal(await waveform.innerHTML(), original)
    assert.equal(await timeline.count(), 0)
    assert.equal(await mainPlay.getAttribute('title'), 'Stop')
    await page.waitForFunction(() => window.usbPlayback.includes('end'))
    assert.doesNotMatch(events(), /recall Songs/)
    await finishReamp('Studio clean')
    assert.deepEqual(await page.evaluate(() => {
      window.restoreStart()
      return window.usbPlayback
    }), ['start', 'start', 'end', 'end'])
    console.log('PASS processed audio starts on the selected QC preset and finishes before restore, no duplicate playback')
    assert.match(events(), new RegExp('recall ' + local + '\\nrecord [0-9]+\\nrecall Songs\\nscene 1'))
    assert.equal(await page.locator('.cs-panel .cs-grid > g').count(), 4)
    await page.getByText('Signal chain from this QC').waitFor()
    assert.equal(await row('Studio clean').locator('.cs-grid > g').nth(2).locator('svg').count(), 0)
    assert.equal(await page.locator('.cs-lane').last().locator('.cs-block').count(), 1)
    assert.equal(await mainPlay.getAttribute('title'), 'Replay')
    assert.equal(await waveform.innerHTML(), original)
    await timeline.fill('0.4')
    await button('Dry DI').click()
    assert.equal(await timeline.inputValue(), '0.4')
    await button('Preset').click()
    assert.equal(await timeline.inputValue(), '0.4')
    await page.locator('.cs-list').focus()
    await page.keyboard.press('p')
    await checkPlayback('Studio clean', 'Pause')
    await button('Dry DI').click()
    await button('Preset').click()
    await checkPlayback('Studio clean', 'Pause')
    assert.equal((events().match(/record /g) || []).length, 1)
    await button('Preset details').click()
    assert.equal(await page.locator('.cs-panel').count(), 0)
    console.log('PASS dirty guard, built-in DI, USB route and scene restore, four rows and cached A/B')

    // A restore from the previous sampler view can arrive after navigation.
    await app.evaluate(({ BrowserWindow }) => {
      BrowserWindow.getAllWindows()[0].webContents.send('leveling:event', { event: 'reamp', phase: 'restore' })
    })
    const di = page.locator('.cs-reference, .lvl-reference')
    const transport = name => di.getByRole('button', { name, exact: true })
    assert.equal(await di.locator('.xport-btn').count(), 2)
    assert.equal(await di.locator('.xport-tape').count(), 1)
    assert.equal(await timeline.count(), 1)
    console.log('PASS one timeline, shared A/B position, shared Leveling controls with a persistent DI waveform')
    await di.locator('.xport-facts').filter({ hasText: /-\d+\.\d LUFS/ }).waitFor()
    assert.match(await di.locator('.xport-facts').innerText(), /-\d+\.\d LUFS/)
    const picker = di.getByRole('button', { name: 'Source', exact: true })
    await picker.click()
    const menu = di.getByRole('listbox')
    await menu.waitFor()
    assert.ok(await menu.evaluate(list => list.getBoundingClientRect().bottom <= innerHeight))
    if (process.env.PATCHBAY_TEST_SHOTS) {
      await page.screenshot({ path: join(process.env.PATCHBAY_TEST_SHOTS, 'picker.png') })
    }
    await page.keyboard.press('ArrowDown')
    await page.keyboard.press('Enter')
    assert.match(await picker.innerText(), /Les Paul/)
    await di.locator('.xport-facts').filter({ hasText: /-\d+\.\d LUFS/ }).waitFor()
    assert.equal(await timeline.count(), 0)
    if (process.env.PATCHBAY_TEST_SHOTS) await page.screenshot({path:join(process.env.PATCHBAY_TEST_SHOTS, 'single.png')})
    const win = await app.browserWindow(page)
    const size = await win.evaluate(w => w.getSize())
    await win.evaluate(w => w.setSize(720, 520))
    await page.waitForFunction(() => window.innerWidth <= 720)
    assert.ok(await di.evaluate(row => row.scrollWidth <= row.clientWidth && row.querySelector('.cs-picker').clientWidth > 80 &&
      row.getBoundingClientRect().bottom <= innerHeight && row.getBoundingClientRect().right <= document.body.getBoundingClientRect().right))
    assert.ok(await di.evaluate(row => {
      const play = row.querySelector('.play').getBoundingClientRect()
      const tape = row.querySelector('.xport-tape').getBoundingClientRect()
      const volume = row.querySelector('.riff-head .slider').getBoundingClientRect()
      return Math.abs(play.width - play.height) < 1 && tape.width > 100 && volume.right < innerWidth
    }))
    if (process.env.PATCHBAY_TEST_SHOTS) {
      await page.screenshot({ path: join(process.env.PATCHBAY_TEST_SHOTS, 'compact.png') })
    }
    await win.evaluate((w, size) => w.setSize(...size), size)
    await button('Tags').click()
    await page.getByRole('option', { name: 'Clean', exact: true }).click()
    assert.equal(await page.locator('.cs-view select').count(), 0)
    const search = page.locator('.cs-tools input')
    await search.focus()
    await page.keyboard.press('p')
    await page.keyboard.press('Space')
    assert.equal(await search.inputValue(), 'p ')
    await search.fill('')
    await button('Dry DI').click()
    await page.locator('.cs-list').focus()
    await page.keyboard.press('p')
    await transport('Stop').waitFor()
    await timeline.waitFor()
    await page.keyboard.press('p')
    assert.equal(await di.locator('.xport-tape').count(), 1)
    assert.equal((events().match(/record /g) || []).length, 1)
    const gain = di.getByRole('slider', { name: 'Input 1 recording gain' })
    assert.equal(await gain.getAttribute('aria-valuenow'), '0')
    await gain.press('ArrowUp')
    assert.equal(await gain.getAttribute('aria-valuenow'), '0.5')
    await gain.dblclick()
    assert.equal(await gain.getAttribute('aria-valuenow'), '0')
    assert.doesNotMatch(await di.innerText(), /Original DI level|0 dB input gain/i)
    const inputGain = () => page.evaluate(async () => (await window.patchbay.leveling.inputLevel()).db)
    assert.equal(await inputGain(), 8)
    await page.locator('.cs-list').focus()
    await page.keyboard.press('Space')
    await button('Cancel').click()
    assert.equal(await inputGain(), 8)
    await transport('Rec').click()
    await button('Arm at 0 dB').click()
    await di.locator('.inmeter.on').waitFor()
    assert.equal(await inputGain(), 0)
    assert.equal(await gain.getAttribute('aria-disabled'), 'true')
    assert.ok(await transport('Armed').isVisible())
    await page.keyboard.press('Space')
    await transport('Rec').waitFor()
    assert.equal(await inputGain(), 8)
    console.log('PASS gain defaults to zero, confirmation, temporary gain, restore on cancel and no duplicate level row')
    fs.writeFileSync(join(root, 'note'), '')
    const existingReference = fs.readFileSync(join(appDir, 'src/renderer/src/generated-riffs/chords.wav'))
    const referencePath = join(root, 'leveling-reference.wav')
    fs.writeFileSync(referencePath, existingReference)
    await page.locator('.cs-list').focus()
    await page.keyboard.press('Space')
    await button('Arm at 0 dB').click()
    await transport('Stop').waitFor()
    await di.locator('.wave.on .head').waitFor()
    assert.ok(await row('Studio clean').locator('button').first().isDisabled())
    await page.keyboard.press('Space')
    await di.getByText('Take 1').waitFor()
    assert.equal(await inputGain(), 8)
    assert.equal(await timeline.count(), 0)
    await di.locator('.xport-facts').filter({ hasText: '-21.0 dBFS' }).waitFor()
    assert.doesNotMatch(await di.innerText(), /too quiet|0 dB input gain/i)
    // Render the actual decoded take to a stereo destination, even under --mute-audio.
    await page.evaluate(() => {
      const start = AudioBufferSourceNode.prototype.start
      AudioBufferSourceNode.prototype.start = function (...args) {
        AudioBufferSourceNode.prototype.start = start
        const offline = new OfflineAudioContext(2, 4096, 48000)
        const node = offline.createBufferSource()
        node.buffer = this.buffer
        node.connect(offline.destination)
        node.start()
        window.previewLevels = offline.startRendering().then(b => [0, 1].map(i => b.getChannelData(i)[2048]))
        return start.apply(this, args)
      }
    })
    await button('Dry DI').click()
    await mainPlay.click()
    await transport('Stop').click()
    const [left, right] = await page.evaluate(() => window.previewLevels)
    assert.equal(left, right)
    assert.ok(Math.abs(left - 0.089125) < 1e-6, 'The centered DI keeps its recorded level after the fade-in')
    console.log('PASS single-input DI plays equally on both sides at -21 dBFS without a low-level warning')
    await button('Loop recording').click()
    await play('Studio clean')
    await live.waitFor()
    await checkPlayback('Studio clean', 'Pause')
    await picker.getByText('Take 1').waitFor()
    await timeline.waitFor()
    assert.ok(events().endsWith('record 98304\nrecall Songs\nscene 1\n'))
    await play('Studio clean')
    await button('Loop recording').click()
    console.log('PASS requested loop continues from the cached recording after restore')
    fs.writeFileSync(join(root, 'silence'), '')
    await transport('Rec').click()
    await button('Arm at 0 dB').click()
    await di.getByText('Take 2').waitFor()
    assert.equal(await inputGain(), 8)
    await transport('Rename DI').click()
    await page.fill('#di-name', 'Take 1')
    await button('Save').click()
    await page.getByText('A recording already has that name.').waitFor()
    await page.fill('#di-name', 'Tele / bridge')
    await button('Save').click()
    await di.getByText('Tele / bridge').waitFor()
    await transport('Delete DI').click()
    await page.getByText('Permanently delete “Tele / bridge” from this computer?').waitFor()
    await button('Cancel').click()
    assert.ok(await di.getByText('Tele / bridge').isVisible())
    assert.deepEqual(fs.readFileSync(referencePath), existingReference)
    console.log('PASS kit menus, DI playback, arm, cancel, stop, reamp, silence and Leveling reference preservation')

    await page.locator('input[type=file]').setInputFiles(join(appDir, 'src/renderer/src/generated-riffs/chords.wav'))
    await picker.getByText('chords.wav').waitFor()
    fs.writeFileSync(join(root, 'hold'), '')
    await page.evaluate(() => {
      const start = AudioBufferSourceNode.prototype.start
      AudioBufferSourceNode.prototype.start = function (when) {
        AudioBufferSourceNode.prototype.start = start
        window.monitorStarted = () => this.context.currentTime > when
        return start.call(this, when)
      }
    })
    await play('Studio clean')
    await live.waitFor()
    await page.waitForFunction(() => window.monitorStarted?.())
    await page.locator('.cs-list').focus()
    await page.keyboard.press('Space')
    assert.ok(await di.locator('.rec').isDisabled())
    assert.equal(await timeline.count(), 0)
    await page.keyboard.press('p')
    await page.locator('.cs-phase').waitFor({ state: 'hidden' })
    assert.match(events(), /cancel\nrecall Songs\nscene 1/)
    fs.unlinkSync(join(root, 'hold'))
    await play('Studio clean')
    await finishReamp('Studio clean')
    fs.writeFileSync(join(root, 'unlisted-capture'), '')
    await button('Studio clean').dblclick()
    await page.getByText('Opened Studio clean on QC').waitFor()
    await page.getByText('Capture not listed in QC library').waitFor()
    fs.unlinkSync(join(root, 'unlisted-capture'))
    assert.ok(events().endsWith('recall ' + local + '\n'))
    console.log('PASS custom WAV, cancel during reamp, replay and double-click recall')

    await page.locator('.cs-tools').getByText('Cloud', { exact: true }).click()
    await page.fill('.cs-tools input', '@guitarist')
    await row('Stage drive').waitFor()
    await button('Stage drive').click()
    await checkActions()
    assert.equal(await mainPlay.getAttribute('title'), 'Play through QC')
    const holdTransfer = join(root, 'hold-transfer')
    fs.writeFileSync(holdTransfer, '')
    await mainPlay.click()
    await page.locator('.cs-phase').filter({ hasText: 'Waiting for QC' }).waitFor()
    assert.equal(await button('Sync all presets…').count(), 0)
    assert.equal((events().match(/queue /g) || []).length, 1)
    assert.equal((events().match(/sync /g) || []).length, 1)
    assert.equal(await page.locator('[role=dialog]').count(), 0)
    await checkActions()
    assert.doesNotMatch(events(), /recall 10000000-0000-0000-0000-000000000002/)
    if (process.env.PATCHBAY_TEST_SHOTS) {
      await page.screenshot({path:join(process.env.PATCHBAY_TEST_SHOTS, 'sync-pending.png')})
    }
    await row('Stage drive').getByRole('button', {name:'Cancel',exact:true}).click()
    await row('Stage drive').getByText('Awaiting QC').waitFor()
    await checkActions()
    await play('Stage drive')
    await page.locator('.cs-phase').filter({ hasText: 'Waiting for QC' }).waitFor()
    await search.fill('Studio')
    await row('Stage drive').waitFor({state:'detached'})
    assert.equal(await page.locator('.riff-head strong').textContent(), 'Stage drive')
    await search.fill('@guitarist')
    await row('Stage drive').waitFor()
    if (process.env.PATCHBAY_TEST_SHOTS) {
      await page.screenshot({path:join(process.env.PATCHBAY_TEST_SHOTS, 'sync-wait.png')})
    }
    fs.unlinkSync(holdTransfer)
    await finishReamp('Stage drive')
    assert.equal((events().match(/queue /g) || []).length, 1)
    assert.equal((events().match(/sync /g) || []).length, 2)
    console.log('PASS UIKit icon sizes, automatic sync, cancellation, retry without requeue and automatic playback')
    assert.ok(events().includes('queue ' + remote))
    assert.ok(events().endsWith('recall ' + local + '\n'))
    await page.reload()
    await sampler()
    await row('Stage drive').getByText('Temporary').waitFor()
    await row('Stage drive').locator('.cs-grid > g').last().locator('svg[x="271"]').waitFor()
    console.log('PASS QC readback supersedes Cloud diagram and survives reload')
    await review()
    await button('Remove').click()
    await button('Cancel').click()
    assert.doesNotMatch(events(), /remove/)
    await review()
    await button('Remove').click()
    await button('Remove').click()
    await row('Stage drive').waitFor({ state: 'detached' })
    assert.ok(events().endsWith('remove ' + remote + '\n'))
    assert.equal(await row('Studio clean').count(), 1)
    console.log('PASS temporary queue, sync, preview, reload, removal confirmation and preservation of existing Downloads')
    await page.locator('.cs-tools').getByText('Cloud', { exact: true }).click()
    await play('Stage drive')
    await finishReamp('Stage drive')
    assert.equal((events().match(/sync /g) || []).length, 3)
    await play('Stage drive')
    await checkPlayback('Stage drive', 'Pause')
    await play('Stage drive')
    await picker.click()
    await menu.getByText('Tele / bridge', { exact: true }).click()
    await di.locator('.xport-facts').filter({ hasText: '-21.0 dBFS' }).waitFor()
    await mainPlay.click()
    await finishReamp('Stage drive')
    await row('Stage drive').getByText('Temporary').waitFor()
    assert.equal((events().match(/sync /g) || []).length, 3)
    assert.equal((events().match(/remove /g) || []).length, 1)
    await button('Home').click()
    await page.waitForFunction(() => document.querySelector('.cs-reference') === null)
    const waitForRemoval = async count => {
      const deadline = Date.now() + 15000
      while ((events().match(/remove /g) || []).length < count && Date.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 100))
      }
      assert.equal((events().match(/remove /g) || []).length, count)
      assert.ok(events().endsWith('remove ' + remote + '\n'))
    }
    await waitForRemoval(2)
    console.log('PASS pause, recorded DI switch, reamp without resync and deferred removal after leaving Presets')
    await sampler()
    await page.locator('.cs-tools').getByText('Cloud', { exact: true }).click()
    const liveMode = button('Live')
    const beforeLive = events()
    assert.equal(await liveMode.getAttribute('aria-pressed'), 'false')
    await liveMode.click()
    assert.equal(await liveMode.getAttribute('aria-pressed'), 'true')
    assert.equal(events(), beforeLive)
    await button('Stage drive').click()
    await page.getByText('Opened Stage drive on QC').waitFor()
    await row('Stage drive').getByText('Temporary').waitFor()
    assert.equal(await page.locator('[role=dialog]').count(), 0)
    await button('Guide').click()
    await page.locator('#tour-title').waitFor()
    await page.keyboard.press('Space')
    await page.keyboard.press('p')
    const tourNext = page.locator('.tour-actions').getByRole('button', { name: 'Next', exact: true })
    for (let i = 0; i < 8; i++) await tourNext.click()
    await page.getByRole('dialog', { name: 'Keep a Cloud preset' }).waitFor()
    assert.ok(await page.evaluate(() => {
      const ring = document.querySelector('.tour-spotlight').getBoundingClientRect()
      const clock = document.querySelector('.cs-previews').getBoundingClientRect()
      return ring.left <= clock.left && ring.right >= clock.right && ring.top <= clock.top && ring.bottom >= clock.bottom
    }))
    await button('Skip tour').click()
    assert.equal(await liveMode.getAttribute('aria-pressed'), 'true')
    const liveEvents = beforeLive + 'queue ' + remote + '\nsync ' + remote + '\nrecall ' + remote + '\n'
    assert.equal(events(), liveEvents)
    if (process.env.PATCHBAY_TEST_SHOTS) {
      await page.screenshot({path:join(process.env.PATCHBAY_TEST_SHOTS, 'live-mode.png')})
    }
    await button('Home').click()
    await page.waitForTimeout(2000) // The fixture uses a one-second cleanup grace period.
    await sampler()
    await row('Stage drive').getByText('Temporary').waitFor()
    assert.equal(await liveMode.getAttribute('aria-pressed'), 'false')
    await button('Studio clean').click()
    assert.equal(events(), liveEvents)
    await liveMode.click()
    await row('Studio clean').locator('.cs-chain').click()
    await page.getByText('Opened Studio clean on QC').waitFor()
    await liveMode.click()
    assert.equal(events(), liveEvents + 'recall ' + local + '\n')
    await button('Home').click()
    await waitForRemoval(3)
    console.log('PASS Live single-click Cloud and QC recall, no DI, protection while active and deferred cleanup')
    await sampler()
    await page.locator('.cs-tools').getByText('Cloud', { exact: true }).click()
    await play('Stage drive')
    await finishReamp('Stage drive')
    await review()
    await button('Keep').click()
    await page.reload()
    await sampler()
    await row('Stage drive').getByText('On QC').waitFor()
    assert.equal(await page.locator('.cs-tools [aria-label="Preview downloads"]').count(), 0)
    assert.equal((events().match(/remove /g) || []).length, 3)
    await picker.click()
    assert.ok(await menu.getByText('Take 1', { exact: true }).isVisible())
    assert.equal(await menu.getByText('chords.wav').count(), 0)
    await menu.getByText('Tele / bridge', { exact: true }).click()
    await di.locator('.xport-facts').filter({ hasText: '-21.0 dBFS' }).waitFor()
    await button('Dry DI').click()
    await mainPlay.click()
    await transport('Stop').click()

    // With no bench rows, measure the current preset via the same production
    // service. The fixture logs the actual DI frame count reaching USB 5/6.
    const measureTake = async (name, frames) => {
      const library = await page.evaluate(() => window.patchbay.leveling.riffs())
      const take = library.takes.find(item => item.name === name)
      assert.ok(take, name + ' missing from the Leveling library')
      assert.equal(library.loaded, 'di:' + take.id)
      const measured = await page.evaluate(() => window.patchbay.leveling.measure())
      assert.ifError(measured.error)
      assert.ok(Number.isFinite(measured.lufs_integrated))
      assert.ok(events().endsWith('measure ' + frames + '\n'))
    }
    const deleteTake = async name => {
      await transport('Delete DI').click()
      await page.getByText('Permanently delete “' + name + '” from this computer?').waitFor()
      await page.locator('[form=di-edit]').click()
      await page.locator('#di-edit').waitFor({ state: 'detached' })
    }
    const leveling = async () => {
      await button('Leveling').click()
      await di.getByText('Your take', { exact: true }).waitFor()
    }
    await leveling()
    await picker.click()
    await menu.getByText('Tele / bridge', { exact: true }).click()
    await di.locator('.xport-facts').filter({ hasText: '-21.0 dBFS' }).waitFor()
    await measureTake('Tele / bridge', 86016)
    await deleteTake('Tele / bridge')
    await di.getByText('Your take', { exact: true }).waitFor()
    assert.equal(await page.evaluate(async () => (await window.patchbay.leveling.audio()).sample), fs.realpathSync(referencePath))
    console.log('PASS Presets take measured in Leveling, delete restores the previous reference')

    fs.writeFileSync(join(root, 'leveling-note'), '')
    await transport('Rec').click()
    await button('Keep +8 dB').click()
    await di.getByText('Take 2', { exact: true }).waitFor()
    await transport('Rename DI').click()
    await page.fill('#di-name', 'Leveling riff')
    await page.locator('[form=di-edit]').click()
    await di.getByText('Leveling riff', { exact: true }).waitFor()
    await measureTake('Leveling riff', 73728)
    await page.reload()
    await sampler()
    await picker.click()
    assert.ok(await menu.getByText('Take 1', { exact: true }).isVisible())
    assert.equal(await menu.getByText('Tele / bridge').count(), 0)
    await menu.getByText('Leveling riff', { exact: true }).click()
    await play('Studio clean')
    await finishReamp('Studio clean')
    assert.ok(events().includes('record 73728\n'))
    await deleteTake('Leveling riff')
    await page.reload()
    await leveling()
    await picker.click()
    assert.ok(await menu.getByText('Take 1', { exact: true }).isVisible())
    assert.equal(await menu.getByText('Leveling riff').count(), 0)
    await page.keyboard.press('Escape')
    assert.deepEqual(fs.readFileSync(referencePath), existingReference)
    console.log('PASS Leveling take recorded, renamed, measured, reamped in Presets and deleted across reloads')
    await sampler()
    await page.click('button:has(.cloud-status-dot)')
    await button('Sign out').click()
    await page.locator('#cloud-email').waitFor()
    await page.reload()
    await page.click('button:has(.cloud-status-dot)')
    await page.locator('#cloud-email').waitFor()
    await button('Forget password').click()
    await button('Forget password').waitFor({ state: 'detached' })
    assert.ok(!fs.existsSync(saved))
    await page.reload()
    await page.click('button:has(.cloud-status-dot)')
    await page.locator('#cloud-email').waitFor()
    assert.equal(await button('Forget password').count(), 0)
    assert.ok(!fs.existsSync(join(root, 'signed-in')))
    console.log('PASS explicit sign-out suspends automatic login and password removal survives reload')
    assert.deepEqual(errors, [])
    console.log('PASS keep across reload and sign-out')
  } catch (error) {
    console.error(errors, events(), (await page.locator('body').innerText()).slice(-900))
    throw error
  }
}

async function checkRestarts(launch, root) {
  fs.writeFileSync(join(root, 'restart-test'), '')
  const session = join(root, 'session.enc')
  const offline = join(root, 'offline')
  const login = join(root, 'cloud-login.enc')
  const run = async checkPage => {
    const app = await launch()
    try {
      const page = await app.firstWindow()
      page.setDefaultTimeout(10000)
      await checkPage(page)
    } finally { await app.close() }
  }
  const account = page => page.locator('button:has(.cloud-status-dot)')
  await run(async page => {
    // Hold the real directory reply until the persisted rows have painted.
    const gate = join(root, 'hold-downloads')
    fs.writeFileSync(gate, '')
    try {
      await page.getByRole('button', { name: 'Presets', exact: true }).click()
      const cached = page.locator('.cs-row').filter({ hasText: 'Studio clean' })
      await cached.waitFor()
      assert.ok(await cached.locator('button').first().isDisabled())
    } finally { fs.unlinkSync(gate) }
    await page.locator('.cs-row').filter({ hasText: 'Updated clean' }).waitFor()
    assert.equal(await page.locator('.cs-name').filter({ hasText: 'Studio clean' }).count(), 0)
    console.log('PASS cached Downloads visible before QC reply, playback gated and changed preset refreshed')
    const di = page.locator('.cs-reference')
    await di.getByRole('button', { name: 'Source' }).click()
    const menu = di.getByRole('listbox')
    await menu.getByText('Take 1', { exact: true }).click()
    await di.locator('.xport-facts').filter({ hasText: '-21.0 dBFS' }).waitFor()
    await page.getByRole('button', {name:'Dry DI',exact:true}).click()
    await page.locator('.cs-reference .xport-btn.play').click()
    await di.getByRole('button', {name:'Stop',exact:true}).click()
    assert.equal(await page.evaluate(async () => (await window.patchbay.recordedDIs()).length), 1)
    console.log('PASS saved DI playback and confirmed deletion across a full process restart')
    await account(page).click()
    await page.fill('#cloud-email', 'restart@example.test')
    await page.fill('#cloud-password', 'test-only-password')
    assert.equal(await page.locator('#cloud-login input[type=checkbox]').isChecked(), false)
    await page.click('[form=cloud-login]')
    await page.locator('#cloud-login').waitFor({ state: 'detached' })
    await page.getByRole('button', { name: /account · Signed in/ }).waitFor()
    // Login returns an expired fixture token. Let verification finish rotating it
    // before comparing the encrypted file across an offline restart.
    const verified = await page.evaluate(() => window.patchbay.cloudStatus())
    assert.ok(verified.authenticated && !verified.error)
  })
  const encrypted = fs.readFileSync(session)
  assert.equal(fs.statSync(session).mode & 0o077, 0)
  assert.doesNotMatch(encrypted.toString(), /test-only-password|restart@example|access-secret|refresh-.*-secret/)
  assert.ok(!fs.existsSync(login))

  fs.writeFileSync(offline, '')
  await run(async page => {
    await account(page).click()
    await page.locator('.cloud-account').getByText('restart@example.test').waitFor()
    await page.getByText('Sign-in status unavailable', { exact: true }).waitFor()
  })
  assert.deepEqual(fs.readFileSync(session), encrypted)
  fs.unlinkSync(offline)

  await run(async page => {
    await page.getByRole('button', { name: /account · Signed in/ }).waitFor()
    await account(page).click()
    await page.locator('.cloud-account').getByText('restart@example.test').waitFor()
    assert.equal(JSON.parse(fs.readFileSync(join(root, 'account.json'))).refreshes, 1)
    assert.ok(!fs.existsSync(login))
    await page.getByRole('button', { name: 'Sign out', exact: true }).click()
    await page.locator('#cloud-login').waitFor()
  })
  assert.ok(!fs.existsSync(session))
  await run(async page => {
    await page.getByRole('button', { name: /account · Signed out/ }).waitFor()
    assert.ok(!fs.existsSync(session))
  })
  console.log('PASS full app restarts, encrypted session without saved password, offline retention, renewal and sign-out')
}

async function main() {
  const root = fs.mkdtempSync(join(appDir, '.sampler-test-'))
  try {
    await bundle(root)
    const entry = join(root, 'background.cjs')
    fs.writeFileSync(entry, `require(${JSON.stringify(join(__dirname, 'test-background.cjs'))}); require('./main/index.cjs')`)
    const env = { ...process.env, HOME: root, TEST_PYTHON: resolve(appDir, '../.venv/bin/python'),
      TEST_FIXTURE: join(appDir, 'tests/sampler-fixture.py') }
    delete env.ELECTRON_RENDERER_URL
    const launch = () => _electron.launch({ executablePath: require('electron'), env,
      args: [entry, '--mute-audio', '--user-data-dir=' + join(root, 'profile')] })
    const app = await launch()
    try { await check(app, root) } finally { await app.close() }
    await checkRestarts(launch, root)
  } finally { fs.rmSync(root, { recursive: true, force: true }) }
}

main().catch(error => { console.error(error); process.exitCode = 1 })
