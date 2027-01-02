export async function resolve(specifier, context, next) {
  try {
    return await next(specifier, context)
  } catch (err) {
    if (err?.code !== 'ERR_MODULE_NOT_FOUND' || !specifier.endsWith('.js')) throw err
    return next(specifier.slice(0, -3) + '.ts', context)
  }
}

// Match Vite's text imports for the device schema.
export async function load(url, context, next) {
  if (!url.endsWith('.proto?raw')) return next(url, context)
  const { readFileSync } = await import('node:fs')
  const text = readFileSync(new URL(url), 'utf8')
  return { format: 'module', shortCircuit: true, source: 'export default ' + JSON.stringify(text) }
}
