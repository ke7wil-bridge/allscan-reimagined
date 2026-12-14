# Sourced only on GitHub-hosted runners; no change to local test behavior.
# Subshell confines timing variables and preserves the command's exit status.
asr_ci_timed() (
  started=$(date +%s%N)
  result=0
  command "$@" || result=$?
  finished=$(date +%s%N)
  printf 'ASR_TIMING ms=%s result=%s command=' "$(((finished-started)/1000000))" "$result" >&2
  printf ' %s' "$@" >&2
  printf '\n' >&2
  exit "$result"
)
python3() { asr_ci_timed python3 "$@"; }
node() { asr_ci_timed node "$@"; }
php() { asr_ci_timed php "$@"; }
bash() { asr_ci_timed bash "$@"; }
sh() { asr_ci_timed sh "$@"; }
pnpm() { asr_ci_timed pnpm "$@"; }
