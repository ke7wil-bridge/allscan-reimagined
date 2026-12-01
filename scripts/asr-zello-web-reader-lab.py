#!/usr/bin/env python3
"""Exercise real Linux service/web identities and the actual PHP reader.

Use on the disposable ASL3 qualification guest only. No service or firewall
actions; all writes are within an allocated temporary directory.
"""
import grp
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile

if len(sys.argv)!=3 or os.geteuid()!=0:
    raise SystemExit("usage (root, disposable guest): script <stage.py> <asr-api.php>")
account=pwd.getpwnam("asr-zello-isolated")
web=pwd.getpwnam("www-data")
assert account.pw_uid!=web.pw_uid and account.pw_gid!=web.pw_gid
stage=Path(sys.argv[1]).resolve()
source=Path(sys.argv[2]).read_text()
start=source.index("function asr_secure_service_runtime_json(")
end=source.index("\nfunction ",start+1)
reader=source[start:end]
with tempfile.TemporaryDirectory(prefix="asr376-web-reader-") as tmp:
    root=Path(tmp)
    root.chmod(0o755)
    history=root/"history"
    dashboard=root/"dashboard"
    credentials=root/"credentials"
    for path,uid,gid,mode in ((history,account.pw_uid,account.pw_gid,0o700),
                              (dashboard,account.pw_uid,web.pw_gid,0o2750),
                              (credentials,0,account.pw_gid,0o750)):
        path.mkdir(mode=0o700)
        os.chown(path,uid,gid)
        path.chmod(mode)
    secret=credentials/"fixture.json"
    secret.write_text("synthetic only")
    os.chown(secret,0,account.pw_gid)
    secret.chmod(0o640)
    subprocess.run([sys.executable,"-c",
        "import runpy,sys; Stage=runpy.run_path(sys.argv[1])['Stage']; Stage(sys.argv[2],publish_directory=sys.argv[3])",
        str(stage),str(history),str(dashboard)],user=account.pw_uid,group=account.pw_gid,extra_groups=[],check=True)
    published=dashboard/"external-dashboard.json"
    st=published.stat()
    assert (st.st_uid,st.st_gid,st.st_mode&0o777)==(account.pw_uid,web.pw_gid,0o640)
    php=root/"reader.php"
    php.write_text("<?php\n"+reader+"""
$dir=$argv[1]; $file=$dir.'/external-dashboard.json';
if(!is_array(asr_secure_service_runtime_json($file,$dir))) exit(1);
if(is_writable($file)||is_writable($dir)||is_readable($argv[2])||is_readable($argv[3])) exit(2);
echo "Actual PHP dashboard read and private-state separation: PASS\\n";
""")
    php.chmod(0o644)
    subprocess.run(["/usr/bin/php",str(php),str(dashboard),str(secret),str(history/"status.json")],
                   user=web.pw_uid,group=web.pw_gid,extra_groups=[],check=True)
    # The published feed is readable, never writable, by the web identity.
    assert subprocess.run(["/usr/bin/test","-w",str(published)],
        user=web.pw_uid,group=web.pw_gid,extra_groups=[]).returncode!=0
print("ASR service identity, setgid group inheritance, PHP reader and credential isolation PASS")
