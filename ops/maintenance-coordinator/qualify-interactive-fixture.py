#!/usr/bin/python3 -I
"""Harmless local PTY qualification; never runs any backup worker."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]/"scripts"


def load(name):
    spec=importlib.util.spec_from_file_location(name,ROOT/(name+".py"))
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    if os.geteuid()!=0 or not all(os.isatty(fd) for fd in (0,1,2)):
        raise PermissionError("Authorized interactive root terminal required")
    core=load("asr-maintenance-coordinator")
    wrapper=load("asr-maintenance-interactive-backup")
    for exit_code in (0,17):
        with tempfile.TemporaryDirectory(prefix="asr568-interactive-",dir="/run") as temp:
            coordinator=core.Coordinator(Path(temp)/"state")
            coordinator.initialize()
            units=[]
            code=("import os,pwd,sys; "
                  "assert os.geteuid()==pwd.getpwnam('josh').pw_uid; "
                  "assert all(os.isatty(fd) for fd in (0,1,2)); "
                  "print('Unprivileged PTY verified',flush=True); "
                  f"sys.exit({exit_code})")
            wrapper.worker_command=lambda *args:["/usr/bin/python3","-I","-c",code]
            def run(argv,**kwargs):
                if argv[0]=="/usr/bin/systemd-run":
                    units.extend(arg[7:] for arg in argv if arg.startswith("--unit="))
                return subprocess.run(argv,**kwargs)
            try:
                if exit_code==0:
                    result=wrapper.execute(coordinator,"credential",[],True,run=run)
                    if result["status"]!="verified" or coordinator.status()["state"]!="ready":
                        raise RuntimeError("Successful PTY fixture not reconciled")
                    print("Interactive worker termination: PASS")
                else:
                    try:
                        wrapper.execute(coordinator,"credential",[],True,run=run)
                    except RuntimeError:
                        if coordinator.status()["state"]!="recovery_required":
                            raise RuntimeError("Failed PTY fixture did not retain admission")
                    else:
                        raise RuntimeError("Failed worker accepted")
                    print("Interactive failure retains admission: PASS")
            finally:
                for unit in units:
                    subprocess.run(["/usr/bin/systemctl","stop",unit],check=False,capture_output=True,timeout=15)
                    subprocess.run(["/usr/bin/systemctl","reset-failed",unit],check=False,capture_output=True,timeout=15)
    print("Interactive PTY fixture qualification: PASS")


if __name__=="__main__":
    main()
