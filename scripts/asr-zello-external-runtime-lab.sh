#!/usr/bin/env bash
# Only an administrator-supplied local external image; no pulls or builds.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ $# != 1 ]]; then
  echo "Usage: $0 <locally built external image>" >&2
  exit 2
fi
IMAGE="$(docker image inspect --format '{{.Id}}' -- "$1")"
[[ "$IMAGE" =~ ^sha256:[0-9a-f]{64}$ ]]
docker run --rm --pull never --network none --add-host zello.io:127.0.0.1 \
  --cap-drop ALL --security-opt no-new-privileges --memory 384m \
  --cpus 1 --pids-limit 64 --read-only --tmpfs /tmp:rw,noexec,nosuid,size=32m \
  -v "$HERE:/lab:ro" --entrypoint /opt/asl-zello-bridge/venv/bin/python \
  "$IMAGE" /lab/asr-zello-external-runtime-lab.py
