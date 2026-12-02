#!/usr/bin/env bash
# Use only the already built ASR transport lab image.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
IMAGE="$(docker image inspect --format '{{.Id}}' asr376-relay-lab:local)"
[[ "$IMAGE" =~ ^sha256:[0-9a-f]{64}$ ]]
ROOT="$(mktemp -d /tmp/asr376-ns.XXXXXXXX)"
mkdir -m 700 "$ROOT/trusted" "$ROOT/runtime"
TAG="$(basename "$ROOT")"
cleanup() {
  docker rm -f "$TAG-trusted" "$TAG-runtime" >/dev/null 2>&1 || true
}
trap cleanup EXIT
run_peer() {
  local role="$1" peer="$2"
  docker run --rm --pull never --name "$TAG-$role" --network none \
    --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
    --memory 128m --cpus .5 --pids-limit 32 --read-only \
    --tmpfs /tmp:rw,noexec,nosuid,size=8m \
    -v "$HERE:/lab:ro" -v "$ROOT/$role:/own:rw" -v "$ROOT/$peer:/peer:ro" \
    "$IMAGE" python3 /lab/asr-zello-namespace-transport-lab.py "$role"
}
run_peer trusted runtime >"$ROOT/trusted.log" 2>&1 &
p1=$!
run_peer runtime trusted >"$ROOT/runtime.log" 2>&1 &
p2=$!
rc=0
wait "$p1" || rc=1
wait "$p2" || rc=1
cat "$ROOT/trusted.log" "$ROOT/runtime.log"
echo "Lab evidence: $ROOT"
exit "$rc"
