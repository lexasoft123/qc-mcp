import { readFileSync, writeFileSync } from 'node:fs'
import type { BrowserWindow, Size } from 'electron'

export function windowSize(file: string, area: Size, scale: number) {
  const minWidth = 720, minHeight = 520
  let width = Math.round(980 * scale), height = Math.round(716 * scale)
  try {
    const saved = JSON.parse(readFileSync(file, 'utf8'))
    if (Number.isSafeInteger(saved?.width) && saved.width > 0 &&
        Number.isSafeInteger(saved.height) && saved.height > 0) {
      width = saved.width
      height = saved.height
    }
  } catch { /* first launch or damaged size file */ }
  return {
    minWidth, minHeight,
    width: Math.max(minWidth, Math.min(width, area.width)),
    height: Math.max(minHeight, Math.min(height, area.height))
  }
}

export function saveWindowSize(file: string, win: Pick<BrowserWindow, 'getNormalBounds'>): void {
  // Keep the user's resizable size even when closing from full screen or maximized.
  const { width, height } = win.getNormalBounds()
  try { writeFileSync(file, JSON.stringify({ width, height })) } catch { /* read-only home */ }
}
