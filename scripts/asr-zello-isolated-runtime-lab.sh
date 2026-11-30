#!/usr/bin/env bash
# Disposable synthetic endpoint only; no external image pulls or builds.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
[[ $# == 1 || $# == 3 ]] || { echo "Usage: $0 <local external image> [--replacement-test <private history dir>]" >&2; exit 2; }
mode=normal
persist=()
if [[ $# == 3 ]]; then
  [[ "$2" == --replacement-test && -d "$3" && ! -L "$3" ]]
  [[ "$(stat -c '%a:%u' "$3")" == "700:$(id -u)" ]]
  persist=(-v "$3:/persist:rw")
  if [[ -f "$3/history.json" ]]; then mode=recovered; else mode=loss; fi
fi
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
  local mounts=()
  if [[ "$role" == trusted ]]; then mounts=("${persist[@]}"); fi
  docker run --rm --pull never --name "$TAG-$role" --network none \
    --add-host zello.io:127.0.0.1 --user "$(id -u):$(id -g)" \
    --cap-drop ALL --security-opt no-new-privileges --read-only \
    --memory 256m --cpus 1 --pids-limit 64 \
    --tmpfs /tmp:rw,noexec,nosuid,size=32m \
    -v "$HERE:/lab:ro" -v "$ROOT/$role:/own:rw" -v "$ROOT/$peer:/peer:ro" \
    "${mounts[@]}" --entrypoint "$python" "$image" "/lab/$script" "$@"
}
args=(--split)
if [[ "$mode" == loss ]]; then args+=(--container-loss); fi
if [[ "$mode" == recovered ]]; then args+=(--expect-history); fi
run_peer trusted runtime "$TRUSTED" /usr/bin/python3 asr-zello-external-runtime-lab.py "${args[@]}" >"$ROOT/trusted.log" 2>&1 &
p1=$!
run_peer runtime trusted "$EXTERNAL" /opt/asl-zello-bridge/venv/bin/python asr-zello-isolated-runtime-peer.py >"$ROOT/runtime.log" 2>&1 &
p2=$!
rc=0
if [[ "$mode" == loss ]]; then
  # Fault injection is restricted to the unique disposable runtime container.
  for ((i=0;i<600;i++)); do
    [[ ! -f "$ROOT/trusted/container-loss" ]] || break
    sleep .05
  done
  if [[ -f "$ROOT/trusted/container-loss" ]]; then
    docker kill "$TAG-runtime" >/dev/null || rc=1
  else
    rc=1
  fi
fi
wait "$p1" || rc=1
if [[ "$mode" == loss ]]; then
  runtime_rc=0
  wait "$p2" || runtime_rc=$?
  [[ "$runtime_rc" == 137 && -f "$ROOT/trusted/loss-verified" ]] || rc=1
else
  wait "$p2" || rc=1
fi
cat "$ROOT/trusted.log" "$ROOT/runtime.log"
echo "Lab evidence: $ROOT"
exit "$rc"
