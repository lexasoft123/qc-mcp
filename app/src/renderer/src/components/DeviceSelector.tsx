import { useEffect, useRef, useState } from 'react'
import type { Snapshot } from '@shared/types'
import { deviceIssue } from '@shared/session'
import { t } from '../i18n.js'
import { act, say } from '../store.js'

export function DeviceIcon({ model }: { model?: string | null }): React.JSX.Element {
  const mini = model?.toLowerCase().includes('mini')
  return (
    <svg className="device-icon" viewBox="0 0 32 24" fill="none"
      stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
      {mini ? (
        <>
          <rect x="1.5" y="4.5" width="29" height="15" rx="2" />
          <rect x="6.8" y="6.5" width="18.4" height="11" rx="0.9" />
          {[4.2, 27.8].map((x) => (
            <g key={x}>
              <circle cx={x} cy="7.6" r="1" />
              <circle cx={x} cy="16.4" r="1" />
            </g>
          ))}
        </>
      ) : (
        <>
          <rect x="1.5" y="2.25" width="29" height="19.5" rx="1.8" />
          <rect x="8.2" y="4.4" width="15.6" height="8.7" rx="0.8" />
          <circle cx="4.6" cy="5.1" r="0.6" fill="currentColor" stroke="none" />
          <circle cx="4.6" cy="8.7" r="1.5" />
          <circle cx="27.8" cy="8.7" r="0.9" />
          {[3.9, 9.95, 16, 22.05, 28.1].map((x) => (
            <g key={x}>
              <circle cx={x} cy="15.8" r="0.9" />
              <circle cx={x} cy="19.1" r="0.9" />
            </g>
          ))}
        </>
      )}
    </svg>
  )
}

export function DeviceSelector({ snap, locked }: { snap: Snapshot; locked?: boolean }): React.JSX.Element {
  const root = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const [open, setOpen] = useState(false)
  const [changing, setChanging] = useState(false)
  const devices = snap.devices ?? []
  const selected = snap.prefs.deviceId ?? snap.daemon.deviceId
  const device = devices.find((d) => d.id === selected)
  const label = device?.model ?? snap.device.model ?? t('device.menu')
  const issue = deviceIssue(snap)

  useEffect(() => {
    if (!open) return
    const close = (e: PointerEvent): void => {
      if (e.target instanceof Node && !root.current?.contains(e.target)) setOpen(false)
    }
    document.addEventListener('pointerdown', close)
    return () => document.removeEventListener('pointerdown', close)
  }, [open])

  async function choose(id: string): Promise<void> {
    setOpen(false)
    trigger.current?.focus()
    setChanging(true)
    try { await act(() => window.patchbay.selectDevice(id)) }
    catch (error) { say(String((error as Error).message ?? error), true) }
    finally { setChanging(false) }
  }

  return (
    <div className="device-selector" ref={root}
      onBlur={(e) => {
        if (e.relatedTarget instanceof Node && !e.currentTarget.contains(e.relatedTarget)) setOpen(false)
      }}
      onKeyDown={(e) => {
        if (e.key === 'Escape' && open) {
          e.stopPropagation()
          setOpen(false)
          trigger.current?.focus()
        }
      }}>
      <button type="button" className="device-trigger" ref={trigger} title={label}
        aria-label={t('device.switcher', { name: label })} aria-expanded={open}
        aria-controls="header-devices" onClick={() => setOpen(!open)}>
        <DeviceIcon model={device?.model ?? snap.device.model} />
        <span>{label}</span>
        <svg className="device-chevron" viewBox="0 0 12 12" fill="none" stroke="currentColor" aria-hidden="true">
          <path d="m3 4.5 3 3 3-3" />
        </svg>
      </button>
      {open && (
        <div className="device-list" id="header-devices" data-sz-popover="" role="group" aria-label={t('device.select')}>
          {devices.map((d, index) => (
            <button type="button" key={d.id} aria-current={d.id === selected ? 'true' : undefined}
              disabled={locked || changing || snap.daemon.state === 'starting'} onClick={() => void choose(d.id)}>
              <DeviceIcon model={d.model} />
              <span>
                <b>{d.model}</b>
                {d.serial
                  ? <small>{d.serial}</small>
                  : devices.some((other) => other.id !== d.id && other.model === d.model) &&
                    <small>{t('device.number', { n: String(index + 1) })}</small>}
              </span>
              {d.id === selected && <i aria-hidden="true">✓</i>}
            </button>
          ))}
          {issue && issue !== 'choose' ? <p>{t(`device.${issue}`)}</p>
            : !devices.length && <p>{t(snap.devices === null ? 'device.setup' : 'device.none')}</p>}
        </div>
      )}
    </div>
  )
}
