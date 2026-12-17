#!/usr/bin/env python3
"""Administer optional ASR passkey sign-in (issue #434).

Passkeys stay off unless an administrator enables them here with the exact
HTTPS address users open the dashboard at. Password login is never changed.

  asr-passkeys.py status
  asr-passkeys.py enable --origin https://node.example.org
  asr-passkeys.py disable
  asr-passkeys.py list [--user NAME]
  asr-passkeys.py revoke --user NAME          # remove all passkeys + sessions
  asr-passkeys.py revoke-sessions [--user NAME]

Run as root. Disabling takes effect immediately: every passkey session stops
working and users sign in with their password.
"""
from __future__ import annotations

import argparse
import json
import os
import pwd
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

CONFIG = Path("/etc/allscan-reimagined/passkeys.json")
STORE = Path("/var/lib/allscan-reimagined/passkeys/passkeys.sqlite3")
ORIGIN_RE = re.compile(
    r"^https://([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*)(:([0-9]{1,5}))?$"
)
NAME_RE = re.compile(r"^[a-zA-Z0-9-. ]{2,24}$")
RP_NAME_RE = re.compile(r"^[A-Za-z0-9 ._()-]{1,64}$")


def fail(message: str) -> None:
    print(f"asr-passkeys: {message}", file=sys.stderr)
    raise SystemExit(2)


def validate_origin(origin: str) -> str:
    match = ORIGIN_RE.match(origin)
    if not match:
        fail("--origin must be https://host[:port] with a DNS name, lower case, no path.")
    host = match.group(1)
    if re.fullmatch(r"[0-9.]+", host):
        fail("passkeys need a DNS name; an IP address cannot be a WebAuthn RP ID.")
    if match.group(6) and not 1 <= int(match.group(6)) <= 65535:
        fail("--origin port is out of range.")
    return origin


def read_config(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        fail(f"{path} is not readable JSON; fix or remove it.")
    return data if isinstance(data, dict) else {}


def write_config(path: Path, data: dict, web_user: str) -> None:
    # Readable by root and the web server group only. If the web user is
    # missing, keep the file root-only: PHP then treats passkeys as off.
    try:
        web_gid = pwd.getpwnam(web_user).pw_gid
    except KeyError:
        web_gid = None
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".passkeys.", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
        if web_gid is None:
            os.chmod(temp, 0o600)
        else:
            os.chown(temp, -1, web_gid)
            os.chmod(temp, 0o640)
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def prepare_store(store: Path, web_user: str) -> None:
    try:
        account = pwd.getpwnam(web_user)
    except KeyError:
        fail(f"web server user {web_user!r} does not exist (use --web-user).")
    store.parent.mkdir(parents=True, exist_ok=True)
    os.chown(store.parent, account.pw_uid, account.pw_gid)
    os.chmod(store.parent, 0o700)
    if store.exists():
        os.chown(store, account.pw_uid, account.pw_gid)
        os.chmod(store, 0o600)


def open_store(store: Path) -> sqlite3.Connection | None:
    if not store.exists():
        return None
    # Never create the database as root: the web worker owns it.
    return sqlite3.connect(f"file:{store}?mode=rw", uri=True, timeout=5)


def user_filter(user: str | None) -> tuple[str, tuple]:
    if user is None:
        return "", ()
    if not NAME_RE.match(user):
        fail("--user must be an AllScan account name.")
    return " WHERE user_name = ?", (user,)


def cmd_status(args: argparse.Namespace) -> int:
    config = read_config(args.config)
    enabled = config.get("enabled") is True
    print(f"Passkeys: {'enabled' if enabled else 'disabled'}")
    if config.get("origin"):
        print(f"Origin: {config['origin']}")
    db = open_store(args.store)
    if db is None:
        print("Store: not created yet")
        return 0
    with db:
        credentials = db.execute("SELECT COUNT(*) FROM credential").fetchone()[0]
        sessions = db.execute("SELECT COUNT(*) FROM session WHERE expires > strftime('%s','now')").fetchone()[0]
    print(f"Passkeys registered: {credentials}")
    print(f"Active passkey sessions: {sessions}")
    return 0


def cmd_enable(args: argparse.Namespace) -> int:
    origin = validate_origin(args.origin)
    rp_name = args.rp_name or "AllScan Reimagined"
    if not RP_NAME_RE.match(rp_name):
        fail("--rp-name must be 1-64 letters, numbers, spaces or . _ ( ) -")
    prepare_store(args.store, args.web_user)
    config = read_config(args.config)
    config.update({"enabled": True, "origin": origin, "rpName": rp_name})
    write_config(args.config, config, args.web_user)
    print(f"Passkeys enabled for {origin}. Password login is unchanged.")
    return 0


def cmd_disable(args: argparse.Namespace) -> int:
    config = read_config(args.config)
    config["enabled"] = False
    write_config(args.config, config, args.web_user)
    print("Passkeys disabled. Passkey sessions no longer work; users sign in with their password.")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    db = open_store(args.store)
    if db is None:
        print("No passkeys registered.")
        return 0
    where, params = user_filter(args.user)
    with db:
        rows = db.execute(
            "SELECT user_name, label, datetime(created,'unixepoch'), "
            "CASE last_used WHEN 0 THEN 'never' ELSE datetime(last_used,'unixepoch') END "
            f"FROM credential{where} ORDER BY user_name, created", params
        ).fetchall()
    if not rows:
        print("No passkeys registered.")
    for name, label, created, used in rows:
        print(f"{name}\t{label}\tadded {created}\tlast used {used}")
    return 0


def cmd_revoke(args: argparse.Namespace) -> int:
    db = open_store(args.store)
    if db is None:
        print("No passkeys registered.")
        return 0
    where, params = user_filter(args.user)
    with db:
        sessions = db.execute(
            "DELETE FROM session WHERE credential IN (SELECT id FROM credential" + where + ")", params
        ).rowcount
        removed = db.execute("DELETE FROM credential" + where, params).rowcount
    print(f"Removed {removed} passkey(s) and {sessions} session(s) for {args.user}.")
    return 0


def cmd_revoke_sessions(args: argparse.Namespace) -> int:
    db = open_store(args.store)
    if db is None:
        print("No passkey sessions.")
        return 0
    if args.user is None:
        where, params = "", ()
    else:
        where, params = user_filter(args.user)
        where = where.replace("user_name", "name")
    with db:
        removed = db.execute("DELETE FROM session" + where, params).rowcount
    print(f"Ended {removed} passkey session(s).")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=CONFIG, help=argparse.SUPPRESS)
    parser.add_argument("--store", type=Path, default=STORE, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    enable = commands.add_parser("enable")
    enable.add_argument("--origin", required=True)
    enable.add_argument("--rp-name")
    enable.add_argument("--web-user", default="www-data")
    disable = commands.add_parser("disable")
    disable.add_argument("--web-user", default="www-data")
    listing = commands.add_parser("list")
    listing.add_argument("--user")
    revoke = commands.add_parser("revoke")
    revoke.add_argument("--user", required=True)
    sessions = commands.add_parser("revoke-sessions")
    sessions.add_argument("--user")
    args = parser.parse_args(argv)
    if args.command in {"enable", "disable", "revoke", "revoke-sessions"} and os.geteuid() != 0 \
            and args.config == CONFIG:
        fail("run as root.")
    handler = {
        "status": cmd_status, "enable": cmd_enable, "disable": cmd_disable, "list": cmd_list,
        "revoke": cmd_revoke, "revoke-sessions": cmd_revoke_sessions,
    }[args.command]
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
