#!/usr/bin/env node
import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { parseReleaseChanges, parseReleaseCategories, parseReleaseUpgradeNotes, resolveOfferedNotes } from '../src/lib/releaseNotes.js'

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8')
const pkg = JSON.parse(read('../package.json'))
const config = read('../src/config/whatsNew.ts')
const css = read('../src/styles/asr/06-compact-controls-and-talkers.css')
const markdown = read(`../release-notes/v${pkg.version}.md`)

// The notes shown to users must come from the authoritative notes for this exact build.
assert.ok(config.includes(`version: '${pkg.version}'`), 'Update popup version does not match the package')
assert.ok(config.includes(`v${pkg.version}.md?raw`), 'Update popup is not tied to this release file')
assert.ok(config.includes('parseReleaseCategories(releaseNotes)'), 'Full release list is not used')
assert.ok(!config.includes('items: ['), 'Manually maintained highlights must not replace release notes')
const categories = parseReleaseCategories(markdown)
const realChanges = categories.flatMap((category) => category.items)
assert.deepEqual(realChanges, parseReleaseChanges(markdown), 'Every shipped change must be included in its category')
// Owner requested cumulative Beta 8.8.1 notes: preserve every original
// Beta 8.8 entry in its original category and add the one shipped hotfix.
if (pkg.version === '1.0.0-beta.8.8.1') {
  const beta88 = parseReleaseCategories(read('../release-notes/v1.0.0-beta.8.8.md'))
  assert.deepEqual(categories.map(c => c.title), beta88.map(c => c.title))
  const fix = 'Docker Updater Reliability — Preserve the configured update mode when saving Settings, preventing the browser updater from disappearing.'
  for (const [index, category] of beta88.entries()) {
    const expected = category.title === 'General Improvements' ? [fix, ...category.items] : category.items
    assert.deepEqual(categories[index].items, expected)
  }
  for (const advisory of parseReleaseUpgradeNotes(read('../release-notes/v1.0.0-beta.8.8.md'))) {
    assert.ok(parseReleaseUpgradeNotes(markdown).includes(advisory))
  }
  assert.ok(parseReleaseUpgradeNotes(markdown).some(item => /updater is not installed/.test(item)))
} else if (pkg.version === '1.0.0-beta.8.8.2') {
  const previous = parseReleaseCategories(read('../release-notes/v1.0.0-beta.8.8.1.md'))
  assert.deepEqual(categories.map(c => c.title), previous.map(c => c.title))
  const fix = 'What’s New — Display the complete cumulative list of fixes and improvements in the ASR updater.'
  for (const [index, category] of previous.entries()) {
    const expected = category.title === 'General Improvements' ? [fix, ...category.items] : category.items
    assert.deepEqual(categories[index].items, expected)
  }
  assert.deepEqual(parseReleaseUpgradeNotes(markdown), parseReleaseUpgradeNotes(read('../release-notes/v1.0.0-beta.8.8.1.md')))
  assert.equal(realChanges.length, 32)
} else if (pkg.version === '1.0.0-rc.1.1') {
  // Owner ruling 2026-12-27: list only this release's changes, never RC.1's again.
  const rc1 = read('../release-notes/v1.0.0-rc.1.md')
  const earlier = [...parseReleaseChanges(rc1), ...parseReleaseUpgradeNotes(rc1)].map(item => item.replace(/ \(RC\.1\)/, ''))
  assert.ok(realChanges.length > 0 && realChanges.every(item => item.includes(' (RC.1.1) — ')), 'Every change must be new in RC.1.1')
  for (const item of [...realChanges, ...parseReleaseUpgradeNotes(markdown)]) {
    if (/^(Back up your configuration|This release has not been tested on Raspberry Pi 3B)/.test(item)) continue
    assert.ok(!earlier.includes(item.replace(' (RC.1.1)', '')), 'Repeated from RC.1: ' + item)
  }
} else {
  assert.ok(categories.length >= 3, 'Changes must be grouped by feature area')
}
// Standing cumulative point-release gate for Beta 8.9 onward. Every
// prior file in the same series is authoritative, including narrow hotfixes.
const series = pkg.version.match(/^(1\.0\.0-beta\.(\d+)\.(\d+))\.(\d+(?:\.\d+)*)$/)
if (series && (Number(series[2]) > 8 || (Number(series[2]) === 8 && Number(series[3]) >= 9))) {
  const currentPoint = series[4].split('.').map(Number)
  const compare = (a,b) => {
    for (let i=0; i<Math.max(a.length,b.length); i++) {
      const diff = (a[i] ?? -1) - (b[i] ?? -1)
      if (diff) return diff
    }
    return 0
  }
  const prefix = 'v' + series[1]
  const files = readdirSync(new URL('../release-notes/',import.meta.url))
    .filter(name => name === prefix+'.md' || (name.startsWith(prefix+'.') && /^\d+(?:\.\d+)*\.md$/.test(name.slice(prefix.length+1))))
    .map(name => ({name,point:name===prefix+'.md'?[]:name.slice(prefix.length+1,-3).split('.').map(Number)}))
    .filter(row => compare(row.point,currentPoint)<0)
    .sort((a,b)=>compare(a.point,b.point))
  // Owner ruling 2026-12-19: from Beta 8.9.8 on, What's New carries only
  // changes from Beta 8.9.7 onward instead of the whole Beta 8.9 series.
  const sinceRuling = series[1] === '1.0.0-beta.8.9' && compare(currentPoint,[8]) >= 0
  if (sinceRuling) {
    for (let i = files.length - 1; i >= 0; i--) if (compare(files[i].point,[7]) < 0) files.splice(i,1)
    assert.ok(files.some(row=>compare(row.point,[7])===0),'Missing Beta 8.9.7 release notes')
  } else assert.ok(files.some(row=>row.point.length===0),'Missing base release notes')
  // A "Coming Soon" section announces upcoming work; it is not a shipped change.
  const shipped = list => list.filter(c => !/^Coming Soon\b/i.test(c.title))
  const originLabel = / \(Beta (\d+\.\d+(?:\.\d+)*)\)$/
  const withoutVersion = item => item.replace(originLabel, '')
  const labelVersion = pkg.version.replace('1.0.0-beta.','')
  const requireVersionLabels = sinceRuling || ['8.9.3','8.9.4','8.9.5','8.9.6','8.9.7'].includes(labelVersion)
  const firstPublished = new Map()
  for (const row of files) {
    const recent = item => compare((item.match(originLabel)?.[1] ?? row.name.slice('v1.0.0-beta.'.length, -3)).split('.').slice(2).map(Number),[7]) >= 0
    const prior = shipped(parseReleaseCategories(read('../release-notes/'+row.name)))
      .map(c => sinceRuling ? {...c, items: c.items.filter(recent)} : c).filter(c => c.items.length)
    for (const category of prior) {
      const current = categories.find(c=>c.title===category.title)
      assert.ok(current,'Missing cumulative category: '+category.title)
      let index=-1
      for (const item of category.items) {
        const original = withoutVersion(item)
        const key = category.title + '\n' + original
        const introduced = item.match(originLabel)?.[1] ?? row.name.slice('v1.0.0-beta.'.length, -3)
        if (!firstPublished.has(key)) firstPublished.set(key, introduced)
        const next=current.items.findIndex((entry, i) => i > index && withoutVersion(entry) === original)
        if (requireVersionLabels && next >= 0) assert.equal(current.items[next].match(originLabel)?.[1], firstPublished.get(key), 'Incorrect original version: '+original)
        assert.ok(next>index,'Missing or reordered cumulative change: '+item)
        index=next
      }
    }
    assert.deepEqual(categories.map(c=>c.title).filter(t=>prior.some(c=>c.title===t)),prior.map(c=>c.title))
  }
  assert.equal(new Set(realChanges.map(withoutVersion)).size,realChanges.length,'Duplicate cumulative change')
  if (requireVersionLabels) {
    const newIn892 = new Set(['Broadcastify Health','IAX Client Disconnect Safety','Health Check Rollback'])
    for (const category of shipped(categories)) for (const item of category.items) {
      const original = withoutVersion(item)
      const key = category.title + '\n' + original
      const expected = firstPublished.get(key) ?? (newIn892.has(original.split(' — ')[0]) ? '8.9.2' : labelVersion)
      assert.equal(item.match(originLabel)?.[1], expected, 'Missing or incorrect version attribution: '+original)
    }
    const shippedChanges = shipped(categories).flatMap(c => c.items)
    assert.equal(new Set(shippedChanges.map(item => item.match(originLabel)?.[1])).size, sinceRuling ? files.length + 1 : ({'8.9.3':4,'8.9.4':5,'8.9.5':6,'8.9.6':7,'8.9.7':8})[labelVersion])
    if (sinceRuling) assert.ok(shippedChanges.every(item => compare((item.match(originLabel)?.[1] ?? '').split('.').slice(2).map(Number),[7]) >= 0), 'What\u2019s New lists a change older than Beta 8.9.7')
    assert.ok(config.includes((sinceRuling ? 'Beta 8.9.7' : 'Beta 8.9') + ' through Beta '+labelVersion))
  }
}
assert.ok(parseReleaseCategories(read('../release-notes/v1.0.0-beta.8.8.md')).length >= 3)
// Preserve the exact Beta 8.7 regression requirements without falsely repeating old features in a maintenance release.
const beta87 = parseReleaseCategories(read('../release-notes/v1.0.0-beta.8.7.md'))
assert.ok(beta87.length >= 4 && beta87.some(c => /AllStar/.test(c.title)) && beta87.some(c => /Talker/.test(c.title)))
const beta87Changes = beta87.flatMap(c => c.items)
assert.ok(beta87Changes.some(item => /bubble chart/i.test(item)))
assert.ok(beta87Changes.some(item => /M17 talker cards/i.test(item)))
assert.ok(beta87Changes.length >= 15, 'Incomplete Beta 8.7 change list')
if (pkg.version === '1.0.0-beta.8.7.1') {
  for (const required of [/1999/, /manual disconnect/i, /Global Ban/i, /M17.*qualification/i, /Zello.*connected.client/i, /What.s New/i]) {
    assert.ok(realChanges.some(item => required.test(item)), `Maintenance change missing: ${required}`)
  }
  assert.deepEqual(categories.map(c => c.title), ['Bridges', 'AllStar', 'General'])
  assert.ok(realChanges.length >= 15, 'Incomplete maintenance change list')
}

// Owner-approved standing ordering, beginning with Beta 8.8; omit empty categories.
if (pkg.version === '1.0.0-beta.8.8' || !/^1\.0\.0-beta\.(?:[1-7](?:\.|$)|8\.[0-7](?:\.|$))/.test(pkg.version)) {
  const order = ['Features', 'General Improvements', 'Dashboard & Appearance', 'AllStar', 'Bridge Features', 'Bridge Improvements']
  const titles = categories.map(c => c.title)
  const present = titles.filter(t => order.includes(t))
  assert.deepEqual(present, order.filter(t => titles.includes(t)), 'Public release category order changed')
  assert.equal(new Set(titles).size, titles.length, 'Duplicate release category')
  assert.deepEqual(titles.slice(0, present.length), present, 'Additional categories must follow the standard categories')
  assert.ok(!/ASRPlus/i.test(markdown), 'Private experimental companion must not appear in public release notes')
}
assert.deepEqual(parseReleaseUpgradeNotes('## Changes — Features\n- Shipped feature\n## Upgrade Notes\n- Keep backups.\n  Verify operation.\n## Installation\n- Not advice.'), ['Keep backups. Verify operation.'])
assert.deepEqual(parseReleaseUpgradeNotes('## Changes — General\n- Fix.'), [])
assert.ok(config.includes('parseReleaseUpgradeNotes(releaseNotes)'), 'Upgrade notes must use the authoritative release file')

// Verify short and long lists, continuation lines, nested bullets, and excluded sections.
assert.deepEqual(parseReleaseChanges('## Changes\n- One fix.\n## Known limitations\n- Not shipped.'), ['One fix.'])
const longList = Array.from({ length: 40 }, (_, index) => `- Change ${index + 1} explained plainly.`).join('\n')
const long = `# Update\n## Changes since last release\n${longList}\n- Another improvement\n  with a wrapped description.\n  - A nested fix.\n1. Final numbered fix.\n## Known limitations\n- Not a released feature.\n## Installation\n- Not a fix.\n`
const items = parseReleaseChanges(long)
assert.equal(items.length, 43, 'Long updates must contain every item, including the last')
assert.equal(items.at(-1), 'Final numbered fix.')
assert.equal(items.at(-3), 'Another improvement with a wrapped description.')
assert.ok(!items.includes('Not a released feature.'))
assert.throws(() => parseReleaseChanges('## Known limitations\n- No shipped changes'), /complete bulleted Changes/)

// #480: future release notes are bound to the live package identity, not the installed build.
const offer = {version:'1.0.0-beta.99',sha256:'a'.repeat(64)}
const futureMarkdown = '# Future fixture\n## Changes — Features\n- Future first change\n## Changes — General Improvements\n' + longList + '\n## Upgrade Notes\n- Keep a backup.\n## Installation / update\n- Use the verified installer.'
const future = {ok:true,installedVersion:pkg.version,availableVersion:offer.version,updateAvailable:true,offer,releaseNotes:{...offer,markdown:futureMarkdown}}
const offered = resolveOfferedNotes(future)
assert.deepEqual(offered.categories.map(c=>c.title),['Features','General Improvements'])
assert.equal(offered.categories.flatMap(c=>c.items).length,41)
assert.deepEqual(offered.upgradeNotes,['Keep a backup.'])
assert.equal(offered.markdown,futureMarkdown)
for(const bad of [{...future,updateAvailable:false},{...future,availableVersion:pkg.version},{...future,releaseNotes:null},{...future,releaseNotes:{...future.releaseNotes,sha256:'b'.repeat(64)}},{...future,releaseNotes:{...future.releaseNotes,version:pkg.version}},{...future,releaseNotes:{...future.releaseNotes,markdown:'## Changes\n- Not categorized.'}},{...future,releaseNotes:{...future.releaseNotes,markdown:'## Changes — Features\n- One\n## Changes\n- Unaccounted change'}}]) assert.equal(resolveOfferedNotes(bad),null)

// A bounded notes scroller keeps the close button and footer outside the scrolling area.
assert.match(css, /\.asr-update-dialog--whats-new\s*\{[^}]*height:[^;]+;/s)
assert.match(css, /\.asr-update-dialog--whats-new \.asr-whats-new\s*\{[^}]*overflow-y:\s*scroll;/s)
assert.match(css, /\.asr-update-dialog--whats-new > footer\s*\{[^}]*flex:\s*0 0 auto;/s)
assert.match(css, /\.asr-whats-new::-webkit-scrollbar\s*\{[^}]*width:\s*12px;/s)

console.log(`ASR release notes self-test passed (${realChanges.length} documented changes; 43-item long-list regression)`)
