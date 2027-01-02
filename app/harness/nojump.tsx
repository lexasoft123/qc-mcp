/*
 * The no-jump check: the whole view is walked through its states on a timer
 * while we track the bounds of bands and controls on each frame. Any change is
 * a jump, and is written to #log (and window.__nojump) — which harness/shot.mjs
 * prints, so this runs without a display:
 *
 *   npx electron harness/shot.mjs http://localhost:4173/nojump.html out.png 16000
 *
 * The table contents can scroll and change columns when switching modes.
 */
import { getSample, height, prefs, setRerender, setSample, snapOf, wait, width } from './bench-stub'
import '@fontsource-variable/bricolage-grotesque/standard.css'
import '@fontsource-variable/martian-mono/standard.css'
import '@singz/ui/kit.css'
import '../src/renderer/src/styles.css'
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import type { Snapshot } from '../src/shared/types'
import type { Leveling as LevelingView } from '../src/renderer/src/views/Leveling'

const fixed = ['.irail', '.lvl-top', '.bt-help', '.xport', '.xport-btn.rec', '.xport-btn.play',
  '.xport-tape', '.xport-facts', '.bt-head', '.lvl-target button', '.bt-work', '.bt-foot', '.dock']
const log: string[] = []
const say = (line: string): void => {
  log.push(line)
  document.getElementById('log')!.textContent = log.join('\n')
  ;(window as unknown as { __nojump: string[] }).__nojump = log
}

function Harness({ Leveling }: { Leveling: typeof LevelingView }): React.JSX.Element {
  const [, tick] = useState(0)
  setRerender(() => tick((n) => n + 1))
  return <Leveling snap={snapOf() as Snapshot} />
}

document.body.style.background = '#0a0908'
document.body.style.margin = '0'

const key = (k: string, mod = false): void =>
  window.dispatchEvent(new KeyboardEvent('keydown', { key: k, metaKey: mod, ctrlKey: mod, bubbles: true }))

void import('../src/renderer/src/views/Leveling').then(async ({ Leveling }) => {
  createRoot(document.getElementById('root')!).render(
    <div style={{ width, height, margin: '20px auto', overflow: 'hidden', display: 'grid' }}>
      <Harness Leveling={Leveling} />
    </div>
  )
  await wait(1200)

  let phase = 'settled'
  const boxes = new Map<string, string>()
  const watch = (): void => {
    for (const selector of fixed) {
      const rect = document.querySelector(selector)?.getBoundingClientRect()
      const now = rect ? [rect.x, rect.y, rect.width, rect.height].join(',') : 'missing'
      const was = boxes.get(selector)
      if (was !== now && (was || !rect)) say(`JUMP ${selector} ${was} -> ${now} during ${phase}`)
      boxes.set(selector, now)
    }
    frame = requestAnimationFrame(watch)
  }
  let frame = requestAnimationFrame(watch)
  const step = async (name: string, act: () => void, ms: number): Promise<void> => {
    phase = name; act(); await wait(ms); say(`ok   ${name}`)
  }
  const recorder = window.patchbay.leveling
  const arm = recorder.sampleArm
  recorder.sampleArm = async () => { throw Error('Check the audio input. '.repeat(12)) }
  await step('recording error', () => key(' '), 250)
  const dismiss = document.querySelector<HTMLButtonElement>('.bt-foot .gear')
  if (!dismiss) say('MISSING recording error')
  await step('dismiss', () => dismiss?.click(), 250)
  recorder.sampleArm = arm
  const base = getSample()
  await step('arm', () => key(' '), 800)
  await step('recording', () => setSample({ ...base, state: 'recording', seconds_recorded: 2.1, input_dbfs: -8, path: undefined,
    peaks: Array.from({ length: 60 }, (_, i) => 0.3 + 0.5 * Math.abs(Math.sin(i))) }), 800)
  await step('recorded', () => setSample({ ...base, state: 'done', path: '/riff.wav', duration_s: 6.8, peak_dbfs: -6, lufs: -21.4,
    peaks: Array.from({ length: 160 }, (_, i) => 0.3 + 0.5 * Math.abs(Math.sin(i))) }), 1200)
  await step('play', () => key('p'), 3200)
  await step('measure', () => key('m'), 500 * (prefs.bench.length + 1) + 600)
  await step('review', () => key('Enter', true), 300)
  await step('cancel', () => document.querySelector<HTMLButtonElement>('.modal-actions button')?.click(), 300)
  await step('manual', () => key('Enter'), 600)
  await step('focus 1', () => key('1'), 1200)
  cancelAnimationFrame(frame)
  say(log.some((l) => l.startsWith('JUMP') || l.startsWith('MISSING')) ? 'RESULT: check failed' : 'RESULT: no jumps')
})
