type FavoriteBackup = { path: string; exists: boolean; symlink: boolean; bytes: number | null; recoverable?: boolean }

export function canPreviewFavoriteBackup(file: FavoriteBackup): boolean {
  const name = file.path.split('/').pop() || ''
  const versioned = /^(?:\/var\/www\/html|\/srv\/http)\/allscan\.bak\.v?[0-9]+(?:\.[0-9]+){1,3}\/favorites(?:-Sample)?\.ini$/.test(file.path)
  const recognized = versioned || /^favorites[\w.\-[\]]*\.ini(?:\.bak|\.asr-backup-[\w-]+)$|^favorites[\w.-]*before[\w.-]*\.ini$/i.test(name)
  // The privileged helper reads approved backups; Apache need not read their contents.
  return file.recoverable !== false && file.exists && !file.symlink && file.bytes !== null && (file.bytes > 0 || file.recoverable === true) && file.bytes <= 2 * 1024 * 1024 && recognized
}
