#!/usr/bin/env python3
"""Opt-in RadioID download-only refresh for ASR's private talker directories."""
import csv
import io
import os
import re
import stat
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path("/var/lib/asr/radioid")
TOKEN = Path("/etc/asr/radioid.token")
MAX_BYTES = 64 * 1024 * 1024
MODES = {
    "dmr": ("user.csv", "DMRIds.dat", 16777215, 1000),
    "nxdn": ("nxdn.csv", "NXDN.csv", 65535, 100),
}
CALL = re.compile(r"(?=[A-Z0-9/]*[A-Z])[A-Z0-9]{1,4}[0-9][A-Z]{1,7}(?:/[A-Z0-9]{1,8})?")

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def token_from(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o077:
            raise ValueError("credential must be a private root-owned regular file")
        raw = handle.read(4097)
    if len(raw) > 4096:
        raise ValueError("invalid credential size")
    token = raw.decode("ascii").strip()
    if not token or any(not 33 <= ord(c) <= 126 for c in token):
        raise ValueError("invalid credential format")
    return token

def user_agent(contact):
    # An operator-provided contact is required; never embed Netoholics
    # credentials or contact information in the public ASR package.
    if not isinstance(contact, str) or len(contact) > 254 or not re.fullmatch(
        r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", contact
    ):
        raise ValueError("valid operator contact email required")
    return f"ASR-RadioID-Directory/1.0 (contact: {contact})"

def download(name, token, contact):
    if name not in {entry[0] for entry in MODES.values()}:
        raise ValueError("unapproved download endpoint")
    req = urllib.request.Request(
        "https://radioid.net/data/download/" + name,
        headers={"X-API-Token": token, "Accept": "text/csv", "User-Agent": user_agent(contact)},
    )
    # Never forward the credential to a redirect or inherit a proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(req, timeout=60) as response:
        if response.status != 200:
            raise ValueError("unexpected download response")
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("directory exceeds maximum size")
    return data

def normalize(data, mode, minimum=None):
    _, _, max_id, default_minimum = MODES[mode]
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    if not reader.fieldnames or not {"RADIO_ID", "CALLSIGN"}.issubset(reader.fieldnames):
        raise ValueError("unexpected CSV schema")
    if len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise ValueError("duplicate CSV headers")
    rows = {}
    conflicts = set()
    total = rejected = 0
    for row in reader:
        total += 1
        if None in row or any(v is None for v in row.values()):
            raise ValueError("incomplete CSV record")
        raw_id = row["RADIO_ID"].strip()
        call = row["CALLSIGN"].strip().upper()
        if not re.fullmatch(r"[0-9]{1,8}", raw_id) or not 0 < int(raw_id) <= max_id or not CALL.fullmatch(call):
            rejected += 1
            continue
        rid = int(raw_id)
        if rid in rows and rows[rid] != call:
            conflicts.add(rid)
        rows[rid] = call
    for rid in conflicts:
        rows.pop(rid, None)
    if len(rows) < (default_minimum if minimum is None else minimum) or (rejected + len(conflicts)) * 10 > total:
        raise ValueError("directory failed completeness/quality check")
    # Store only the identity fields needed for local resolution.
    header = "RADIO_ID,CALLSIGN\n" if mode == "nxdn" else ""
    sep = "," if mode == "nxdn" else " "
    return (header + "".join(f"{rid}{sep}{call}\n" for rid, call in sorted(rows.items()))).encode("ascii"), len(rows)

def publish(path, data, count, owner=0):
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != owner or parent.st_mode & 0o022:
        raise ValueError("unsafe destination directory")
    try:
        old = path.lstat()
    except FileNotFoundError:
        old = None
    if old is not None:
        if not stat.S_ISREG(old.st_mode) or old.st_uid != owner or old.st_nlink != 1 or old.st_mode & 0o022 or old.st_size > MAX_BYTES:
            raise ValueError("unsafe existing directory file")
        previous = path.read_bytes()
        if previous == data:
            return False
        previous_count = previous.count(b"\n") - int(path.suffix == ".csv")
        if count * 2 < previous_count:
            raise ValueError("large directory shrink; manual review required")
    fd, name = tempfile.mkstemp(prefix=".refresh-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            os.fchmod(f.fileno(), 0o640)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return True
    finally:
        Path(name).unlink(missing_ok=True)

def main():
    # Do not print exceptions: they could contain request data or personal records.
    try:
        token = token_from(TOKEN)
    except Exception:
        print("RadioID refresh disabled: private credential missing or invalid")
        return 1
    contact = os.environ.get("ASR_RADIOID_CONTACT", "")
    try:
        user_agent(contact)
    except ValueError:
        print("RadioID refresh disabled: valid operator contact required")
        return 1
    failed = False
    for mode, (source, target, _, _) in MODES.items():
        try:
            data, count = normalize(download(source, token, contact), mode)
            changed = publish(ROOT / target, data, count)
            print(f"{mode}: {'updated' if changed else 'unchanged'} ({count} identities)")
        except Exception:
            print(f"{mode}: refresh failed; retained previous directory where available")
            failed = True
    return int(failed)

if __name__ == "__main__":
    raise SystemExit(main())
