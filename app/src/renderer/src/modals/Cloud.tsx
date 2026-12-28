import { Dialog } from '../components/Dialog.js'
import { useState, type FormEvent } from 'react'
import { Button, ModalActions, StatusDot } from '@singz/ui'
import { t } from '../i18n.js'
import type { CloudStatus } from '@shared/types'

export function Cloud({ status, onStatus, onClose }: {
  status: CloudStatus | null
  onStatus: (status: CloudStatus) => void
  onClose: () => void
}): React.JSX.Element {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [saveChoice, setSaveChoice] = useState<boolean>()
  const savePassword = saveChoice ?? !status?.passwordSaved
  const [visible, setVisible] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function login(event: FormEvent): Promise<void> {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    const request = window.patchbay.cloudLogin(email.trim(), password, savePassword)
    setPassword('')
    setVisible(false)
    try {
      const result = await request
      onStatus(result)
      setError(result.error ?? '')
    } catch {
      setError(t('cloud.loginFailed'))
    } finally {
      setBusy(false)
    }
  }

  async function forget(): Promise<void> {
    if (!status || busy) return
    setBusy(true)
    setError('')
    try {
      const result = await window.patchbay.cloudForgetPassword()
      if (result.error) setError(result.error)
      else {
        setSaveChoice(false)
        onStatus({ ...status, passwordSaved: false })
      }
    } catch {
      setError(t('cloud.forgetFailed'))
    } finally {
      setBusy(false)
    }
  }

  const forgetButton = status?.passwordSaved && (
    <Button size="sm" type="button" disabled={busy} onClick={() => { void forget() }}>{t('cloud.forget')}</Button>
  )

  async function logout(): Promise<void> {
    setBusy(true)
    setError('')
    try {
      const result = await window.patchbay.cloudLogout()
      setSaveChoice(undefined)
      onStatus(result)
      setError(result.error ?? '')
    } catch {
      setError(t('cloud.logoutFailed'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog onClose={onClose} busy={busy} cardClassName="cloud-card" title={t(status?.authenticated ? 'cloud.account' : 'cloud.loginTitle')}>
      {!status && <p className="cloud-message" role="status">{t('cloud.checking')}</p>}

      {status?.authenticated ? (
        <>
          <div className="dialog-body">
            <div className="cloud-account">
              <StatusDot tone={status.error ? 'warn' : 'ok'} />
              <div><strong>{t(status.error ? 'cloud.statusUnavailable' : 'cloud.signedIn')}</strong><span>{status.email || t('cloud.account')}</span></div>
            </div>
            {forgetButton && <div className="cloud-saved"><span>{t('cloud.saved')}</span>{forgetButton}</div>}
            {!busy && (error || status.error) && <p className="cloud-error" role="alert">{error || status.error}</p>}
          </div>
          <ModalActions>
            <Button variant="danger" disabled={busy} onClick={() => { void logout() }}>{busy ? t('cloud.signingOut') : t('cloud.signOut')}</Button>
            <span className="grow" />
            <Button variant="primary" disabled={busy} onClick={onClose}>{t('cloud.done')}</Button>
          </ModalActions>
        </>
      ) : status && (
        <>
          <form id="cloud-login" className="cloud-form dialog-body" onSubmit={(event) => { void login(event) }}>
            <p className="fine">{t('cloud.intro')}</p>
            <label htmlFor="cloud-email">{t('cloud.email')}</label>
            <input id="cloud-email" name="username" type="email" spellCheck={false} autoCapitalize="none" autoComplete="username" required maxLength={320}
              value={email} onChange={(event) => setEmail(event.target.value)} disabled={busy} autoFocus />
            <div className="cloud-password-label">
              <label htmlFor="cloud-password">{t('cloud.password')}</label>
              {window.patchbay.cloudAutoFill && <button type="button" disabled={busy} onClick={() => {
                setVisible(false)
                document.getElementById('cloud-password')?.focus()
                void window.patchbay.cloudAutoFill?.()
              }}>{t('cloud.autofill')}</button>}
            </div>
            <div className="cloud-password">
              <input id="cloud-password" name="password" maxLength={4096} type={visible ? 'text' : 'password'} autoComplete="current-password" required
                value={password} onChange={(event) => setPassword(event.target.value)} disabled={busy} />
              <button type="button" onClick={() => setVisible(!visible)} disabled={busy}
                aria-label={visible ? t('cloud.hidePassword') : t('cloud.showPassword')} aria-pressed={visible}>{visible ? t('cloud.hide') : t('cloud.show')}</button>
            </div>
            <div className="cloud-storage">
              <label><input type="checkbox" checked={savePassword} disabled={busy}
                onChange={event => setSaveChoice(event.target.checked)} />
                {t(status.passwordSaved ? 'cloud.replace' : 'cloud.remember')}</label>
              <p>{t(status.passwordSaved ? 'cloud.paused' : 'cloud.storage')}</p>
              {forgetButton}
            </div>
            {!busy && (error || status.error) && <p className="cloud-error" role="alert">{error || status.error}</p>}
            {busy && <p className="cloud-message" role="status">{t('cloud.working')}</p>}
          </form>
          <ModalActions>
            <Button type="button" disabled={busy} onClick={onClose}>{t('cloud.cancel')}</Button>
            <Button type="submit" form="cloud-login" variant="primary" disabled={busy || !email.trim() || !password}>{busy ? t('cloud.signingIn') : t('cloud.signIn')}</Button>
          </ModalActions>
        </>
      )}
    </Dialog>
  )
}
