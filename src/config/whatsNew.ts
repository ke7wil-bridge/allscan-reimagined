import releaseNotes from '../../release-notes/v1.0.0-beta.8.9.6.1.md?raw'
import { parseReleaseCategories, parseReleaseUpgradeNotes } from '../lib/releaseNotes'

// Read the authoritative notes included in this exact installed release.
// Never maintain a second, shorter or out-of-date highlights array here.
export const ASR_WHATS_NEW = {
  version: '1.0.0-beta.8.9.6.1',
  label: 'Beta 8.9.6.1',
  summary: 'Complete changes from Beta 8.9 through Beta 8.9.6.1. Each entry identifies the version that introduced it:',
  categories: parseReleaseCategories(releaseNotes),
  upgradeNotes: parseReleaseUpgradeNotes(releaseNotes),
}
