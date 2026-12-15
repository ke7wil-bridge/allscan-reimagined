#!/usr/bin/env python3
import importlib.util
from pathlib import Path
import sys
import tempfile
from datetime import datetime, timezone
spec = importlib.util.spec_from_file_location('health', Path(__file__).with_name('asr-echolink-module-health.py'))
mod = importlib.util.module_from_spec(spec); sys.modules[spec.name] = mod; spec.loader.exec_module(mod)
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp); conf=root/'modules.conf'; binary=root/'chan_echolink.so'; ast=root/'asterisk'; echo=root/'echolink.conf'
    ast.write_text('#!/bin/sh\ncase "$*" in *dbget*) echo "123456|N0CALL-L|127.0.0.1";; *) echo "chan_echolink.so  Echolink Channel Driver  0  Running  extended";; esac\n'); ast.chmod(0o755)
    echo.write_text('[el0]\ncall=N0CALL-L\nnode=123456\npwd=must-not-appear\n')
    conf.write_text('[modules]\nnoload = chan_echolink.so\n'); binary.touch()
    assert mod.check(conf,binary,str(ast))['configState']=='disabled'
    assert not mod.check(conf,binary,str(ast))['operational']
    conf.write_text('[modules]\nload = chan_echolink.so\n')
    now = datetime(2026, 12, 15, 18, 8, 15, tzinfo=timezone.utc).timestamp()
    def directory(row, stamp='15 Dec 2026 18:08:15', count=1):
        return (f'<h1>As of {stamp} UTC</h1><b>Total Logged In: {count}</b><table>{row}</table>').encode()
    own = '<tr><td>N0CALL-L</td><td>Test</td><td>ON</td><td>11:00</td><td>123456</td></tr>'
    other = '<tr><td>OTHER-L</td><td>Test</td><td>ON</td><td>11:00</td><td>999999</td></tr>'
    checked = mod.check(conf,binary,str(ast),echolink_conf=echo,directory_fn=lambda:directory(own),clock=lambda:now)
    assert checked['operational'] and checked['registration'] == 'verified'
    assert 'must-not-appear' not in str(checked)
    binary.unlink()
    assert not mod.check(conf,binary,str(ast))['operational']
    binary.touch(); ast.write_text('#!/bin/sh\necho "0 modules loaded"\n')
    assert not mod.check(conf,binary,str(ast))['loaded']
    conf.write_text('[modules]\n; noload = chan_echolink.so\n')
    assert mod.config_state(conf.read_text()) == 'automatic-or-unspecified'
    moddir=root/'lib'/'x86_64-linux-gnu'/'asterisk'/'modules'; moddir.mkdir(parents=True)
    discovered=moddir/'chan_echolink.so'; discovered.touch(); asterisk_conf=root/'asterisk.conf'
    asterisk_conf.write_text(f'[directories](!)\nastmoddir => {moddir}\n')
    assert mod.discover_module_path(asterisk_conf) == discovered
    ast.write_text('#!/bin/sh\ncase "$*" in *dbget*) echo "0 database entries found";; *) echo "chan_echolink.so  Echolink Channel Driver  0  Running  extended";; esac\n')
    assert mod.check(conf,binary,str(ast),echolink_conf=echo,directory_fn=lambda:directory(other),clock=lambda:now)['registration'] == 'missing'
    assert mod.remote_registration(directory(own, '15 Dec 2026 17:00:00'), 'N0CALL-L', '123456', now) == 'stale'
    assert mod.remote_registration(directory(own, count=2), 'N0CALL-L', '123456', now) == 'unavailable'
    assert mod.remote_registration(directory(own.replace('123456','654321')), 'N0CALL-L', '123456', now) == 'unavailable'
    assert mod.remote_registration(directory(own, '15 Dec 2026 19:00:00'), 'N0CALL-L', '123456', now) == 'unavailable'
    assert mod.remote_registration(directory(own.replace('ON</td>', 'BUSY</td>')), 'N0CALL-L', '123456', now) == 'verified'
    assert mod.check(conf,binary,str(ast),echolink_conf=echo,directory_fn=lambda:directory(own),clock=lambda:now)['registration'] == 'verified'
print('EchoLink module readiness: PASS')
