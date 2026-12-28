import { Dialog } from '../components/Dialog.js'
import { useState } from 'react'
import { Button, ModalActions } from '@singz/ui'
import type { Release } from '@shared/releases'
import { t } from '../i18n.js'
import { AppWindow, Bubble, Device, Equalizer, Gear, Midi, PatchCable, Pitch, Refresh } from '../components/Icons.js'

const icons = {
  cloudBrowser: AppWindow, liveSwitch: PatchCable, signalChains: Equalizer,
  usbRecovery: Refresh, qcAsio: Device, cloudRemember: Gear,
  cloudAudition: AppWindow, liveGuitar: PatchCable, sharedTakes: Pitch, phasing: Equalizer, qcEdits: Device, thanks080: Bubble,
  dspMonitor: Equalizer, dspFit: Pitch, windowsFixes: AppWindow, assetChecks: Device, thanks070: Bubble,
  verifiedEdits: Device, pedalBypass: Equalizer, tempoControl: Midi, directCpu: PatchCable, contributors: Bubble,
  realRiffs: Pitch, offlinePlayer: AppWindow, benchEdits: Equalizer, macAudio: Gear,
  coros42: Device, liveMidi: Midi, scenes: Equalizer, devices: PatchCable,
  midi: Midi, pitch: Pitch, usb: PatchCable, controls: Equalizer,
  browse: AppWindow, meters: Device, cloud: Bubble, saves: Device, measure: Device,
  language: Bubble, updates: Refresh, leveling: Gear, signed: AppWindow, connect: PatchCable
}

export function WhatsNew({ version, entries, onClose }: {
  version: string
  entries: Release[]
  onClose: () => void
}): React.JSX.Element {
  const [failed, setFailed] = useState(false)
  const title = t('notes.title')
  const open = (link: () => Promise<void>): void => {
    setFailed(false)
    void link().catch(() => setFailed(true))
  }
  return (
    <Dialog onClose={onClose} title={title} cardClassName="notes-card"
            badge={<span className="notes-version mono">v{version}</span>}>
      <button type="button" className="notes-telegram" onClick={() => open(window.patchbay.update.openTelegram)}>
        <svg width="28" height="28" viewBox="0 0 36 36" aria-hidden="true">
          <circle cx="18" cy="18" r="18" fill="#269ed8" />
          <path fill="white" d="M7 17.5 27 9q1.6-.6 1.2 1.5l-3.1 15q-.3 1.8-2 1L16 21q-.8-.6.2-1.6l7.2-6.7q.5-.6-.3-.2l-10.5 6.9q-.6.4-1.4.2L7 18.4q-1-.4 0-.9" />
        </svg>
        <span className="grow"><strong>{t('notes.telegram')}</strong><small>t.me/qc_mcp</small></span>
        <span aria-hidden>↗</span>
      </button>
      <div className="notes-list" tabIndex={0}>
        {!entries.length && <p>{t('notes.empty')}</p>}
        {entries.map(entry => (
          <section key={entry.version}>
            {entries.length > 1 && <h3 className="mono">v{entry.version}</h3>}
            {entry.highlights.map(id => {
              const Icon = icons[id]
              return <article key={id}>
                <Icon />
                <div>
                  <strong>{t(`notes.${id}`)}</strong>
                  <p>{t(`notes.${id}.body`)}</p>
                </div>
              </article>
            })}
          </section>
        ))}
      </div>
      {failed && <p role="alert">{t('notes.failed')}</p>}
      <ModalActions>
        <Button onClick={() => open(window.patchbay.update.openNotes)}>{t('notes.full')} ↗</Button>
        <Button autoFocus variant="primary" onClick={onClose}>{t('gotIt')}</Button>
      </ModalActions>
    </Dialog>
  )
}
