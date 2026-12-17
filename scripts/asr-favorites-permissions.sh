#!/bin/bash
set -Eeuo pipefail

detect_allscan_dir() {
  if [ -n "${ASR_ALLSCAN_DIR:-}" ]; then
    printf '%s\n' "$ASR_ALLSCAN_DIR"
  elif [ -d /var/www/html/asr ]; then
    printf '%s\n' /var/www/html/asr
  elif [ -d /srv/http/asr ]; then
    printf '%s\n' /srv/http/asr
  else
    printf '%s\n' /var/www/html/asr
  fi
}

canonicalize_planned_path() {
  local cursor="$1" parent component resolved suffix=""
  case "$cursor" in
    /*) ;;
    *) return 1 ;;
  esac
  cursor=${cursor%/}
  [ -n "$cursor" ] || cursor=/
  while [ ! -e "$cursor" ] && [ ! -L "$cursor" ]; do
    parent=$(dirname "$cursor")
    [ "$parent" != "$cursor" ] || return 1
    component=${cursor##*/}
    case "$component" in
      ''|.) ;;
      ..) return 1 ;;
      *) suffix="/$component$suffix" ;;
    esac
    cursor="$parent"
  done
  resolved=$(realpath "$cursor") || return 1
  printf '%s%s\n' "${resolved%/}" "$suffix"
}

path_is_within() {
  case "$1" in
    "$2"|"$2"/*) return 0 ;;
    *) return 1 ;;
  esac
}

# The Favorites directory is writable by the web group. Apply ownership and
# mode through a descriptor opened without following symlinks, and refuse
# anything other than a singly linked regular file. With a source, first
# create an absent target exclusively from that source, also never followed.
secure_regular_file() {
  python3 - "$@" <<'PY'
import grp, os, pwd, shutil, stat, sys
owner, mode, path = sys.argv[1:4]
source = sys.argv[4] if len(sys.argv) > 4 else ""
user, _, group = owner.partition(":")
flags = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
def checked(descriptor, name):
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(descriptor)
        sys.exit(f"Refusing unsafe Favorites file: {name}")
    return descriptor
try:
    target = -1
    if source:
        source_fd = checked(os.open(source, os.O_RDONLY | flags), source)
        with os.fdopen(source_fd, "rb") as reader:
            try:
                target = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | flags, 0o600)
            except FileExistsError:
                target = -1
            if target >= 0:
                with open(target, "wb", closefd=False) as writer:
                    shutil.copyfileobj(reader, writer)
    if target < 0:
        target = os.open(path, os.O_RDONLY | flags)
    checked(target, path)
    try:
        os.fchown(target, pwd.getpwnam(user).pw_uid, grp.getgrnam(group).gr_gid)
        os.fchmod(target, int(mode, 8))
    finally:
        os.close(target)
except OSError as error:
    sys.exit(f"Refusing unsafe Favorites file: {path}: {error.strerror}")
PY
}

apply_favorites_permissions() {
  local requested_allscan_dir allscan_dir etc_dir data_dir owner owner_user owner_group web_favorite etc_favorite
  local migration_dir migration_backup favorite backup stock_candidate stock_root
  requested_allscan_dir=$(detect_allscan_dir) || { echo "AllScan installation not found." >&2; return 1; }
  allscan_dir=$(canonicalize_planned_path "$requested_allscan_dir") || {
    echo "ASR web root is not a safe absolute path." >&2
    return 1
  }
  stock_candidate="${ASR_STOCK_ALLSCAN_DIR:-$(dirname "$requested_allscan_dir")/allscan}"
  for stock_candidate in "$stock_candidate" /var/www/html/allscan /srv/http/allscan; do
    stock_root=$(canonicalize_planned_path "$stock_candidate") || continue
    if path_is_within "$allscan_dir" "$stock_root"; then
      echo "Refusing to modify the stock AllScan web root." >&2
      return 1
    fi
  done
  etc_dir="${ASR_ETC_ALLSCAN_DIR:-/etc/allscan}"
  data_dir="${ASR_DATA_DIR:-/var/lib/allscan-reimagined}"
  owner="${ASR_OWNER:-root:${ASR_WEB_GROUP:-www-data}}"
  owner_user=${owner%%:*}
  owner_group=${owner#*:}
  web_favorite="$allscan_dir/favorites.ini"
  etc_favorite="$etc_dir/favorites.ini"

  install -d -o "$owner_user" -g "$owner_group" -m 775 "$etc_dir"
  install -d -o "$owner_user" -g "$owner_group" -m 755 "$allscan_dir"

  if [ ! -e "$etc_favorite" ] && [ -f "$web_favorite" ] && [ ! -L "$web_favorite" ]; then
    install -o "$owner_user" -g "$owner_group" -m 664 "$web_favorite" "$etc_favorite"
  fi

  if [ -e "$etc_favorite" ]; then
    if [ -f "$web_favorite" ] && [ ! -L "$web_favorite" ] && ! cmp -s "$web_favorite" "$etc_favorite"; then
      migration_dir="$data_dir/migrations"
      install -d -o "$owner_user" -g "$owner_group" -m 700 "$migration_dir"
      migration_backup="$migration_dir/favorites-web-before-link-$(date +%Y%m%d-%H%M%S)-$$.ini"
      install -o "$owner_user" -g "$owner_group" -m 600 "$web_favorite" "$migration_backup"
      echo "Preserved a differing web-root Favorites copy at $migration_backup"
    fi
    rm -f "$web_favorite"
    ln -s "$etc_favorite" "$web_favorite"
  fi

  shopt -s nullglob
  for favorite in "$etc_dir"/favorites*.ini "$allscan_dir"/favorites*.ini; do
    [ -f "$favorite" ] || continue
    [ ! -L "$favorite" ] || continue
    backup="${favorite}.bak"
    secure_regular_file "$owner" 664 "$favorite" || continue
    secure_regular_file "$owner" 664 "$backup" "$favorite" || true
  done
  shopt -u nullglob
}

self_test() {
  local tmp owner target rejected_target
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/asr-favorites-test.XXXXXX")
  trap 'rm -rf "$tmp"' RETURN
  owner="$(id -un):$(id -gn)"
  mkdir -p "$tmp/web" "$tmp/etc" "$tmp/data"
  printf '%s\n' 'label[] = "Web Favorite 12345"' > "$tmp/web/favorites.ini"

  ASR_ALLSCAN_DIR="$tmp/web" \
  ASR_ETC_ALLSCAN_DIR="$tmp/etc" \
  ASR_DATA_DIR="$tmp/data" \
  ASR_OWNER="$owner" \
    apply_favorites_permissions

  [ -L "$tmp/web/favorites.ini" ] || { echo "self-test did not create the web Favorites symlink" >&2; return 1; }
  target=$(readlink "$tmp/web/favorites.ini")
  [ "$target" = "$tmp/etc/favorites.ini" ] || { echo "self-test symlink target is incorrect" >&2; return 1; }
  [ -f "$tmp/etc/favorites.ini.bak" ] || { echo "self-test did not create the stock AllScan backup file" >&2; return 1; }
  cmp -s "$tmp/etc/favorites.ini" "$tmp/etc/favorites.ini.bak" || { echo "self-test backup contents differ" >&2; return 1; }

  rm -f "$tmp/web/favorites.ini"
  printf '%s\n' 'label[] = "Different Web Favorite 54321"' > "$tmp/web/favorites.ini"
  ASR_ALLSCAN_DIR="$tmp/web" \
  ASR_ETC_ALLSCAN_DIR="$tmp/etc" \
  ASR_DATA_DIR="$tmp/data" \
  ASR_OWNER="$owner" \
    apply_favorites_permissions >/dev/null

  [ -L "$tmp/web/favorites.ini" ] || { echo "self-test did not restore the Favorites symlink" >&2; return 1; }
  find "$tmp/data/migrations" -type f -name 'favorites-web-before-link-*.ini' -exec grep -q 'Different Web Favorite' {} \; -print -quit \
    | grep -q . || { echo "self-test did not preserve a differing web Favorites copy" >&2; return 1; }

  printf '%s\n' 'private' > "$tmp/outside-private"
  chmod 600 "$tmp/outside-private"
  printf '%s\n' 'label[] = "Linked Backup 22222"' > "$tmp/etc/favorites-linked.ini"
  printf '%s\n' 'label[] = "Dangling Backup 33333"' > "$tmp/etc/favorites-dangling.ini"
  chmod 600 "$tmp/etc/favorites-linked.ini"
  ln -s "$tmp/outside-private" "$tmp/etc/favorites-linked.ini.bak"
  ln -s "$tmp/outside-created" "$tmp/etc/favorites-dangling.ini.bak"
  ASR_ALLSCAN_DIR="$tmp/web" \
  ASR_ETC_ALLSCAN_DIR="$tmp/etc" \
  ASR_DATA_DIR="$tmp/data" \
  ASR_OWNER="$owner" \
    apply_favorites_permissions >/dev/null 2>&1 || { echo "self-test failed with a symlinked backup" >&2; return 1; }
  [ "$(stat -c %a "$tmp/outside-private")" = 600 ] && grep -qx private "$tmp/outside-private" \
    || { echo "self-test followed a symlinked Favorites backup" >&2; return 1; }
  [ ! -e "$tmp/outside-created" ] || { echo "self-test created a file through a dangling backup link" >&2; return 1; }
  [ -L "$tmp/etc/favorites-linked.ini.bak" ] && [ -L "$tmp/etc/favorites-dangling.ini.bak" ] \
    || { echo "self-test replaced a refused backup link" >&2; return 1; }
  [ "$(stat -c %a "$tmp/etc/favorites-linked.ini")" = 664 ] \
    || { echo "self-test did not repair a regular Favorites file beside a refused backup" >&2; return 1; }

  mkdir -p "$tmp/allscan" "$tmp/asr"
  ln -s "$tmp/allscan" "$tmp/allscan-alias"
  for rejected_target in \
    /var/www/html/allscan/ \
    "$tmp/asr/../allscan" \
    "$tmp/allscan-alias" \
    "$tmp/allscan/subdirectory"; do
    if ASR_ALLSCAN_DIR="$rejected_target" \
      ASR_STOCK_ALLSCAN_DIR="$tmp/allscan" \
      ASR_ETC_ALLSCAN_DIR="$tmp/etc" \
      ASR_DATA_DIR="$tmp/data" \
      ASR_OWNER="$owner" \
        apply_favorites_permissions >/dev/null 2>&1; then
      echo "self-test allowed stock AllScan target: $rejected_target" >&2
      return 1
    fi
  done
  echo "favorites permissions and single-source self-test: ok"
}

case "${1:---apply}" in
  --apply) apply_favorites_permissions ;;
  --self-test) self_test ;;
  *) echo "Usage: $0 [--apply|--self-test]" >&2; exit 2 ;;
esac
