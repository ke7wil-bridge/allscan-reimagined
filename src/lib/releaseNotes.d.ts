export declare function parseReleaseChanges(markdown: string): string[]
export declare function parseReleaseCategories(markdown: string): Array<{ title: string; items: string[] }>
export declare function parseReleaseUpgradeNotes(markdown: string): string[]

export declare function resolveOfferedNotes(check: import('./allscanLive').UpdateCheck | null): {
  version: string; label: string; summary: string; categories: Array<{ title: string; items: string[] }>; upgradeNotes: string[]; markdown: string; offer: import('./allscanLive').UpdateOffer
} | null
