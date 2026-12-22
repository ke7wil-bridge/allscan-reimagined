import releaseNotes from '../../release-notes/v1.0.0-rc.1.md?raw'
import { parseReleaseCategories, parseReleaseUpgradeNotes } from '../lib/releaseNotes'

// Read the authoritative notes included in this exact installed release.
// Never maintain a second, shorter or out-of-date highlights array here.
export const ASR_WHATS_NEW = {
  version: '1.0.0-rc.1',
  label: 'RC.1',
  summary: 'Changes from Beta 8.9.7 through RC.1. Each entry identifies the version that introduced it:',
  categories: parseReleaseCategories(releaseNotes),
  upgradeNotes: parseReleaseUpgradeNotes(releaseNotes),
}
