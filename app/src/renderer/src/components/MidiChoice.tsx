import { useLayoutEffect, useRef, useState } from 'react'
import { Button, Chip, SegmentedControl, useDismissable } from '@singz/ui'

export function Choice({ label, items, value, disabled, disabledValue, onChange }: {
  label: string; items: string[]; value: number; disabled?: boolean; disabledValue?: number; onChange: (v: number) => void
}) {
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const panel = useRef<HTMLDivElement>(null)
  const close = () => {
    setOpen(false)
    if (panel.current?.contains(document.activeElement)) trigger.current?.focus()
  }
  useDismissable(panel, close, { enabled: open })
  useLayoutEffect(() => {
    const menu = panel.current
    if (!open || !menu) return
    menu.querySelector<HTMLButtonElement>('[aria-pressed=true]')?.focus({ preventScroll: true })
    // The grid can move between columns while the menu stays the same size.
    // Reveal the whole panel without resetting keyboard focus to the saved value.
    const reveal = () => menu.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    reveal()
    const view = menu.closest('.view')
    if (!view) return
    const observer = new ResizeObserver(reveal)
    observer.observe(view)
    return () => observer.disconnect()
  }, [open])
  if (items.length <= 4) return <SegmentedControl aria-label={label} disabled={disabled}
    options={items.map((label, value) => ({ label, value, disabled: value === disabledValue }))}
    value={value} onChange={onChange} />
  const isChannel = items.length >= 16
  return <div className="m-picker" onBlur={e => {
    if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false)
  }}>
    <Button size="sm" ref={trigger} disabled={disabled} aria-label={label + ' · ' + items[value]}
      aria-expanded={open} active={open} onClick={() => setOpen(!open)}>
      {items[value]}
      <svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" aria-hidden="true">
        <path d="m3 4.5 3 3 3-3" />
      </svg>
    </Button>
    {open && <div ref={panel} className={isChannel ? 'm-options channels' : 'm-options'} role="group"
      aria-label={label} data-sz-popover="" onKeyDown={e => {
        const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -4, ArrowDown: 4 }[e.key]
        if (!step) return
        e.preventDefault()
        const options = Array.from(e.currentTarget.querySelectorAll('button'))
        const index = options.indexOf(document.activeElement as HTMLButtonElement)
        // Omni and the first two setlists each span a full row.
        const fullRows = isChannel ? items.length - 16 : 2
        let next = index + step
        if (step === 4 && index < fullRows) next = index + 1
        if (step === -4 && next < fullRows) next = index < fullRows ? index - 1 : fullRows - 1
        if (next >= 0 && next < options.length) options[next].focus()
      }}>
      {items.map((text, i) => <Chip key={i} wide active={i === value} aria-label={text} title={text}
        onClick={() => { onChange(i); close() }}>{isChannel || i < 2 ? text : i}</Chip>)}
    </div>}
  </div>
}
