/**
 * Extract the complete user-visible change list from the installed release's
 * authoritative Markdown notes. Other sections (known issues, install steps)
 * are not changes and must not appear as shipped improvements.
 * @param {string} markdown
 * @returns {string[]}
 */
export function parseReleaseChanges(markdown) {
  const items = []
  let inChanges = false
  let sections = 0

  for (const line of markdown.replace(/\r\n?/g, '\n').split('\n')) {
    const heading = /^##\s+(.+?)\s*$/.exec(line)
    if (heading) {
      inChanges = /^(?:changes|fixes|improvements|enhancements|features|updates|what[’']s (?:new|included))\b/i.test(heading[1])
      if (inChanges) sections += 1
      continue
    }
    if (!inChanges) continue
    // Include nested and numbered release bullets too; none may be discarded.
    const item = /^\s*(?:[-*+]|\d+[.)])\s+(.+?)\s*$/.exec(line)
    if (item) {
      items.push(item[1])
    } else if (/^\s{2,}\S/.test(line) && items.length) {
      // Keep wrapped notes instead of silently dropping their second line.
      items[items.length - 1] += ` ${line.trim()}`
    }
  }

  if (!sections || !items.length) {
    throw new Error('Release notes must include a complete bulleted Changes section.')
  }
  return items
}

/** Group all shipped changes by their release-note section. */
export function parseReleaseCategories(markdown) {
  const categories = []
  let current = null
  for (const line of markdown.replace(/\r\n?/g, '\n').split('\n')) {
    const heading = /^##\s+Changes\s*[—–:-]\s*(.+?)\s*$/.exec(line)
    if (heading) {
      current = { title: heading[1], items: [] }
      categories.push(current)
      continue
    }
    if (/^##\s+/.test(line)) { current = null; continue }
    if (!current) continue
    const bullet = /^\s*(?:[-*+]|\d+[.)])\s+(.+?)\s*$/.exec(line)
    if (bullet) current.items.push(bullet[1])
    else if (/^\s{2,}\S/.test(line) && current.items.length) current.items[current.items.length - 1] += ` ${line.trim()}`
  }
  if (!categories.length || categories.some(c => !c.items.length)) throw new Error('Release notes require populated Changes categories.')
  return categories
}

/** Return installation advice separately from the shipped change count. */
export function parseReleaseUpgradeNotes(markdown) {
  const items = []
  let active = false
  for (const line of markdown.replace(/\r\n?/g, '\n').split('\n')) {
    const heading = /^##\s+(.+?)\s*$/.exec(line)
    if (heading) { active = /^upgrade notes$/i.test(heading[1]); continue }
    if (!active) continue
    const bullet = /^\s*(?:[-*+]|\d+[.)])\s+(.+?)\s*$/.exec(line)
    if (bullet) items.push(bullet[1])
    else if (/^\s{2,}\S/.test(line) && items.length) items[items.length - 1] += ` ${line.trim()}`
  }
  return items
}

/** The live check, not the installed build or cached banner, identifies the offer.
 * Reject mismatched package identity and unparseable/incomplete changes.
 * All Markdown is rendered as text, never executable HTML.
 */
export function resolveOfferedNotes(check) {
  const offer = check?.offer, notes = check?.releaseNotes
  if (!check?.updateAvailable || !offer || !notes || offer.version !== check.availableVersion ||
      typeof offer.version !== 'string' || !/^[0-9]+\.[0-9]+\.[0-9]+(?:-(?:alpha|beta|rc)\.[0-9]+(?:\.[0-9]+)*)?$/.test(offer.version) ||
      !/^[a-f0-9]{64}$/.test(offer.sha256) || notes.version !== offer.version || notes.sha256 !== offer.sha256 ||
      typeof notes.markdown !== 'string' || !notes.markdown.trim() || notes.markdown.length > 65536) return null
  try {
    const categories = parseReleaseCategories(notes.markdown)
    const complete = parseReleaseChanges(notes.markdown)
    if (JSON.stringify(categories.flatMap(c => c.items)) !== JSON.stringify(complete)) return null
    return {version: offer.version, label: 'ASR ' + offer.version, summary: complete.every(item => / \(Beta \d+\.\d+(?:\.\d+)*\)$/.test(item)) ? 'Complete changes in the offered update, with the version that introduced each change:' : 'Complete changes in the offered update:',
      categories, upgradeNotes: parseReleaseUpgradeNotes(notes.markdown), markdown: notes.markdown, offer: {version: offer.version, sha256: offer.sha256}}
  } catch { return null }
}
