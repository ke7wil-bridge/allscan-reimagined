#!/bin/bash
set -Eeuo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
VERSION=$(sed -n 's/^[[:space:]]*"version":[[:space:]]*"\([^"]*\)".*/\1/p' "$ROOT/package.json" | head -1)
VERSION_LABEL="v$(printf '%s' "$VERSION" | sed -E 's/-beta\.([0-9]+)/ Beta \1/; s/-rc\.([0-9.]+)/ RC.\1/; s/-test/ Test/; s/-/ /g')"
case "$VERSION" in
  *-rc.*) PUBLIC_BETA_LABEL="RC.${VERSION#*-rc.}" ;;
  *) PUBLIC_BETA_LABEL="Beta ${VERSION#*-beta.}" ;;
esac
OUT="$ROOT/release"
STAGE="$OUT/allscan-reimagined-$VERSION"
PACKAGE="$OUT/allscan-reimagined-$VERSION.tar.gz"
RELEASE_NOTES="$ROOT/release-notes/v${VERSION}.md"
TERMINAL_UPDATE_COMMAND='curl -fsSLo /tmp/asr-bootstrap.sh https://raw.githubusercontent.com/ke7wil-bridge/allscan-reimagined/main/bootstrap.sh && sudo bash /tmp/asr-bootstrap.sh'

MODE=full
GROUP=
if [ "$#" -ne 0 ]; then
  # Only the reviewed GitHub workflow can select partial execution. Ordinary
  # invocations always run the complete source and package gates.
  [ "${GITHUB_ACTIONS:-}" = true ] && [ -n "${GITHUB_SHA:-}" ] &&
    [ "$(git -C "$ROOT" rev-parse HEAD)" = "$GITHUB_SHA" ] || {
      echo "CI release modes require the exact GitHub checkout." >&2; exit 2;
    }
  case "$1:$#" in
    --ci-group:2)
      [ "${GITHUB_JOB:-}" = regression ] || exit 2
      MODE=ci-group
      GROUP=$2 ;;
    --ci-package:1)
      [ "${GITHUB_JOB:-}" = build-and-test ] &&
        [ "${ASR_CI_APPROVAL_RESULT:-}" = success ] &&
        [ "${ASR_CI_REGRESSION_RESULT:-}" = success ] || {
          echo "Required approval and all regression jobs must pass before packaging." >&2; exit 2;
        }
      MODE=ci-package ;;
    *) echo "Unsupported release gate mode." >&2; exit 2 ;;
  esac
  # CI must exercise full scenarios, not optional developer smoke modes.
  unset ASR_SORT_SMOKE ASR_TOUCH_TEST
fi

command -v pnpm >/dev/null 2>&1 || { echo "pnpm is required." >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "python3 is required." >&2; exit 1; }
command -v node >/dev/null 2>&1 || { echo "node is required." >&2; exit 1; }
if [ "${GITHUB_ACTIONS:-}" = true ]; then
  command -v php >/dev/null 2>&1 || { echo "CI requires PHP." >&2; exit 1; }
fi
# Diagnostics preserve stdout and exit status, including nested shell gates.
if [ "${GITHUB_ACTIONS:-}" = true ]; then
  . "$ROOT/scripts/asr-ci-timing.sh"
fi

[ -n "$VERSION" ] || { echo "package.json version is missing." >&2; exit 1; }
[ -f "$RELEASE_NOTES" ] || { echo "Release notes are missing: $RELEASE_NOTES" >&2; exit 1; }
grep -Fqx "$TERMINAL_UPDATE_COMMAND" "$RELEASE_NOTES" || {
  echo "Release notes must include the supported terminal installation/update command." >&2
  exit 1
}

COMPAT_VERSIONS="v1.02 v1.03 v1.04 v1.05 v1.06 v1.07 v1.08 v1.09 v1.10 v1.14"
COMPAT_FILES=$(cat <<'EOF'
LICENSE
asr-instructions/index.php
asr-settings/index.php
asr-settings/rollback-status.php
asr-settings/settings-controller.php
astapi/AMI.php
astapi/asrAmiGuard.php
astapi/asrEchoLink.php
astapi/asrTalkerIdentity.php
astapi/cmd.php
astapi/server.php
css/asr-admin.css
echolink-lookup/index.php
include/CfgModel.php
include/UserModel.php
include/asrBridgeStatus.php
include/asrCpuTemperature.php
include/asrFavorites.php
include/asrLinkState.php
include/asrPasskeys.php
include/asrPerformanceContract.php
include/asrRuntime.php
include/common.php
include/dbUtils.php
js/asr-cmd-buttons-config.js
js/asr-favorites-config.js
lookup/index.php
performance/index.php
tgif/index.php
user/settings/index.php
EOF
)
COMPAT_MANIFEST=$(
  for compat_version in $COMPAT_VERSIONS; do
    while IFS= read -r compat_file; do
      printf 'allscan-%s/%s\n' "$compat_version" "$compat_file"
    done <<< "$COMPAT_FILES"
    if [ "$compat_version" = "v1.05" ] || [ "$compat_version" = "v1.06" ] || [ "$compat_version" = "v1.07" ] || [ "$compat_version" = "v1.08" ] || [ "$compat_version" = "v1.09" ] || [ "$compat_version" = "v1.10" ] || [ "$compat_version" = "v1.14" ]; then
      printf 'allscan-%s/lookup/network-graph.php\n' "$compat_version"
      printf 'allscan-%s/lookup/node-info.php\n' "$compat_version"
    fi
    if [ "$compat_version" = "v1.06" ] || [ "$compat_version" = "v1.07" ] || [ "$compat_version" = "v1.08" ] || [ "$compat_version" = "v1.09" ] || [ "$compat_version" = "v1.10" ] || [ "$compat_version" = "v1.14" ]; then
      printf 'allscan-%s/_tools/runSchedule.php\n' "$compat_version"
      printf 'allscan-%s/include/scheduleUtils.php\n' "$compat_version"
    fi
  done | LC_ALL=C sort
)
ACTUAL_COMPAT_MANIFEST=$(cd "$ROOT/compat" && find . -type f -print | sed 's#^\./##' | LC_ALL=C sort)
[ -z "$(find "$ROOT/compat" -type l -print -quit)" ] || {
  echo "compat contains a symlink; refusing to package it." >&2
  exit 1
}
[ "$ACTUAL_COMPAT_MANIFEST" = "$COMPAT_MANIFEST" ] || {
  echo "compat file manifest changed; review it before packaging." >&2
  printf '%s\n' "$ACTUAL_COMPAT_MANIFEST" >&2
  exit 1
}

for file in asr-api.php src/lib/allscanLive.ts \
  compat/allscan-v1.02/include/common.php \
  compat/allscan-v1.03/include/common.php \
  compat/allscan-v1.04/include/common.php \
  compat/allscan-v1.05/include/common.php \
  compat/allscan-v1.06/include/common.php \
  compat/allscan-v1.07/include/common.php \
  compat/allscan-v1.08/include/common.php \
  compat/allscan-v1.09/include/common.php \
  compat/allscan-v1.10/include/common.php \
  compat/allscan-v1.14/include/common.php; do
  if ! grep -Fq "$VERSION_LABEL" "$ROOT/$file"; then
    echo "$file does not contain expected version label: $VERSION_LABEL" >&2
    exit 1
  fi
done
grep -Fq 'SCRIPT_DIR/package.json' "$ROOT/install.sh" || {
  echo "install.sh must read its version from the release manifest." >&2
  exit 1
}
grep -Fq "const ASR_VERSION = '$VERSION';" "$ROOT/asr-api.php" || {
  echo "asr-api.php ASR_VERSION does not match package.json version: $VERSION" >&2
  exit 1
}
grep -Fq "version: '$VERSION'" "$ROOT/src/config/whatsNew.ts" || {
  echo "What's New version does not match package.json: $VERSION" >&2
  exit 1
}
grep -Fq '<title>AllScan Reimagined</title>' "$ROOT/index.html" || {
  echo "index.html must use the generic pre-configuration browser title." >&2
  exit 1
}
grep -Fq "This archive is **$PUBLIC_BETA_LABEL**" "$ROOT/README.md" || {
  echo "README.md public release wording does not match: $PUBLIC_BETA_LABEL" >&2
  exit 1
}
for compat_version in $COMPAT_VERSIONS; do
  grep -Fq "<p>$PUBLIC_BETA_LABEL keeps the original AllScan" \
    "$ROOT/compat/allscan-$compat_version/asr-instructions/index.php" || {
    echo "Help public release wording does not match: $PUBLIC_BETA_LABEL ($compat_version)" >&2
    exit 1
  }
done
run_core() (
pnpm lint
python3 "$ROOT/scripts/asr-ci-shards-self-test.py"
python3 "$ROOT/scripts/asr-bootstrap-self-test.py"
python3 "$ROOT/scripts/asr-updater-self-test.py"
python3 -I "$ROOT/scripts/asr-maintenance-coordinator-self-test.py"
python3 -I "$ROOT/scripts/asr-maintenance-adapters-self-test.py"
python3 -I "$ROOT/scripts/asr-maintenance-writer-self-test.py"
python3 -I "$ROOT/scripts/asr-maintenance-interactive-self-test.py"
python3 -I "$ROOT/scripts/asr-maintenance-apt-self-test.py"
python3 -I "$ROOT/scripts/asr-maintenance-m17-proof-self-test.py"
python3 -I "$ROOT/scripts/asr-maintenance-m17-adapter-self-test.py"
python3 "$ROOT/scripts/asr-updater-api-self-test.py"
python3 "$ROOT/scripts/asr-stock-allscan.py" self-test
python3 "$ROOT/scripts/asr-packaged-allscan-self-test.py"
python3 "$ROOT/scripts/asr-allscan-v106-migrate.py" self-test
python3 "$ROOT/scripts/asr-rollback.py" self-test
python3 "$ROOT/scripts/asr-installer-rollback-self-test.py" --self-test
python3 "$ROOT/scripts/asr-bridge-control.py" --self-test
python3 "$ROOT/scripts/asr-net-bridge-mode-control-self-test.py"
python3 "$ROOT/scripts/asr-bridge-endpoint-collisions-self-test.py"
python3 "$ROOT/scripts/asr-standard-node-reservation-self-test.py"
python3 "$ROOT/scripts/asr-net-bridge-mode-self-test.py"
python3 "$ROOT/scripts/asr-net-bridge-plumbing-acceptance.py" --self-test
python3 "$ROOT/scripts/asr-bridge-setup-helper-self-test.py"
python3 "$ROOT/scripts/asr-beacon-setup-self-test.py"
python3 "$ROOT/scripts/asr-beacon-install-self-test.py"
python3 "$ROOT/scripts/asr-native-install-journal-self-test.py"
python3 "$ROOT/scripts/asr-native-install-process-self-test.py"
python3 "$ROOT/scripts/asr-native-runtime-cache-self-test.py"
python3 "$ROOT/scripts/asr-beacon-update-check-self-test.py"
python3 "$ROOT/scripts/asr-beacon-runtime-update-self-test.py"
python3 "$ROOT/scripts/asr-beacon-automatic-update-self-test.py"
python3 "$ROOT/scripts/asr-beacon-update-notify-self-test.py"
python3 "$ROOT/scripts/asr-beacon-status-self-test.py"
python3 "$ROOT/scripts/asr-beacon-control-self-test.py"
python3 "$ROOT/scripts/asr-beacon-control-permission-self-test.py"
python3 "$ROOT/scripts/asr-bridge-setup-dmr-self-test.py"
python3 "$ROOT/scripts/asr-bridge-setup-dmr-net-self-test.py"
python3 "$ROOT/scripts/asr-dmr-network-self-test.py"
python3 "$ROOT/scripts/asr-connect-announcements-self-test.py"
python3 "$ROOT/scripts/asr-bridge-renumber-self-test.py"
python3 "$ROOT/scripts/asr-retired-reflector-absence-self-test.py"
python3 "$ROOT/scripts/asr-urf-absence-self-test.py"
python3 "$ROOT/scripts/asr-bridge-audio-telemetry.py" --self-test
node "$ROOT/scripts/asr-net-bridge-mode-order-self-test.mjs"
node "$ROOT/scripts/asr-bridge-install-browser-self-test.mjs"
# Exercise both Beacon activation paths on every supported Settings controller.
for compat in 1.02 1.03 1.04 1.05 1.06 1.07 1.08 1.09 1.10 1.14; do
  node "$ROOT/scripts/asr-bridge-install-browser-self-test.mjs" --beacon --compat="$compat"
  node "$ROOT/scripts/asr-bridge-install-browser-self-test.mjs" --beacon --auto-activate --compat="$compat"
done
python3 "$ROOT/scripts/asr-global-ban-storage-self-test.py"
python3 "$ROOT/scripts/asr-standalone-admin-self-test.py"
python3 "$ROOT/scripts/asr-native-udp-admin-self-test.py"
python3 "$ROOT/scripts/asr-bridge-kick-filter-self-test.py"
python3 "$ROOT/scripts/asr-bridge-card-parity-self-test.py"
python3 "$ROOT/scripts/asr-zello-client-management-self-test.py"
python3 "$ROOT/scripts/asr-asl-ban-self-test.py"
python3 "$ROOT/scripts/asrplus-agent-ban-routing-self-test.py"
python3 "$ROOT/scripts/asrplus-ban-fanout-self-test.py"
python3 "$ROOT/scripts/asr-node-ban-callsign-self-test.py"
python3 "$ROOT/scripts/asr-ysf-bridge-control.py" --self-test
python3 "$ROOT/scripts/asr-bridge-stale-status-self-test.py"
python3 "$ROOT/scripts/asr-dmr-radio-id-callsign-self-test.py"
python3 "$ROOT/scripts/asr-m17-relay-loopback-self-test.py"
python3 "$ROOT/scripts/asr-dmr-kick-tgif-self-test.py"
python3 "$ROOT/scripts/asr-tgif-user-session.py" self-test
python3 "$ROOT/scripts/bridge-relays/asr-tgif-standalone-relay.py" --self-test
python3 "$ROOT/scripts/asr-dmr-admin-lock-self-test.py"
python3 "$ROOT/scripts/asr-zello-kick-mute-self-test.py"
python3 "$ROOT/scripts/asr-zello-stream-clear-self-test.py"
python3 "$ROOT/scripts/asr-zello-exact-ban-storage-self-test.py"
python3 "$ROOT/scripts/asr-bridge-recent-activity-labels-self-test.py"
python3 "$ROOT/scripts/asr-bridge-link-events-self-test.py"
python3 "$ROOT/scripts/asr-bridge-conn-events-all-cards-self-test.py"
python3 "$ROOT/scripts/asr-net-bridge-link-events-self-test.py"
python3 "$ROOT/scripts/asr-install-preflight-self-test.py"
python3 "$ROOT/scripts/asr-install-diagnostics-self-test.py"
python3 "$ROOT/scripts/asr-p25-bridge-control.py" self-test
python3 "$ROOT/scripts/asr-nxdn-bridge-control.py" self-test
python3 "$ROOT/scripts/asr-ambe-usb-server.py" --self-test
python3 "$ROOT/scripts/asr-standard-bridge-runtime-self-test.py"
python3 "$ROOT/scripts/asr-m17-bridge-control.py" --self-test
python3 "$ROOT/scripts/asr-m17-usrp-connector.py" --self-test
python3 "$ROOT/scripts/asr-bridge-setup-m17-self-test.py"
python3 "$ROOT/scripts/asr-reapply-m17-selection-self-test.py"
python3 "$ROOT/scripts/asr-reapply-apache-self-test.py"
python3 "$ROOT/scripts/asr-node-diagnostics.py" --self-test
python3 "$ROOT/scripts/asr-asterisk-queue-self-test.py"
python3 "$ROOT/scripts/asr-asterisk-cursor-self-test.py"
python3 "$ROOT/scripts/asr-asterisk-container-cursor-self-test.py"
python3 "$ROOT/scripts/asr-asterisk-backlog-self-test.py"
python3 "$ROOT/scripts/asr-alert-state-self-test.py"
python3 "$ROOT/scripts/asr-broadcastify-health-self-test.py"
python3 "$ROOT/scripts/asr-echolink-module-health-self-test.py"
python3 "$ROOT/scripts/asr-echolink-session-self-test.py"
python3 "$ROOT/scripts/asr-echolink-docker-transport-self-test.py"
python3 "$ROOT/scripts/asr-echolink-docker-feed-self-test.py"
python3 "$ROOT/scripts/asr-echolink-docker-service-self-test.py"
python3 "$ROOT/scripts/asr-echolink-docker-service-install-self-test.py"
python3 "$ROOT/scripts/asr-echolink-setup-self-test.py"
python3 "$ROOT/scripts/asr-echolink-ui-api-self-test.py"
python3 "$ROOT/scripts/asr-version-drift-self-test.py"
python3 "$ROOT/scripts/asr-config-export-self-test.py"
node "$ROOT/scripts/asr-config-backup-browser-self-test.mjs"
python3 "$ROOT/scripts/asr-apache-listeners.py" self-test
python3 "$ROOT/scripts/asr-docker-trust-proxy.py" self-test
python3 "$ROOT/scripts/asr-standard-bridge-repair.py" --self-test
python3 "$ROOT/scripts/asr-patch-html-nullability.py" --self-test
TMPDIR=$(python3 -c 'import os; print(os.path.realpath("/tmp"))') \
  python3 "$ROOT/scripts/asr-container-provisioning-self-test.py"
python3 "$ROOT/scripts/asr-container-updater-self-test.py"
python3 "$ROOT/scripts/asr-fixed-bridge-recovery.py" --self-test
python3 "$ROOT/scripts/asr-bridge-lifecycle.py" self-test
python3 "$ROOT/scripts/asr-startup-bridge-summary.py" --self-test
bash -n "$ROOT/bootstrap.sh"
bash -n "$ROOT/install.sh"
sh -n "$ROOT/scripts/asr-asterisk-read.sh"
sh "$ROOT/scripts/asr-asterisk-read.sh" --self-test
sh -n "$ROOT/scripts/asr-reboot-helper.sh"
sh "$ROOT/scripts/asr-reboot-helper.sh" --self-test

)

run_dashboard() (
node "$ROOT/scripts/asr-bridge-dashboard-self-test.mjs"
node "$ROOT/scripts/asr-325-flicker-browser-self-test.mjs"
node "$ROOT/scripts/asr-client-management-browser-self-test.mjs"
node "$ROOT/scripts/asr-beacon-dashboard-browser-self-test.mjs"
node "$ROOT/scripts/asr-612-bridge-removal-browser-self-test.mjs"
python3 "$ROOT/scripts/beta86-talker-parity-self-test.py"
node "$ROOT/scripts/asr-bridge-recent-activity-self-test.mjs"
node "$ROOT/scripts/asr-bridge-card-parity-self-test.mjs"
node "$ROOT/scripts/asr-mobile-layout-browser-self-test.mjs"
node "$ROOT/scripts/asr-sticky-header-browser-self-test.mjs"
node "$ROOT/scripts/asr-system-health-browser-self-test.mjs"
python3 "$ROOT/scripts/asr-sticky-header-account-self-test.py" "$ROOT/asr-api.php"
python3 "$ROOT/scripts/asr-bridge-ui-regression-self-test.py"
python3 "$ROOT/scripts/asr-dashboard-auth-gate-self-test.py"
python3 "$ROOT/scripts/asr-post-reboot-health-self-test.py"
python3 "$ROOT/scripts/asr-health-integrity-completion-self-test.py"
python3 "$ROOT/qa/disposable-node/asr-qa-gate-self-test.py"
python3 "$ROOT/qa/issue130/qualify.py" --self-test
bash "$ROOT/scripts/asr-integrity-large-asset-self-test.sh"
python3 "$ROOT/scripts/asr-frontend-lock.py" self-test
python3 "$ROOT/scripts/asr-docker-frontend-monitor.py" --self-test
python3 "$ROOT/scripts/asr-design-lock-approval.py" --self-test
python3 "$ROOT/scripts/asr-bridge-admin-controls-self-test.py"
python3 "$ROOT/scripts/asr-standalone-admin-self-test.py"
python3 "$ROOT/scripts/asr-ysf-client-management-self-test.py"
python3 "$ROOT/scripts/asr-zello-client-management-self-test.py"
python3 "$ROOT/scripts/asr-dmr-roster-stability-self-test.py"

)

run_favorites() (
node "$ROOT/scripts/asr-favorites-placement-self-test.mjs"
node --experimental-strip-types "$ROOT/scripts/asr-favorite-connection-names-self-test.mjs"
node --experimental-strip-types "$ROOT/scripts/asr-dashboard-interaction-self-test.mjs"
node --experimental-strip-types "$ROOT/scripts/asr-read-refresh-self-test.mjs"
node --experimental-strip-types "$ROOT/scripts/asr-dashboard-query-self-test.mjs"
node --experimental-strip-types "$ROOT/scripts/asr-fast-card-poll-self-test.mjs"
node --experimental-strip-types "$ROOT/scripts/asr-recent-talker-identity-self-test.mjs"
node "$ROOT/scripts/asr-fast-card-api-self-test.mjs"
node "$ROOT/scripts/asr-favorite-connection-names-browser-self-test.mjs"
node "$ROOT/scripts/asr-favorites-palette-browser-self-test.mjs"
node "$ROOT/scripts/asr-favorites-recovery-self-test.mjs"
python3 "$ROOT/scripts/asr-protected-config-metadata.py" --self-test
bash "$ROOT/scripts/asr-side-by-side-self-test.sh"
python3 "$ROOT/scripts/asr-favorites-update.py" --self-test
python3 "$ROOT/scripts/asr-favorites-manager.py" --self-test
python3 "$ROOT/scripts/asr-favorites-order-self-test.py"
python3 "$ROOT/scripts/asr-favorites-source.py" --self-test
python3 "$ROOT/scripts/asr-favorites-legacy-recovery-self-test.py"
python3 "$ROOT/scripts/asr-loopback-validate.py" --self-test
python3 "$ROOT/scripts/asr-loopback-validate-integration-self-test.py"
# Exercises asr-configure.sh, which needs PHP like the PHP self-tests above.
if command -v php >/dev/null 2>&1; then
  python3 "$ROOT/scripts/asr-installer-prompts-self-test.py"
fi
python3 "$ROOT/scripts/asr-instructions-self-test.py"
python3 "$ROOT/scripts/asr-stock-count-helper.py" --self-test
node "$ROOT/scripts/asr-lookup-map-browser-self-test.mjs"
node "$ROOT/scripts/asr-support-self-test.mjs"
node "$ROOT/scripts/asr-cpu-temperature-consumers-self-test.mjs"
node "$ROOT/scripts/asr-update-dialog-self-test.mjs"
node "$ROOT/scripts/asr-custom-command-buttons-self-test.mjs"
node "$ROOT/scripts/asr-maintenance-regression-self-test.mjs"
python3 "$ROOT/scripts/asr-deployment-source-consistency-self-test.py"

)

run_bridge() (
# Unified bridge gate: includes Thomas's protocol, roster, Kick/Ban,
# relay identity, Recent Activity and real-dashboard behavioral blockers.
sh "$ROOT/scripts/asr-beta8-bridge-regression-self-test.sh"
sh "$ROOT/scripts/asrplus-security-regression-self-test.sh"

)

run_misc() (
# Regression tests that had fallen out of the gate (Dec 2026 coverage audit).
# asr-test-inventory-self-test.py keeps every test file wired in from now on.
python3 "$ROOT/scripts/asr-test-inventory-self-test.py"
python3 "$ROOT/scripts/asr-hub-voip-sysctl-self-test.py"
python3 "$ROOT/scripts/asr-zello-state-retention-self-test.py"
python3 "$ROOT/scripts/asr-zello-egress-container-self-test.py"
python3 "$ROOT/scripts/asr-zello-container-network-self-test.py"
python3 "$ROOT/scripts/asr-zello-docker-lifecycle-self-test.py"
python3 "$ROOT/scripts/asr-zello-docker-broker-self-test.py"
python3 "$ROOT/scripts/asr-zello-updater-self-test.py"
php -d zend.assertions=1 -d assert.exception=1 "$ROOT/scripts/asr-performance-contract-self-test.php"
php "$ROOT/scripts/asr-dmr-net-status-calls-self-test.php"
php "$ROOT/scripts/asr-cpu-temperature-self-test.php"
python3 "$ROOT/scripts/asr-authoritative-feed-self-test.py"
python3 "$ROOT/scripts/asr-bridge-setup-core-self-test.py"
python3 "$ROOT/scripts/asr-integrity-master-version-self-test.py"
python3 "$ROOT/scripts/asr-issue-154-settings-permissions-self-test.py"
python3 "$ROOT/scripts/asr-settings-container-rollback-self-test.py"
python3 "$ROOT/scripts/asr-low-memory-recovery-self-test.py"
python3 "$ROOT/scripts/asr-managed-dmr-net-control-self-test.py"
python3 "$ROOT/scripts/asr-dmr-net-networks-self-test.py"
python3 "$ROOT/scripts/asr-dmr-proxy-refresh-self-test.py"
python3 "$ROOT/scripts/asr-dmr-empty-roster-self-test.py"
python3 "$ROOT/runtime/dmr/asr-tgif-dmr-proxy.py" --self-test
python3 "$ROOT/scripts/asr-stock-admin-bootstrap-self-test.py"
python3 "$ROOT/scripts/asrplus-hub-label-self-test.py"
python3 "$ROOT/scripts/asrplus-relay-parity-self-test.py"
# ASRPlus (asrplus/): every asrplus/tests/test_*.py runs here.
python3 -m unittest discover -s "$ROOT/asrplus/tests" -p 'test_*.py'
php "$ROOT/scripts/asr-astapi-timing-self-test.php"
php "$ROOT/scripts/asr-bridge-audio-meter-self-test.php"
node "$ROOT/scripts/asr-connection-description-link-self-test.mjs"
node "$ROOT/scripts/asr-207-dashboard-modal-self-test.mjs"
# Actual public-node connectivity is operator-dependent; see manual-tests.txt.
node "$ROOT/scripts/asr-207-bubble-browser-self-test.mjs"
node "$ROOT/scripts/asr-lookup-bubble-self-test.mjs"
node "$ROOT/scripts/asr-settings-redesign-self-test.mjs"
node "$ROOT/scripts/asr-settings-tabs-self-test.mjs"
sh "$ROOT/scripts/asr-settings-tabs-browser-self-test.sh"
node "$ROOT/scripts/asr-support-browser-self-test.mjs"
node "$ROOT/scripts/asr-issue-155-browser-self-test.mjs"
node "$ROOT/scripts/asr-favorites-legacy-recovery-browser-self-test.mjs"
node "$ROOT/scripts/asr-six-talkers-browser-self-test.mjs"
node "$ROOT/scripts/asr-johnny2-navigation-favorites-browser-self-test.mjs"
node "$ROOT/scripts/asr-st-asl-parity-browser-self-test.mjs"

)

run_commands() (
node "$ROOT/scripts/asr-384-named-drop-browser-self-test.mjs"
node "$ROOT/scripts/asr-384-connection-commands-browser-self-test.mjs"
node "$ROOT/scripts/asr-passkeys-browser-self-test.mjs"
node "$ROOT/scripts/asr-449-ai-protocol-self-test.mjs"
php "$ROOT/scripts/asr-449-assistant-self-test.php"
node "$ROOT/scripts/asr-449-assistant-browser-self-test.mjs"
node --experimental-strip-types "$ROOT/scripts/asr-449-assistant-voice-self-test.mjs"

)

run_responsive() (
if [ "$#" -eq 0 ]; then
  node "$ROOT/scripts/asr-384-responsive-connections-browser-self-test.mjs"
else
  node "$ROOT/scripts/asr-384-responsive-connections-browser-self-test.mjs" --ci-theme "$1"
fi

)

run_php() (
if command -v php >/dev/null 2>&1; then
	for compat_version in $COMPAT_VERSIONS; do
		for compat_file in AMI.php asrAmiGuard.php cmd.php server.php asrEchoLink.php asrTalkerIdentity.php; do
			php -l "$ROOT/compat/allscan-$compat_version/astapi/$compat_file" >/dev/null
		done
	done
	for compat_version in $COMPAT_VERSIONS; do
		php -d zend.assertions=1 -d assert.exception=1 "$ROOT/scripts/asr-link-state-self-test.php" "$ROOT/compat/allscan-$compat_version/include/asrLinkState.php"
	done
	# Optional passkey sign-in (issue #434): one shared module in every layer.
	for compat_version in $COMPAT_VERSIONS; do
		cmp -s "$ROOT/compat/allscan-v1.07/include/asrPasskeys.php" "$ROOT/compat/allscan-$compat_version/include/asrPasskeys.php" \
			|| { echo "asrPasskeys.php differs in allscan-$compat_version." >&2; exit 1; }
		php -l "$ROOT/compat/allscan-$compat_version/include/asrPasskeys.php" >/dev/null
	done
	python3 "$ROOT/scripts/asr-passkeys-self-test.py" "$ROOT/compat/allscan-v1.07/include"
	php "$ROOT/scripts/asr-bridge-clients.php" --self-test
  php "$ROOT/scripts/asr-settings-bridge-self-test.php"
  for compat_version in $COMPAT_VERSIONS; do
    php "$ROOT/scripts/asr-user-delete-self-test.php" "$ROOT/compat/allscan-$compat_version/include/UserModel.php" json
    php "$ROOT/scripts/asr-user-delete-self-test.php" "$ROOT/compat/allscan-$compat_version/include/UserModel.php" legacy
  done
  php "$ROOT/scripts/asr-bridge-status-privacy-self-test.php"
  php "$ROOT/scripts/asr-echolink-self-test.php"
  php "$ROOT/scripts/asr-echolink-session-self-test.php"
  php "$ROOT/scripts/asr-talker-identity-self-test.php"
  php "$ROOT/scripts/asr-talker-history-persistence-self-test.php"
  php "$ROOT/scripts/asr-favorites-discovery-self-test.php"
  php "$ROOT/scripts/asr-runtime-source-self-test.php"
  php "$ROOT/scripts/asr-zello-connection-count-self-test.php"
  php "$ROOT/scripts/asr-lookup-map-self-test.php"
  php "$ROOT/scripts/asr-access-policy-self-test.php"
  php "$ROOT/scripts/asr-ami-guard-self-test.php"
else
  echo "PHP is not available locally; packaged PHP tests must pass on the target node."
fi

)

# Source groups retain original order for ordinary local builds. GitHub runs
# these in separate hosted jobs; shared fixtures stay sequential within each.
run_all_source_tests() {
  run_core
  run_dashboard
  run_favorites
  run_bridge
  run_misc
  run_commands
  run_responsive
  run_php
}

case "$MODE" in
  full) run_all_source_tests ;;
  ci-group)
    case "$GROUP" in
      core) run_core ;;
      dashboard) run_dashboard ;;
      favorites) run_favorites ;;
      bridge) run_bridge ;;
      misc) run_misc ;;
      commands) run_commands ;;
      responsive-0|responsive-1|responsive-2|responsive-3|responsive-4)
        run_responsive "${GROUP#responsive-}" ;;
      php) run_php ;;
      *) echo "Unknown release regression group: $GROUP" >&2; exit 2 ;;
    esac
    echo "ASR regression group $GROUP passed"
    exit 0 ;;
  ci-package) ;; # Workflow dependency gate already verified every source group.
esac

rm -rf "$STAGE"
mkdir -p "$STAGE/payload/web" "$STAGE/payload/server" "$STAGE/payload/bin" "$STAGE/payload/scripts"
mkdir -p "$STAGE/payload/compat"
mkdir -p "$STAGE/payload/public/js" "$STAGE/payload/personalization" "$STAGE/container"
mkdir -p "$STAGE/docs"
mkdir -p "$STAGE/release-notes"

cd "$ROOT"
ASR_BASE_PATH=/asr/ pnpm run build
cp -a dist/. "$STAGE/payload/web/"
find "$STAGE/payload/web" -maxdepth 1 -type f \
  ! -name 'index.html' \
  ! -name 'favicon-bolt-r-c.png' \
  ! -name 'asr-logo-bright-r-tight.png' \
  ! -name 'bolt-test-tight.png' \
  -delete
# Pin the exact qualified bundle, outside the live web tree. Never generate on a node during repair.
python3 scripts/asr-frontend-lock.py generate "$STAGE/payload/web" "$STAGE/payload/frontend-manifest.json"
python3 scripts/asr-frontend-lock.py verify "$STAGE/payload/frontend-manifest.json" "$STAGE/payload/web"
install -m 755 scripts/asr-frontend-lock.py "$STAGE/payload/scripts/asr-frontend-lock.py"
install -m 755 scripts/asr-docker-frontend-monitor.py "$STAGE/payload/scripts/asr-docker-frontend-monitor.py"
# ASRPlus rides every ASR release (covered by the release signature). install.sh
# updates it on nodes where the ASRPlus package is already installed; never installs it.
sh asrplus/package/assemble.sh "$(cat asrplus/VERSION)" "$STAGE/payload/asrplus"
install -m 644 asr-api.php "$STAGE/payload/server/asr-api.php"
install -m 755 allscan_wt_clients.sh "$STAGE/payload/bin/allscan_wt_clients.sh"
install -m 755 scripts/asr-configure.sh "$STAGE/payload/scripts/asr-configure.sh"
install -m 755 scripts/asr-stock-admin-bootstrap.php "$STAGE/payload/scripts/asr-stock-admin-bootstrap.php"
install -m 755 scripts/asr-reapply.sh "$STAGE/payload/scripts/asr-reapply.sh"
install -m 755 scripts/asr-node-diagnostics.py "$STAGE/payload/scripts/asr-node-diagnostics.py"
for diagnostic_script in \
  asr-alert-state.py asr-alert-state-self-test.py \
  asr-broadcastify-health.py asr-broadcastify-health-self-test.py \
  asr-echolink-module-health.py asr-echolink-module-health-self-test.py \
  asr-post-reboot-health.py asr-post-reboot-health-self-test.py asr-health-integrity-completion-self-test.py \
  asr-version-drift.py asr-version-drift-self-test.py \
  asr-config-export.py asr-config-export-self-test.py; do
  install -m 755 "scripts/$diagnostic_script" "$STAGE/payload/scripts/$diagnostic_script"
done
install -m 755 scripts/asr-integrity-check.sh "$STAGE/payload/scripts/asr-integrity-check.sh"
install -m 755 scripts/asr-protected-config-metadata.py "$STAGE/payload/scripts/asr-protected-config-metadata.py"
install -m 755 scripts/asr-asterisk-read.sh "$STAGE/payload/scripts/asr-asterisk-read.sh"
install -m 755 scripts/asr-reboot-helper.sh "$STAGE/payload/scripts/asr-reboot-helper.sh"
install -m 755 scripts/asr-friendly-names.php "$STAGE/payload/scripts/asr-friendly-names.php"
install -m 755 scripts/asr-bridge-clients.php "$STAGE/payload/scripts/asr-bridge-clients.php"
install -m 755 scripts/asr-tgif-user-session.py "$STAGE/payload/scripts/asr-tgif-user-session.py"
install -m 755 scripts/asr-apache-listeners.py "$STAGE/payload/scripts/asr-apache-listeners.py"
install -m 755 scripts/asr-standard-bridge-repair.py "$STAGE/payload/scripts/asr-standard-bridge-repair.py"
install -m 755 scripts/asr-global-ban.py "$STAGE/payload/scripts/asr-global-ban.py"
install -m 755 scripts/asr-native-udp-admin.py "$STAGE/payload/scripts/asr-native-udp-admin.py"
# Bridge-path Kick/Ban for YSF, P25, NXDN and M17 (#708).
for kick_script in asr_kick_admin.py asr-bridge-kick-filter.py asr-bridge-kick-filter-setup.py; do
  install -m 755 "scripts/$kick_script" "$STAGE/payload/scripts/$kick_script"
done
mkdir -p "$STAGE/payload/ops/talker-authority"
install -m 644 ops/talker-authority/allscan-reimagined-echolink-session.service "$STAGE/payload/ops/talker-authority/"
install -m 644 ops/talker-authority/allscan-reimagined-echolink-docker-641890.service "$STAGE/payload/ops/talker-authority/"
install -m 644 ops/talker-authority/allscan-reimagined-echolink-watchdog-641890.service ops/talker-authority/allscan-reimagined-echolink-watchdog-641890.timer "$STAGE/payload/ops/talker-authority/"
mkdir -p "$STAGE/payload/ops/native-udp-admin"
install -m 644 ops/native-udp-admin/allscan-reimagined-native-admin@.service "$STAGE/payload/ops/native-udp-admin/allscan-reimagined-native-admin@.service"
# RadioID refresh is operator opt-in. Package tooling only; never install or enable it here.
mkdir -p "$STAGE/payload/ops/radioid"
install -m 755 scripts/asr-radioid-refresh.py "$STAGE/payload/ops/radioid/asr-radioid-refresh.py"
install -m 755 scripts/asr-radioid-refresh-self-test.py "$STAGE/payload/ops/radioid/asr-radioid-refresh-self-test.py"
for radioid_file in README.md asr-radioid-refresh.service asr-radioid-refresh.timer compose.radioid.yml; do
  install -m 644 "ops/radioid/$radioid_file" "$STAGE/payload/ops/radioid/$radioid_file"
done
install -m 755 scripts/asr-asl-ban.py "$STAGE/payload/scripts/asr-asl-ban.py"
install -m 755 scripts/asr-echolink-setup.py "$STAGE/payload/scripts/asr-echolink-setup.py"
install -m 755 scripts/asr-echolink-setup-self-test.py "$STAGE/payload/scripts/asr-echolink-setup-self-test.py"
install -m 755 scripts/asr-zello-session-patch.py "$STAGE/payload/scripts/asr-zello-session-patch.py"
install -m 755 scripts/asr-standalone-admin.py "$STAGE/payload/scripts/asr-standalone-admin.py"
install -m 755 scripts/asr-manager-perms.sh "$STAGE/payload/scripts/asr-manager-perms.sh"
install -m 755 scripts/asr-favorites-permissions.sh "$STAGE/payload/scripts/asr-favorites-permissions.sh"
install -m 755 scripts/asr-patch-connected-clients.py "$STAGE/payload/scripts/asr-patch-connected-clients.py"
install -m 755 scripts/asr-migrate-tgif-environment.py "$STAGE/payload/scripts/asr-migrate-tgif-environment.py"
install -m 755 scripts/asr-patch-allscan-index.py "$STAGE/payload/scripts/asr-patch-allscan-index.py"
install -m 755 scripts/asr-patch-html-nullability.py "$STAGE/payload/scripts/asr-patch-html-nullability.py"
install -m 755 scripts/asr-release-check.py "$STAGE/payload/scripts/asr-release-check.py"
install -m 755 scripts/asr-rollback.py "$STAGE/payload/scripts/asr-rollback.py"
install -m 755 scripts/asr-passkeys.py "$STAGE/payload/scripts/asr-passkeys.py"
install -m 755 scripts/asr-performance-contract-self-test.php "$STAGE/payload/scripts/asr-performance-contract-self-test.php"
install -m 755 scripts/asr-dmr-net-status-calls-self-test.php "$STAGE/payload/scripts/asr-dmr-net-status-calls-self-test.php"
install -m 755 scripts/asr-cpu-temperature-self-test.php "$STAGE/payload/scripts/asr-cpu-temperature-self-test.php"
install -m 755 scripts/asr-installer-rollback-self-test.py "$STAGE/payload/scripts/asr-installer-rollback-self-test.py"
install -m 755 scripts/asr-reapply-apache-self-test.py "$STAGE/payload/scripts/asr-reapply-apache-self-test.py"
install -m 755 scripts/asr-bridge-control.py "$STAGE/payload/scripts/asr-bridge-control.py"
install -m 755 scripts/asr-managed-dmr-net-control.py "$STAGE/payload/scripts/asr-managed-dmr-net-control.py"
for setup_script in asr-bridge-endpoint-collisions.py asr-bridge-setup-core.py asr-m17-hosts-update.py asr-bridge-setup-m17.py asr-bridge-setup-helper.py asr-bridge-renumber.py asr-bridge-renumber-self-test.py asr-provisioning-backend.py asr-bridge-runtime-sources.py asr-bridge-setup-digital.py asr-bridge-setup-digital-render.py asr-bridge-setup-digital-install.py asr-ambe-usb-server.py asr-bridge-setup-dmr.py asr-bridge-setup-dmr-render.py asr-bridge-setup-dmr-install.py asr-bridge-setup-dmr-self-test.py asr-bridge-setup-dmr-net-self-test.py asr-dmr-network-migrate.py asr-dmr-network-self-test.py asr-connect-announcements.py asr-connect-announcements-self-test.py asr-dmr-standalone-admin-adapter.py asr-dmr-net-networks.py asr-bridge-setup-zello.py asr-bridge-setup-zello-install.py asr-bridge-setup-zello-isolated.py asr-bridge-setup-beacon.py asr-bridge-setup-beacon-install.py asr-native-install-journal.py asr-beacon-control.py asr-beacon-global-ban.py; do
  install -m 755 "scripts/$setup_script" "$STAGE/payload/scripts/$setup_script"
done
# ASR-owned isolated runtime support only; no third-party images or source.
for zello_script in asr-zello-service-manager.py asr-zello-service-peer.py asr-zello-channel-proxy.py asr-zello-channel-adapter.py asr-zello-dashboard-stage.py asr-zello-namespace-transport.py asr-zello-usrp-adapter.py asr-zello-runtime-supervisor.py asr-zello-docker-pair.py asr-zello-pair-lifecycle.py asr-zello-egress.py; do
  install -m 755 "scripts/$zello_script" "$STAGE/payload/scripts/$zello_script"
done
install -D -m 644 scripts/systemd/allscan-reimagined-zello-isolated.service "$STAGE/payload/scripts/systemd/allscan-reimagined-zello-isolated.service"
for beacon_script in asr-beacon-update-check.py asr-beacon-update-check-self-test.py asr-beacon-runtime-update.py asr-beacon-runtime-update-self-test.py asr-beacon-automatic-update.py asr-beacon-automatic-update-self-test.py asr-beacon-update-notify.py asr-beacon-update-notify-self-test.py; do
  install -m 755 "scripts/$beacon_script" "$STAGE/payload/scripts/$beacon_script"
done
for beacon_unit in allscan-reimagined-beacon-update-check.service allscan-reimagined-beacon-update-check.timer allscan-reimagined-beacon-runtime-update.service allscan-reimagined-beacon-runtime-update.timer allscan-reimagined-beacon-update-notify.service asr-beacon-update-check.sysusers.conf; do
  install -D -m 644 "scripts/systemd/$beacon_unit" "$STAGE/payload/scripts/systemd/$beacon_unit"
done
for container_script in asr-maintenance-coordinator.py asr-maintenance-adapters.py asr-maintenance-writer.py asr-maintenance-reboot-proof.py asr-maintenance-m17-adapter.py asr-maintenance-m17-proof.py asr-maintenance-status.py asr-provisioning-detect.py asr-container-host-client.py asr-container-host-control-client.py asr-container-update-client.py asr-container-updater.py asr-container-host-broker.py asr-container-host-install.py asr-container-netns-exec.py asr-container-systemctl.py asr-container-asterisk.py asr-container-bridge-recovery.py asr-container-standard-link.py asr-container-zello-dashboard.py asr-net-bridge-mode-control.py asr_bridge_status.py; do
  install -m 755 "scripts/$container_script" "$STAGE/payload/scripts/$container_script"
done
install -m 755 scripts/asr-container-provisioning-self-test.py "$STAGE/payload/scripts/asr-container-provisioning-self-test.py"
mkdir -p "$STAGE/payload/runtime"
cp -a runtime/dmr "$STAGE/payload/runtime/dmr"
install -m 755 scripts/asr-ysf-bridge-control.py "$STAGE/payload/scripts/asr-ysf-bridge-control.py"
install -m 644 scripts/asr_bridge_status.py "$STAGE/payload/scripts/asr_bridge_status.py"
install -m 755 scripts/asr-bridge-stale-status-self-test.py "$STAGE/payload/scripts/asr-bridge-stale-status-self-test.py"
install -m 755 scripts/asr-install-preflight.py "$STAGE/payload/scripts/asr-install-preflight.py"
install -m 755 scripts/asr-install-preflight-self-test.py "$STAGE/payload/scripts/asr-install-preflight-self-test.py"
install -m 755 scripts/asr-install-diagnostics-self-test.py "$STAGE/payload/scripts/asr-install-diagnostics-self-test.py"
install -m 755 scripts/asr-host-bridge-clients.py "$STAGE/payload/scripts/asr-host-bridge-clients.py"
install -m 755 scripts/asr-host-bridge-clients-self-test.py "$STAGE/payload/scripts/asr-host-bridge-clients-self-test.py"
install -m 755 scripts/asr-dmr-roster-stability-self-test.py "$STAGE/payload/scripts/asr-dmr-roster-stability-self-test.py"
install -m 755 scripts/asr-p25-bridge-control.py "$STAGE/payload/scripts/asr-p25-bridge-control.py"
install -m 755 scripts/asr-nxdn-bridge-control.py "$STAGE/payload/scripts/asr-nxdn-bridge-control.py"
install -m 755 scripts/asr-m17-bridge-control.py "$STAGE/payload/scripts/asr-m17-bridge-control.py"
install -m 755 scripts/asr-m17-usrp-connector.py "$STAGE/payload/scripts/asr-m17-usrp-connector.py"
install -m 755 scripts/asr-bridge-audio-telemetry.py "$STAGE/payload/scripts/asr-bridge-audio-telemetry.py"
install -m 755 scripts/asr-fixed-bridge-recovery.py "$STAGE/payload/scripts/asr-fixed-bridge-recovery.py"
install -m 755 scripts/asr-bridge-lifecycle.py "$STAGE/payload/scripts/asr-bridge-lifecycle.py"
install -m 755 scripts/asr-startup-bridge-summary.py "$STAGE/payload/scripts/asr-startup-bridge-summary.py"
install -m 755 scripts/asr-settings-bridge-self-test.php "$STAGE/payload/scripts/asr-settings-bridge-self-test.php"
install -m 755 scripts/asr-bridge-status-privacy-self-test.php "$STAGE/payload/scripts/asr-bridge-status-privacy-self-test.php"
install -m 755 scripts/asr-echolink-self-test.php "$STAGE/payload/scripts/asr-echolink-self-test.php"
for session_script in asr-echolink-session-identity.py asr-echolink-session-self-test.py asr-echolink-session-self-test.php asr-echolink-docker-transport.py asr-echolink-docker-feed-writer.py asr-echolink-docker-transport-self-test.py asr-echolink-docker-feed-self-test.py asr-echolink-docker-service.py asr-echolink-docker-service-self-test.py asr-echolink-docker-service-install.py asr-echolink-docker-service-install-self-test.py asr-echolink-docker-watchdog.py; do
  install -m 755 "scripts/$session_script" "$STAGE/payload/scripts/$session_script"
done
install -m 755 scripts/asr-talker-identity-self-test.php "$STAGE/payload/scripts/asr-talker-identity-self-test.php"
install -m 755 scripts/asr-talker-history-persistence-self-test.php "$STAGE/payload/scripts/asr-talker-history-persistence-self-test.php"
install -m 755 scripts/asr-ami-guard-self-test.php "$STAGE/payload/scripts/asr-ami-guard-self-test.php"
install -m 755 scripts/asr-side-by-side-self-test.sh "$STAGE/payload/scripts/asr-side-by-side-self-test.sh"
install -m 755 scripts/asr-favorites-update.py "$STAGE/payload/scripts/asr-favorites-update.py"
install -m 755 scripts/asr-favorites-manager.py "$STAGE/payload/scripts/asr-favorites-manager.py"
install -m 755 scripts/asr-favorites-source.py "$STAGE/payload/scripts/asr-favorites-source.py"
install -m 755 scripts/asr-loopback-validate.py "$STAGE/payload/scripts/asr-loopback-validate.py"
install -m 755 scripts/asr-loopback-validate-integration-self-test.py "$STAGE/payload/scripts/asr-loopback-validate-integration-self-test.py"
install -m 755 scripts/asr-stock-allscan.py "$STAGE/payload/scripts/asr-stock-allscan.py"
install -m 755 scripts/asr-allscan-v106-migrate.py "$STAGE/payload/scripts/asr-allscan-v106-migrate.py"
install -m 755 scripts/asr-systemd-timers.py "$STAGE/payload/scripts/asr-systemd-timers.py"
install -m 755 scripts/asr-systemd-timers-self-test.py "$STAGE/payload/scripts/asr-systemd-timers-self-test.py"
install -m 755 scripts/asr-timer-control.py "$STAGE/payload/scripts/asr-timer-control.py"
install -m 755 scripts/asr-timer-control-self-test.py "$STAGE/payload/scripts/asr-timer-control-self-test.py"
install -m 755 scripts/asr-schedule-safety-self-test.py "$STAGE/payload/scripts/asr-schedule-safety-self-test.py"
install -m 755 scripts/asr-schedule-integration-self-test.php "$STAGE/payload/scripts/asr-schedule-integration-self-test.php"
install -m 755 scripts/asr-favorites-discovery-self-test.php "$STAGE/payload/scripts/asr-favorites-discovery-self-test.php"
install -m 755 scripts/asr-installer-prompts-self-test.py "$STAGE/payload/scripts/asr-installer-prompts-self-test.py"
install -m 755 scripts/asr-instructions-self-test.py "$STAGE/payload/scripts/asr-instructions-self-test.py"
install -m 755 scripts/asr-stock-count-helper.py "$STAGE/payload/scripts/asr-stock-count-helper.py"
install -m 755 scripts/asr-lookup-map-self-test.php "$STAGE/payload/scripts/asr-lookup-map-self-test.php"
install -m 755 scripts/asr-lookup-map-browser-self-test.mjs "$STAGE/payload/scripts/asr-lookup-map-browser-self-test.mjs"
install -m 644 scripts/asr-config-backup-browser-self-test.mjs "$STAGE/payload/scripts/asr-config-backup-browser-self-test.mjs"
install -m 755 scripts/asr-access-policy-self-test.php "$STAGE/payload/scripts/asr-access-policy-self-test.php"
install -m 755 scripts/asr-runtime-source-self-test.php "$STAGE/payload/scripts/asr-runtime-source-self-test.php"
install -m 644 scripts/asr-cpu-temperature-consumers-self-test.mjs "$STAGE/payload/scripts/asr-cpu-temperature-consumers-self-test.mjs"
while IFS= read -r compat_file; do
  mkdir -p "$STAGE/payload/compat/$(dirname "$compat_file")"
  install -m 644 "compat/$compat_file" "$STAGE/payload/compat/$compat_file"
done <<< "$COMPAT_MANIFEST"
for compat_version in $COMPAT_VERSIONS; do
  install -m 644 public/js/asr-settings-modern.js "$STAGE/payload/compat/allscan-$compat_version/js/asr-settings-modern.js"
  install -m 644 public/js/asr-backup-transport.js "$STAGE/payload/compat/allscan-$compat_version/js/asr-backup-transport.js"
done
install -m 755 install.sh "$STAGE/install.sh"
install -m 755 bootstrap.sh "$STAGE/bootstrap.sh"
bash -n "$STAGE/install.sh"
bash -n "$STAGE/bootstrap.sh"
install -m 644 package.json "$STAGE/package.json"
install -m 644 stock-allscan.json "$STAGE/payload/stock-allscan.json"
mkdir -p "$STAGE/payload/scripts/bridge-relays"
install -m 755 scripts/bridge-relays/asr-tgif-standalone-relay.py "$STAGE/payload/scripts/bridge-relays/asr-tgif-standalone-relay.py"
install -m 755 scripts/asr-updater.py "$STAGE/payload/scripts/asr-updater.py"
install -m 755 scripts/asr-node-db-link.sh "$STAGE/payload/scripts/asr-node-db-link.sh"
install -m 644 public/js/asr-settings-modern.js "$STAGE/payload/public/js/asr-settings-modern.js"
install -m 644 public/js/asr-backup-transport.js "$STAGE/payload/public/js/asr-backup-transport.js"
install -m 644 personalization/config.seed.json "$STAGE/payload/personalization/config.seed.json"
install -m 644 docker/Dockerfile.release "$STAGE/container/Dockerfile.layered"
install -m 755 docker/layered-entrypoint.sh "$STAGE/container/layered-entrypoint.sh"
install -m 755 docker/layered-reapply.sh "$STAGE/container/layered-reapply.sh"
install -m 755 docker/package-upstream-allscan.sh "$STAGE/container/package-upstream-allscan.sh"
install -m 644 README.md "$STAGE/README.md"
install -m 644 LICENSE "$STAGE/LICENSE"
install -m 644 ATTRIBUTION.md "$STAGE/ATTRIBUTION.md"
install -m 644 docs/lookup-map.md "$STAGE/docs/lookup-map.md"
install -m 644 docs/issue-200-admin-scheduling.md "$STAGE/docs/issue-200-admin-scheduling.md"
install -m 644 docs/private-asrplus-login.md "$STAGE/docs/private-asrplus-login.md"
install -m 644 docs/passkeys.md "$STAGE/docs/passkeys.md"
python3 - "$STAGE" "$ROOT/install.sh" <<'PY'
from pathlib import Path
import re
import sys

stage, installer = Path(sys.argv[1]), Path(sys.argv[2]).read_text()
for name in set(re.findall(r'\$RELEASE_(?:STAGE|DIR)/scripts/([A-Za-z0-9_.-]+)', installer)):
    if not (stage / "payload/scripts" / name).is_file():
        raise SystemExit(f"Installer references a missing packaged script: {name}")
PY
python3 - "$STAGE/payload/scripts" <<'PY'
import ast
from pathlib import Path
import sys

scripts = Path(sys.argv[1])
if not (scripts / "asr-asl-ban.py").is_file():
    raise SystemExit("Native Global Ban helper is missing from the release archive")
if not (scripts / "asr-echolink-setup.py").is_file():
    raise SystemExit("EchoLink setup helper is missing from the release archive")
# Prevent a release that builds successfully but fails the DMR installer
# self-test on the target machine due to missing nested relay sources.
for required in (
    "bridge-relays/asr-tgif-standalone-relay.py",
    "asr-dmr-standalone-admin-adapter.py",
    "asr-dmr-net-networks.py",
    "asr-bridge-setup-dmr-install.py",
    "asr-bridge-setup-dmr-self-test.py",
):
    if not (scripts / required).is_file():
        raise SystemExit(f"Managed DMR runtime source missing from release archive: {required}")
installer_path = scripts / "asr-container-host-install.py"
tree = ast.parse(installer_path.read_text(encoding="utf-8"), filename=str(installer_path))
required_groups = {"HOST_FILES", "CONTROL_FILES", "SUPPORT_FILES"}
groups = {}
for node in tree.body:
    if not isinstance(node, (ast.Assign, ast.AnnAssign)):
        continue
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    value = node.value
    for target in targets:
        if isinstance(target, ast.Name) and target.id in required_groups:
            groups[target.id] = ast.literal_eval(value)

missing_groups = sorted(required_groups - groups.keys())
if missing_groups:
    raise SystemExit(f"Container host installer file groups are missing: {', '.join(missing_groups)}")
missing_files = sorted({name for names in groups.values() for name in names if not (scripts / name).is_file()})
if missing_files:
    raise SystemExit(f"Container host installer references missing packaged scripts: {', '.join(missing_files)}")
PY
install -m 644 "$RELEASE_NOTES" "$STAGE/release-notes/v${VERSION}.md"

if command -v php >/dev/null 2>&1; then
  for compat_version in $COMPAT_VERSIONS; do
    for compat_file in \
      astapi/AMI.php astapi/asrAmiGuard.php astapi/cmd.php astapi/server.php \
      astapi/asrEchoLink.php astapi/asrTalkerIdentity.php \
      include/asrBridgeStatus.php include/asrCpuTemperature.php \
      include/asrLinkState.php include/asrPasskeys.php include/asrPerformanceContract.php; do
      php -l "$STAGE/payload/compat/allscan-$compat_version/$compat_file" >/dev/null
    done
  done
  php -l "$STAGE/payload/compat/allscan-v1.06/asr-settings/settings-controller.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.06/include/scheduleUtils.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.06/_tools/runSchedule.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.07/asr-settings/settings-controller.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.08/asr-settings/settings-controller.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.09/asr-settings/settings-controller.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.10/asr-settings/settings-controller.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.14/asr-settings/settings-controller.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.07/include/scheduleUtils.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.08/include/scheduleUtils.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.09/include/scheduleUtils.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.10/include/scheduleUtils.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.14/include/scheduleUtils.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.07/_tools/runSchedule.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.08/_tools/runSchedule.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.09/_tools/runSchedule.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.10/_tools/runSchedule.php" >/dev/null
  php -l "$STAGE/payload/compat/allscan-v1.14/_tools/runSchedule.php" >/dev/null
  php "$STAGE/payload/scripts/asr-schedule-integration-self-test.php"
  php "$STAGE/payload/scripts/asr-bridge-status-privacy-self-test.php"
  php "$STAGE/payload/scripts/asr-settings-bridge-self-test.php"
  php "$STAGE/payload/scripts/asr-echolink-self-test.php"
  php "$STAGE/payload/scripts/asr-echolink-session-self-test.php"
  php "$STAGE/payload/scripts/asr-talker-identity-self-test.php"
  php "$STAGE/payload/scripts/asr-talker-history-persistence-self-test.php"
  php "$STAGE/payload/scripts/asr-ami-guard-self-test.php"
fi
sh -n "$STAGE/payload/scripts/asr-reboot-helper.sh"
sh "$STAGE/payload/scripts/asr-reboot-helper.sh" --self-test
sh -n "$STAGE/payload/scripts/asr-asterisk-read.sh"
sh "$STAGE/payload/scripts/asr-asterisk-read.sh" --self-test
python3 "$STAGE/payload/scripts/asr-installer-rollback-self-test.py" --self-test
python3 "$STAGE/payload/scripts/asr-stock-allscan.py" self-test
python3 "$STAGE/payload/scripts/asr-reapply-apache-self-test.py"
python3 "$STAGE/payload/scripts/asr-bridge-stale-status-self-test.py"
python3 "$STAGE/payload/scripts/asr-install-preflight-self-test.py"
python3 "$STAGE/payload/scripts/asr-install-diagnostics-self-test.py"
python3 "$STAGE/payload/scripts/asr-alert-state-self-test.py"
python3 "$STAGE/payload/scripts/asr-host-bridge-clients.py" --self-test
python3 "$STAGE/payload/scripts/asr-host-bridge-clients-self-test.py"
python3 "$STAGE/payload/scripts/asr-broadcastify-health-self-test.py"
python3 "$STAGE/payload/scripts/asr-echolink-module-health-self-test.py"
python3 "$STAGE/payload/scripts/asr-echolink-session-self-test.py"
python3 "$STAGE/payload/scripts/asr-echolink-docker-transport-self-test.py"
python3 "$STAGE/payload/scripts/asr-echolink-docker-feed-self-test.py"
python3 "$STAGE/payload/scripts/asr-echolink-docker-service-self-test.py"
python3 "$STAGE/payload/scripts/asr-echolink-docker-service-install-self-test.py"
python3 "$STAGE/payload/scripts/asr-echolink-setup-self-test.py"
python3 "$STAGE/payload/scripts/asr-post-reboot-health-self-test.py"
python3 "$STAGE/payload/scripts/asr-health-integrity-completion-self-test.py"
python3 "$STAGE/payload/scripts/asr-version-drift-self-test.py"
python3 "$STAGE/payload/scripts/asr-config-export-self-test.py"
python3 "$STAGE/payload/scripts/asr-systemd-timers-self-test.py"
python3 "$STAGE/payload/scripts/asr-timer-control-self-test.py"
python3 "$STAGE/payload/scripts/asr-schedule-safety-self-test.py"
python3 "$STAGE/payload/scripts/asr-beacon-update-check-self-test.py"
python3 "$STAGE/payload/scripts/asr-beacon-runtime-update-self-test.py"
python3 "$STAGE/payload/scripts/asr-beacon-automatic-update-self-test.py"
python3 "$STAGE/payload/scripts/asr-beacon-update-notify-self-test.py"

find "$STAGE" \( -name '._*' -o -name '.DS_Store' \) -delete
find "$STAGE" -type d -name '__pycache__' -prune -exec rm -rf -- {} +
if command -v xattr >/dev/null 2>&1; then
  xattr -cr "$STAGE" 2>/dev/null || true
fi
TAR_OWNER_ARGS=(--uid 0 --gid 0 --uname root --gname root)
if tar --version 2>/dev/null | grep -Fq 'GNU tar'; then
  TAR_OWNER_ARGS=(--owner=0 --group=0 --numeric-owner)
fi
COPYFILE_DISABLE=1 tar --no-xattrs --format ustar "${TAR_OWNER_ARGS[@]}" \
  --exclude='._*' --exclude='.DS_Store' -czf "$PACKAGE" -C "$OUT" "allscan-reimagined-$VERSION"
if command -v xattr >/dev/null 2>&1; then
  xattr -c "$PACKAGE" 2>/dev/null || true
fi
if command -v sha256sum >/dev/null 2>&1; then
  (
    cd "$OUT"
    sha256sum "$(basename "$PACKAGE")"
  ) > "$PACKAGE.sha256"
else
  (
    cd "$OUT"
    shasum -a 256 "$(basename "$PACKAGE")"
  ) > "$PACKAGE.sha256"
fi

# Validate the exact packaged layout after compression. Source-tree tests cannot
# catch path assumptions that differ between the repository and release payload.
VERIFY_DIR=$(mktemp -d "$OUT/.verify-package.XXXXXX")
trap 'rm -rf "$VERIFY_DIR"' EXIT
tar -xzf "$PACKAGE" -C "$VERIFY_DIR"
python3 "$ROOT/scripts/asr-frontend-lock.py" verify "$VERIFY_DIR/allscan-reimagined-$VERSION/payload/frontend-manifest.json" "$VERIFY_DIR/allscan-reimagined-$VERSION/payload/web"
RADIOID_PACKAGE="$VERIFY_DIR/allscan-reimagined-$VERSION/payload/ops/radioid"
for radioid_file in README.md asr-radioid-refresh.service asr-radioid-refresh.timer compose.radioid.yml asr-radioid-refresh.py asr-radioid-refresh-self-test.py; do
  test -f "$RADIOID_PACKAGE/$radioid_file"
done
python3 "$RADIOID_PACKAGE/asr-radioid-refresh-self-test.py"
python3 - "$VERIFY_DIR/allscan-reimagined-$VERSION/payload/scripts" <<'PY'
import ast
from pathlib import Path
import sys

scripts = Path(sys.argv[1])
installer_path = scripts / "asr-container-host-install.py"
tree = ast.parse(installer_path.read_text(encoding="utf-8"), filename=str(installer_path))
required_groups = {"HOST_FILES", "CONTROL_FILES", "SUPPORT_FILES"}
groups = {}
for node in tree.body:
    if not isinstance(node, (ast.Assign, ast.AnnAssign)):
        continue
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    value = node.value
    for target in targets:
        if isinstance(target, ast.Name) and target.id in required_groups:
            groups[target.id] = ast.literal_eval(value)

missing_groups = sorted(required_groups - groups.keys())
if missing_groups:
    raise SystemExit(f"Container host installer file groups are missing: {', '.join(missing_groups)}")
missing_files = sorted({name for names in groups.values() for name in names if not (scripts / name).is_file()})
if missing_files:
    raise SystemExit(f"Container host installer references missing packaged scripts: {', '.join(missing_files)}")
PY
if command -v php >/dev/null 2>&1; then
  php "$VERIFY_DIR/allscan-reimagined-$VERSION/payload/scripts/asr-settings-bridge-self-test.php"
fi
rm -rf "$VERIFY_DIR"
trap - EXIT
echo "Created: $PACKAGE"
cat "$PACKAGE.sha256"
