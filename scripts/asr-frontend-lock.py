#!/usr/bin/env python3
"""Verify the exact qualified frontend bytes, independent of live/reapply copies."""
import argparse
import hashlib
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

NAME = 'asr-frontend-manifest.json'
ASSET = re.compile(r'(?:/asr/|\./)?(assets/[A-Za-z0-9_-]+\.(?:js|css))\Z')

class References(HTMLParser):
    def __init__(self):
        super().__init__()
        self.assets = set()
    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key not in ('src', 'href') or not value:
                continue
            match = ASSET.fullmatch(value)
            if match:
                self.assets.add(match[1])
            elif 'assets/' in value and value.split('?')[0].endswith(('.js', '.css')):
                raise ValueError('unexpected frontend asset URL')

def digest(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError(f'missing/unsafe file: {path}')
    return hashlib.sha256(path.read_bytes()).hexdigest()

def measure(root):
    parser = References()
    index = root / 'index.html'
    index_hash = digest(index)
    parser.feed(index.read_text(encoding='utf-8'))
    if not any(x.endswith('.js') for x in parser.assets) or not any(x.endswith('.css') for x in parser.assets):
        raise ValueError('index missing JS or CSS bundle')
    if (root / 'assets').is_symlink():
        raise ValueError('unsafe assets directory')
    return {'schema': 1, 'files': {'index.html': index_hash, **{name: digest(root / name) for name in sorted(parser.assets)}}}

def verify(manifest, roots):
    if manifest.is_symlink():
        raise ValueError('unsafe manifest')
    expected = json.loads(manifest.read_text(encoding='utf-8'))
    for root in roots:
        if measure(root) != expected:
            raise ValueError(f'frontend differs from qualified manifest: {root}')
        print(f'Frontend integrity PASS: {root}')

def self_test():
    import tempfile
    import shutil
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory) / 'qualified'; (root / 'assets').mkdir(parents=True)
        (root / 'index.html').write_text('<script src="/asr/assets/index-good.js"></script><link href="/asr/assets/index-good.css" rel="stylesheet">')
        (root / 'assets/index-good.js').write_text('abc')
        (root / 'assets/index-good.css').write_text('xyz')
        manifest = Path(directory) / NAME
        manifest.write_text(json.dumps(measure(root)))
        live = Path(directory) / 'live'; shutil.copytree(root, live)
        verify(manifest, [root, live])
        def rejected():
            try: verify(manifest, [root, live])
            except (OSError, ValueError): return
            raise AssertionError('unqualified frontend accepted')
        (live / 'assets/index-good.css').write_text('zyx'); rejected()
        (root / 'assets/index-good.css').write_text('zyx'); rejected() # identical stale copies are not proof
        (root / 'assets/index-good.css').write_text('xyz'); (live / 'assets/index-good.css').write_text('xyz')
        (live / 'index.html').write_text((root / 'index.html').read_text().replace('index-good.css','index-old.css'))
        (live / 'assets/index-old.css').write_text('xyz'); rejected()
        shutil.copyfile(root / 'index.html', live / 'index.html'); (live / 'assets/index-good.js').unlink(); rejected()
        (live / 'assets/index-good.js').symlink_to(root / 'assets/index-good.js'); rejected()
    print('Frontend lock negative tests PASS')

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='command', required=True)
    create = subs.add_parser('generate'); create.add_argument('root', type=Path); create.add_argument('manifest', type=Path)
    check = subs.add_parser('verify'); check.add_argument('manifest', type=Path); check.add_argument('roots', type=Path, nargs='+')
    subs.add_parser('self-test')
    args = parser.parse_args()
    try:
        if args.command == 'generate':
            if args.manifest.exists() or args.manifest.is_symlink(): raise ValueError('refusing to overwrite approved manifest')
            with args.manifest.open('x', encoding='utf-8') as handle:
                json.dump(measure(args.root), handle, indent=2, sort_keys=True); handle.write('\n')
        elif args.command == 'verify': verify(args.manifest, args.roots)
        else: self_test()
    except (OSError, ValueError, UnicodeError) as exc:
        print(f'Frontend integrity FAIL: {exc}', file=sys.stderr); return 1
    return 0

if __name__ == '__main__': sys.exit(main())
