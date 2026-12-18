#!/usr/bin/env python3
"""Offline runtime inventory and private cache regression tests.

Synthetic data is used only to test the verifier, not to qualify any binary.
"""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,HERE/path)
    module=importlib.util.module_from_spec(spec)
    sys.modules[name]=module
    spec.loader.exec_module(module)
    return module

source=load("native_cache_source","asr-bridge-runtime-sources.py")
helper=load("native_cache_helper","asr-bridge-setup-helper.py")

def rejected(action):
    try:
        action()
    except (source.SourceError,helper.HelperError):
        return
    raise AssertionError("Unsafe runtime stage was accepted")

for mode in ("dmr","ysf","p25","nxdn"):
    with tempfile.TemporaryDirectory() as tmp:
        stage=Path(tmp)/mode;stage.mkdir()
        expected=source.describe(mode)
        installed={"Analog_Bridge","MMDVM_Bridge","RemoteCommand","md380-emu","qemu-arm-static"}
        assets={"Analog_Bridge.ini.template","MMDVM_Bridge.ini.template","DVSwitch.ini.template",
                "dvswitch.sh","dvsm.macro"}
        if mode!="dmr":
            installed.add(source.MODES[mode].binary)
            assets.add(source.MODES[mode].directory+".ini")
            assets.add("Audio/fixture.dat")
        for name in installed|assets:
            path=stage/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(("fixture:"+name).encode())
        # Test the upstream checksum comparison with fixture-pinned hashes.
        for name,entry in expected["binaryArtifacts"].items():
            entry["sha256"]=source.sha256(stage/name)
        manifest={**expected,
                  "installed":[{"name":n,"sha256":source.sha256(stage/n)} for n in sorted(installed)],
                  "assets":[{"name":n,"sha256":source.sha256(stage/n)} for n in sorted(assets)]}
        path=stage/"asr-runtime-manifest.json"
        def write(value=manifest):
            path.write_text(json.dumps(value))
        write()
        templates={name: (*value[:3],source.sha256(stage/name))
                   for name,value in source.template_artifacts().items()}
        with patch.object(source,"describe",return_value=expected),patch.object(source,"template_artifacts",return_value=templates):
            assert source.verify(stage,mode)["ok"]
            # Extra file is never consumed merely because it exists in Audio.
            extra=stage/"unlisted.dat";extra.write_bytes(b"unlisted")
            rejected(lambda:source.verify(stage,mode));extra.unlink()
            # Binary, asset, and manifest symlinks are all rejected.
            for name in ("Analog_Bridge","dvsm.macro","asr-runtime-manifest.json"):
                target=stage/name;original=target.read_bytes()
                external=Path(tmp)/"external";external.write_bytes(original)
                target.unlink();target.symlink_to(external)
                rejected(lambda:source.verify(stage,mode))
                target.unlink();target.write_bytes(original)
                external.unlink()
            # Hardlinked and checksum-mismatched files are rejected.
            asset=stage/"dvsm.macro";external=Path(tmp)/"hardlink"
            os.link(asset,external);rejected(lambda:source.verify(stage,mode));external.unlink()
            original=asset.read_bytes();asset.write_bytes(b"tampered")
            rejected(lambda:source.verify(stage,mode));asset.write_bytes(original)
            # A forged replacement checksum cannot override a pinned binary.
            binary=stage/"Analog_Bridge";original=binary.read_bytes();binary.write_bytes(b"replacement")
            forged={**manifest,"installed":[{**e,"sha256":source.sha256(binary)}
                   if e["name"]=="Analog_Bridge" else e for e in manifest["installed"]]}
            write(forged);rejected(lambda:source.verify(stage,mode));binary.write_bytes(original)
            template=stage/"dvsm.macro";original=template.read_bytes();template.write_bytes(b"replacement")
            forged={**manifest,"assets":[{**e,"sha256":source.sha256(template)}
                   if e["name"]=="dvsm.macro" else e for e in manifest["assets"]]}
            write(forged);rejected(lambda:source.verify(stage,mode));template.write_bytes(original)
            for bad in (
                {**manifest,"schema":True},
                {**manifest,"installed":[]},
                {**manifest,"assets":[*manifest["assets"],manifest["assets"][0]]},
                {**manifest,"assets":[*manifest["assets"],{"name":"../external","sha256":"0"*64}]},
                {**manifest,"assets":[*manifest["assets"],{"name":"/etc/passwd","sha256":"0"*64}]},
                {**manifest,"assets":[*manifest["assets"],manifest["installed"][0]]},
                {**manifest,"assets":[e for e in manifest["assets"] if e["name"]!="dvsm.macro"]},
            ):
                write(bad);rejected(lambda:source.verify(stage,mode))
            write()
            assert source.verify(stage,mode)["ok"]
print("Native runtime cache: all four modes, pinned binary substitution, complete inventory, schema, traversal, symlink and hardlink refusal PASS")

# Test the real local Mosquitto converter if available, using a generated
# fixture credential and only a private scratch directory.
import shutil
if shutil.which("mosquitto_passwd"):
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        actual=helper.subprocess.run
        calls=[]
        def run(argv,**kwargs):
            calls.append(argv)
            assert len(argv)==3 and argv[:2]==["mosquitto_passwd","-U"]
            assert Path(argv[2]).stat().st_mode & 0o777 == 0o600
            assert Path(argv[2]).parent.stat().st_mode & 0o777 == 0o700
            return actual(argv,**kwargs)
        with patch.object(helper,"DIGITAL_STAGE_ROOT",root/"private"),patch.object(helper,"MQTT_SECRETS_PATH",root/"absent.json"),patch.object(helper.subprocess,"run",side_effect=run):
            credential=helper.digital_credentials("p25","fixture")
        assert credential["passwordHash"].startswith("$") and len(calls)==1
        assert credential["password"] not in calls[0] and not list((root/"private").iterdir())
    print("Generated broker credential: real hash conversion through private file, no password in argv PASS")
else:
    print("Broker credential conversion: NOT RUN (mosquitto_passwd unavailable)")

# Isolate the native prerequisite gate from the actual root-owned cache and
# package database. Model ownership/permissions without altering host files.
from types import SimpleNamespace
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)/"cache"
    stage=root/"p25"
    stage.mkdir(parents=True)
    root.chmod(0o700)
    artifact=stage/"fixture"
    artifact.write_bytes(b"fixture")
    real_lstat=Path.lstat
    overrides={}
    def mock_lstat(path):
        info=real_lstat(path)
        return SimpleNamespace(st_mode=overrides.get(path,(info.st_mode,0))[0],
                               st_uid=overrides.get(path,(info.st_mode,0))[1])
    # All ancestors in the mocked metadata belong to root and are private
    # or non-writable by other users. The actual temporary tree stays untouched.
    import stat
    for parent in (*root.parents,root,stage):
        overrides[parent]=(stat.S_IFDIR|(0o700 if parent==root else 0o755),0)
    overrides[artifact]=(stat.S_IFREG|0o644,0)
    checks=[]
    package_calls=[]
    class FixtureSource:
        def verify(self,path,mode):
            assert path==stage and mode=="p25"
            checks.append(mode)
        def runtime_packages(self, mode=""):
            return ("fixture-package",)
    def query(argv,**kwargs):
        assert argv[0]=="dpkg-query" and argv[-1]=="fixture-package"
        package_calls.append(argv)
        return SimpleNamespace(returncode=0,stdout="install ok installed")
    with patch.object(helper,"DIGITAL_STAGE_ROOT",root),patch.object(Path,"lstat",mock_lstat),patch.object(helper.subprocess,"run",side_effect=query):
        assert helper.recovery_stage(FixtureSource(),"p25")==stage
        assert len(checks)==1 and len(package_calls)==1
        for path,bad in ((root,(stat.S_IFDIR|0o770,0)),
                         (stage,(stat.S_IFDIR|0o755,1000)),
                         (artifact,(stat.S_IFREG|0o666,0)),
                         (artifact,(stat.S_IFREG|0o644,1000))):
            original=overrides[path]
            overrides[path]=bad
            rejected(lambda:helper.recovery_stage(FixtureSource(),"p25"))
            overrides[path]=original
        assert len(package_calls)==1
print("Native prerequisite gate: private ownership, read-only package verification and unsafe cache refusal PASS")
