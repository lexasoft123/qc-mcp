import { execFileSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { defineConfig } from 'electron-vite'
import react from '@vitejs/plugin-react'

// Ship offline previews even when the end user hasn't run Setup yet.
const win = process.platform === 'win32'
const local = resolve(__dirname, '../.venv', win ? 'Scripts/python.exe' : 'bin/python')
const python = existsSync(local) ? local : win ? 'python' : 'python3'
execFileSync(python, [resolve(__dirname, 'scripts/render-riffs.py')], { stdio: 'inherit' })

export default defineConfig({
  main: {},
  preload: {},
  renderer: {
    root: resolve(__dirname, 'src/renderer'),
    resolve: { alias: { '@shared': resolve(__dirname, 'src/shared') } },
    build: { rolldownOptions: { input: resolve(__dirname, 'src/renderer/index.html') } },
    plugins: [react()]
  }
})
