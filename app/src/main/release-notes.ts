import { releases, type Release } from '../shared/releases.js'
import { newer } from './update-rules.js'

/** Older installs without a marker get just the current release. */
export function unseenReleases(current: string, seen?: string): Release[] {
  if (!releases.some(r => r.version === current)) return []
  if (typeof seen !== 'string' || !/^\d+\.\d+\.\d+$/.test(seen)) {
    return releases.filter(r => r.version === current)
  }
  return releases.filter(r => newer(r.version, seen) && !newer(r.version, current))
}
