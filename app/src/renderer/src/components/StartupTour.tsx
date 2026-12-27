import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { Button, useModalLock } from '@singz/ui'
import { t } from '../i18n.js'
import './startup-tour.css'

type Rect = Pick<DOMRect, 'top' | 'left' | 'right' | 'bottom'>

// LoopZ's StartupTour places the card below, above, then beside the target.
function tourPlacement(rect: Rect, card: HTMLElement) {
  const gap = innerHeight <= 650 ? 8 : 16
  const { offsetWidth: width, offsetHeight: height } = card
  let left = rect.left
  let top = rect.bottom + gap
  if (top + height > innerHeight - gap) {
    if (rect.top - height - gap >= gap) top = rect.top - height - gap
    else {
      left = rect.right + width + 2 * gap <= innerWidth ? rect.right + gap : rect.left - width - gap
      top = rect.top
    }
  }
  return {
    left: Math.max(gap, Math.min(left, innerWidth - width - gap)),
    top: Math.max(gap, Math.min(top, innerHeight - height - gap))
  }
}

interface Props {
  target: string
  title: string
  children: ReactNode
  index: number
  total: number
  onStep: (index: number) => void
  onFinish: () => void
}

export function StartupTour({ target, title, children, index, total, onStep, onFinish }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const card = useRef<HTMLElement>(null)
  const [layout, setLayout] = useState<{ rect: Rect; placement: { top: number; left: number } }>()
  useModalLock()

  useLayoutEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])

  useLayoutEffect(() => {
    const panel = card.current!
    const control = document.querySelector<HTMLElement>(target)
    panel.querySelector('h2')!.focus({ preventScroll: true })
    panel.scrollTop = 0
    const measure = () => {
      if (!control) return
      control.scrollIntoView({ block: 'nearest', inline: 'nearest' })
      const bounds = control.getBoundingClientRect()
      const rect = {
        left: Math.max(4, bounds.left - 6), right: Math.min(innerWidth - 4, bounds.right + 6),
        top: Math.max(4, bounds.top - 6), bottom: Math.min(innerHeight - 4, bounds.bottom + 6)
      }
      setLayout({ rect, placement: tourPlacement(rect, panel) })
    }
    const observer = new ResizeObserver(measure)
    if (control) observer.observe(control)
    observer.observe(panel)
    window.addEventListener('resize', measure)
    measure()
    return () => {
      observer.disconnect()
      window.removeEventListener('resize', measure)
    }
  }, [target, index])

  const rect = layout?.rect
  const last = index === total - 1
  return <dialog ref={dialog} className="startup-tour" aria-labelledby="tour-title" aria-describedby="tour-body"
    onCancel={event => { event.preventDefault(); onFinish() }}
    onKeyDown={event => {
      if (event.key !== 'Tab') return
      const buttons = event.currentTarget.querySelectorAll('button')
      const first = buttons[0], end = buttons[buttons.length - 1]
      if (event.shiftKey ? document.activeElement === first || document.activeElement?.tagName === 'H2'
        : document.activeElement === end) {
        event.preventDefault()
        ;(event.shiftKey ? end : first).focus()
      }
    }}>
    {rect && <div className="tour-spotlight" aria-hidden="true" style={{
      left: rect.left, top: rect.top, width: rect.right - rect.left, height: rect.bottom - rect.top
    }} />}
    <section ref={card} className="tour-card" style={layout?.placement}>
      <div className="eyebrow">{t('tour.demo')} · {index + 1} / {total}</div>
      <h2 id="tour-title" tabIndex={-1}>{title}</h2>
      <p id="tour-body">{children}</p>
      <div className="tour-actions">
        <Button size="sm" onClick={onFinish}>{t('tour.skip')}</Button>
        <span className="grow" />
        {index > 0 && <Button size="sm" onClick={() => onStep(index - 1)}>{t('tour.back')}</Button>}
        <Button size="sm" variant="primary" onClick={last ? onFinish : () => onStep(index + 1)}>
          {t(last ? 'gotIt' : 'tour.next')}
        </Button>
      </div>
    </section>
  </dialog>
}
