'use strict';
// Shared by the settings-copy and full-backup forms: the SMB and NFS share fields.
// prefix is 'd' (settings copies) or 'f' (full backups). The password is write-only.
window.asrplusShareFields = prefix => {
  const field = name => document.getElementById(`${prefix}-${name}`);
  return {
    fill(place) {
      const smb = place.type === 'smb';
      const nfs = place.type === 'nfs';
      field('shost').value = smb ? (place.host || '') : '';
      field('sshare').value = place.share || '';
      field('spath').value = smb ? (place.path || '') : '';
      field('suser').value = smb ? (place.user || '') : '';
      field('spass').value = '';
      field('spass').placeholder = place.passwordSaved ? 'Saved; leave blank to keep' : '';
      field('sdomain').value = place.domain || '';
      field('sver').value = place.smbVersion || '3.0';
      field('nhost').value = nfs ? (place.host || '') : '';
      field('nexport').value = place.export || '';
      field('npath').value = nfs ? (place.path || '') : '';
    },
    read(kind) {
      const text = name => field(name).value.trim();
      if (kind === 'smb') {
        return {host: text('shost'), share: text('sshare'), path: text('spath'), user: text('suser'),
          password: field('spass').value, domain: text('sdomain'), smbVersion: field('sver').value};
      }
      return {host: text('nhost'), export: text('nexport'), path: text('npath')};
    },
  };
};
