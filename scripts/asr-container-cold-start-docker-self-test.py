#!/usr/bin/env python3
"""Opt-in, isolated Docker smoke test for late host broker startup.

Uses either a locally built image for this checkout's version with this
checkout's entrypoint, reapply and helper scripts mounted over it, or the
unmodified scripts of an exact packaged release image (--packaged-image).
No external networking, real host sockets or bridge state.
The socket peer is a read-only protocol fixture, not a privileged broker.
"""
from __future__ import annotations

import json
import argparse
import secrets
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# An older image with only a newer reapply script is not an upgrade path (the
# updater always builds the whole new image), so the default pairs this
# checkout's scripts with an image of the same version.
BASE = os.environ.get("ASR_QA_IMAGE", "allscan-reimagined:" + json.loads((ROOT / "package.json").read_text())["version"])
RUNTIME = ("bridge-control", "ysf-bridge-control", "p25-bridge-control",
           "nxdn-bridge-control", "m17", "host")


def docker(*args, check=True, input=None):
    result = subprocess.run(["docker", *args], input=input, capture_output=True, text=True, timeout=90)
    if check and result.returncode:
        raise RuntimeError(f"Docker {args[0]} failed: {result.stderr[-1000:]}")
    return result


def main():
    if os.geteuid() == 0:
        raise SystemExit("Run as the Docker-authorized development user, not root")
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", action="store_true", help="also test the actual browser and PHP authorization boundary")
    parser.add_argument("--packaged-image", help="use the exact locally built release image, without a reapply override")
    args_cli = parser.parse_args()
    image = args_cli.packaged_image or BASE
    docker("image", "inspect", image)
    name = f"asr316-cold-{os.getpid()}"
    network = name + "-isolated"
    volumes = [f"{name}-{key}" for key in ("web", "allscan", "config", "state")]
    with tempfile.TemporaryDirectory(prefix="asr316-cold-") as tmp:
        root = Path(tmp)
        db = root / "node-db"
        db.mkdir()
        (db / "astdb.txt").write_text("".join(f"{n}|N0CALL|Isolated test node|QA\n" for n in range(100001, 100061)))
        # Fresh Docker-created host directories are often 0755, not the
        # eventual asr-bridge ownership/2750 expected by the host installer.
        before = {}
        for mode in RUNTIME:
            path = root / mode
            path.mkdir(mode=0o755)
            (path / "sentinel").write_text(mode)
            info = path.stat()
            before[mode] = (info.st_uid, info.st_gid, info.st_mode)
        seed = root / "config.seed.json"
        config = json.loads((ROOT / "personalization/config.seed.json").read_text())
        config.update(node="100001", callsign="N0CALL", bridges=[], requireLogin=True)
        seed.write_text(json.dumps(config))
        seed.chmod(0o644)
        args = ["run", "-d", "--name", name, "--network", network if args_cli.browser else "none",
                "-e", "ASR_UPDATE_MODE=container",
                "-e", "ASR_NODE_NUMBER=100001", "-e", "ASR_CALLSIGN=N0CALL",
                "-e", "ASR_AMI_HOST=127.0.0.1", "-e", "ASR_AMI_PASS=offline-qa-only",
                "-e", "ASR_REQUIRE_LOGIN=1",
                "-v", f"{db}:/var/lib/asterisk:ro",
                "-v", f"{seed}:/opt/asr-source/personalization/config.seed.json:ro"]
        if not args_cli.packaged_image:
            script = root / "layered-reapply.sh"
            script.write_bytes((ROOT / "docker/layered-reapply.sh").read_bytes())
            script.chmod(0o755)
            args += ["-v", f"{script}:/usr/local/sbin/allscan-reimagined-docker-reapply:ro"]
            entry = root / "layered-entrypoint.sh"
            entry.write_bytes((ROOT / "docker/layered-entrypoint.sh").read_bytes())
            entry.chmod(0o755)
            scripts = root / "scripts"
            shutil.copytree(ROOT / "scripts", scripts, ignore=shutil.ignore_patterns("__pycache__"))
            args += ["-v", f"{entry}:/usr/local/bin/layered-entrypoint.sh:ro",
                     "-v", f"{scripts}:/opt/asr-source/scripts:ro"]
        else:
            print(f"Testing packaged image {image} without a reapply override", flush=True)
        for mode in RUNTIME:
            args += ["-v", f"{root / mode}:/run/allscan-reimagined-{mode}:ro"]
        for volume, dest in zip(volumes, ("/var/www/html", "/etc/allscan",
                                         "/etc/allscan-reimagined", "/var/lib/allscan-reimagined")):
            args += ["-v", f"{volume}:{dest}"]
        try:
            if args_cli.browser:
                docker("network", "create", "--internal", network)
            docker(*args, image)
            for _ in range(60):
                result = docker("exec", name, "php", "-r",
                    '$v=@file_get_contents("http://127.0.0.1/asr/");exit(is_string($v)&&str_contains($v,"assets/index-")?0:1);',
                    check=False)
                if result.returncode == 0:
                    break
                if docker("inspect", "--format", "{{.State.Running}}", name).stdout.strip() != "true":
                    raise AssertionError("Container stopped: " + docker("logs", "--tail", "25", name).stderr)
                time.sleep(1)
            else:
                raise AssertionError("Clean layered startup failed: " + docker("logs", "--tail", "25", name).stderr)
            print("Clean layered web startup with read-only host mounts and no broker: PASS", flush=True)
            for mode in RUNTIME:
                path = root / mode
                info = path.stat()
                assert before[mode] == (info.st_uid, info.st_gid, info.st_mode)
                assert (path / "sentinel").read_text() == mode
            print("Read-only runtime ownership, mode and content unchanged: PASS", flush=True)
            docker("exec", name, "test", "-x", "/usr/local/sbin/allscan-reimagined-updater")
            result = docker("exec", "-u", "www-data", name, "sudo", "-n",
                "/usr/local/sbin/allscan-reimagined-updater", "--check-json", check=False)
            assert result.returncode != 0 and "Container updater unavailable" in result.stdout, result.stdout
            print("Updater fails closed with absent host broker: PASS", flush=True)

            # Settings executes this exact sudo command; sudo removes the
            # Compose environment. Verify repair and repeated reapply.
            helper = "/usr/local/sbin/allscan-reimagined-updater"
            reapply = "/usr/local/sbin/allscan-reimagined-docker-reapply"
            mode_file = "/run/allscan-reimagined-startup/update-mode"
            docker("exec", name, "test", "-f", mode_file)
            assert docker("exec", name, "cat", mode_file).stdout.strip() == "container"
            assert docker("exec", "-u", "www-data", name, "test", "-w", mode_file, check=False).returncode != 0
            docker("exec", name, "rm", helper)
            for _ in range(2):
                docker("exec", "-u", "www-data", name, "env", "-u", "ASR_UPDATE_MODE", "sudo", "-n", reapply)
                docker("exec", name, "cmp", helper, "/opt/asr-source/scripts/asr-container-update-client.py")
            result = docker("exec", "-e", "ASR_UPDATE_MODE=native", name, reapply, check=False)
            assert result.returncode != 0 and "Conflicting ASR update mode" in result.stderr
            docker("exec", name, "test", "-x", helper)
            docker("exec", name, "mv", mode_file, mode_file + ".saved")
            try:
                result = docker("exec", "-u", "www-data", name, "env", "-u", "ASR_UPDATE_MODE", "sudo", "-n", reapply, check=False)
                assert result.returncode != 0 and "Missing or unsafe ASR startup update mode" in result.stderr
                docker("exec", name, "test", "-x", helper)
            finally:
                docker("exec", name, "mv", mode_file + ".saved", mode_file)
            print("Settings sudo reapply repairs and preserves updater; missing/conflicting mode rejected: PASS", flush=True)

            # The late socket is a fixed read-only responder. No host control,
            # shell, Docker API or production path is exposed to the container.
            observed = []
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                endpoint = root / "host" / "bridge-setup.sock"
                listener.bind(str(endpoint))
                endpoint.chmod(0o666)
                listener.listen(4)
                listener.settimeout(10)
                def reply():
                    with listener.accept()[0] as peer:
                        peer.settimeout(5)
                        data = b""
                        while chunk := peer.recv(4096):
                            data += chunk
                        request = json.loads(data)
                        observed.append(request)
                        result = {"schema": 1, "exitCode": 0 if request == {"schema": 1, "update": "check"} else 1,
                                  "stdout": json.dumps({"ok": True, "updateAvailable": False}), "stderr": ""}
                        peer.sendall(json.dumps(result).encode())
                worker = threading.Thread(target=reply, daemon=True)
                worker.start()
                result = docker("exec", "-u", "www-data", name, "sudo", "-n",
                    "/usr/local/sbin/allscan-reimagined-updater", "--check-json")
                worker.join(10)
                assert observed == [{"schema": 1, "update": "check"}] and json.loads(result.stdout)["ok"]
            print("Late broker socket becomes usable without web restart: PASS (read-only protocol fixture)", flush=True)
            endpoint.unlink()
            if args_cli.browser:
                # Genuine web login and UI, but no privileged update. The
                # fixture offers an update and explicitly refuses queueing it.
                password = "Qa9!" + secrets.token_hex(6)
                docker("exec", "-i", "-u", "www-data", name, "php",
                       "/opt/asr-source/scripts/asr-stock-admin-bootstrap.php", "/var/www/html",
                       "/var/www/html/allscan", input="asrqa\n" + password + "\n")
                addresses = json.loads(docker("inspect", name).stdout)[0]["NetworkSettings"]["Networks"]
                ip = addresses[network]["IPAddress"]
                assert ip
                requests = []
                stopped = threading.Event()
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                    listener.bind(str(endpoint))
                    endpoint.chmod(0o666)
                    listener.listen(8)
                    listener.settimeout(0.25)
                    def serve():
                        while not stopped.is_set():
                            try:
                                peer, _ = listener.accept()
                            except socket.timeout:
                                continue
                            except OSError:
                                break
                            with peer:
                                peer.settimeout(5)
                                try:
                                    data = b""
                                    while chunk := peer.recv(4096):
                                        data += chunk
                                        if len(data) > 65536:
                                            raise ValueError("oversize fixture request")
                                    req = json.loads(data)
                                    requests.append(req)
                                    if req == {"schema": 1, "update": "check"}:
                                        payload = {"ok": True, "installedVersion": "1.0.0-beta.8.7.1",
                                                   "availableVersion": "1.0.0-beta.8.7.2", "updateAvailable": True,
                                                   "updateMode": "container",
                                                   "offer": {"version":"1.0.0-beta.8.7.2","sha256":"a"*64},
                                                   "releaseNotes": {"version":"1.0.0-beta.8.7.2","sha256":"a"*64,"markdown":"# Offered fixture\n## Changes — General Improvements\n- Fixture change\n## Upgrade Notes\n- Fixture advisory"}}
                                        code = 0
                                    else:
                                        payload = {"ok": False, "error": "Isolated QA fixture refuses host mutations"}
                                        code = 1
                                    peer.sendall(json.dumps({"schema": 1, "exitCode": code,
                                                             "stdout": json.dumps(payload), "stderr": ""}).encode())
                                except (OSError, ValueError):
                                    continue
                    worker = threading.Thread(target=serve, daemon=True)
                    worker.start()
                    try:
                        env = {**os.environ, "ASR_QA_WEB": f"http://{ip}", "ASR_QA_PASSWORD": password}
                        subprocess.run(["node", str(ROOT / "scripts/asr-container-cold-start-browser-self-test.mjs")],
                                       env=env, check=True, timeout=80)
                    finally:
                        stopped.set()
                        worker.join(2)
                assert sum(req == {"schema": 1, "update": "queue", "offer": {"version":"1.0.0-beta.8.7.2","sha256":"a"*64}} for req in requests) == 1, requests
                print("Exactly one authenticated browser Update Now request reached the fixture: PASS", flush=True)
        finally:
            docker("rm", "-f", name, check=False)
            for volume in volumes:
                docker("volume", "rm", volume, check=False)
            if args_cli.browser:
                docker("network", "rm", network, check=False)


if __name__ == "__main__":
    main()
