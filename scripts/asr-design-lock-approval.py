#!/usr/bin/env python3
"""Require a head-specific repository-owner approval when locked criteria change."""
import json
import sys
from pathlib import Path

PROTECTED = frozenset({
    'docs/qualification/asr-regression-design-lock.md',
    'scripts/asr-mobile-layout-browser-self-test.mjs',
    'scripts/asr-bridge-ui-regression-self-test.py',
    'scripts/asr-bridge-dashboard-self-test.mjs',
    'scripts/asr-bridge-recent-activity-self-test.mjs',
    'scripts/asr-bridge-stale-status-self-test.py',
    'scripts/asr-talker-identity-self-test.php',
    'scripts/asr-container-provisioning-self-test.py',
    'scripts/asr-fixed-bridge-recovery.py',
    'scripts/asr-frontend-lock.py',
    'scripts/asr-design-lock-approval.py',
    '.github/workflows/release-gate.yml',
    'build-release.sh',
    'scripts/asr-ci-shards-self-test.py',
    'scripts/asr-ci-timing.sh',
    'scripts/asr-beta8-bridge-regression-self-test.sh',
    'scripts/asrplus-security-regression-self-test.sh',
    'scripts/asr-384-responsive-connections-browser-self-test.mjs',
    # Every test file must run; weakening this or adding manual-only
    # exemptions needs the same owner approval.
    'scripts/asr-test-inventory-self-test.py',
    'docs/qualification/manual-tests.txt',
})

def approved(files, comments, owner, head):
    changed = {f['filename'] for f in files} | {f.get('previous_filename', '') for f in files}
    if not (changed & PROTECTED or any(x.startswith('docs/qualification/') and 'lock' in x for x in changed)):
        return True
    return any(c.get('user', {}).get('login', '').lower() == owner.lower()
               and c.get('author_association') == 'OWNER'
               and c.get('body', '').strip() == 'approve-design-lock ' + head for c in comments)

def self_test():
    files = [{'filename':'scripts/asr-mobile-layout-browser-self-test.mjs'}]
    head = 'a'*40
    comment = {'user':{'login':'owner'}, 'author_association':'OWNER', 'body':'approve-design-lock '+head}
    assert approved([{'filename':'src/App.tsx'}], [], 'owner', head)
    assert not approved(files, [], 'owner', head)
    assert not approved(files, [comment], 'owner', 'b'*40)
    assert not approved(files, [dict(comment, user={'login':'other'})], 'owner', head)
    assert approved(files, [comment], 'owner', head)
    assert not approved([{'filename':'new.mjs','previous_filename':files[0]['filename']}], [], 'owner', head)
    print('Design lock approval self-test PASS')

if __name__ == '__main__':
    if sys.argv[1:] == ['--self-test']:
        self_test()
    else:
        files, comments, owner, head = sys.argv[1:]
        def flatten(path):
            return [row for page in json.loads(Path(path).read_text()) for row in page]
        if not approved(flatten(files), flatten(comments), owner, head):
            sys.exit('Locked regression criteria changed. Repository owner must explicitly approve this exact PR head; see design lock document.')
        print('Design lock approval PASS')
