#!/usr/bin/env python3
"""The network's exemption list, signed on its own with the master's Ed25519 key.

Bridges and whitelisted stations never use a capacity slot. The master signs
one list for the whole network with its Ed25519 key (the same key every member
pinned when it joined, used here only under its own signature namespace, so a
list signature can never pass for an SSH login or anything else). The list
rides inside each node's settings, but a node uses it only when that Ed25519
signature checks out: the settings channel alone cannot add an exemption.

Every entry is scoped to how the caller arrives (its ingress):

  allstar   AllStar node numbers, linked natively or outbound
  echolink  EchoLink callsigns, as the EchoLink directory reports them
  iax       callsigns from the AllStar web and phone apps, and IAX accounts

Bridges are AllStar node numbers. A whitelisted node number does not exempt an
EchoLink or app caller with the same name, and the other way round.

How it fails, and why: an exemption only ever names stations; nothing here can
exempt everyone. A list that is unsigned, damaged, signed by another key, or
older than the last one this node verified is refused, and the node keeps its
last verified list (the outage rule). With no verified list at all the node
has no extra exemptions: bridges and whitelisted stations count as ordinary
callers, still admitted while there is room. So a bad list never opens the
node to everyone and never locks anyone out; at worst an exempt station takes
an ordinary slot. The network's own nodes come from the network definition and
stay exempt whatever happens to this list.

Checking a signature runs ssh-keygen, so it happens when settings are applied,
never while a caller waits: the admission service only reads the resulting
plain lists.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any

NAMESPACE = "asrplus-exemptions-v1"
PRINCIPAL = "asrplus-master"
KIND = "asrplus-exemptions"
VERSION = 1
SCOPES = ("allstar", "echolink", "iax")
MOST = {"bridges": 50, "allstar": 200, "echolink": 200, "iax": 200}
NODE = re.compile(r"[0-9]{3,10}")
# A callsign or IAX account name, stored in capitals (matching ignores case).
STATION = re.compile(r"[A-Z0-9][A-Z0-9/_.@:-]{0,39}")
ED25519 = re.compile(r"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5[A-Za-z0-9+/]{48}")
MAX_DOCUMENT = 64 * 1024
MAX_SIGNATURE = 2048
SIG_BEGIN, SIG_END = "-----BEGIN SSH SIGNATURE-----", "-----END SSH SIGNATURE-----"

MASTER_KEY = "etc/asrplus/master-ssh-key"
PINNED_KEY = "etc/asrplus/master-signing.pub"
AUTHORIZED = "var/lib/asrplus-ssh/.ssh/authorized_keys"
AUTHORIZED_MARK = "asrplus-member:master"
SIGNED = "etc/asrplus/capacity-exemptions.signed.json"     # master: the list it last signed
FLOOR = "etc/asrplus/capacity-exemptions.floor.json"  # every node: newest revision ever verified (stops replay after a full revoke)
LAST_GOOD = "etc/asrplus/capacity-exemptions.last-good.json"  # every node: the last list it verified
KEYGEN = "ssh-keygen"


class ListError(ValueError):
    """A list refused, with a short reason (never shown with secrets)."""


def empty() -> dict:
    return {"bridges": [], "whitelist": {scope: [] for scope in SCOPES}}


def _station_list(items: Any, scope: str, most: int) -> list[str]:
    if type(items) is not list or len(items) > most:
        raise ListError(f"{scope} must be a list of at most {most}")
    pattern = NODE if scope in ("bridges", "allstar") else STATION
    for item in items:
        if type(item) is not str or not pattern.fullmatch(item):
            raise ListError(f"{scope} has an entry that is not allowed")
    if items != sorted(set(items)):
        raise ListError(f"{scope} must be sorted, each entry once")
    return list(items)


def check_entries(value: Any) -> dict:
    """Exactly the list's entries, each scope sorted and within its limits."""
    if type(value) is not dict or set(value) != {"bridges", "whitelist"}:
        raise ListError("the list has the wrong fields")
    whitelist = value["whitelist"]
    if type(whitelist) is not dict or set(whitelist) != set(SCOPES):
        raise ListError("the whitelist has the wrong fields")
    return {"bridges": _station_list(value["bridges"], "bridges", MOST["bridges"]),
            "whitelist": {scope: _station_list(whitelist[scope], scope, MOST[scope]) for scope in SCOPES}}


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def check_document(value: Any) -> dict:
    if (type(value) is not dict or set(value) != {"kind", "version", "network", "revision", "issued", "entries"}
            or value["kind"] != KIND or value["version"] != VERSION):
        raise ListError("not an exemption list")
    if type(value["network"]) is not str or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value["network"]):
        raise ListError("the list names no network")
    for name in ("revision", "issued"):
        if type(value[name]) is not int or not 1 <= value[name] < 2**53:
            raise ListError(f"the list {name} is invalid")
    return value | {"entries": check_entries(value["entries"])}


def check_blob(value: Any) -> dict | None:
    """The shape the settings channel carries: None, or a document with its signature."""
    if value is None:
        return None
    if (type(value) is not dict or set(value) != {"document", "signature"}
            or type(value["document"]) is not str or type(value["signature"]) is not str
            or not 0 < len(value["document"]) <= MAX_DOCUMENT * 4 // 3 + 8
            or not 0 < len(value["signature"]) <= MAX_SIGNATURE
            or not value["signature"].startswith(SIG_BEGIN) or not value["signature"].rstrip().endswith(SIG_END)
            or not re.fullmatch(r"[A-Za-z0-9+/= \n-]+", value["signature"])):
        raise ListError("the signed list has the wrong shape")
    return {"document": value["document"], "signature": value["signature"]}


# ------------------------------------------------------------------ keys


def _read_key(path: Path) -> str | None:
    try:
        words = path.read_text(encoding="utf-8").split()
    except (OSError, UnicodeDecodeError):
        return None
    key = " ".join(words[:2])
    return key if ED25519.fullmatch(key) else None


def signer_key(env, controller: bool) -> str | None:
    """The Ed25519 public key a list must be signed with, or None (then nothing verifies).

    The master uses its own key. A member uses the key it pinned when it joined
    (root-only file). A member that joined before that file existed takes the
    key from its root-owned login list, once, and pins it.
    """
    if controller:
        return _read_key(env.path(MASTER_KEY + ".pub"))
    pinned = _read_key(env.path(PINNED_KEY))
    if pinned:
        return pinned
    if not trusted_path(env.path(AUTHORIZED), env.root):
        return None
    try:
        lines = env.path(AUTHORIZED).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    found = set()
    for line in lines:
        if not line.rstrip().endswith(" " + AUTHORIZED_MARK):
            continue
        match = re.search(r"(?:^| )(" + ED25519.pattern + r")(?: |$)", line)
        if match:
            found.add(match.group(1))
    if len(found) != 1:
        return None
    key = found.pop()
    try:
        _write(env.path(PINNED_KEY), (key + "\n").encode(), 0o600)
    except OSError:
        pass
    return key


NEEDS_REJOIN = ("This node has no trusted copy of the master's key, so it cannot check the "
                "exemption list. Join it to the network again (sudo asrplus join).")
TRUSTED_UID = 0


def trusted_path(path: Path, root: Path | None = None) -> bool:
    """True only if the file and every folder above it (up to /) are owned by root,
    not writable by group or others, and none of them is a symlink (lstat).

    Under a test root, the folders above that root are not checked and the owner
    checked is TRUSTED_UID (tests set it to their own uid)."""
    import stat
    path = Path(os.path.abspath(path))
    stop = Path(os.path.abspath(root)) if root is not None and Path(root) != Path("/") else None
    current = path
    while True:
        try:
            info = os.lstat(current)
        except OSError:
            return False
        if stat.S_ISLNK(info.st_mode) or info.st_uid != TRUSTED_UID or info.st_mode & 0o022:
            return False
        if current == path and not stat.S_ISREG(info.st_mode):
            return False
        if current != path and not stat.S_ISDIR(info.st_mode):
            return False
        if current.parent == current or (stop is not None and current == stop):
            return True
        current = current.parent


def _write(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _keygen(arguments: list[str], data: bytes) -> subprocess.CompletedProcess:
    return subprocess.run([KEYGEN, *arguments], input=data, capture_output=True, timeout=20, check=False)


# ------------------------------------------------------------------ master


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def sign(env, entries: dict, network: str) -> dict:
    """The signed list for these entries. Reuses the last one while nothing changed,
    so settings are not re-sent for no reason. Raises ListError when it cannot sign."""
    entries = check_entries(entries)
    key = signer_key(env, True)
    if key is None:
        raise ListError("this master has no Ed25519 key to sign the exemption list")
    stored = _read_json(env.path(SIGNED))
    previous = 0
    if isinstance(stored, dict):
        try:
            document = verify(stored, key)
            if document["entries"] == entries and document["network"] == network:
                return {"document": stored["document"], "signature": stored["signature"]}
            previous = document["revision"]
        except ListError:
            previous = stored.get("revision") if type(stored.get("revision")) is int else 0
    now = int(env.clock())
    revision = max(previous + 1, now)
    document = {"kind": KIND, "version": VERSION, "network": network, "revision": revision,
                "issued": now, "entries": entries}
    data = canonical(check_document(document))
    result = _keygen(["-q", "-Y", "sign", "-f", str(env.path(MASTER_KEY)), "-n", NAMESPACE], data)
    signature = result.stdout.decode("ascii", "replace") if result.returncode == 0 else ""
    blob = {"document": base64.b64encode(data).decode("ascii"), "signature": signature}
    try:
        check_blob(blob)
        verify(blob, key)
    except ListError:
        raise ListError("the exemption list could not be signed") from None
    _write(env.path(SIGNED), json.dumps(blob | {"revision": revision}, sort_keys=True).encode(), 0o600)
    return blob


# ------------------------------------------------------------------ every node


def verify(blob: Any, key: str | None) -> dict:
    """The list's document when the signature checks out under key, else ListError."""
    if key is None or not ED25519.fullmatch(key):
        raise ListError("no signing key is pinned")
    blob = check_blob({name: blob.get(name) for name in ("document", "signature")} if isinstance(blob, dict) else blob)
    if blob is None:
        raise ListError("no list")
    try:
        data = base64.b64decode(blob["document"], validate=True)
    except (binascii.Error, ValueError):
        raise ListError("the list is not valid data") from None
    if not 0 < len(data) <= MAX_DOCUMENT:
        raise ListError("the list is too large")
    with tempfile.TemporaryDirectory(prefix="asrplus-exempt-") as folder:
        allowed = Path(folder) / "allowed"
        signature = Path(folder) / "list.sig"
        allowed.write_text(f'{PRINCIPAL} namespaces="{NAMESPACE}" {key}\n', encoding="ascii")
        signature.write_text(blob["signature"], encoding="ascii")
        result = _keygen(["-Y", "verify", "-f", str(allowed), "-I", PRINCIPAL, "-n", NAMESPACE,
                          "-s", str(signature)], data)
    if result.returncode != 0:
        raise ListError("the list signature does not verify")
    try:
        document = json.loads(data)
    except ValueError:
        raise ListError("the list is not valid data") from None
    document = check_document(document)
    if canonical(document) != data:
        raise ListError("the list is not in its signed form")
    return document


def _floor(env) -> int:
    value = _read_json(env.path(FLOOR))
    revision = value.get("revision") if isinstance(value, dict) else 0
    return revision if type(revision) is int else 0


def _raise_floor(env, revision: int) -> None:
    if revision > _floor(env):
        try:
            _write(env.path(FLOOR), json.dumps({"revision": revision}).encode(), 0o600)
        except OSError:
            pass


def effective(env, blob: Any, controller: bool, network: str | None = None) -> dict:
    """The exemptions this node uses now, and why.

    state: "none" (no list sent), "verified" (this list checked out),
    "last-good" (this list was refused; the last verified one stays),
    "refused" (refused, and no verified list to fall back on).
    """
    last = _read_json(env.path(LAST_GOOD))
    last = last if isinstance(last, dict) else None
    try:
        last_document = check_document(last["document"]) if last else None
    except (ListError, KeyError, TypeError):
        last_document = None
    if blob is None:
        # The node's own authenticated settings say there is no list: that
        # revokes every extra exemption (fewer exemptions is the safe way).
        if last_document:
            _raise_floor(env, last_document["revision"])
        env.path(LAST_GOOD).unlink(missing_ok=True)
        return {"state": "none", "revision": 0, "entries": empty(), "problem": ""}
    try:
        document = verify(blob, signer_key(env, controller))
        if network is not None and document["network"] != network:
            raise ListError("the list is for another network")
        if last_document:
            older = document["revision"] < max(_floor(env), last_document["revision"])
        else:   # nothing in force: a list at or below the newest ever verified was revoked
            older = document["revision"] <= _floor(env)
        if older:
            raise ListError("the list is older than the one already verified")
    except ListError as error:
        if not controller and signer_key(env, controller) is None:
            error = ListError(NEEDS_REJOIN)
        if last_document:
            return {"state": "last-good", "revision": last_document["revision"],
                    "entries": last_document["entries"], "problem": str(error)}
        return {"state": "refused", "revision": 0, "entries": empty(), "problem": str(error)}
    _raise_floor(env, document["revision"])
    if not last_document or last_document != document:
        try:
            _write(env.path(LAST_GOOD), json.dumps({"document": document}, sort_keys=True).encode(), 0o600)
        except OSError:
            pass
    return {"state": "verified", "revision": document["revision"], "entries": document["entries"], "problem": ""}


__all__ = ["ListError", "check_blob", "check_entries", "effective", "empty", "sign", "signer_key", "verify"]
