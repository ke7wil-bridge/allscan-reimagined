import releaseNotes from '../../release-notes/v1.0.0-rc.1.1.md?raw'
import { parseReleaseCategories, parseReleaseUpgradeNotes } from '../lib/releaseNotes'

// Read the authoritative notes included in this exact installed release.
// Never maintain a second, shorter or out-of-date highlights array here.
export const ASR_WHATS_NEW = {
  version: '1.0.0-rc.1.1',
  label: 'RC.1.1',
  summary: 'What is new in RC.1.1:',
  categories: parseReleaseCategories(releaseNotes),
  upgradeNotes: parseReleaseUpgradeNotes(releaseNotes),
}
