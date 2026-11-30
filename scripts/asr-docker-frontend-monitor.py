#!/usr/bin/env python3
"""Repair only manifest-pinned frontend assets; run as the web user, never root."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import sys
import time

spec = importlib.util.spec_from_file_location('frontend_lock', Path(__file__).with_name('asr-frontend-lock.py'))
lock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lock)

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

def replace_file(directory_fd, name, data):
    temporary = '.asr-repair-' + secrets.token_hex(12)
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=directory_fd)
        with os.fdopen(fd, 'wb') as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
    finally:
        try: os.unlink(temporary, dir_fd=directory_fd)
        except FileNotFoundError: pass


def reconcile(manifest, authority, live):
    # Read only the independent manifest; never bless live bytes. Verify all
    # source bytes before touching the live tree and again after copying.
    if manifest.is_symlink(): raise ValueError('unsafe manifest')
    expected = json.loads(manifest.read_text(encoding='utf-8'))
    if lock.measure(authority) != expected: raise ValueError('unqualified frontend authority; no repair performed')
    if live.is_symlink(): raise ValueError('unsafe live directory')
    try:
        if lock.measure(live) == expected: return False
    except (OSError, ValueError): pass
    files = expected['files']
    data = {name: (authority / name).read_bytes() for name in files}
    if any(hashlib.sha256(value).hexdigest() != files[name] for name, value in data.items()):
        raise ValueError('authority changed during verification; no repair performed')
    rootfd = os.open(live, DIR_FLAGS)
    try:
        try: os.mkdir('assets', mode=0o755, dir_fd=rootfd)
        except FileExistsError: pass
        assetsfd = os.open('assets', DIR_FLAGS, dir_fd=rootfd)
        try:
            # Restore assets before publishing the HTML pointer. Atomic replace
            # never follows a stale destination symlink or modifies its target.
            for name in sorted(files):
                if name == 'index.html': continue
                if not lock.ASSET.fullmatch(name): raise ValueError('invalid asset name')
                replace_file(assetsfd, Path(name).name, data[name])
            replace_file(rootfd, 'index.html', data['index.html'])
        finally: os.close(assetsfd)
    finally: os.close(rootfd)
    if lock.measure(live) != expected or lock.measure(authority) != expected:
        raise ValueError('frontend repair did not verify')
    return True


def self_test():
    import tempfile
    import shutil
    with tempfile.TemporaryDirectory() as raw:
        base=Path(raw); auth=base/'authority'; (auth/'assets').mkdir(parents=True)
        (auth/'index.html').write_text('<script src="/asr/assets/index-good.js"></script><link href="/asr/assets/index-good.css">')
        (auth/'assets/index-good.js').write_text('valid-js'); (auth/'assets/index-good.css').write_text('valid-css')
        manifest=base/'manifest.json'; manifest.write_text(json.dumps(lock.measure(auth)))
        live=base/'live'; shutil.copytree(auth,live); runtime=live/'bridge-live.json'; runtime.write_text('preserve')
        assert not reconcile(manifest,auth,live)
        (live/'assets/index-good.css').write_text('stale-css'); assert reconcile(manifest,auth,live)
        (live/'assets/index-good.js').unlink(); assert reconcile(manifest,auth,live)
        (live/'index.html').write_text('stale'); assert reconcile(manifest,auth,live)
        outside=base/'outside'; outside.write_text('untouched'); (live/'assets/index-good.css').unlink(); (live/'assets/index-good.css').symlink_to(outside)
        assert reconcile(manifest,auth,live) and outside.read_text()=='untouched'
        (auth/'assets/index-good.css').write_text('bad'); (live/'index.html').write_text('keep')
        try: reconcile(manifest,auth,live)
        except ValueError: pass
        else: raise AssertionError('invalid authority accepted')
        assert (live/'index.html').read_text()=='keep' and runtime.read_text()=='preserve'
        (auth/'assets/index-good.css').write_text('valid-css'); shutil.rmtree(live/'assets'); (live/'assets').symlink_to(base)
        try: reconcile(manifest,auth,live)
        except OSError: pass
        else: raise AssertionError('unsafe live directory accepted')
        assert outside.read_text()=='untouched' and runtime.read_text()=='preserve'
    print('Docker frontend monitor self-test PASS')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--self-test', action='store_true'); parser.add_argument('--once',action='store_true')
    parser.add_argument('--manifest',type=Path,default=Path('/opt/asr-source/frontend-manifest.json'))
    parser.add_argument('--authority',type=Path,default=Path('/opt/asr-ui-dist'))
    parser.add_argument('--live',type=Path,default=Path('/var/www/html/asr'))
    parser.add_argument('--interval',type=int,default=60)
    args=parser.parse_args()
    if args.self_test: self_test(); return 0
    if os.geteuid()==0: parser.error('monitor must not run as root')
    if args.interval < 5: parser.error('interval must be at least five seconds')
    previous=None
    while True:
        try:
            repaired=reconcile(args.manifest,args.authority,args.live)
            message='Frontend integrity repaired and verified' if repaired else 'Frontend integrity monitor PASS'
            result=0
        except (OSError,ValueError,UnicodeError) as exc:
            message=f'Frontend integrity monitor FAIL: {exc}'; result=1
        if message!=previous or args.once:
            print(message,flush=True); previous=message
        if args.once: return result
        time.sleep(args.interval)

if __name__=='__main__': sys.exit(main())
