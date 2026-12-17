import { useEffect, useState } from 'react'
import { Button, Chip } from '@singz/ui'
import type { FootState, MidiSlot, MidiStatus } from '@shared/types'
import { Choice } from '../components/MidiChoice.js'
import { t } from '../i18n.js'
import { say } from '../store.js'
import { footMessage, footKinds, footFields } from '../midi.js'

const letters = 'ABCDEFGH'
const channels = Array.from({ length: 16 }, (_, i) => String(i + 1))
const labels = ['foot.none', 'foot.cc', 'foot.toggle', 'foot.pc', 'foot.relative'] as const
const fields = { cc: 'mon.controller', value: 'mon.value', minimum: 'foot.minimum', maximum: 'foot.maximum',
  program: 'midi.program', bank_msb: 'foot.bank_msb', bank_lsb: 'foot.bank_lsb' } as const
const codes = [0, 1, 2, 3, 11]
const modes = ['PP', 'SS', 'TT', 'PS', 'PT', 'SP', 'ST', 'TP', 'TS']
const role = (mode: number, i: number) => modes[mode]?.[i < 4 ? 0 : 1]
const roleLabel = (m: string) => m === 'P' ? t('foot.presetName') : m === 'S' ? t('midi.scene') : m === 'T' ? t('foot.stomp') : '—'

export function useFoot(session: string | undefined, watch: boolean) {
  const [foot, setFoot] = useState<FootState | null>(null)
  const [error, setError] = useState('')
  const [revision, refresh] = useState(0)
  useEffect(() => {
    setFoot(null)
    setError('')
    if (!session) return
    let cancelled = false
    const read = async () => {
      try {
        const next = await window.patchbay.midiFoot(session)
        if (!cancelled) { setFoot(next); setError('') }
      } catch (e) {
        if (!cancelled) { setFoot(null); setError((e as Error).message) }
      }
      if (!cancelled && watch) timer = setTimeout(read, 500)
    }
    let timer = setTimeout(read, 0)
    return () => { cancelled = true; clearTimeout(timer) }
  }, [session, watch, revision])
  return { foot, error, reload: () => refresh(v => v + 1) }
}

export function Diagnostics({ foot, usb }: { foot: FootState; usb: boolean }) {
  const mapped = foot.slots.map((slots, i) => slots.some(s => s.type) ? letters[i] : '').join('')
  const press = foot.slots.some(slots => slots.some(s => [1, 2, 3].includes(s.type)))
  return <>
    <p><b>{foot.name.trim() && foot.name + ' · '}{t('midi.scene')} {letters[foot.scene]}</b><br />
      A–D {roleLabel(role(foot.mode, 0))} · E–H {roleLabel(role(foot.mode, 4))}</p>
    {!usb && <p className="m-warn">{t('foot.usb')}</p>}
    {mapped && <p>{t('foot.active')} {mapped.split('').join(' · ')}</p>}
    {!foot.slots.length ? <p>{t('foot.unsupported')}</p> : !press &&
      <p className="m-warn">{mapped ? t('foot.turn') : t('foot.empty')}</p>}
    {modes[foot.mode]?.includes('P') && <p className="m-warn">{t('foot.preset')}</p>}
  </>
}

const fromSlot = (s: MidiSlot) => [s.param1, s.param2, s.param3].map(v => v === 0xffffffff ? '' : String(v))

function SlotEditor({ foot, session, source, slot, reload }: {
  foot: FootState; session: string; source: number; slot: number; reload: () => void
}) {
  const expected = foot.slots[source][slot]
  const original = codes.indexOf(expected.type)
  const [kind, setKind] = useState(original)
  const [channel, setChannel] = useState(expected.channel || 1)
  const [values, setValues] = useState(fromSlot(expected))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  if (original < 0) return <p>{t('foot.unsupported')} #{expected.type}</p>
  const message = footMessage(footKinds[kind], channel, values)
  const invalid = (i: number) => {
    if (kind === 3 && !values[i]) return false
    return !/^\d{1,3}$/.test(values[i]) || Number(values[i]) > 127 ||
      (kind === 2 && i > 0 && Number(values[1]) > Number(values[2]))
  }
  const dirty = kind !== original || (kind !== 0 && (channel !== expected.channel ||
    footFields[footKinds[kind]].some((_, i) => values[i] !== fromSlot(expected)[i])))
  async function apply() {
    if (!message || !dirty || busy) return
    setBusy(true)
    try {
      await window.patchbay.midiEdit({ session, name: foot.name, position: foot.position,
        source, slot, expected, message, confirm: true })
      say(t('foot.done'))
      reload()
    } catch (e) { setError((e as Error).message) }
    finally { setBusy(false) }
  }
  return <>
    <h2>{t('foot.switch')} {letters[source]} · {t('foot.slot')} {slot + 1}</h2>
    <h3>{t('foot.kind')}</h3>
    <div className="foot-types" role="group" aria-label={t('foot.kind')}>{labels.map((k, i) =>
      <Chip key={k} wide active={kind === i} disabled={busy} onClick={() => {
        if (kind === i) return
        setKind(i); setValues(i === original ? fromSlot(expected) : i === 3 ? ['', '', '0'] : ['22', '0', '127'])
      }}>{t(k)}</Chip>)}</div>
    {kind !== 0 && <div className="m-fields">
      <div>{t('mon.channel')}<Choice label={t('mon.channel')} items={channels} disabled={busy}
        value={channel - 1} onChange={i => setChannel(i + 1)} /></div>
      {footFields[footKinds[kind]].map((field, i) => <div key={field}>
        <label htmlFor={'foot-' + field}>{t(fields[field])}</label>
        <input id={'foot-' + field} inputMode="numeric" maxLength={3} value={values[i]} disabled={busy}
          aria-invalid={invalid(i)}
          placeholder={kind === 3 ? t('midi.off') : '0–127'}
          onChange={e => setValues(values.map((v, j) => i === j ? e.target.value : v))} />
      </div>)}
    </div>}
    {kind === 3 && <p>{t('foot.blank')}</p>}
    {kind === 4 && <p>{t('foot.turn')}</p>}
    {!message && <p className="m-warn" role="alert">{t('foot.range')}</p>}
    <p>{t('foot.note')}</p>
    {error && <p role="alert" className="m-warn">{error}</p>}
    <div className="mon-tools">
      <Button disabled={!dirty || busy} onClick={reload}>{t('foot.reset')}</Button>
      <span className="grow" />
      <Button variant="primary" disabled={!dirty || busy || !message} onClick={() => void apply()}>
        {kind === 0 ? t('foot.clear') : t('foot.apply')}</Button>
    </div>
  </>
}

export function Footswitches({ data }: { data: MidiStatus }) {
  const { foot, error, reload } = useFoot(data.session, false)
  const [source, setSource] = useState(0)
  const [slot, setSlot] = useState(0)
  if (!foot) return <p role="status">{error || t('midi.wait')}</p>
  return <div className="m-columns foot-columns">
    <section>
      <h2>{t('foot.diagnose')}</h2>
      <Diagnostics foot={foot} usb={data.settings.midi_over_usb} />
      {foot.slots.length > 0 && <>
        <h3>{t('foot.switch')}</h3>
        <div className="m-scenes" role="group" aria-label={t('foot.switch')}>{[...letters].map((letter, i) =>
          <Chip key={letter} active={source === i} onClick={() => { if (i !== source) { setSource(i); setSlot(0) } }}>{letter}</Chip>)}</div>
        <h3>{t('foot.slots')}</h3>
        <div className="foot-slots" role="group" aria-label={t('foot.slots')}>{foot.slots[source]?.map((s, i) =>
          <Chip key={i} wide active={i === slot} title={s.type ? t('mon.channel') + ' ' + s.channel : undefined}
            onClick={() => setSlot(i)}>{i + 1} · {s.type === 0 ? '—' : s.type === 3 ? 'PC' : codes.includes(s.type) ? 'CC ' + s.param1 : '?'}</Chip>)}</div>
      </>}
    </section>
    {foot.slots[source]?.[slot] && <section className="mon-test">
      <SlotEditor key={source + '-' + slot} {...{ foot, source, slot, reload }} session={data.session} />
    </section>}
  </div>
}
