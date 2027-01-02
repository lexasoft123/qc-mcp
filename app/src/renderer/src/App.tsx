import { useEffect, useRef, useState } from 'react'
import { releases } from '@shared/releases'
import type { CloudStatus } from '@shared/types'
import { Button, modalCoversApp, SegmentedControl, StatusDot, WindowButtons } from '@singz/ui'
import { isLinked, isMac, railText, regCount, sessionWord } from './derive.js'
import { useSnapshot, useToast, useUpdate } from './store.js'
import { t, tn } from './i18n.js'
import { Gear, Keyboard } from './components/Icons.js'
import { UpdateChip } from './components/Bits.js'
import { Language } from './components/Language.js'
import { Home } from './views/Home.js'
import { Console } from './views/Console.js'
import { Setup } from './views/Setup.js'
import { Logs } from './views/Logs.js'
import { Phasing } from './views/Phasing.js'
import { Leveling } from './views/Leveling.js'
import { Midi } from './views/Midi.js'
import { Prefs } from './modals/Prefs.js'
import { Shortcuts } from './modals/Shortcuts.js'
import { WhatsNew } from './modals/WhatsNew.js'
import { matches, shortcut, typing } from './keys.js'
import { CloudSampler } from './views/CloudSampler.js'
import { Captures } from './views/Captures.js'
import { Cloud } from './modals/Cloud.js'
import { DeviceSelector } from './components/DeviceSelector.js'

type View = 'home' | 'console' | 'leveling' | 'setup' | 'logs' | 'midi' | 'sampler' | 'captures' | 'phasing'

/** Built per render: the labels follow the language. */
const views = (): { value: View; label: string }[] => [
  { value: 'home', label: t('view.home') },
  { value: 'sampler', label: t('cloud.presets') },
  { value: 'captures', label: t('view.captures') },
  { value: 'leveling', label: t('view.leveling') },
  { value: 'phasing', label: t('view.phasing') },
  { value: 'midi', label: 'MIDI' },
  { value: 'console', label: t('view.console') },
  { value: 'setup', label: t('view.setup') },
  { value: 'logs', label: t('view.logs') }
]

export function App(): React.JSX.Element {
  const snap = useSnapshot()
  const toast = useToast()
  const update = useUpdate()
  const [view, setView] = useState<View>('home')
  const [levelLocked, setLevelLocked] = useState(false)
  const leaveLeveling = useRef<((next: () => void) => void) | null>(null)
  const navigate = (next: View) => {
    if (leaveLeveling.current) leaveLeveling.current(() => setView(next))
    else setView(next)
  }
  const [phaseBusy, setPhaseBusy] = useState(false)
  const [phaseOpened, setPhaseOpened] = useState(false)
  useEffect(() => { if (view === 'phasing') setPhaseOpened(true) }, [view])
  const connected = snap && isLinked(snap)
  const allowCleanup = view !== 'sampler' && view !== 'leveling' && view !== 'midi' && view !== 'phasing'
  useEffect(() => {
    if (connected) void window.patchbay.cloudCleanup(allowCleanup).catch(() => {})
  }, [connected, allowCleanup, snap?.daemon.startedAt, snap?.daemon.deviceId])
  const [prefs, setPrefs] = useState(false)
  const [cloud, setCloud] = useState<{ signingIn: boolean; afterLogin?: () => void } | null>(null)
  const [cloudStatus, setCloudStatus] = useState<CloudStatus | null>(null)
  const cloudStatusRevision = useRef(0)
  const [keysOpen, setKeysOpen] = useState(false)
  const versionButton = useRef<HTMLButtonElement>(null)
  const [notes, setNotes] = useState<'auto' | 'open' | 'closed'>('auto')
  useEffect(() => {
    if (notes === 'closed') versionButton.current?.focus()
  }, [notes])

  function updateCloudStatus(status: CloudStatus): void {
    cloudStatusRevision.current += 1
    setCloudStatus(status)
    if (cloud?.signingIn && status.authenticated && !status.error) {
      cloud.afterLogin?.()
      setCloud(null)
    }
  }

  useEffect(() => {
    const revision = ++cloudStatusRevision.current
    void window.patchbay.cloudStatus().then((status) => {
      if (revision === cloudStatusRevision.current) updateCloudStatus(status)
    }).catch(() => {
      if (revision === cloudStatusRevision.current) {
        setCloudStatus({ authenticated: false, session_persisted: false, error: t('cloud.checkFailed') })
      }
    })
    return () => { cloudStatusRevision.current += 1 }
  }, [cloud])

  /*
   * Getting around, by key. The whole navigation was a mouse-only segmented
   * control, which for a tool operated with a guitar in both hands is most of
   * the tool being out of reach.
   */
  useEffect(() => {
    const jump = shortcut('keys.views')
    const sheet = shortcut('keys.thisList')
    const settings = shortcut('prefs.open')

    const onKey = (e: KeyboardEvent): void => {
      if (phaseBusy || modalCoversApp() || typing(e)) return
      if (matches(e, jump)) {
        e.preventDefault()
        navigate(views()[Number(e.key) - 1].value)
      } else if (matches(e, sheet)) {
        e.preventDefault()
        setKeysOpen((v) => !v)
      } else if (matches(e, settings)) {
        e.preventDefault()
        setPrefs((v) => !v)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [phaseBusy])

  /* A view change should move the caret to the new view, not leave it in the
     titlebar so the next Tab starts the tour again. */
  useEffect(() => {
    const main = document.querySelector<HTMLElement>('.view:not([hidden] *)')
    if (!main || main.closest('[inert]')) return
    // -1 so it takes focus programmatically without joining the tab order
    main.tabIndex = -1
    main.focus({ preventScroll: true })
  }, [view])

  // the kit's chrome only belongs on Windows; macOS keeps its traffic lights
  const cloudLabel = !cloudStatus ? t('cloud.checking')
    : cloudStatus.error ? t('cloud.statusUnavailable')
      : cloudStatus.authenticated ? t('cloud.signedIn') : t('cloud.signedOut')
  function signIn(afterLogin?: () => void): void {
    setCloud({ signingIn: true, afterLogin })
  }

  function expired(message: string): void {
    cloudStatusRevision.current += 1
    setCloudStatus({ authenticated: false, session_persisted: false, passwordSaved: cloudStatus?.passwordSaved, error: message })
    signIn()
  }

  const onWindows = document.body.classList.contains('win')

  if (!snap) {
    return (
      <div className="app">
        <div className="titlebar"><span className="logo">Patch<span>bay</span></span></div>
        <div className="view" />
      </div>
    )
  }

  const sessionLabel = railText(snap)
  const live = snap.daemon.state === 'running'
  const n = regCount(snap)
  const showNotes = notes === 'open' || (notes === 'auto' && snap.unseenReleases.length > 0)
  const versionLabel = t('rail.version', { version: snap.version, os: isMac(snap) ? 'macOS' : 'Windows' })

  return (
    <div className="app">
      <div className="app-content">
        <div className="titlebar" inert={phaseBusy}>
          <span className="logo">Patch<span>bay</span></span>
          <SegmentedControl options={views()} value={view} onChange={navigate} aria-label={t('aria.view')} />
          <span className="grow" />
          <DeviceSelector locked={levelLocked} snap={snap} />
          <div className="tb-status">
            <StatusDot tone={live ? 'ok' : 'idle'} />
            <span className="tb-session-label">
              {live
                ? t('tb.session', { mode: sessionWord(snap), clients: tn('clients', n) })
                : snap.daemon.state === 'starting'
                  ? t('tb.connecting')
                  : t('tb.stopped')}
            </span>
          </div>
          {/* The flag alone, beside the gear: the one control someone who cannot
              read the window needs to find, on every screen, without opening a
              dialog whose title they cannot read either. */}
          <Language snap={snap} compact />
          <Button size="sm" icon title={t('keys.open')} aria-label={t('keys.open')}
                  onClick={() => setKeysOpen(true)}>
            <Keyboard />
          </Button>
          <Button size="sm" title={t('cloud.buttonStatus', { status: cloudLabel })} aria-label={t('cloud.buttonStatus', { status: cloudLabel })}
                  onClick={() => setCloud({ signingIn: cloudStatus?.authenticated === false })}>
            <StatusDot tone={!cloudStatus ? 'idle' : cloudStatus.authenticated && !cloudStatus.error ? 'ok' : 'warn'} className="cloud-status-dot" />
            <span className="tb-cloud-label">{t(cloudStatus && !cloudStatus.authenticated ? 'cloud.signIn' : 'cloud.accountShort')}</span>
          </Button>
          <Button size="sm" icon title={t('prefs.open')} aria-label={t('prefs.open')} onClick={() => setPrefs(true)}>
            <Gear />
          </Button>
        </div>

        {view === 'home' && <Home snap={snap} goto={(v) => setView(v as View)} />}
        {view === 'console' && <Console snap={snap} />}
        {view === 'leveling' && <Leveling onLock={setLevelLocked} leaveRef={leaveLeveling} key={snap.prefs.deviceId ?? snap.daemon.deviceId ?? 'single'} snap={snap} />}
        {(phaseOpened || view === 'phasing') && (
          <div hidden={view !== 'phasing'} style={view === 'phasing' ? { display: 'contents' } : undefined}>
            <Phasing key={[snap.prefs.deviceId, snap.daemon.deviceId, snap.daemon.startedAt].join('/')}
              snap={snap} active={view === 'phasing'} onBusy={setPhaseBusy} />
          </div>
        )}
        {view === 'setup' && <Setup snap={snap} />}
        {view === 'sampler' && <CloudSampler snap={snap} status={cloudStatus} signIn={signIn} expired={expired}
          key={[snap.prefs.deviceId, snap.daemon.deviceId, snap.daemon.startedAt, snap.daemon.state, snap.device.serial].join('/')} />}
        {view === 'captures' && <Captures key={cloudStatus?.email} status={cloudStatus} signIn={() => signIn()} expired={expired} />}
        {view === 'logs' && <Logs snap={snap} />}
        {view === 'midi' && <Midi snap={snap} key={[snap.prefs.deviceId, snap.daemon.deviceId,
          snap.daemon.startedAt, snap.daemon.state, snap.device.serial].join('/')} />}

        <div className="rail">
          <div className="sess">
            <StatusDot
              tone={live && snap.device.present ? 'ok' : 'idle'}
              className={!snap.device.present ? 'bad' : ''}
            />
            <span title={sessionLabel}>{sessionLabel}</span>
          </div>
          <span className="grow" />
          <UpdateChip update={update} />
          <button ref={versionButton} type="button" className="ver" title={t('notes.title')}
                  aria-label={`${versionLabel} — ${t('notes.title')}`} aria-haspopup="dialog"
                  onClick={() => setNotes('open')}>
            {versionLabel}
          </button>
        </div>
      </div>

      {/* Electron applies overlapping drag regions in document order. Keep
          no-drag after the title bar and outside the inert dialog background. */}
      {onWindows && <WindowButtons api={window.patchbay.window} />}

      {showNotes && (
        <WhatsNew version={snap.version}
          entries={notes === 'auto' ? snap.unseenReleases : releases.filter(r => r.version === snap.version)}
          onClose={() => {
            setNotes('closed')
            window.patchbay.update.dismissNotes()
          }} />
      )}
      {prefs && <Prefs snap={snap} onClose={() => setPrefs(false)} />}
      {keysOpen && <Shortcuts onClose={() => setKeysOpen(false)} />}
      {cloud && <Cloud status={cloudStatus} onStatus={updateCloudStatus} onClose={() => setCloud(null)} />}

      {toast && (
        <div className={toast.bad ? 'toast bad' : 'toast'} key={toast.id}>
          <StatusDot tone="ok" className={toast.bad ? 'bad' : ''} />
          <span>{toast.text}</span>
        </div>
      )}
    </div>
  )
}
