import { spawn } from 'node:child_process'
import type { CloudCategory, CloudSort, CloudPresetDetails, CloudProductPage, CloudRequestError, CloudStatus, Paths } from '../shared/types.js'
import { exists } from './util.js'

type Action = 'resume' | 'status' | 'login' | 'logout'
const failure = (error: string): CloudStatus => ({ authenticated: false, session_persisted: false, error })

/** The Python backend owns the session; credentials never enter argv or logs. */
export async function cloudAuth(paths: Paths, action: Action, credentials?: { email: string; password: string; savePassword: boolean }): Promise<CloudStatus> {
  const input = action === 'login' && credentials ? { ...credentials, remember: true } : undefined
  const args = action === 'resume' ? ['status', '--json', '--verify', '--auto-login']
    : action === 'status' ? [action, '--json', '--verify'] : [action, '--json']
  const value = await runCloud(paths, args, input)
  const error = typeof value.error === 'string' ? value.error.slice(0, 500) : undefined
  if (typeof value.authenticated !== 'boolean') return { ...failure(error ?? 'Cortex Cloud returned an unexpected sign-in response.'), passwordSaved: value.passwordSaved === true }
  return {
    authenticated: value.authenticated,
    passwordSaved: value.passwordSaved === true,
    session_persisted: value.session_persisted === true,
    ...(typeof value.email === 'string' ? { email: value.email.slice(0, 320) } : {}),
    ...(error ? { error } : {})
  }
}

export async function forgetCloudPassword(paths: Paths): Promise<{ error?: string }> {
  const result = await runCloud(paths, ['forget-password', '--json'])
  return result.forgotten === true ? {} : requestError(result, 'Could not forget the saved password.')
}

export async function searchCloud(paths: Paths, category: CloudCategory, query: string, page: number, sort: CloudSort = 'popular', tag = ''): Promise<CloudProductPage> {
  const args = ['search', '--json', '--category=' + category, '--query=' + query, '--page=' + page]
  if (category === 'presets') args.push('--sort=' + sort, '--tag=' + tag)
  const result = await runCloud(paths, args)
  if (Array.isArray(result.products) && typeof result.hasNext === 'boolean') {
    const total = typeof result.total === 'number' && Number.isSafeInteger(result.total) && result.total >= 0 ? result.total : undefined
    return { products: result.products, hasNext: result.hasNext, total }
  }
  return requestError(result, 'Cortex Cloud returned an unexpected search response.')
}

export async function cloudPresetDetails(paths: Paths, productId: string): Promise<CloudPresetDetails> {
  const result = await runCloud(paths, ['preset-details', '--json', '--product-id=' + productId])
  const { compatibility, blocks, scenes, updated, downloadState, grid } = result
  if (Array.isArray(compatibility) && Array.isArray(blocks) && Array.isArray(scenes)) {
    return {
      compatibility, blocks, scenes,
      ...(Array.isArray(grid) && grid.length === 4 ? { grid } : {}),
      ...(typeof updated === 'string' ? { updated } : {}),
      ...(typeof downloadState === 'string' ? { downloadState } : {})
    }
  }
  return requestError(result, 'Cortex Cloud returned unexpected preset details.')
}

export async function queueCloudPreset(paths: Paths, productId: string): Promise<{ queued: true } | CloudRequestError> {
  const result = await runCloud(paths, ['queue-preset', '--json', '--product-id=' + productId])
  return result.queued === true ? { queued: true } : requestError(result, 'Could not queue the preset.')
}

function requestError(result: Record<string, unknown>, fallback: string): CloudRequestError {
  return {
    error: typeof result.error === 'string' ? result.error.slice(0, 500) : fallback,
    ...(result.rateLimited === true ? { rateLimited: true } : {}),
    ...(result.signInRequired === true ? { signInRequired: true } : {})
  }
}

function runCloud(paths: Paths, args: string[], input?: object): Promise<Record<string, unknown>> {
  if (!exists(paths.python)) return Promise.resolve({ error: 'Finish Patchbay setup before using Cortex Cloud.' })
  return new Promise((resolve) => {
    let done = false
    let out = ''
    const env: NodeJS.ProcessEnv = { ...process.env, PYTHONIOENCODING: 'utf-8' }
    // The account sheet always uses the shared OS-protected session, including
    // when Patchbay inherited old shell-based cloud configuration.
    for (const key of ['QC_CLOUD_PASSWORD', 'QC_CLOUD_EMAIL', 'QC_CLOUD_ACCESS_TOKEN', 'QC_CLOUD_SESSION_FILE']) delete env[key]
    const child = spawn(paths.python, ['-m', 'qc_mcp.cloud_auth', ...args], {
      cwd: paths.repo,
      env,
      windowsHide: true,
      stdio: ['pipe', 'pipe', 'ignore']
    })
    const finish = (result: Record<string, unknown>): void => {
      if (done) return
      done = true
      clearTimeout(timer)
      resolve(result)
    }
    // A native credential-store permission prompt can need user interaction.
    const timer = setTimeout(() => {
      child.kill()
      finish({ error: 'Cortex Cloud timed out. Check for a system credential-store prompt, then try again.' })
    }, 120000)
    child.on('error', () => finish({ error: 'Could not start Cortex Cloud. Run Patchbay setup and try again.' }))
    child.stdin.on('error', () => { /* exit/error below reports a safe, useful message */ })
    child.stdout.setEncoding('utf8')
    child.stdout.on('data', (data: string) => {
      out += data
      if (out.length > (args.includes('--category=presets') ? 2097152 : 262144)) {
        child.kill()
        finish({ error: 'Cortex Cloud returned an unexpected response.' })
      }
    })
    child.on('close', (code) => {
      if (done) return
      try {
        const data: unknown = JSON.parse(out)
        if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('invalid response')
        finish(data as Record<string, unknown>)
      } catch {
        finish({ error: code === 0
          ? 'Cortex Cloud returned an unexpected response.'
          : 'Cortex Cloud is unavailable. Run Patchbay setup to update its backend.' })
      }
    })
    child.stdin.end(input ? JSON.stringify(input) : '')
  })
}
