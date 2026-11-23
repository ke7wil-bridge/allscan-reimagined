#!/usr/bin/env python3
"""Non-destructive VM teardown regression checks with mocked hypervisor commands."""
from pathlib import Path
import os
import subprocess
import tempfile

script = Path(__file__).with_name('asr-vm-cycle.sh')
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    bin_dir = root / 'bin'
    bin_dir.mkdir()
    disk = root / 'asr-qa-disposable.qcow2'
    disk.write_bytes(b'keep')
    log = root / 'calls'
    virsh = bin_dir / 'virsh'
    virsh.write_text('''#!/bin/sh
printf '%s\\n' "$*" >> "$MOCK_CALLS"
case "$*" in
  *dominfo*) exit 0 ;;
  *domblklist*) printf 'Type Device Target Source\\nfile disk vda %s\\n' "$MOCK_ATTACHED"; [ -z "$MOCK_EXTRA" ] || printf 'file disk vdb %s\\n' "$MOCK_EXTRA"; exit 0 ;;
  *) echo 'Unexpected mutation' >&2; exit 44 ;;
esac
''')
    virsh.chmod(0o755)
    for name in ('qemu-img', 'virt-install'):
        path = bin_dir / name
        path.write_text('#!/bin/sh\nexit 0\n')
        path.chmod(0o755)
    env = dict(os.environ, PATH=f'{bin_dir}:{os.environ["PATH"]}',
               ASR_QA_DIR=str(root), MOCK_CALLS=str(log), MOCK_ATTACHED=str(root / 'wrong.qcow2'), MOCK_EXTRA='')
    for wrong in (str(root / 'wrong.qcow2'), str(disk) + '.backup'):
        env['MOCK_ATTACHED'] = wrong
        result = subprocess.run(['bash', str(script), 'destroy'], env=env,
                                capture_output=True, text=True, timeout=10)
        assert result.returncode != 0, result.stdout
        assert disk.read_bytes() == b'keep'
        assert 'destroy ' not in log.read_text()
        assert 'undefine ' not in log.read_text()
    # Even with the expected disk present, additional disks prohibit teardown.
    env['MOCK_ATTACHED'] = str(disk)
    env['MOCK_EXTRA'] = str(root / 'unrelated.qcow2')
    result = subprocess.run(['bash', str(script), 'destroy'], env=env,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode != 0, result.stdout
    assert disk.read_bytes() == b'keep'
    assert 'destroy ' not in log.read_text()
    assert 'undefine ' not in log.read_text()
    # A symlinked disk must not be followed or removed, even when attached.
    env['MOCK_EXTRA'] = ''
    disk.unlink()
    protected = root / 'protected.qcow2'
    protected.write_bytes(b'protected')
    disk.symlink_to(protected)
    result = subprocess.run(['bash', str(script), 'destroy'], env=env,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode != 0, result.stdout
    assert disk.is_symlink()
    assert protected.read_bytes() == b'protected'
    assert 'destroy ' not in log.read_text()
    assert 'undefine ' not in log.read_text()
    print('Disposable VM teardown mismatch safety: PASS')
