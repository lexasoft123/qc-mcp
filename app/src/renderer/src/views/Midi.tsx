import { useEffect, useState } from 'react'
import { Button, Chip, ModalActions, SegmentedControl, StatusDot } from '@singz/ui'
import type { MidiSettings, MidiStatus, Snapshot } from '@shared/types'
import { changedSettings, controllers, matchesControl, presetAddress } from '../midi.js'
import { t } from '../i18n.js'
import { Dialog } from '../components/Dialog.js'
import { Choice } from '../components/MidiChoice.js'
import { MidiMonitor } from './MidiMonitor.js'
import { Footswitches } from './Footswitches.js'
import { say } from '../store.js'

const sequence = (n: number) => Array.from({ length: n }, (_, i) => i)
type Field = keyof MidiSettings

function fields(mini: boolean): Record<Field, string[]> {
  const toggle = [t('midi.off'), t('midi.on')]
  return {
    midi_over_usb: toggle,
    midi_channel: [t('midi.omni'), ...sequence(16).map(i => String(i + 1))],
    midi_thru: [...toggle, t('midi.merge')],
    ignore_duplicate_pc: toggle,
    midi_clock_in_enabled: toggle,
    midi_clock_out: [t('midi.off'), mini ? 'TRS' : 'DIN', 'USB', t('midi.both')],
    internal_midi_clock_enabled: toggle
  }
}

function Settings({ data, onRead }: { data: MidiStatus; onRead: () => void }) {
  const [draft, setDraft] = useState(data.settings)
  const [review, setReview] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const options = fields(data.mini)
  const diff = changedSettings(data.settings, draft)
  const changes = Object.keys(diff) as Field[]
  const warning = draft.midi_clock_in_enabled && draft.midi_clock_out ? t('midi.loop')
    : !draft.midi_over_usb ? t('midi.usb') : draft.midi_thru ? t('midi.thru') : ''
  async function apply() {
    setBusy(true)
    try {
      await window.patchbay.midiApply(data.session, data.settings, diff, true)
      say(t('midi.done'))
      onRead()
    } catch (e) {
      setError((e as Error).message)
      setBusy(false)
      setReview(false)
    }
  }
  return <>
    <div className="m-fields">
      {(Object.keys(options) as Field[]).map(k =>
        <div key={k} className={k in diff ? 'edited' : ''}>
          {t(`midi.${k}`)}
          <Choice label={t(`midi.${k}`)} items={options[k]} value={Number(draft[k])} disabled={busy}
            disabledValue={data.mini && k === 'midi_thru' ? 2 : undefined}
            onChange={v => setDraft({ ...draft, [k]: typeof draft[k] === 'boolean' ? Boolean(v) : v })} />
        </div>)}
    </div>
    {warning && <p className="m-warn">{warning}</p>}
    {error && <p role="alert" className="m-warn">{error}</p>}
    <div className="m-actions">
      <Button size="sm" disabled={busy || !changes.length} onClick={() => setDraft(data.settings)}>{t('midi.undo')}</Button>
      <Button variant="primary" size="sm" disabled={busy || !!error || !changes.length}
        onClick={() => setReview(true)}>{t('midi.apply')}</Button>
    </div>
    {review && <Dialog onClose={() => setReview(false)} busy={busy} title={t('midi.apply')} cardClassName="m-review">
      <div className="dialog-body">
        <p>{t('midi.persist')}</p>
        {changes.map(k => <div key={k}><span>{t(`midi.${k}`)}</span>
          <b>{options[k][Number(data.settings[k])]} → {options[k][Number(draft[k])]}</b></div>)}
        {warning && <p className="m-warn">{warning}</p>}
      </div>
      <ModalActions>
        <Button disabled={busy} onClick={() => setReview(false)}>{t('cloud.cancel')}</Button>
        <Button variant="primary" disabled={busy} onClick={() => void apply()}>{t('midi.confirm')}</Button>
      </ModalActions>
    </Dialog>}
  </>
}

function Guide({ channel }: { channel: number }) {
  const [daw, setDaw] = useState<'reaper' | 'live' | 'logic'>('reaper')
  const steps = [
    [t('midi.route'), t(`midi.${daw}Route`, { ch: channel })],
    [t('midi.automate'), t(`midi.${daw}Auto`)],
    [t('midi.sync'), t(`midi.${daw}Sync`)],
    [t('midi.return'), t(`midi.${daw}In`)]
  ]
  return <>
    <SegmentedControl aria-label={t('midi.daw')} value={daw} onChange={setDaw}
      options={[{ value: 'reaper', label: 'REAPER' }, { value: 'live', label: 'Ableton Live' }, { value: 'logic', label: 'Logic Pro' }]} />
    <ol>{steps.map(([title, detail], i) => <li key={title}>
      <span>{i + 1}</span><div><b>{title}</b><p>{detail}</p></div>
    </li>)}</ol>
    <details><summary>{t('midi.trouble')}</summary><p>{t('midi.tips')}</p></details>
  </>
}

function Calculator({ mini, channel }: { mini: boolean; channel: number }) {
  const [small, setSmall] = useState(mini)
  const [list, setList] = useState(1)
  const [slot, setSlot] = useState('1A')
  const [scene, setScene] = useState(0)
  const address = presetAddress(slot, small, list)
  const events = address ? [...address, scene] : []
  const labels = ['CC 0', 'CC 32', 'PC', 'CC 43']
  const copy = () => navigator.clipboard.writeText(events.map((v, i) => labels[i] + ' = ' + v).join('\n'))
    .then(() => say(t('midi.copied'))).catch(() => say(t('midi.copyfail'), true))
  return <>
    <div className="m-inputs">
      <div>{t('midi.model')}<Choice label={t('midi.model')} items={['Quad Cortex', 'Mini']}
        value={Number(small)} onChange={v => setSmall(Boolean(v))} /></div>
      <div>{t('midi.setlist')}<Choice label={t('midi.setlist')} value={list} onChange={setList}
        items={sequence(13).map(i => i === 0 ? '0 · ' + t('midi.factory') : i === 1 ? '1 · ' + t('midi.mine') : t('midi.user', { n: i }))} /></div>
      <label>{t('midi.slot')}<input maxLength={3} value={slot} aria-invalid={!address}
        onChange={e => setSlot(e.target.value.toUpperCase())} /></label>
      <div>{t('midi.scene')}<div className="m-scenes" role="group" aria-label={t('midi.scene')}>
        {sequence(8).map(i => <Chip key={i} active={scene === i} onClick={() => setScene(i)}>
          {small ? (i < 4 ? 'I·' : 'II·') + 'ABCD'[i % 4] : 'ABCDEFGH'[i]}
        </Chip>)}
      </div></div>
    </div>
    {address ? <div aria-live="polite">
      <h3>{t('midi.raw', { ch: channel })}</h3>
      <div className="m-bytes">{events.map((v, i) => <span key={i}>{labels[i]}<strong>{v}</strong></span>)}</div>
      <h3>{t('midi.one')}</h3>
      <div className="m-offset">{address.map((v, i) =>
        <span key={i}>{[t('midi.bank'), t('midi.sub'), t('midi.program')][i]} <b>{v + 1}</b></span>)}</div>
      <p>{t('midi.order')}</p>
      <Button size="sm" onClick={() => void copy()}>{t('midi.copy')}</Button>
    </div> : <p className="m-warn" role="alert">{t('midi.invalid')}</p>}
  </>
}

function Reference() {
  const [query, setQuery] = useState('')
  const rows = controllers.filter(n => matchesControl(n, t(`midi.cc${n}`), query))
  return <>
    <input type="search" placeholder={t('midi.search')} aria-label={t('midi.search')}
      value={query} onChange={e => setQuery(e.target.value)} />
    {rows.length === 0 && <p>{t('midi.empty')}</p>}
    {rows.map(n => <div className="m-cc" key={n}><code>CC {n}</code>{t(`midi.cc${n}`)}</div>)}
    {rows.includes('65–68') && <><p>{t('midi.grid')}</p><div className="m-grid">
      {sequence(11).map(i => <div key={i}>
        {i === 0 ? t('midi.gate') : i === 9 ? t('midi.mute') : i === 10 ? t('midi.solo') : t('midi.block', { n: i })}
        <code>{i * 10} / {i * 10 + 5}</code>
      </div>)}
    </div></>}
  </>
}

export function Midi({ snap }: { snap: Snapshot }) {
  const [view, setView] = useState<'setup' | 'monitor' | 'foot'>('setup')
  const [data, setData] = useState<MidiStatus | null>(null)
  const [tab, setTab] = useState<'guide' | 'calc' | 'ref'>('guide')
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const live = snap.daemon.state === 'running'
  const legacy = /^4\.[01]\b/.test(snap.device.firmware ?? '')
  const mini = data?.mini ?? /mini/i.test(snap.device.model ?? '')
  const ch = data?.settings.midi_channel || 1
  const refresh = () => { setError(''); setData(null); setRevision(i => i + 1) }
  useEffect(() => {
    if (!live || legacy) return
    let cancelled = false
    const timer = setTimeout(() => {
      void window.patchbay.midiRead().then(s => { if (!cancelled) setData(s) })
        .catch((e: Error) => { if (!cancelled) setError(e.message.includes('verified CorOS') ? t('midi.legacy') : e.message) })
    }, 0)
    return () => { cancelled = true; clearTimeout(timer) }
  }, [live, legacy, revision])
  const port = (names?: string[]) => !names?.length ? t('midi.noport') : names.length === 1 ? names[0] : t('midi.multi')
  const clock = !data?.settings.midi_clock_in_enabled ? t('midi.off') : data.outOfRange
    ? t('midi.range') : data.bpm > 0 ? Number(data.bpm.toFixed(2)) + ' BPM' : t('midi.waiting')
  const message = !live ? t('midi.offline') : legacy ? t('midi.legacy') : error || t('midi.wait')
  return <main className="view midi">
    <div className="m-wrap">
      <header>
        <SegmentedControl aria-label={t('mon.mode')} value={view} onChange={setView}
          options={[{ value: 'setup', label: t('midi.title') }, { value: 'monitor', label: t('mon.title') },
            { value: 'foot', label: t('foot.title') }]} />
        {data && <span className="mono">{mini ? 'Quad Cortex Mini' : 'Quad Cortex'} · CorOS {data.firmware}</span>}
        <span className="grow" />
        {live && !legacy && <Button size="sm" disabled={!data && !error} onClick={refresh}>{t('midi.refresh')}</Button>}
      </header>
      {view === 'monitor' && <MidiMonitor data={live && !legacy ? data : null} win={snap.platform === 'win'} />}
      {view === 'foot' && (live && !legacy && data ? <Footswitches data={data} /> : <p>{message}</p>)}
      <div hidden={view !== 'setup'}>
      {data && !legacy && <div className="m-status" aria-live="polite">
        {(['to_qc', 'from_qc'] as const).map((key, i) => <div key={key}>
          <StatusDot tone={data.settings.midi_over_usb && data.ports?.[key].length === 1 ? 'ok' : 'warn'} />
          <span>{i ? t('midi.from') : t('midi.to')}</span><b>{port(data.ports?.[key])}</b>
        </div>)}
        <div><StatusDot tone={data.settings.midi_clock_in_enabled && data.bpm > 0 && !data.outOfRange ? 'ok' : 'idle'} />
          <span>{t('midi.clock')}</span><b>{clock}</b></div>
      </div>}
      <div className="m-columns">
        <section>
          <div className="m-heading"><h2>{t('midi.config')}</h2><span className="eyebrow">{t('midi.global')}</span></div>
          {data && !legacy ? <>
            {!data.ports ? <p className="m-warn">{t('midi.driver')}</p> :
              (data.ports.to_qc.length !== 1 || data.ports.from_qc.length !== 1) && <p className="m-warn">{t('midi.portwarn')}</p>}
            <Settings data={data} onRead={refresh} />
          </> : <div role="status"><p>{message}</p>
            <p>{t('midi.usb')}</p><p>{t('midi.thru')}</p></div>}
        </section>
        <section className="m-help">
          <div className="m-tabs" role="group" aria-label={t('midi.help')}>
            {(['guide', 'calc', 'ref'] as const).map(k => <button key={k} type="button"
              aria-pressed={tab === k} onClick={() => setTab(k)}>{t(`midi.${k}`)}</button>)}
          </div>
          {tab === 'guide' && <Guide channel={ch} />}
          {tab === 'calc' && <Calculator key={String(mini)} mini={mini} channel={ch} />}
          {tab === 'ref' && <Reference />}
        </section>
      </div>
      </div>
    </div>
  </main>
}
