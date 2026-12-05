#!/usr/bin/env python3
"""Opt-in #408 integration test using a local release image and disposable Docker volumes."""
from __future__ import annotations
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
IMAGE = os.environ.get("ASR_QA_IMAGE", "allscan-reimagined:" + json.loads((ROOT / "package.json").read_text())["version"])
NAME = f"asr408-qa-{os.getpid()}"
NETWORK = NAME + "-net"
DESTS = ("/var/www/html", "/etc/allscan", "/etc/allscan-reimagined", "/var/lib/allscan-reimagined")
VOLUMES = [NAME + "-" + n for n in ("web", "allscan", "config", "state")]
MOUNTS = [part for volume, dest in zip(VOLUMES, DESTS) for part in ("-v", f"{volume}:{dest}")]


def docker(*args, input=None, check=True):
    r = subprocess.run(["docker", *args], text=True, input=input, capture_output=True, timeout=90)
    if check and r.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {r.stderr[-1500:]}\n{r.stdout[-1500:]}")
    return r


def main():
    if os.geteuid() == 0:
        raise SystemExit("Run as the Docker-authorized development user, not root")
    docker("image", "inspect", IMAGE)
    try:
        with tempfile.TemporaryDirectory(prefix="asr408-qa-") as tmp:
            root = Path(tmp)
            # No production bind mounts, host sockets, credentials, or external network.
            seed = root / "config.seed.json"
            config = json.loads((ROOT / "personalization/config.seed.json").read_text())
            config.update(node="100001", callsign="N0CALL", bridges=[], requireLogin=True)
            seed.write_text(json.dumps(config))
            seed.chmod(0o644)
            node_db = root / "node-db"
            node_db.mkdir()
            (node_db / "astdb.txt").write_text("".join(f"{n}|N0CALL|Synthetic QA node|QA\n" for n in range(10000, 10030)) + "100001|N0CALL|QA local|QA\n")
            fixture = '''from pathlib import Path
p=Path("/var/www/html/allscan/favorites-Sample.ini")
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text("[general]\\n" + "".join(f'label[] = "Custom QA favorite {n}"\\ncmd[] = "rpt cmd %node% ilink 3 {n}"\\n' for n in range(10000,10019)))
Path("/etc/allscan").mkdir(parents=True,exist_ok=True)
Path("/etc/allscan/favorites.ini").write_bytes(b"")
'''
            docker("run", "--rm", "--network", "none", *MOUNTS, "--entrypoint", "python3", IMAGE, "-c", fixture)
            docker("network", "create", "--internal", NETWORK)
            # Use the current candidate frontend and source scripts rather than
            # mixing an old image's frontend with a new entrypoint.
            ui = root / "ui"
            shutil.copytree(ROOT / "dist", ui)
            manifest = root / "frontend-manifest.json"
            subprocess.run(["python3", str(ROOT / "scripts/asr-frontend-lock.py"), "generate", str(ui), str(manifest)], check=True)
            scripts = root / "scripts"
            shutil.copytree(ROOT / "scripts", scripts, ignore=shutil.ignore_patterns("__pycache__"))
            overrides = {
                "docker/layered-entrypoint.sh": "/usr/local/bin/layered-entrypoint.sh",
                "docker/layered-reapply.sh": "/usr/local/sbin/allscan-reimagined-docker-reapply",
                "server/asr-api.php": "/opt/asr-source/asr-api.php",
            }
            args = ["run", "-d", "--name", NAME, "--network", NETWORK, *MOUNTS,
                    "-e", "ASR_UPDATE_MODE=container", "-e", "ASR_NODE_NUMBER=100001",
                    "-e", "ASR_CALLSIGN=N0CALL", "-e", "ASR_AMI_HOST=127.0.0.1",
                    "-e", "ASR_AMI_PASS=offline-qa-only", "-e", "ASR_REQUIRE_LOGIN=1",
                    "-v", f"{ui}:/opt/asr-ui-dist:ro",
                    "-v", f"{manifest}:/opt/asr-source/frontend-manifest.json:ro",
                    "-v", f"{scripts}:/opt/asr-source/scripts:ro",
                    "-v", f"{node_db}:/var/lib/asterisk:ro",
                    "-v", f"{seed}:/opt/asr-source/personalization/config.seed.json:ro"]
            for src, dest in overrides.items():
                copy = root / Path(src).name
                copy.write_bytes((ROOT / src).read_bytes())
                copy.chmod(0o755)
                args += ["-v", f"{copy}:{dest}:ro"]
            docker(*args, IMAGE)
            for _ in range(50):
                ready = docker("exec", NAME, "php", "-r", '$v=@file_get_contents("http://127.0.0.1/asr/");exit(is_string($v)&&str_contains($v,"assets/index-")?0:1);', check=False)
                if ready.returncode == 0:
                    break
                if docker("inspect", "--format", "{{.State.Running}}", NAME).stdout.strip() != "true":
                    raise AssertionError(docker("logs", "--tail", "30", NAME).stdout + docker("logs", "--tail", "30", NAME).stderr)
                time.sleep(1)
            else:
                raise AssertionError("Docker layered entrypoint did not become ready")
            assert docker("exec", NAME, "wc", "-c", "/etc/allscan/favorites.ini").stdout.split()[0] == "0"
            assert "Custom QA favorite" not in docker("exec", NAME, "cat", "/var/www/html/allscan/favorites-Sample.ini").stdout
            result = json.loads(docker("exec", NAME, "/usr/local/sbin/allscan-reimagined-favorites-manager", "list-recovery").stdout)
            custom = [f for f in result["files"] if f["entryCount"] == 19 and "legacy-sample-before-" in f["path"]]
            assert len(custom) == 1, result
            print("PASS actual layered startup captures 19 customized entries before stock refresh; empty primary preserved", flush=True)
            password = "Qa9!" + secrets.token_hex(6)
            docker("exec", "-i", "-u", "www-data", NAME, "php",
                   "/opt/asr-source/scripts/asr-stock-admin-bootstrap.php", "/var/www/html", "/var/www/html/allscan",
                   input="asrqa\n" + password + "\n")
            ip = json.loads(docker("inspect", NAME).stdout)[0]["NetworkSettings"]["Networks"][NETWORK]["IPAddress"]
            env = {**os.environ, "ASR_QA_WEB": f"http://{ip}", "ASR_QA_PASSWORD": password, "ASR_QA_FAVORITES_SOURCE": custom[0]["path"], "ASR_QA_CONTAINER": NAME}
            subprocess.run(["node", str(ROOT / "scripts/asr-favorites-legacy-recovery-http-self-test.mjs")], env=env, timeout=90, check=True)
            assert docker("exec", NAME, "wc", "-c", "/etc/allscan/favorites.ini").stdout.split()[0] == "0"
            # Real upstream resolution, not merely a mocked cfg_id assertion.
            cmd = '$_SERVER["DOCUMENT_ROOT"]="/var/www/html";$_SERVER["SCRIPT_NAME"]="/allscan/index.php";chdir("/var/www/html/allscan");require_once("include/common.php");$msg=[];asInit($msg);$db=dbInit();$cfgModel=new CfgModel($db);$f="";findFavsFiles($f);echo json_encode(["file"=>$f,"real"=>realpath($f)]);'
            stock = json.loads(docker("exec", "-u", "www-data", NAME, "php", "-r", cmd).stdout)
            assert stock["real"] == "/etc/allscan/favorites.ini", stock
            print("PASS stock AllScan resolves the same canonical file after rollback", flush=True)
            before_restart = json.loads(docker("exec", NAME, "/usr/local/sbin/allscan-reimagined-favorites-manager", "list-recovery").stdout)
            empty_rollbacks = {f["path"] for f in before_restart["files"] if f["entryCount"] == 0}
            assert empty_rollbacks
            docker("restart", NAME)
            for _ in range(40):
                if docker("exec", NAME, "php", "-r", '$v=@file_get_contents("http://127.0.0.1/asr/");exit(is_string($v)?0:1);', check=False).returncode == 0:
                    break
                time.sleep(1)
            else:
                raise AssertionError("Container restart failed")
            result = json.loads(docker("exec", NAME, "/usr/local/sbin/allscan-reimagined-favorites-manager", "list-recovery").stdout)
            assert any(f["path"] == custom[0]["path"] and f["entryCount"] == 19 for f in result["files"])
            assert empty_rollbacks <= {f["path"] for f in result["files"] if f["entryCount"] == 0}

            assert docker("exec", NAME, "wc", "-c", "/etc/allscan/favorites.ini").stdout.split()[0] == "0"
            print("PASS actual container restart retains candidate, private empty rollback and intentionally empty canonical", flush=True)
    finally:
        docker("rm", "-f", NAME, check=False)
        for volume in VOLUMES:
            docker("volume", "rm", volume, check=False)
        docker("network", "rm", NETWORK, check=False)


if __name__ == "__main__":
    main()
