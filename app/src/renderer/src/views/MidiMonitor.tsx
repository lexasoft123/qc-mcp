import { useEffect, useRef, useState } from 'react'
import { Button, Chip, SegmentedControl, StatusDot } from '@singz/ui'
import type { MidiEvent, MidiRoute, MidiStatus } from '@shared/types'
import { Choice } from '../components/MidiChoice.js'
import { t } from '../i18n.js'
import { midiLabel, qcChanges } from '../midi.js'
import { Diagnostics, useFoot } from './Footswitches.js'
import { say } from '../store.js'

const api = window.patchbay.monitor
const channels = Array.from({ length: 16 }, (_, i) => String(i + 1))
const endpoints = { dawIn: 'Patchbay In', dawOut: 'Patchbay Out', qcIn: 'QC', qcOut: 'QC', qcDest: 'QC', local: '' }
const byte = (value: string) => /^\d{1,3}$/.test(value) && Number(value) < 128
const incoming = (e: MidiEvent) => e.route.endsWith('In')
const outgoing = (e: MidiEvent) => e.route !== 'local' && !incoming(e)
const timing = (e: MidiEvent) => e.data[0] === 0xf8 || e.data[0] === 0xfe
type Row = MidiEvent & { id: number }

function TestPanel({ data, routes, append, direct }: {
  direct: boolean
  data: MidiStatus | null; routes: MidiRoute[]; append: (events: MidiEvent[]) => void
}) {
  const [kind, setKind] = useState<'cc' | 'pc' | 'scene'>('cc')
  const [controller, setController] = useState('22')
  const [value, setValue] = useState('85')
  const [channel, setChannel] = useState<number | null>(null)
  const [scene, setScene] = useState(0)
  const [busy, setBusy] = useState(false)
  const ch = channel ?? (data?.settings.midi_channel || 1)
  const qc = kind === 'scene'
  const invalid = qc ? !data?.settings.midi_over_usb || data.settings.midi_thru !== 0
    ? t('mon.disabled') : data.settings.midi_channel && data.settings.midi_channel !== ch ? t('mon.channelMatch') : ''
    : !byte(value) || kind === 'cc' && !byte(controller) ? t('mon.choose') : ''
  const ready = qc ? !!data : routes.includes('dawOut')

  async function send() {
    if (!ready || busy || invalid) return
    setBusy(true)
    try {
      if (kind === 'scene') {
        if (!data) return
        const msg = await api.scene(data.session, ch, scene, true)
        if (!direct) append([msg])
        say(t('mon.qcSent'))
      } else {
        const payload = { channel: ch, value: Number(value) }
        await api.send(kind === 'pc' ? { ...payload, kind } : { ...payload, kind, controller: Number(controller) })
        say(t('mon.sent'))
      }
    } catch (e) { say((e as Error).message, true) }
    finally { setBusy(false) }
  }
  return <section className="mon-test">
    <h2>{t('mon.test')}</h2>
    <SegmentedControl aria-label={t('mon.kind')} value={kind} onChange={setKind}
      options={[{ value: 'cc', label: 'CC' }, { value: 'pc', label: 'PC' }, { value: 'scene', label: t('midi.scene') }]} />
    <div className="m-fields">
      <div>{t('mon.channel')}<Choice label={t('mon.channel')} items={channels}
        value={ch - 1} onChange={n => setChannel(n + 1)} /></div>
      {kind === 'cc' && <div><label htmlFor="mon-cc">{t('mon.controller')}</label>
        <input id="mon-cc" inputMode="numeric" maxLength={3} value={controller} aria-invalid={!byte(controller)}
          onChange={e => setController(e.target.value)} /></div>}
      {!qc && <div><label htmlFor="mon-val">{kind === 'pc' ? t('midi.program') : t('mon.value')}</label>
        <input id="mon-val" inputMode="numeric" maxLength={3} value={value} aria-invalid={!byte(value)}
          onChange={e => setValue(e.target.value)} /></div>}
    </div>
    {qc && <div className="m-scenes" role="group" aria-label={t('midi.scene')}>
      {[...'ABCDEFGH'].map((letter, i) => <Chip key={letter} active={scene === i} onClick={() => setScene(i)}>{letter}</Chip>)}
    </div>}
    {invalid ? <p className="m-warn" role="alert">{invalid}</p> : qc && <p>{t('mon.warn')}</p>}
    <Button variant="primary" disabled={!ready || busy || !!invalid} onClick={() => void send()}>
      {qc ? t('mon.scene', { scene: 'ABCDEFGH'[scene] }) : t('mon.send')}
    </Button>
  </section>
}

function eventRow(e: Row, win: boolean) {
  const [status] = e.data
  const time = new Date(e.at)
  const stamp = time.toTimeString().slice(0, 8) + '.' + String(time.getMilliseconds()).padStart(3, '0')
  if (e.route === 'local') return <tr key={e.id} className="mon-local">
    <td>{stamp}</td><td>◉ {t('foot.local')}</td><td>—</td><td colSpan={2}>{e.activity}</td>
  </tr>
  const hex = e.data.map(v => v.toString(16).padStart(2, '0').toUpperCase()).join(' ') + (e.size > e.data.length ? ' …' : '')
  return <tr key={e.id}>
    <td>{stamp}</td>
    <td className={incoming(e) ? 'mon-in' : 'mon-out'}>
      {e.route === 'qcDest' ? '↗ ' + t(win ? 'mon.pc' : 'foot.direct') :
        (incoming(e) ? '↙ ' + t('mon.in') : '↗ ' + t('mon.out')) + ' · ' + endpoints[e.route]}</td>
    <td>{status < 240 ? (status & 15) + 1 : '—'}</td>
    <td>{midiLabel(e.data, e.size, t)}</td>
    <td title={hex}>{hex}</td>
  </tr>
}

export function MidiMonitor({ data, win }: { data: MidiStatus | null; win: boolean }) {
  const [running, setRunning] = useState(true)
  const [routes, setRoutes] = useState<MidiRoute[] | null>(null)
  const [error, setError] = useState('')
  const [rows, setRows] = useState<Row[]>([])
  const [frozen, setFrozen] = useState<Row[] | null>(null)
  const [direction, setDirection] = useState<'all' | 'in' | 'out' | 'local'>('all')
  const [direct, setDirect] = useState(false)
  const [usb, setUsb] = useState<'pending' | 'active' | 'failed' | null>(null)
  const [installed, setInstalled] = useState(false)
  const { foot, error: footError } = useFoot(running ? data?.session : undefined, true)
  const previous = useRef<typeof foot>(null)
  const [clock, setClock] = useState(false)
  const captureClock = useRef(false)
  const [drops, setDrops] = useState(0)
  const id = useRef(0)
  const append = (events: MidiEvent[]) => {
    const next = events.map(e => ({ ...e, id: ++id.current })).reverse()
    setRows(old => [...next, ...old].sort((a, b) => b.at - a.at).slice(0, 500))
  }
  useEffect(() => {
    const last = previous.current
    previous.current = foot
    if (!last || !foot || !running) return
    const changes = qcChanges(last, foot, t)
    if (changes.length) append(changes.map(activity => ({
      route: 'local', at: Date.now(), activity, data: [], size: 0
    })))
  }, [foot, running])
  useEffect(() => {
    if (!running) return
    let disposed = false
    let timer: ReturnType<typeof setTimeout>
    const fail = (e: Error) => {
      if (disposed) return
      setError(e.message)
      setRunning(false)
    }
    const poll = async () => {
      try {
        const batch = await api.read()
        if (disposed) return
        setDirect(batch.direct)
        if (batch.usb) {
          setUsb(batch.usb)
          if (batch.usb === 'failed' || batch.usb === 'active') {
            setRoutes(old => {
              if (!old || old.includes('qcIn') === batch.usbInput) return old
              return batch.usbInput ? [...old, 'qcIn'] : old.filter(r => r !== 'qcIn')
            })
          }
        }
        // Hidden clocks and active sensing would evict useful events in seconds.
        const events = captureClock.current ? batch.events : batch.events.filter(e => !timing(e))
        if (events.length) append(events)
        if (batch.dropped) setDrops(n => n + batch.dropped)
        timer = setTimeout(poll, 100)
      } catch (e) { fail(e as Error) }
    }
    timer = setTimeout(() => {
      void api.start().then(result => {
        if (disposed) return
        setRoutes(result.routes)
        setInstalled(result.installed)
        setDirect(result.direct)
        void poll()
      }).catch(fail)
    }, 0)
    return () => { disposed = true; clearTimeout(timer); void api.stop() }
  }, [running])

  const source = frozen ?? rows
  const visible = source.filter(e => (direction === 'all' || (direction === 'local' ? e.route === 'local' :
    direction === 'in' ? incoming(e) : outgoing(e))) &&
    (clock || !timing(e)))
  const listening = running && !!routes && (!!routes.length || direct || !!foot)
  const status = !running ? t('mon.stopped') : !routes ? t('mon.opening') :
    listening ? t('mon.live') : t('midi.noport')
  return <div className="mon">
    <div className="mon-strip">
      <StatusDot tone={listening ? 'ok' : 'idle'} /><b role="status">{status}</b>
      {running && <span className={direct ? 'available' : ''}>{t(win ? 'mon.pc' : 'foot.direct')} {direct ? '✓' : '—'}</span>}
      {running && routes && (['qcIn', 'dawIn', 'dawOut'] as const).map(route =>
        <span key={route} className={routes.includes(route) ? 'available' : ''}>
          {route === 'qcIn' ? 'QC →' : endpoints[route]} {routes.includes(route) ? '✓' : '—'}
        </span>)}
      <span className="grow" />
      <Button size="sm" onClick={() => {
        setError(''); setRoutes(null); setDirect(false); setUsb(null); setFrozen(null); setRunning(!running)
      }}>{running ? t('mon.stop') : t('mon.start')}</Button>
    </div>
    {error && <p className="m-warn" role="alert">{t('midi.driver')} {error}</p>}
    <div className="m-columns mon-columns">
      <section>
        <div className="mon-tools">
          <SegmentedControl aria-label={t('mon.direction')} value={direction} onChange={setDirection}
            options={(['all', 'in', 'out', 'local'] as const).map(k =>
              ({ value: k, label: k === 'local' ? t('foot.local') : t(`mon.${k}`) }))} />
          <Button size="sm" active={clock} onClick={() => {
            captureClock.current = !clock
            setClock(!clock)
          }}>{t('mon.clock')}</Button>
          <span className="grow" />
          <Button size="sm" active={!!frozen} disabled={!running} onClick={() => setFrozen(frozen ? null : rows)}>
            {frozen ? t('mon.resume') : t('mon.hold')}</Button>
          <Button size="sm" onClick={() => { setRows([]); setFrozen(null); setDrops(0) }}>{t('mon.clear')}</Button>
        </div>
        <div className="mon-log" tabIndex={0} role="region" aria-label={t('mon.title')}>
          <table><thead><tr>{(['time', 'route', 'ch', 'event', 'hex'] as const).map(k =>
            <th key={k}>{t(`mon.${k}`)}</th>)}</tr></thead>
            <tbody>{visible.map(e => eventRow(e, win))}</tbody></table>
          {!visible.length && <div className="mon-empty">
            <b>{source.length ? t('mon.filtered') : listening ? t('mon.empty') : status}</b>
            {listening && !source.length && <p>{t(direct ? 'foot.press' : 'foot.fallback')}</p>}
          </div>}
        </div>
        <div className="mon-stats"><span className="mon-in">↙ {t('mon.in')} {source.filter(incoming).length}</span>
          <span className="mon-out">↗ {t('mon.out')} {source.filter(outgoing).length}</span>
          <span className="grow" />{frozen ? t('mon.frozen') : t('mon.count')}</div>
        {drops > 0 && <p className="m-warn">{t('mon.dropped', { n: drops })}</p>}
      </section>
      <aside>
        {listening && <TestPanel data={data} routes={routes!} append={append} direct={direct} />}
        {running && (foot || footError) && <section>
          <h2>{t('foot.diagnose')}</h2>
          {foot && <Diagnostics foot={foot} usb={!!data?.settings.midi_over_usb} />}
          {footError && <p className="m-warn">{footError}</p>}
          <p>{t('foot.localHint')}</p>
        </section>}
        <section>
          <h2>{t('mon.ports')}</h2>
          {running && routes && !routes.includes('qcIn') && <p className="m-warn">{t('mon.missing')}</p>}
          {running && routes && (!routes.includes('dawIn') || !routes.includes('dawOut')) &&
            <p className="m-warn">{win ? t('mon.win') : t('mon.unavailable')}</p>}
          {win && running && routes && !direct && <>
            <p>{t(installed ? 'mon.usbHint' : 'mon.usbInstall')}</p>
            {installed && <Button size="sm" disabled={usb === 'pending'}
              onClick={() => {
                setUsb('pending')
                void api.direct().catch((e: Error) => { setUsb('failed'); say(e.message, true) })
              }}>{t(usb === 'pending' ? 'mon.opening' : 'mon.capture')}</Button>}
            {usb === 'failed' && <p className="m-warn" role="alert">{t('mon.usbFail')}</p>}
          </>}
          {!win && running && routes && !direct && <>
            <p>{t(installed ? 'foot.installed' : 'foot.driverHint')}</p>
            {!installed && <Button size="sm" onClick={() => void api.installDriver()
              .then(() => setInstalled(true)).catch((e: Error) => say(e.message, true))}>{t('foot.driver')}</Button>}
          </>}
          {running && <p>{t(direct ? 'foot.directHint' : 'foot.fallback')}</p>}
          {win && running && <p>{t('mon.winOrder')}</p>}
          <p>{t('foot.test')}</p>
        </section>
      </aside>
    </div>
  </div>
}
