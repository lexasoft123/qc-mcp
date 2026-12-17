import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Button, Modal } from '@singz/ui'
import { t } from '../i18n.js'

interface Props {
  title: string
  badge?: ReactNode
  cardClassName?: string
  busy?: boolean
  onClose: () => void
  children: ReactNode
}

/** Keep view-owned dialogs outside the inert view, beside the window chrome. */
export function Dialog({ title, badge, cardClassName, busy, onClose, children }: Props): React.JSX.Element {
  const header = useRef<HTMLElement>(null)
  // The startup changelog can mount in the same render as the app shell.
  const [host] = useState(() => document.querySelector('.app'))
  const [opener] = useState(() => document.activeElement)
  useLayoutEffect(() => {
    const card = header.current!.parentElement!
    const content = document.querySelector<HTMLElement>('.app-content')
    if (content) content.inert = true
    if (!card.contains(document.activeElement)) {
      const start = card.querySelector<HTMLElement>('.dialog-body') ?? card
      start.tabIndex = -1
      start.focus({ preventScroll: true })
    }
    const trap = (e: KeyboardEvent): void => {
      if (e.key !== 'Tab' || e.defaultPrevented) return
      const controls = [...card.querySelectorAll<HTMLElement>(
        'button, input, select, textarea, a[href], summary, [tabindex]'
      )].filter(el => el.tabIndex >= 0 && !el.matches(':disabled') && el.checkVisibility())
      const first = controls[0], last = controls.at(-1)
      if (!first || !last) { e.preventDefault(); return }
      if (!controls.includes(document.activeElement as HTMLElement) ||
          document.activeElement === (e.shiftKey ? first : last)) {
        e.preventDefault()
        ;(e.shiftKey ? last : first).focus()
      }
    }
    window.addEventListener('keydown', trap)
    return () => {
      window.removeEventListener('keydown', trap)
      if (content) content.inert = false
      if (opener instanceof HTMLElement) opener.focus({ preventScroll: true })
    }
  }, [opener])

  const modal = (
    <Modal onClose={onClose} cardClassName={cardClassName} busy={busy} aria-label={title}>
      <header ref={header} className="dialog-head">
        <h2>{title}</h2>
        {badge}
        <Button icon size="sm" onClick={onClose} disabled={busy} aria-label={t('notes.close')}>×</Button>
      </header>
      {children}
    </Modal>
  )
  return host ? createPortal(modal, host) : modal
}
