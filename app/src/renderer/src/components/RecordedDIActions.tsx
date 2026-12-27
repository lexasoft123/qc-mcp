import { useState } from 'react'
import { Button, ModalActions } from '@singz/ui'
import { Dialog } from './Dialog.js'
import { cleanError } from '../derive.js'
import { t } from '../i18n.js'

export function RecordedDIActions({ id, name, disabled, onRename, onDelete }: {
  id: string
  name: string
  disabled: boolean
  onRename: (next: string) => void
  onDelete: () => void
}): React.JSX.Element {
  const [dialog, setDialog] = useState<'rename' | 'delete'>()
  const [draft, setDraft] = useState(name)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const deleting = dialog === 'delete'
  const close = (): void => {
    setDialog(undefined)
    setError('')
  }

  async function submit(): Promise<void> {
    if (saving || disabled) return
    setSaving(true)
    try {
      if (deleting) {
        await window.patchbay.deleteDI(id, true)
        onDelete()
      } else {
        onRename(await window.patchbay.renameDI(id, draft))
      }
      close()
    } catch (e) {
      const why = cleanError(String(e))
      setError(why === t('cs.duplicateTake') || why === t('cs.invalidTake') ? why : t('cs.editFailed'))
    } finally { setSaving(false) }
  }

  return <>
    <Button size="sm" icon aria-label={t('cs.renameTake')} title={t('cs.renameTake')} disabled={disabled}
      onClick={() => { setDraft(name); setDialog('rename') }}>
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" aria-hidden>
        <path d="M4 16 16.5 3.5a2.8 2.8 0 0 1 4 4L8 20l-5 1zM14 6l4 4"/>
      </svg>
    </Button>
    <Button size="sm" icon aria-label={t('cs.deleteTake')} title={t('cs.deleteTake')} disabled={disabled}
      onClick={() => setDialog('delete')}>
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
        <path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7"/>
      </svg>
    </Button>
    {dialog && <Dialog title={t(deleting ? 'cs.deleteTake' : 'cs.renameTake')} busy={saving} onClose={close}>
      <form className="dialog-body cloud-form" id="di-edit" onSubmit={e => { e.preventDefault(); void submit() }}>
        {deleting ? <p>{t('cs.deleteQuestion', { name })}</p> : <>
          <label htmlFor="di-name">{t('cs.takeName')}</label>
          <input id="di-name" value={draft} required maxLength={48} autoFocus autoComplete="off" disabled={saving}
            onFocus={e => e.target.select()} onChange={e => { setDraft(e.target.value); setError('') }}/>
        </>}
        {error && <p className="cloud-error" role="alert">{error}</p>}
      </form>
      <ModalActions>
        <Button type="button" disabled={saving} onClick={close}>{t('cloud.cancel')}</Button>
        <Button type="submit" form="di-edit" variant={deleting ? 'danger' : 'primary'}
          disabled={saving || disabled || (!deleting && (!draft.trim() || draft.trim() === name))}>
          {t(deleting ? 'cs.deleteTake' : 'lvl.save')}
        </Button>
      </ModalActions>
    </Dialog>}
  </>
}
