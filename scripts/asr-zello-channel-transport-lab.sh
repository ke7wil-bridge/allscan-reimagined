#!/usr/bin/env bash
# Developer-only disposable network-none transport test. No live Zello traffic.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BUILD="$(mktemp -d)"
trap 'rm -rf -- "$BUILD"' EXIT
cat > "$BUILD/Dockerfile" <<'DOCKER'
FROM debian:stable-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3-aiohttp ca-certificates openssl && rm -rf /var/lib/apt/lists/*
DOCKER
docker build -t asr376-relay-lab:local "$BUILD"
docker run --rm --network none --add-host zello.io:127.0.0.1 \
  --cap-drop ALL --security-opt no-new-privileges --memory 256m \
  --cpus 1 --pids-limit 64 --read-only --tmpfs /tmp:rw,noexec,nosuid,size=32m \
  -v "$HERE:/lab:ro" asr376-relay-lab:local \
  python3 /lab/asr-zello-channel-transport-lab.py
