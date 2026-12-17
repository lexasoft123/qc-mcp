import { deepEqual, ok } from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { unseenReleases } from '../src/main/release-notes.ts'
import { releases } from '../src/shared/releases.ts'
import { newer } from '../src/main/update-rules.ts'
import { en } from '../src/shared/i18n/en.ts'
import { zhCN } from '../src/shared/i18n/zh-CN.ts'

test('stable releases include in-app highlights and GitHub release notes', () => {
  const { version } = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
  if (version.includes('-')) return
  ok(releases.some(r => r.version === version), `Add v${version} to app/src/shared/releases.ts before tagging`)
  const file = new URL(`../../docs/release-notes/v${version}.md`, import.meta.url)
  const [title, ...body] = readFileSync(file, 'utf8').split(/\r?\n/)
  ok(title.trim() && body.join('').trim(), `Write a title and body in ${file.pathname}`)
})

test('highlights are localized and releases are newest first', () => {
  releases.forEach((r, i) => {
    ok(r.highlights.length, `Add highlights for v${r.version}`)
    if (i) ok(newer(releases[i - 1].version, r.version))
    for (const id of r.highlights) {
      for (const [locale, dict] of Object.entries({ en, 'zh-CN': zhCN })) {
        ok(dict[`notes.${id}`]?.trim() && dict[`notes.${id}.body`]?.trim(),
          `Add a ${locale} title and description for notes.${id}`)
      }
    }
  })
})

test('upgrades show skipped releases, stopping at the installed version', () => {
  const versions = (seen?: string) => unseenReleases('0.3.1', seen).map(r => r.version)
  deepEqual(versions(), ['0.3.1'])
  deepEqual(versions('invalid'), ['0.3.1'])
  deepEqual(versions('0.1.4'), ['0.3.1', '0.3.0', '0.2.0'])
  deepEqual(versions('0.3.1'), [])
  deepEqual(versions('0.4.0'), [])
  deepEqual(unseenReleases('0.4.0-rc1', '0.3.0'), [])
})
