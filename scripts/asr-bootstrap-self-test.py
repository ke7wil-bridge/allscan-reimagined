#!/usr/bin/env python3
"""Exercise first-install release selection without contacting GitHub or a host install."""

import ast
import contextlib
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from unittest import mock
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
source = (ROOT / "bootstrap.sh").read_text()
assert "apt-get install -y unzip" in source, "bootstrap must provision upstream AllScan unzip dependency"
assert '${ASR_STAGE_DIR:-${TMPDIR:-/var/tmp}}' in source
assert 'export ASR_STAGE_DIR TMPDIR' in source
assert '\nASR_STAGE_DIR=/var/tmp\n' not in source
assert "apt-get install -y openssl" in source, "bootstrap must provision the openssl signature checker"
code = source.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
KEYS_LITERAL = re.search(r"(?m)^RELEASE_SIGNING_KEYS = \([^)]*\)$", code)
assert KEYS_LITERAL, "bootstrap must embed RELEASE_SIGNING_KEYS"
PINNED = tuple(path.read_text().strip() for path in sorted((ROOT / "release-signing").glob("*.pub.pem")))
assert tuple(key.strip() for key in ast.literal_eval(KEYS_LITERAL.group(0).split("=", 1)[1].strip())) == PINNED, \
    "bootstrap RELEASE_SIGNING_KEYS differ from release-signing/*.pub.pem"
UNSIGNED = "This release isn't signed by the ASR release key."
VERSION = "1.0.0-beta.8.2"
NAME = "allscan-reimagined-" + VERSION + ".tar.gz"
PREFIX = "https://github.com/ke7wil-bridge/allscan-reimagined/releases/download/v" + VERSION + "/"


def archive_bytes(link=False, legacy=False, wrong_version=False):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        files = {
            "install.sh": (b'#!/bin/bash\nASR_VERSION="' +
                           (b"1.0.0-beta.7" if wrong_version else VERSION.encode()) +
                           b'"\nexit 0\n'),
            "payload/server/asr-api.php": b"<?php",
            "payload/web/index.html": b"<html></html>",
        }
        if not legacy:
            files["package.json"] = json.dumps({"version": VERSION}).encode()
        for name, value in files.items():
            data = tarfile.TarInfo("allscan-reimagined-" + VERSION + "/" + name)
            data.size = len(value)
            archive.addfile(data, io.BytesIO(value))
        if link:
            data = tarfile.TarInfo("allscan-reimagined-" + VERSION + "/unsafe")
            data.type = tarfile.SYMTYPE
            data.linkname = "/etc/passwd"
            archive.addfile(data)
    return output.getvalue()


class Response(io.BytesIO):
    def __init__(self, body, length=True):
        super().__init__(body)
        self.headers = {"Content-Length": str(len(body))} if length else {}


KEYS = Path(tempfile.mkdtemp(prefix="asr-bootstrap-keys-"))


def keypair(name):
    """Throwaway Ed25519 key made with the same openssl CLI bootstrap uses."""
    key = KEYS / (name + ".key")
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)],
                   check=True, capture_output=True)
    return key, subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout"],
                               check=True, capture_output=True, text=True).stdout


def sign(key, data):
    source, signature = KEYS / "data", KEYS / "sig"
    source.write_bytes(data)
    subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", str(key), "-rawin",
                    "-in", str(source), "-out", str(signature)], check=True, capture_output=True)
    return signature.read_bytes()


RELEASE_KEY, RELEASE_PUBLIC = keypair("release")
NEXT_KEY, NEXT_PUBLIC = keypair("next")
ROGUE_KEY, ROGUE_PUBLIC = keypair("rogue")


def run_case(payload, *, wrong_hash=False, keys=(RELEASE_PUBLIC,), signer=RELEASE_KEY,
             signature=None, signed=None, served=None, listed=True, length=True):
    releases = [{"tag_name": "v" + VERSION, "draft": False, "assets": [
        {"name": NAME, "browser_download_url": PREFIX + NAME},
        {"name": NAME + ".sha256", "browser_download_url": PREFIX + NAME + ".sha256"},
    ] + ([{"name": NAME + ".sha256.sig", "browser_download_url": PREFIX + NAME + ".sha256.sig"}]
         if listed else [])}]
    checksum = ("0" * 64 if wrong_hash else hashlib.sha256(payload).hexdigest())
    checksum_bytes = (checksum + "  " + NAME + "\n").encode()
    if signature is None:
        signature = sign(signer, checksum_bytes if signed is None else signed)
    def open_url(request, timeout):
        url = request.full_url
        if url.endswith("releases?per_page=20"):
            return Response(json.dumps(releases).encode())
        if url == PREFIX + NAME + ".sha256":
            return Response(checksum_bytes if served is None else served)
        if url == PREFIX + NAME + ".sha256.sig":
            return Response(signature, length=length)
        if url == PREFIX + NAME:
            return Response(payload)
        raise AssertionError("Unexpected download URL")
    pinned = code.replace(KEYS_LITERAL.group(0), "RELEASE_SIGNING_KEYS = " + repr(tuple(keys)), 1)
    with tempfile.TemporaryDirectory(prefix="asr-bootstrap-test-") as temp:
        with mock.patch.object(urllib.request, "urlopen", side_effect=open_url), mock.patch.object(
                sys, "argv", ["-", temp]), contextlib.redirect_stdout(io.StringIO()) as output:
            exec(compile(pinned, "bootstrap.sh", "exec"), {"__name__": "__main__"})
        assert output.getvalue().strip() == VERSION
        assert (Path(temp) / ("allscan-reimagined-" + VERSION) / "install.sh").is_file()


def fails(payload, *, message=None, **options):
    try:
        run_case(payload, **options)
    except ValueError as error:
        assert message is None or str(error) == message, str(error)
        return
    raise AssertionError("Invalid bootstrap release accepted")


run_case(archive_bytes())
run_case(archive_bytes(legacy=True))
fails(archive_bytes(legacy=True, wrong_version=True))
fails(archive_bytes(link=True))
fails(archive_bytes(), wrong_hash=True)
# The checksum is trusted only when signed by a pinned key; any pinned key works.
good = archive_bytes()
good_checksum = (hashlib.sha256(good).hexdigest() + "  " + NAME + "\n").encode()
run_case(good, keys=(RELEASE_PUBLIC, NEXT_PUBLIC), signer=NEXT_KEY)
run_case(good, keys=(RELEASE_PUBLIC, NEXT_PUBLIC), signer=RELEASE_KEY)
fails(good, message=UNSIGNED, listed=False)
fails(good, message=UNSIGNED, signer=ROGUE_KEY)
fails(good, message=UNSIGNED, keys=(RELEASE_PUBLIC, NEXT_PUBLIC), signer=ROGUE_KEY)
fails(good, message=UNSIGNED, served=good_checksum.replace(b"  ", b" *"))
fails(good, message=UNSIGNED, signed=("0" * 64 + "  " + NAME + "\n").encode())
fails(good, message=UNSIGNED, signature=sign(RELEASE_KEY, good_checksum)[:-1])
fails(good, message=UNSIGNED, signature=sign(RELEASE_KEY, good_checksum) + b"\0")
fails(good, message=UNSIGNED, signature=sign(RELEASE_KEY, good_checksum) + b"\0", length=False)
fails(good, message=UNSIGNED, signature=b"\0" * 1024 * 1024)
fails(good, message="No ASR release key is pinned in this bootstrap, so the release can't be checked.", keys=())
fails(good, message="Invalid pinned ASR release key", keys=(RELEASE_PUBLIC.replace("A", "B", 1),))
# A valid signature over the right checksum still cannot rescue a wrong archive.
fails(good, signed=("0" * 64 + "  " + NAME + "\n").encode(), wrong_hash=True)
shutil.rmtree(KEYS)
print("ASR bootstrap self-test: ok")
