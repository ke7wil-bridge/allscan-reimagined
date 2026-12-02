#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
[[ $# == 1 ]] || exit 2
EXTERNAL="$(docker image inspect --format '{{.Id}}' -- "$1")"
TRUSTED="$(docker image inspect --format '{{.Id}}' asr376-trusted-lab:local)"
ROOT="$(mktemp -d /tmp/asr376-service-peer.XXXXXXXX)"
TAG="$(basename "$ROOT")"
umask 077
mkdir "$ROOT"/{trusted,runtime,credentials,settings,policy,history,dashboard}
chmod 2750 "$ROOT/dashboard"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$ROOT/credentials/zello.key" >/dev/null 2>&1
printf '%s\n' '{"schema":1,"channel":"ASR synthetic fixture","username":"fixture-user","password":"fixture-only","issuer":"fixture-only","wsEndpoint":"wss://zello.io/ws"}' > "$ROOT/credentials/zello.json"
printf '%s\n' '{"schema":1,"channel":"ASR synthetic fixture","usrp_rx":34001,"usrp_tx":32001,"inbound_db":2.5,"outbound_db":-1.5}' > "$ROOT/settings/trusted.json"
printf '# fixture\n' > "$ROOT/policy/global-bans.list"
cleanup() { docker rm -f "$TAG-trusted" "$TAG-runtime" >/dev/null 2>&1 || true; }
trap cleanup EXIT
common=(--pull never --network none --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges --read-only --memory 256m --cpus 1 --pids-limit 64 --tmpfs /tmp:rw,noexec,nosuid,size=32m -v "$HERE:/lab:ro")
docker run --rm "${common[@]}" --name "$TAG-trusted" --add-host zello.io:127.0.0.1 \
  -v "$ROOT/trusted:/own" -v "$ROOT/runtime:/peer:ro" -v "$ROOT/settings:/settings:ro" \
  -v "$ROOT/policy:/policy:ro" -v "$ROOT/history:/history" -v "$ROOT/dashboard:/dashboard" \
  --entrypoint /usr/bin/python3 "$TRUSTED" /lab/asr-zello-service-peer-lab.py > "$ROOT/trusted.log" 2>&1 &
p1=$!
docker run --rm "${common[@]}" --name "$TAG-runtime" \
  -v "$ROOT/runtime:/own" -v "$ROOT/trusted:/peer:ro" -v "$ROOT/credentials:/credentials:ro" \
  --entrypoint /opt/asl-zello-bridge/venv/bin/python "$EXTERNAL" /lab/asr-zello-service-peer.py runtime > "$ROOT/runtime.log" 2>&1 &
p2=$!
rc=0
wait "$p1" || rc=1
docker stop -t 8 "$TAG-runtime" >/dev/null 2>&1 || true
wait "$p2" || rc=1
cat "$ROOT/trusted.log" "$ROOT/runtime.log"
echo "Lab evidence: $ROOT"
exit "$rc"
