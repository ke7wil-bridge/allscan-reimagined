from pathlib import Path
from importlib.machinery import SourceFileLoader
from importlib.util import spec_from_loader,module_from_spec
import tempfile,os,fcntl
root=Path(__file__).resolve().parents[1]
loader=SourceFileLoader("guard",str(root/"bin/asrplus-protected-config-guard"))
spec=spec_from_loader(loader.name,loader);g=module_from_spec(spec);loader.exec_module(g)
with tempfile.TemporaryDirectory() as d:
    p=Path(d); c=p/"config.json"; c.write_text("{}");c.chmod(0o664)
    calls=[]
    def fix(): calls.append(1);c.chmod(0o664)
    assert not g.repair(p,os.getuid(),os.getgid(),fix)
    c.chmod(0o600)
    lock=os.open(p,os.O_RDONLY|os.O_DIRECTORY);fcntl.flock(lock,fcntl.LOCK_EX)
    assert not g.repair(p,os.getuid(),os.getgid(),fix)
    os.close(lock)
    assert g.repair(p,os.getuid(),os.getgid(),fix) and len(calls)==1
    assert c.read_text()=="{}"
    assert not g.repair(p,os.getuid(),os.getgid(),fix)
    c.unlink(); c.symlink_to("/etc/passwd")
    try:g.repair(p,os.getuid(),os.getgid(),fix)
    except RuntimeError:pass
    else:raise AssertionError("symlink accepted")
print("Protected metadata guard: no-op, contention, repair, unchanged content and unsafe path PASS")
