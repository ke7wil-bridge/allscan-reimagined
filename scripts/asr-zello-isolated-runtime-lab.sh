#!/usr/bin/env bash
# Disposable synthetic endpoint only; no external image pulls or builds.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
[[ $# == 1 ]] || { echo "Usage: $0 <local external image>" >&2; exit 2; }
EXTERNAL="$(docker image inspect --format '{{.Id}}' -- "$1")"
TRUSTED="$(docker image inspect --format '{{.Id}}' asr376-trusted-lab:local)"
[[ "$EXTERNAL" =~ ^sha256:[0-9a-f]{64}$ && "$TRUSTED" =~ ^sha256:[0-9a-f]{64}$ ]]
ROOT="$(mktemp -d /tmp/asr376-split.XXXXXXXX)"
mkdir -m 700 "$ROOT/trusted" "$ROOT/runtime"
TAG="$(basename "$ROOT")"
cleanup() {
  docker rm -f "$TAG-trusted" "$TAG-runtime" >/dev/null 2>&1 || true
}
trap cleanup EXIT
run_peer() {
  local role="$1" peer="$2" image="$3" python="$4" script="$5"
  shift 5
  docker run --rm --pull never --name "$TAG-$role" --network none \
    --add-host zello.io:127.0.0.1 --user "$(id -u):$(id -g)" \
    --cap-drop ALL --security-opt no-new-privileges --read-only \
    --memory 256m --cpus 1 --pids-limit 64 \
    --tmpfs /tmp:rw,noexec,nosuid,size=32m \
    -v "$HERE:/lab:ro" -v "$ROOT/$role:/own:rw" -v "$ROOT/$peer:/peer:ro" \
    --entrypoint "$python" "$image" "/lab/$script" "$@"
}
run_peer trusted runtime "$TRUSTED" /usr/bin/python3 asr-zello-external-runtime-lab.py --split >"$ROOT/trusted.log" 2>&1 &
p1=$!
run_peer runtime trusted "$EXTERNAL" /opt/asl-zello-bridge/venv/bin/python asr-zello-isolated-runtime-peer.py >"$ROOT/runtime.log" 2>&1 &
p2=$!
rc=0
wait "$p1" || rc=1
wait "$p2" || rc=1
cat "$ROOT/trusted.log" "$ROOT/runtime.log"
echo "Lab evidence: $ROOT"
exit "$rc"
