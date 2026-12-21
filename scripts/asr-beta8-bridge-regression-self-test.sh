#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ "${GITHUB_ACTIONS:-}" = true ]; then
  command -v php >/dev/null 2>&1 || { echo "CI requires PHP." >&2; exit 1; }
  . "$ROOT/scripts/asr-ci-timing.sh"
fi
cd "$ROOT"
python3 scripts/asr-net-bridge-plumbing-acceptance.py --self-test
python3 scripts/asr-net-bridge-mode-control-self-test.py
python3 scripts/asr-net-bridge-mode-self-test.py
python3 scripts/asr-container-provisioning-self-test.py
python3 scripts/asr-bridge-setup-digital-self-test.py
python3 scripts/asr-bridge-setup-m17-self-test.py
python3 scripts/asr-bridge-stale-status-self-test.py
python3 scripts/asr-standard-bridge-five-protocol-self-test.py
python3 scripts/asr-dmr-admin-lock-self-test.py
python3 scripts/bridge-relays/asr-tgif-standalone-relay-self-test.py
python3 scripts/bridge-relays/asr-tgif-standalone-relay-udp-self-test.py
python3 scripts/asr-standalone-admin-self-test.py
python3 scripts/asr-asl-ban-self-test.py                # #291: callsign deny for web-transceiver stations
python3 scripts/asrplus-agent-ban-routing-self-test.py  # #291: ASRPlus callsign bans use Global Ban
python3 scripts/asrplus-ban-fanout-self-test.py         # #291: every ban/unban reaches every hub
python3 scripts/asr-node-ban-callsign-self-test.py      # #291: a node ban also bans its owner on EchoLink and bridges
python3 scripts/asr-global-ban-storage-self-test.py  # #129: skipped wizard bridges = partial, not failure
python3 scripts/asr-beacon-global-ban-self-test.py
python3 scripts/asr-rollback.py self-test             # #129: restored scheduler state stays web-readable
python3 scripts/asr-native-udp-admin-self-test.py
python3 scripts/asr-bridge-control.py --self-test
python3 scripts/asr-ysf-bridge-control.py --self-test
python3 scripts/asr-p25-bridge-control.py self-test
python3 scripts/asr-nxdn-bridge-control.py self-test
python3 scripts/asr-standard-bridge-runtime-self-test.py
python3 scripts/asr-m17-bridge-control.py --self-test
python3 scripts/asr-m17-usrp-connector.py --self-test
node scripts/asr-bridge-dashboard-self-test.mjs
node scripts/asr-client-management-browser-self-test.mjs
node scripts/asr-384-named-drop-browser-self-test.mjs  # #384/#457: exact named-client drop and boundary safety
node scripts/asr-appauth-identity-self-test.mjs  # #457: offline named IAX identity/channel safety
python3 scripts/asr-appauth-dialplan-audit.py --self-test  # #457: safe ASL002 dialplan readiness
python3 scripts/asr-bridge-ui-regression-self-test.py
python3 scripts/asr-zello-client-management-self-test.py
# #134 Netoholics live-accepted fixes (Nov 23-24, 2026). Each lock was proven
# by breaking the fix and watching the test fail; do not weaken these tests.
python3 scripts/asr-m17-relay-loopback-self-test.py
python3 scripts/asr-ysf-own-callsign-self-test.py
python3 scripts/asr-talker-sequence-edge-self-test.py
python3 scripts/asr-radioid-refresh-self-test.py
python3 scripts/asr-dmr-radio-id-callsign-self-test.py
python3 scripts/asr-dmr-kick-tgif-self-test.py
python3 scripts/asr-tgif-user-session.py self-test
python3 scripts/asr-tgif-persistent-monitor-self-test.py
python3 scripts/bridge-relays/asr-tgif-standalone-relay.py --self-test
python3 scripts/asr-zello-kick-mute-self-test.py
python3 scripts/asr-zello-stream-clear-self-test.py
python3 scripts/asr-zello-exact-ban-storage-self-test.py
python3 scripts/asr-bridge-recent-activity-labels-self-test.py  # CONN / DISC / TX
node scripts/asr-bridge-recent-activity-self-test.mjs           # real dashboard code
node scripts/asr-bridge-card-parity-self-test.mjs              # every card: clients, last talker, activity
python3 scripts/asr-bridge-card-parity-self-test.py              # every card: Kick/Ban on every node type
python3 scripts/asr-deployment-source-consistency-self-test.py
# Always test repository Talker code. Never substitute the deployed copy.
if command -v php >/dev/null 2>&1; then
  php scripts/asr-talker-identity-self-test.php
  php scripts/asr-astdb-reload-self-test.php
  php scripts/asr-talker-history-persistence-self-test.php
  php scripts/asr-friendly-names.php --self-test
elif command -v docker >/dev/null 2>&1 && docker inspect allscan-reimagined-layered-allscan-1 >/dev/null 2>&1; then
  image=$(docker inspect -f '{{.Config.Image}}' allscan-reimagined-layered-allscan-1)
  docker run --rm --entrypoint php -v "$ROOT:/src:ro" -w /src "$image" scripts/asr-talker-identity-self-test.php
  docker run --rm --entrypoint php -v "$ROOT:/src:ro" -w /src "$image" scripts/asr-astdb-reload-self-test.php
  docker run --rm --entrypoint php -v "$ROOT:/src:ro" -w /src "$image" scripts/asr-talker-history-persistence-self-test.php
  docker run --rm --entrypoint php -v "$ROOT:/src:ro" -w /src "$image" scripts/asr-friendly-names.php --self-test
else
  echo 'FAIL: PHP unavailable for Talker identity regression test' >&2
  exit 1
fi
bash scripts/asr-side-by-side-self-test.sh
# Live-container comparison is opt-in. Never inspect an unrelated running node.
if [ "${ASR_CHECK_LIVE_CONTAINER:-0}" = "1" ] && command -v docker >/dev/null 2>&1 && docker inspect allscan-reimagined-layered-allscan-1 >/dev/null 2>&1; then
  python3 scripts/asr-deployment-source-consistency-self-test.py --live
fi
git diff --check
echo 'PASS: Beta 8 bridge + Talker regression gate'
