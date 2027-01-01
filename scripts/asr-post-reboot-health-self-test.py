#!/usr/bin/env python3
from pathlib import Path
import importlib.util
import subprocess
spec = importlib.util.spec_from_file_location('health', Path(__file__).with_name('asr-post-reboot-health.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

def healthy(command, **kwargs):
    return subprocess.CompletedProcess(command, 0, 'LoadState=loaded\nActiveState=active\nSubState=running\n', '')

def failed(command, **kwargs):
    if command[2] == 'apache2.service':
        return subprocess.CompletedProcess(command, 0, 'LoadState=loaded\nActiveState=failed\n', '')
    return healthy(command, **kwargs)

config = {'bridges': [{'mode': 'm17', 'node': '1006', 'backendMode': 'managed'},
                      {'mode': 'p25', 'backendMode': 'display_only'}]}
result = module.inspect(config, healthy)
assert not result['ok'] and len(result['checks']) == 5
assert result['checks'][-1]['state'] == 'configured-not-connectivity-verified'
assert not module.inspect(config, failed)['ok']
assert not module.inspect({'bridges': {}}, healthy)['ok']

# #131: verify actual AllStar link state, not just the service.
LSTATS = ("NODE      PEER                RECONNECTS  DIRECTION  CONNECT TIME        CONNECT STATE\n"
          "----      ----                ----------  ---------  ------------        -------------\n"
          "1001      127.0.0.1           0           IN         20:37:31:81         ESTABLISHED\n"
          "1006      127.0.0.1           0           OUT        00:22:40:236        ESTABLISHED\n"
          "1004      127.0.0.1           0           OUT        00:00:01:000        CONNECTING\n")
calls = []
def with_links(command, **kwargs):
    if command[0] == 'asterisk':
        calls.append(command)
        assert command == ['asterisk', '-rx', 'rpt lstats 674982'], command
        return subprocess.CompletedProcess(command, 0, LSTATS, '')
    return healthy(command, **kwargs)
hub = {'node': '674982', 'bridges': [
    {'mode': 'dmr', 'node': '1001', 'backendMode': 'managed', 'manualDisconnect': False},
    {'mode': 'ysf', 'node': '1002', 'backendMode': 'managed', 'manualDisconnect': False},
    {'mode': 'm17', 'node': '1004', 'backendMode': 'managed'},
    {'mode': 'beacon', 'node': '1006', 'backendMode': 'managed'},
    {'mode': 'p25', 'node': '1003', 'backendMode': 'display_only'}]}
result = module.inspect(hub, with_links)
links = {c['node']: c for c in result['checks'] if c['kind'] == 'bridge-link'}
assert set(links) == {'1001', '1002', '1004', '1006'}, 'display-only bridges must not be link-checked'
assert links['1001']['state'] == 'linked' and links['1001']['ok']
assert links['1006']['state'] == 'linked', 'beacon bridge must be verified'
assert links['1002']['state'] == 'not-linked' and not links['1002']['ok'], 'running service with missing link must fail'
assert links['1004']['state'] == 'not-linked', 'CONNECTING is not an established link'
assert not result['ok'] and len(calls) == 1, 'one read-only lstats query'
# Manual disconnect is respected, and a hand-relinked bridge with a stale flag is a warning.
hub['bridges'][1]['manualDisconnect'] = True
hub['bridges'][2]['manualDisconnect'] = True
result = module.inspect(hub, with_links)
links = {c['node']: c for c in result['checks'] if c['kind'] == 'bridge-link'}
assert links['1002']['state'] == 'manual-disconnect' and links['1002']['ok']
assert result['ok'], 'manual disconnects must not fail health'
hub['bridges'][0]['manualDisconnect'] = True
result = module.inspect(hub, with_links)
assert {w['node'] for w in result['warnings']} == {'1001'}
assert result['checks'][-4]['state'] == 'linked-despite-manual-disconnect' or any(
    c.get('state') == 'linked-despite-manual-disconnect' for c in result['checks'])
assert result['ok'], 'stale manual flag is a warning, not a failure'
# Asterisk unavailable: never report bridges as linked.
def no_asterisk(command, **kwargs):
    if command[0] == 'asterisk':
        raise OSError('no asterisk')
    return healthy(command, **kwargs)
result = module.inspect(hub, no_asterisk)
assert all(c['state'] == 'link-state-unavailable' and not c['ok'] for c in result['checks'] if c['kind'] == 'bridge-link')
assert not result['ok']

# Docker-based ASL: Asterisk runs in a container; query it through docker exec.
import os, json as _json, tempfile as _tempfile
os.environ['ASR_ASTERISK_LOG_CONTAINER'] = 'allstarlink3'
seen = []
def docker_runner(command, **kwargs):
    seen.append(command)
    if command[:2] == ['/usr/bin/docker', 'inspect']:
        return subprocess.CompletedProcess(command, 0, 'true\n', '')
    if command[:3] == ['/usr/bin/docker', 'exec', 'allstarlink3']:
        assert command[3:] == ['asterisk', '-rx', 'rpt lstats 674982'], command
        return subprocess.CompletedProcess(command, 0, LSTATS, '')
    assert command[2] != 'asterisk.service', 'container installs have no host asterisk.service'
    return healthy(command, **kwargs)
hub['bridges'][0]['manualDisconnect'] = False
result = module.inspect(hub, docker_runner)
assert any(c.get('kind') == 'asterisk-container' and c['ok'] for c in result['checks'])
assert any(c[:3] == ['/usr/bin/docker', 'exec', 'allstarlink3'] for c in seen)
os.environ['ASR_ASTERISK_LOG_CONTAINER'] = 'bad name; rm -rf /'
assert module.asterisk_container() == '', 'unsafe container names are ignored'
del os.environ['ASR_ASTERISK_LOG_CONTAINER']
# Report is published atomically and is world-readable JSON.
with _tempfile.TemporaryDirectory() as d:
    target = Path(d) / 'run' / 'post-reboot-health.json'
    module.write_report({'ok': True, 'checks': []}, target)
    assert _json.loads(target.read_text())['ok'] is True
    assert oct(target.stat().st_mode & 0o777) == '0o644'
    assert not [p for p in target.parent.iterdir() if p.name.startswith('.post-reboot-health.')]
# #570: HTTP/HTTPS-only dashboard health. No implicit redirect following,
# no proxy, credentials, curl config, certificate bypass or remote requests.
from unittest.mock import patch
GOOD = '{"ok":true,"loggedIn":false}'
HTTP, HTTPS = module.DASHBOARD_HTTP, module.DASHBOARD_HTTPS

def api_case(replies, expected, urls, host=""):
    observed = []
    def runner(command, **kwargs):
        observed.append(command)
        assert command[:2] == ["/usr/bin/curl", "-q"]
        assert "--noproxy" in command and "--max-time" in command
        assert not any(opt in command for opt in ("-k", "--insecure", "-L", "--location", "--user", "--cookie"))
        if host:
            assert command[command.index("--connect-to")+1] == "::127.0.0.1:443"
        assert kwargs["timeout"] == 5
        rc, body, status, location = replies[len(observed)-1]
        return subprocess.CompletedProcess(command, rc, body+"\n"+status+"\n"+location, "")
    with patch.dict(os.environ, {"ASR_HEALTH_HTTPS_HOST": host}), \
            patch.object(module, "apache_tls_sites", return_value=[]):
        check = module.dashboard_api_check(runner)
    assert check["state"] == expected, check
    assert check["ok"] == (expected == "responsive")
    assert check["detail"] and (check["ok"] or check["action"])
    assert [c[-1] for c in observed] == urls
    assert len(observed) == len(replies)

def reply(body=GOOD, status="200", location="", rc=0):
    return rc, body, status, location

api_case([reply()], "responsive", [HTTP])
for status in ("301", "302", "303", "307", "308"):
    api_case([reply("<html>redirect</html>", status, HTTPS), reply()], "responsive", [HTTP, HTTPS])
api_case([reply("", "301", "https://127.0.0.1:443"+module.DASHBOARD_API_PATH), reply()], "responsive", [HTTP, HTTPS])
for unsafe in ("https://example.com"+module.DASHBOARD_API_PATH, HTTP,
               "https://127.0.0.1:444"+module.DASHBOARD_API_PATH, HTTPS+"&other=1",
               "https://user@127.0.0.1"+module.DASHBOARD_API_PATH, "file:///etc/passwd"):
    api_case([reply("", "301", unsafe)], "local-api-redirect-unverified", [HTTP])
api_case([reply("", "301", HTTPS), reply("", "302", HTTP)], "local-api-redirect-unverified", [HTTP, HTTPS])
api_case([reply("", "301", HTTPS), reply("", "000", rc=60)], "local-api-tls-unverified", [HTTP, HTTPS])
api_case([reply("", "301", HTTPS), reply("", "000", rc=35)], "local-api-tls-failed", [HTTP, HTTPS])
api_case([reply("", "000", rc=28)], "local-api-unavailable", [HTTP])
api_case([reply(GOOD, "503")], "local-api-http-error", [HTTP])
for invalid in ("<html>OK</html>", "[]", '{"ok":true,"loggedIn":0}', '{"ok":false,"loggedIn":false}'):
    api_case([reply(invalid)], "local-api-invalid-response", [HTTP])
host = "radio.example.test"
named = "https://"+host+module.DASHBOARD_API_PATH
api_case([reply()], "responsive", [named], host)
api_case([reply("", "000", rc=60)], "local-api-tls-unverified", [named], host)
api_case([reply("", "301", HTTPS)], "local-api-redirect-unverified", [named], host)
for invalid_host in ("https://example.com", "bad:443", "foo..bar", "user@host", "bad/host"):
    api_case([], "local-api-config-invalid", [], invalid_host)
# #570 field case: loopback HTTPS certificate names only the node's DNS name.
# With no setting, ASR tries the enabled Apache HTTPS site: system trust, then
# the exact root-owned certificate Apache serves. Never -k, always loopback.
def auto_case(replies, trusted, sites=(("n7xak-qth.local", "/etc/ssl/certs/node.pem"),)):
    observed = []
    def runner(command, **kwargs):
        observed.append(command)
        assert not any(opt in command for opt in ("-k", "--insecure", "-L", "--location"))
        if command[-1].startswith("https://n7xak"):
            assert command[command.index("--connect-to")+1] == "::127.0.0.1:443"
        rc, body, status, location = replies[len(observed)-1]
        return subprocess.CompletedProcess(command, rc, body+"\n"+status+"\n"+location, "")
    with patch.dict(os.environ, {"ASR_HEALTH_HTTPS_HOST": "", "ASR_HEALTH_HTTPS_CAFILE": ""}), \
            patch.object(module, "apache_tls_sites", return_value=list(sites)), \
            patch.object(module, "trusted_https_cafile", return_value=trusted):
        check = module.dashboard_api_check(runner)
    assert len(observed) == len(replies), observed
    return check, observed
site = "https://n7xak-qth.local"+module.DASHBOARD_API_PATH
check, calls = auto_case([reply("", "301", HTTPS), reply("", "000", rc=60), reply("", "000", rc=60), reply()], True)
assert check["state"] == "responsive" and "n7xak-qth.local" in check["detail"], check
assert [c[-1] for c in calls] == [HTTP, HTTPS, site, site]
assert "--cacert" not in calls[2] and calls[3][calls[3].index("--cacert")+1] == "/etc/ssl/certs/node.pem"
check, calls = auto_case([reply("", "301", HTTPS), reply("", "000", rc=60), reply()], True)
assert check["state"] == "responsive" and "--cacert" not in calls[2]
check, calls = auto_case([reply("", "301", HTTPS), reply("", "000", rc=60), reply("", "000", rc=60)], False)
assert check["state"] == "local-api-tls-unverified" and "certificate" in check["action"], check
check, calls = auto_case([reply("", "301", site), reply()], False)
assert check["state"] == "responsive" and [c[-1] for c in calls] == [HTTP, site]
check, calls = auto_case([reply("", "301", HTTPS), reply("", "000", rc=60)], True, sites=())
assert check["state"] == "local-api-tls-unverified"
check, calls = auto_case([reply("", "503")], True)
assert check["state"] == "local-api-http-error" and len(calls) == 1
with _tempfile.TemporaryDirectory() as d:
    enabled = Path(d) / "sites-enabled"
    enabled.mkdir()
    (enabled / "000-default.conf").write_text("<VirtualHost *:80>\n ServerName plain.test\n</VirtualHost>\n")
    (enabled / "default-ssl.conf").write_text("""<IfModule mod_ssl.c>
<VirtualHost _default_:443>
  # ServerName commented.test
  ServerName https://radio.example.test:443
  SSLEngine on
  SSLCertificateFile "/etc/ssl/certs/radio.pem"
</VirtualHost>
<VirtualHost *:443>
  SSLCertificateFile /etc/ssl/certs/snakeoil.pem
</VirtualHost>
<VirtualHost *:443>
  ServerName no-cert.test
</VirtualHost>
</IfModule>
""")
    names = {"/etc/ssl/certs/snakeoil.pem": ["n7xak-qth.local", "*.bad", "n7xak-qth"]}
    found = module.apache_tls_sites(Path(d), lambda cert: names.get(cert, []))
    assert found == [("radio.example.test", "/etc/ssl/certs/radio.pem"), ("n7xak-qth.local", "/etc/ssl/certs/snakeoil.pem")], found
    assert module.apache_tls_sites(Path(d) / "missing") == []
    # #933: Debian snakeoil style certificate, Common Name only, no SAN, no ServerName.
    cn_cert = Path(d) / "cn-only.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=N7XAK-Work.local", "-keyout", str(Path(d) / "cn-only.key"), "-out", str(cn_cert)],
                   check=True, capture_output=True, timeout=15)
    assert module.certificate_dns_names(str(cn_cert)) == []
    assert module.certificate_cn_names(str(cn_cert)) == ["N7XAK-Work.local"]
    (Path(d) / "sites-enabled" / "cn.conf").write_text("<VirtualHost *:443>\nSSLCertificateFile %s\n</VirtualHost>\n" % cn_cert)
    assert ("N7XAK-Work.local", str(cn_cert)) in module.apache_tls_sites(Path(d))
print("ASR #570 HTTPS site auto-detection self-test: PASS")
# Adam (N7XAK) follow-up: explicit local certificate for a self-signed HTTPS host.
def cafile_case(trusted, host, expected, cafile="/etc/ssl/certs/ssl-cert-snakeoil.pem"):
    observed = []
    def runner(command, **kwargs):
        observed.append(command)
        assert command[command.index("--cacert")+1] == cafile
        assert "-k" not in command and "--insecure" not in command
        return subprocess.CompletedProcess(command, 0, GOOD+"\n200\n", "")
    with patch.object(module, "trusted_https_cafile", return_value=trusted), \
            patch.dict(os.environ, {"ASR_HEALTH_HTTPS_HOST": host, "ASR_HEALTH_HTTPS_CAFILE": cafile}):
        check = module.dashboard_api_check(runner)
    assert check["state"] == expected, check
    return observed
assert len(cafile_case(True, host, "responsive")) == 1
assert cafile_case(False, host, "local-api-config-invalid") == []
assert cafile_case(True, "", "local-api-config-invalid") == []
with _tempfile.TemporaryDirectory() as d:
    uid = os.getuid()
    pem = Path(d) / "cert.pem"
    pem.write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")
    pem.chmod(0o644)
    key = Path(d) / "key.pem"
    key.write_text("-----BEGIN CERTIFICATE-----\n-----BEGIN PRIVATE KEY-----\n")
    link = Path(d) / "link.pem"
    link.symlink_to(pem)
    writable = Path(d) / "writable.pem"
    writable.write_text(pem.read_text())
    writable.chmod(0o666)
    for bad in ("relative.pem", str(key), str(link), str(writable), str(Path(d) / "missing.pem")):
        assert not module.trusted_https_cafile(bad, uid), bad
    # Wrong owner, and parents not controlled by the owner, are both refused.
    assert not module.trusted_https_cafile(str(pem), uid + 1)
    assert not module.trusted_https_cafile(str(pem), uid)
print("PASS dashboard API HTTP, HTTPS redirect, configured hostname, TLS and unsafe redirect cases")

# Real loopback HTTP/TLS fixture, with ephemeral ports (no installed services).
# The runner changes only the test socket destination and trusted CA bundle.
import http.server
import ssl
import sys
import threading

with _tempfile.TemporaryDirectory() as d:
    cert = Path(d) / "cert.pem"
    key = Path(d) / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-days", "1", "-subj", "/CN=radio.example.test",
                    "-addext", "subjectAltName=DNS:radio.example.test,IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)],
                   check=True, capture_output=True, timeout=15)
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            assert self.path == module.DASHBOARD_API_PATH
            if self.server.redirect:
                self.send_response(301)
                self.send_header("Location", self.server.redirect)
                self.send_header("Content-Length", str(len(b"<html>redirect</html>")))
                self.end_headers()
                self.wfile.write(b"<html>redirect</html>")
            else:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(GOOD.encode())))
                self.end_headers()
                self.wfile.write(GOOD.encode())
    class FixtureServer(http.server.HTTPServer):
        def handle_error(self, request, client_address):
            # A client rejecting the certificate can reset the TLS socket.
            if not isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError)):
                super().handle_error(request, client_address)
    httpd = FixtureServer(("127.0.0.1", 0), Handler)
    httpsd = FixtureServer(("127.0.0.1", 0), Handler)
    httpd.redirect = ""
    httpsd.redirect = ""
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    httpsd.socket = tls.wrap_socket(httpsd.socket, server_side=True)
    threads = [threading.Thread(target=server.serve_forever, daemon=True)
               for server in (httpd, httpsd)]
    for thread in threads:
        thread.start()

    def real_case(expected, host="", trust=True, sites=()):
        calls = []
        def runner(command, **kwargs):
            calls.append(command[-1])
            args = command[:-1]
            if "--connect-to" in args:
                i = args.index("--connect-to")
                assert args[i+1] == "::127.0.0.1:443"
                del args[i:i+2]
            server = httpsd if command[-1].startswith("https:") else httpd
            args += ["--connect-to", "::127.0.0.1:"+str(server.server_port)]
            if trust:
                args += ["--cacert", str(cert)]
            response = subprocess.run(args+["--show-error", command[-1]], **kwargs)
            return response
        with patch.dict(os.environ, {"ASR_HEALTH_HTTPS_HOST": host}), \
                patch.object(module, "apache_tls_sites", return_value=sites):
            check = module.dashboard_api_check(runner)
        assert check["state"] == expected, (check, calls)
        return calls
    try:
        assert real_case("responsive") == [HTTP]
        httpd.redirect = HTTPS
        assert real_case("responsive") == [HTTP, HTTPS]
        assert real_case("local-api-tls-unverified", trust=False) == [HTTP, HTTPS]
        # #570: real curl, no setting: the node's own Apache HTTPS site and its
        # exact certificate verify; a different certificate still fails.
        with patch.object(module, "trusted_https_cafile", return_value=True):
            assert real_case("responsive", trust=False, sites=[("radio.example.test", str(cert))]) == [HTTP, HTTPS, named, named]
            assert real_case("local-api-tls-unverified", trust=False, sites=[("wrong.example.test", str(cert))]) == [
                HTTP, HTTPS] + ["https://wrong.example.test"+module.DASHBOARD_API_PATH] * 2
        assert real_case("responsive", host="radio.example.test") == [named]
        # Configured local certificate trusts only that certificate (no default bundle).
        with patch.object(module, "trusted_https_cafile", return_value=True):
            with patch.dict(os.environ, {"ASR_HEALTH_HTTPS_CAFILE": str(cert)}):
                assert real_case("responsive", host="radio.example.test", trust=False) == [named]
            other = Path(d) / "other.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=radio.example.test", "-addext", "subjectAltName=DNS:radio.example.test",
                            "-keyout", str(Path(d) / "other.key"), "-out", str(other)],
                           check=True, capture_output=True, timeout=15)
            with patch.dict(os.environ, {"ASR_HEALTH_HTTPS_CAFILE": str(other)}):
                assert real_case("local-api-tls-unverified", host="radio.example.test", trust=False) == [named]
        assert real_case("local-api-tls-unverified", host="wrong.example.test") == [
            "https://wrong.example.test"+module.DASHBOARD_API_PATH]
        httpd.redirect = "https://example.test"+module.DASHBOARD_API_PATH
        assert real_case("local-api-redirect-unverified") == [HTTP]
    finally:
        for server in (httpd, httpsd):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(timeout=3)
print("PASS real curl loopback HTTP, trusted HTTPS, untrusted CA, wrong hostname and external redirect")

print('ASR post-reboot read-only health self-test: PASS')


# #562: measure the Apache log filesystem, not only the root filesystem.
from types import SimpleNamespace
def storage(blocks=8192, available=8192, files=1000, favail=1000):
    return SimpleNamespace(f_frsize=4096, f_bsize=4096, f_blocks=blocks,
                           f_bavail=available, f_files=files, f_favail=favail)
def sample(**kwargs):
    def read(path):
        assert path == Path('/var/log/apache2')
        return storage(**kwargs)
    return module.apache_log_storage_check(statvfs=read)
assert sample(available=2049)['state'] == 'storage-available'
warn = sample(available=2048)
assert warn['ok'] and warn['warning'] and '8.0 MiB' in warn['detail']
assert sample(available=820)['state'] == 'storage-low'
assert sample(available=819)['state'] == 'storage-critical'
assert not sample(available=0)['ok']
assert sample(favail=0)['state'] == 'storage-critical'
assert sample(favail=250)['state'] == 'storage-low'
assert sample(files=0, favail=0)['state'] == 'storage-available'
assert sample(blocks=0)['state'] == 'storage-unverified'
assert sample(available=8193)['state'] == 'storage-unverified'
assert sample(favail=-1)['state'] == 'storage-unverified'
def inaccessible(path):
    raise PermissionError(path)
assert module.apache_log_storage_check(statvfs=inaccessible)['warning']
print('ASR #562 Apache log storage self-test: PASS (12 assertions)')
