#!/usr/bin/env python3
"""Real PHP/SQLite/HTTP test of optional ASR passkey sign-in (issue #434).

Runs the packaged UserModel.php and asrPasskeys.php under `php -S` against a
synthetic AllScan user table, with a software WebAuthn authenticator (real
P-256 and RSA keys, real signatures) written in PHP. Needs PHP with openssl,
sqlite3 and pdo_sqlite. All accounts and keys are synthetic; nothing here
touches a live node.

  python3 scripts/asr-passkeys-self-test.py [compat/allscan-v1.07/include]
"""
import argparse, base64, http.client, json, os, pwd, re, socket, sqlite3, stat
import subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('include', type=Path, nargs='?', default=ROOT / 'compat/allscan-v1.07/include')
args = parser.parse_args()

ORIGIN = 'https://asr.passkey-test.invalid'
RP_ID = 'asr.passkey-test.invalid'
# The same origin over plain HTTP: every check below expects it to be refused.
PLAIN_HTTP_ORIGIN = ORIGIN.replace('https:', 'http:', 1)
WEEK = 604800

FIXTURE = r'''<?php
declare(strict_types=0);
function arrayToObj($a, $keys) { $o = new stdClass; foreach($keys as $k) if(isset($a[$k])) $o->$k = $a[$k]; return $o; }
function validIpAddr($ip) { return filter_var($ip, FILTER_VALIDATE_IP) !== false; }
function validDbID($i) { return is_numeric($i) && (int)$i > 0; }
function csvToArray($s) { return ($s === null || $s === '') ? [] : explode(',', (string)$s); }
function arrayToCsv($a) { return is_array($a) ? implode(',', $a) : (string)$a; }
function _count($a) { return is_array($a) ? count($a) : 0; }
function diffSecs($t) { return time() - (int)$t; }
function checkIntVals($o, $k) {}
class DB {
	public $error; private $db;
	function __construct($path) { $this->db = new SQLite3($path); $this->db->busyTimeout(3000); }
	function exec($sql) { return $this->db->exec($sql); }
	function getRecords($table, $where = null, $orderBy = null) {
		$rows = []; $r = $this->db->query("SELECT * FROM $table" . ($where ? " WHERE $where" : ''));
		while($row = $r->fetchArray(SQLITE3_ASSOC)) $rows[] = (object)$row; return $rows; }
	function getColList($table) { $cols = []; $r = $this->db->query("PRAGMA table_info($table)");
		while($row = $r->fetchArray(SQLITE3_ASSOC)) $cols[] = $row['name']; return $cols; }
	function updateRow($table, $cols, $vals, $where) {
		$set = implode(',', array_map(function($c) { return "$c=?"; }, $cols));
		$st = $this->db->prepare("UPDATE $table SET $set WHERE $where");
		foreach(array_values($vals) as $i => $v) $st->bindValue($i + 1, $v);
		return $st->execute() !== false; }
}
$urlbase = '/asr';
$GLOBALS['asrPasskeyConfigPath'] = __DIR__ . '/passkeys.json';
$GLOBALS['asrPasskeyStorePath'] = __DIR__ . '/store/passkeys.sqlite3';
if(is_file(__DIR__ . '/now')) $GLOBALS['asrPasskeyNow'] = (int)file_get_contents(__DIR__ . '/now');
require __DIR__ . '/include/UserModel.php';
require __DIR__ . '/authenticator.php';
header('Content-Type: application/json');
$db = new DB(__DIR__ . '/users.db');
$userModel = new UserModel($db);
$route = $_GET['route'] ?? '';
if($route === 'authenticator') { echo json_encode(fixtureAuthenticator(json_decode(file_get_contents('php://input'), true))); exit; }
if($route === 'password-login') {
	$ok = $userModel->validateLogin($_POST['name'] ?? '', $_POST['pass'] ?? '', false);
	echo json_encode(['ok' => $ok, 'error' => $userModel->error ?? '']); exit; }
if($route === 'logout') { $userModel->logout(); echo json_encode(['ok' => true]); exit; }
$user = $userModel->validate();
if($route === 'whoami') { echo json_encode(['name' => $user->name ?? null, 'permission' => (int)($user->permission ?? 0)]); exit; }
[$payload, $status] = asrPasskeyHandle($_GET['action'] ?? '', $userModel, $user);
http_response_code($status); echo json_encode($payload);
'''

AUTHENTICATOR = r'''<?php
// Software WebAuthn authenticator for tests only.
function cborHead($major, $n) {
	if($n < 24) return chr(($major << 5) | $n);
	if($n < 256) return chr(($major << 5) | 24) . chr($n);
	if($n < 65536) return chr(($major << 5) | 25) . pack('n', $n);
	return chr(($major << 5) | 26) . pack('N', $n);
}
function cbor($v) {
	if(is_int($v)) return $v >= 0 ? cborHead(0, $v) : cborHead(1, -1 - $v);
	if(is_array($v) && isset($v['__bytes'])) return cborHead(2, strlen($v['__bytes'])) . $v['__bytes'];
	if(is_string($v)) return cborHead(3, strlen($v)) . $v;
	if(is_array($v)) { $out = cborHead(5, count($v)); foreach($v as $k => $x) $out .= cbor($k) . cbor($x); return $out; }
	throw new Exception('cbor');
}
function b64u($raw) { return rtrim(strtr(base64_encode($raw), '+/', '-_'), '='); }
function ub64u($s) { return base64_decode(strtr($s, '-_', '+/') . str_repeat('=', (4 - strlen($s) % 4) % 4)); }
function fixtureAuthenticator($req) {
	$o = $req['options'];
	$origin = $req['origin'];
	$rpId = $req['rpId'] ?? ($o['rp']['id'] ?? $o['rpId']);
	$flags = $req['flags'] ?? null;
	if($req['op'] === 'create') {
		if(($req['kind'] ?? 'ec') === 'rsa') {
			$key = openssl_pkey_new(['private_key_type' => OPENSSL_KEYTYPE_RSA, 'private_key_bits' => 2048]);
			$d = openssl_pkey_get_details($key)['rsa'];
			$cose = cbor([1 => 3, 3 => -257, -1 => ['__bytes' => $d['n']], -2 => ['__bytes' => $d['e']]]);
		} else {
			$key = openssl_pkey_new(['private_key_type' => OPENSSL_KEYTYPE_EC, 'curve_name' => 'prime256v1']);
			$d = openssl_pkey_get_details($key)['ec'];
			$cose = cbor([1 => 2, 3 => -7, -1 => 1, -2 => ['__bytes' => str_pad($d['x'], 32, "\0", STR_PAD_LEFT)], -3 => ['__bytes' => str_pad($d['y'], 32, "\0", STR_PAD_LEFT)]]);
		}
		openssl_pkey_export($key, $pem);
		$credId = random_bytes(32);
		$counter = (int)($req['counter'] ?? 0);
		$auth = hash('sha256', $rpId, true) . chr($flags ?? 0x45) . pack('N', $counter) . str_repeat("\0", 16) . pack('n', strlen($credId)) . $credId . $cose;
		$client = json_encode(['type' => $req['type'] ?? 'webauthn.create', 'challenge' => $o['challenge'], 'origin' => $origin, 'crossOrigin' => false]);
		$att = cbor(['fmt' => 'none', 'attStmt' => [], 'authData' => ['__bytes' => $auth]]);
		return ['credential' => ['id' => b64u($credId), 'response' => ['clientDataJSON' => b64u($client), 'attestationObject' => b64u($att)]],
			'key' => ['id' => b64u($credId), 'pem' => $pem, 'handle' => $o['user']['id']]];
	}
	$k = $req['key'];
	$auth = hash('sha256', $rpId, true) . chr($flags ?? 0x05) . pack('N', (int)($req['counter'] ?? 0));
	$client = json_encode(['type' => $req['type'] ?? 'webauthn.get', 'challenge' => $o['challenge'], 'origin' => $origin, 'crossOrigin' => false]);
	openssl_sign($auth . hash('sha256', $client, true), $sig, $k['pem'], OPENSSL_ALGO_SHA256);
	if(!empty($req['corrupt'])) $sig[10] = chr(ord($sig[10]) ^ 1);
	return ['id' => $req['id'] ?? $k['id'], 'response' => ['clientDataJSON' => b64u($client), 'authenticatorData' => b64u($auth),
		'signature' => b64u($sig), 'userHandle' => $k['handle']]];
}
'''

passed = 0


def check(label, condition, detail=None):
    global passed
    assert condition, (label, detail)
    passed += 1
    print('PASS', label, flush=True)


with tempfile.TemporaryDirectory(prefix='asr-passkeys-') as directory:
    root = Path(directory)
    (root / 'include').mkdir()
    for name in ('UserModel.php', 'asrPasskeys.php'):
        (root / 'include' / name).write_text((args.include / name).read_text())
    (root / 'index.php').write_text(FIXTURE)
    (root / 'authenticator.php').write_text(AUTHENTICATOR)
    users_db = root / 'users.db'

    def hash_password(password):
        return subprocess.check_output(['php', '-r', 'echo password_hash($argv[1], PASSWORD_BCRYPT);', password], text=True)

    with sqlite3.connect(users_db) as db:
        db.execute('CREATE TABLE user(user_id INTEGER PRIMARY KEY, name TEXT, hash TEXT, email TEXT, location TEXT, nodenums TEXT, permission INTEGER, timezone_id INTEGER, last_login INTEGER DEFAULT 0, last_ip_addr TEXT)')
        db.execute("INSERT INTO user(user_id,name,hash,permission) VALUES (1,'alice',?,10),(2,'bob',?,2)",
                   (hash_password('alice-pass1'), hash_password('bob-pass1')))
    store_dir = root / 'store'
    store_dir.mkdir(mode=0o700)
    os.chmod(store_dir, 0o700)
    config = root / 'passkeys.json'
    now_file = root / 'now'
    base_now = int(time.time())

    def set_now(offset):
        now_file.write_text(str(base_now + offset))

    def enable(on=True, origin=ORIGIN):
        config.write_text(json.dumps({'enabled': on, 'origin': origin}))

    def user_sql(sql, params=()):
        with sqlite3.connect(users_db) as db:
            db.execute(sql, params)

    def store_sql(sql, params=()):
        with sqlite3.connect(store_dir / 'passkeys.sqlite3') as db:
            return db.execute(sql, params).fetchall()

    def reset_failures():
        if (store_dir / 'passkeys.sqlite3').exists():
            store_sql('DELETE FROM failure')

    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    server = subprocess.Popen(['php', '-S', f'127.0.0.1:{port}', str(root / 'index.php')],
                              cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    class Browser:
        def __init__(self):
            self.cookies = {}
            self.last_set_cookie = []

        def request(self, path, method='GET', body=None, headers=None, form=False):
            send = {}
            if self.cookies:
                send['Cookie'] = '; '.join(f'{k}={v}' for k, v in self.cookies.items())
            if body is not None and not form:
                send['Content-Type'] = 'application/json'
                body = json.dumps(body)
            if form:
                send['Content-Type'] = 'application/x-www-form-urlencoded'
            send.update(headers or {})
            connection = http.client.HTTPConnection('127.0.0.1', port, timeout=20)
            try:
                connection.request(method, path, body, send)
                response = connection.getresponse()
                raw = response.read()
                self.last_set_cookie = [v for k, v in response.getheaders() if k.lower() == 'set-cookie']
                for header in self.last_set_cookie:
                    name, _, rest = header.partition('=')
                    value = rest.split(';', 1)[0]
                    if value == '' or 'expires=Thu, 01 Jan 1970' in header or 'Max-Age=0' in header:
                        self.cookies.pop(name, None)
                    else:
                        self.cookies[name] = value
                return response.status, json.loads(raw) if raw else {}
            finally:
                connection.close()

        def api(self, action, body=None, origin=ORIGIN, requested='passkey', method='POST'):
            headers = {'Origin': origin} if origin else {}
            if requested:
                headers['X-ASR-Requested-With'] = requested
            return self.request(f'/?action={action}', method, {} if body is None and method == 'POST' else body, headers)

        def whoami(self):
            return self.request('/?route=whoami')[1]

        def password_login(self, name, password):
            from urllib.parse import urlencode
            return self.request('/?route=password-login', 'POST', urlencode({'name': name, 'pass': password}), form=True)[1]

        def logout(self):
            return self.request('/?route=logout')

    tool = Browser()

    def authenticator(payload):
        return tool.request('/?route=authenticator', 'POST', payload)[1]

    def stepup(browser, password, key, **extra):
        status, up = browser.api('passkey-stepup-options', {'password': password})
        assert status == 200 and up['required'], (status, up)
        return authenticator({'op': 'get', 'options': up['publicKey'], 'origin': ORIGIN, 'key': key, 'counter': 0, **extra})

    def register(browser, password, kind='ec', label='Test key', mutate=None, confirm=None):
        body = {'password': password}
        if confirm is not None:
            body['stepUp'] = stepup(browser, password, confirm)
        status, options = browser.api('passkey-register-options', body)
        assert status == 200, (status, options)
        request = {'op': 'create', 'options': options['publicKey'], 'origin': ORIGIN, 'kind': kind}
        if mutate:
            request.update(mutate)
        made = authenticator(request)
        status, result = browser.api('passkey-register', {**made['credential'], 'label': label})
        return status, result, made

    def login(browser, key, counter=0, mutate=None, reuse=None):
        status, options = browser.api('passkey-login-options')
        assert status == 200, (status, options)
        request = {'op': 'get', 'options': options['publicKey'], 'origin': ORIGIN, 'key': key, 'counter': counter}
        if mutate:
            request.update(mutate)
        assertion = reuse or authenticator(request)
        status, result = browser.api('passkey-login', assertion)
        return status, result, assertion

    try:
        for _ in range(100):
            try:
                tool.whoami()
                break
            except OSError:
                time.sleep(.1)
        set_now(0)

        # --- Feature off: nothing changes for password users.
        alice = Browser()
        status, data = alice.api('passkey-status', method='GET')
        check('disabled by default', status == 200 and data == {'ok': True, 'enabled': False}, data)
        check('disabled endpoints refuse', alice.api('passkey-login-options')[0] == 404)
        check('password login works while disabled', alice.password_login('alice', 'alice-pass1')['ok'] is True)
        check('password session works while disabled', alice.whoami()['name'] == 'alice')
        check('legacy cookie is not a passkey token', not alice.cookies['cpass'].startswith('asrk1.'))
        forged = Browser()
        forged.cookies = {'name': 'alice', 'cpass': 'asrk1.' + '0' * 64}
        check('forged passkey token rejected while disabled', forged.whoami()['name'] is None)

        # --- Configuration must be complete and safe.
        for bad in (PLAIN_HTTP_ORIGIN, 'https://192.0.2.10', 'https://Asr.Example', 'https://a.invalid/asr'):
            enable(origin=bad)
            check(f'unsafe origin {bad} keeps passkeys off', alice.api('passkey-status', method='GET')[1]['enabled'] is False)
        enable()
        status, data = alice.api('passkey-status', method='GET')
        check('enabled status lists no credentials', status == 200 and data['enabled'] and data['credentials'] == [], data)
        # Any group or other access bit on the store directory is unsafe.
        for unsafe_mode in (0o750, 0o701):
            os.chmod(store_dir, unsafe_mode)
            status, data = alice.api('passkey-login-options')
            check(f'unsafe store permissions {oct(unsafe_mode)} fail closed', status == 503, data)
        check('password login unaffected by passkey store failure', Browser().password_login('bob', 'bob-pass1')['ok'] is True)
        os.chmod(store_dir, 0o700)
        store_mode = stat.S_IMODE(os.stat(store_dir / 'passkeys.sqlite3').st_mode)
        check('store database is private', store_mode & 0o077 == 0, oct(store_mode))

        # --- CSRF / request shape.
        anon = Browser()
        check('missing Origin rejected', anon.api('passkey-login-options', origin=None)[0] == 403)
        check('foreign Origin rejected', anon.api('passkey-login-options', origin='https://evil.invalid')[0] == 403)
        check('plain-HTTP Origin rejected', anon.api('passkey-login-options', origin=PLAIN_HTTP_ORIGIN)[0] == 403)
        check('missing control header rejected', anon.api('passkey-login-options', requested=None)[0] == 403)
        check('GET to login rejected', anon.api('passkey-login-options', method='GET')[0] == 405)

        # --- Enrollment needs a signed-in account and its current password.
        check('enrollment needs sign-in', anon.api('passkey-register-options', {'password': 'x'})[0] == 403)
        status, data = alice.api('passkey-register-options', {'password': 'wrong-pass'})
        check('enrollment needs current password', status == 403, data)
        status, result, alice_key_made = register(alice, 'alice-pass1', label='Alice phone')
        check('ES256 passkey enrolled', status == 200 and len(result['credentials']) == 1, result)
        alice_key = alice_key_made['key']
        status, result = alice.api('passkey-register', {**alice_key_made['credential'], 'label': 'again'})
        check('registration response cannot be replayed', status == 400, result)
        # --- #594: a second passkey needs one of the account's existing passkeys.
        status, up = alice.api('passkey-stepup-options', {'password': 'wrong-pass'})
        check('step-up options need the current password', status == 403, up)
        status, up = alice.api('passkey-stepup-options', {'password': 'alice-pass1'})
        check('step-up required once a passkey exists', status == 200 and up['required'] is True
              and [c['id'] for c in up['publicKey']['allowCredentials']] == [alice_key_made['credential']['id']], up)
        status, data = alice.api('passkey-register-options', {'password': 'alice-pass1'})
        check('second passkey refused without step-up', status == 403 and 'existing passkeys' in data['error'], data)
        status, data = alice.api('passkey-register-options', {'password': 'alice-pass1', 'stepUp': stepup(alice, 'alice-pass1', alice_key, corrupt=True)})
        check('forged step-up signature refused', status == 400, data)
        used = stepup(alice, 'alice-pass1', alice_key)
        status, data = alice.api('passkey-register-options', {'password': 'alice-pass1', 'stepUp': used})
        check('valid step-up admits enrollment', status == 200 and 'publicKey' in data, data)
        status, data = alice.api('passkey-register-options', {'password': 'alice-pass1', 'stepUp': used})
        check('step-up assertion cannot be replayed', status == 400, data)
        status, login_options = Browser().api('passkey-login-options')
        as_login = authenticator({'op': 'get', 'options': login_options['publicKey'], 'origin': ORIGIN, 'key': alice_key, 'counter': 0})
        status, data = alice.api('passkey-register-options', {'password': 'alice-pass1', 'stepUp': as_login})
        check('sign-in challenge is not a step-up', status == 400, data)
        status, up = Browser().api('passkey-stepup-options', {'password': 'x'})
        check('step-up needs sign-in', status == 403, up)
        reset_failures()
        status, result, _ = register(alice, 'alice-pass1', mutate={'origin': 'https://evil.invalid'}, confirm=alice_key)
        check('registration with foreign origin rejected', status == 400, result)
        status, result, _ = register(alice, 'alice-pass1', mutate={'rpId': 'evil.invalid'}, confirm=alice_key)
        check('registration with foreign RP ID rejected', status == 400, result)
        status, result, _ = register(alice, 'alice-pass1', mutate={'flags': 0x41}, confirm=alice_key)
        check('registration without user verification rejected', status == 400, result)
        status, result, _ = register(alice, 'alice-pass1', mutate={'type': 'webauthn.get'}, confirm=alice_key)
        check('registration with wrong ceremony type rejected', status == 400, result)
        status, result, _ = register(alice, 'alice-pass1', label='<script>', confirm=alice_key)
        check('unsafe passkey label rejected', status == 400, result)
        reset_failures()
        status, result, rsa_made = register(alice, 'alice-pass1', kind='rsa', label='Alice laptop', confirm=alice_key)
        check('RS256 passkey enrolled (additional device)', status == 200 and len(result['credentials']) == 2, result)
        rsa_key = rsa_made['key']
        status, options = alice.api('passkey-register-options', {'password': 'alice-pass1', 'stepUp': stepup(alice, 'alice-pass1', rsa_key)})
        check('existing passkeys excluded from new enrollment', len(options['publicKey']['excludeCredentials']) == 2, options)

        # --- Sign-in.
        phone = Browser()
        status, result, assertion = login(phone, alice_key)
        check('passkey sign-in succeeds', status == 200 and result['username'] == 'alice', result)
        login_set_cookie = list(phone.last_set_cookie)
        check('passkey session recognised', phone.whoami() == {'name': 'alice', 'permission': 10})
        check('passkey token issued', phone.cookies['cpass'].startswith('asrk1.'))
        cookie = next(h for h in login_set_cookie if h.startswith('cpass='))
        check('session cookie is Secure, HttpOnly, SameSite=Lax, scoped to /asr/',
              all(part in cookie for part in ('secure', 'HttpOnly', 'SameSite=Lax', 'path=/asr/', 'expires=')), cookie)
        expires = int(phone.cookies['lexp'])
        check('cookie expiry is exactly seven days', expires == base_now + WEEK, expires - base_now)
        check('assertion cannot be replayed', phone.api('passkey-login', assertion)[0] == 400)
        status, result, _ = login(Browser(), alice_key, mutate={'corrupt': True})
        check('bad signature rejected', status == 400, result)
        status, result, _ = login(Browser(), alice_key, mutate={'origin': 'https://evil.invalid'})
        check('foreign origin assertion rejected', status == 400, result)
        status, result, _ = login(Browser(), alice_key, mutate={'flags': 0x01})
        check('assertion without user verification rejected', status == 400, result)
        status, result, _ = login(Browser(), alice_key, mutate={'id': 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'})
        check('unknown credential rejected', status == 400, result)
        status, result, _ = login(Browser(), {**alice_key, 'handle': 'bm90LXRoZS1oYW5kbGU'})
        check('mismatched user handle rejected', status == 400, result)
        reset_failures()
        laptop = Browser()
        status, result, _ = login(laptop, rsa_key, counter=5)
        check('RS256 sign-in with counter succeeds', status == 200, result)
        status, result, _ = login(Browser(), rsa_key, counter=5)
        check('non-advancing signature counter rejected', status == 400, result)

        # --- Independent device sessions and explicit sign-out.
        check('second device has its own session', laptop.whoami()['name'] == 'alice' and laptop.cookies['cpass'] != phone.cookies['cpass'])
        phone_cookies = dict(phone.cookies)
        phone.logout()
        check('sign-out clears this browser', phone.whoami()['name'] is None)
        stale = Browser()
        stale.cookies = phone_cookies
        check('signed-out token is dead server-side', stale.whoami()['name'] is None)
        check('other device stays signed in', laptop.whoami()['name'] == 'alice')
        check('password session unaffected', alice.whoami()['name'] == 'alice')

        # --- Fixed seven-day lifetime, never extended by use.
        set_now(WEEK - 60)
        check('session valid just before seven days', laptop.whoami()['name'] == 'alice')
        check('use does not reissue or extend cookie', not any(h.startswith('cpass=') for h in laptop.last_set_cookie))
        set_now(WEEK + 1)
        check('session expires after seven days', laptop.whoami()['name'] is None)
        set_now(0)

        # --- Current account state is enforced on every request.
        reset_failures()
        tablet = Browser()
        login(tablet, alice_key)
        user_sql('UPDATE user SET permission=4 WHERE user_id=1')
        check('role change ends passkey session', tablet.whoami()['name'] is None)
        status, _, _ = login(tablet, alice_key)
        check('new sign-in carries the new role', status == 200 and tablet.whoami() == {'name': 'alice', 'permission': 4})
        user_sql('UPDATE user SET permission=0 WHERE user_id=1')
        check('disabled account session rejected', tablet.whoami()['name'] is None)
        status, result, _ = login(Browser(), alice_key)
        check('disabled account cannot sign in with passkey', status == 403, result)
        user_sql('UPDATE user SET permission=10 WHERE user_id=1')
        check('re-enabling does not revive the old session', tablet.whoami()['name'] is None)
        login(tablet, alice_key)
        user_sql('UPDATE user SET hash=? WHERE user_id=1', (hash_password('alice-pass2'),))
        check('password change ends passkey sessions', tablet.whoami()['name'] is None)
        check('recovery: password sign-in always available', tablet.password_login('alice', 'alice-pass2')['ok'] is True)

        # --- Revocation.
        reset_failures()
        login(laptop, rsa_key, counter=6)
        status, data = tablet.api('passkey-revoke', {'password': 'alice-pass2', 'credentialId': 'AAAAAAAAAAAAAAAAAAAAAA'})
        check('revoking an unknown passkey fails', status == 404, data)
        status, data = tablet.api('passkey-revoke', {'password': 'wrong-pass', 'credentialId': rsa_key['id']})
        check('revocation needs current password', status == 403, data)
        bob = Browser()
        bob.password_login('bob', 'bob-pass1')
        status, data = bob.api('passkey-revoke', {'password': 'bob-pass1', 'credentialId': rsa_key['id']})
        check("another account cannot revoke alice's passkey", status == 404, data)
        status, data = tablet.api('passkey-revoke', {'password': 'alice-pass2', 'credentialId': rsa_key['id']})
        check('passkey revoked', status == 200 and [c['id'] for c in data['credentials']] == [alice_key['id']], data)
        check('revocation ends sessions it created', laptop.whoami()['name'] is None)
        status, result, _ = login(Browser(), rsa_key, counter=7)
        check('revoked passkey cannot sign in', status == 400, result)

        # --- Account deleted and recreated with the same name.
        reset_failures()
        user_sql('DELETE FROM user WHERE user_id=1')
        user_sql("INSERT INTO user(user_id,name,hash,permission) VALUES (3,'alice',?,10)", (hash_password('alice-pass3'),))
        status, result, _ = login(Browser(), alice_key)
        check('recreated account does not inherit old passkeys', status == 403, result)

        # --- Rate limiting.
        reset_failures()
        statuses = []
        for _ in range(25):
            attacker = Browser()
            status, options = attacker.api('passkey-login-options')
            if status != 200:
                statuses.append(status)
                break
            forged_assertion = authenticator({'op': 'get', 'options': options['publicKey'], 'origin': ORIGIN, 'key': alice_key, 'corrupt': True})
            statuses.append(attacker.api('passkey-login', forged_assertion)[0])
        check('repeated failures are rate limited', statuses[-1] == 429 and statuses.count(400) == 20, statuses)
        reset_failures()

        # --- Turning the feature off ends passkey sessions; passwords keep working.
        user_sql("UPDATE user SET name='carol' WHERE user_id=3")
        user_sql("INSERT INTO user(user_id,name,hash,permission) VALUES (4,'dave',?,6)", (hash_password('dave-pass1'),))
        dave = Browser()
        dave.password_login('dave', 'dave-pass1')
        _, _, dave_made = register(dave, 'dave-pass1')
        dave_phone = Browser()
        login(dave_phone, dave_made['key'])
        check('dave signed in with passkey', dave_phone.whoami()['name'] == 'dave')
        enable(False)
        check('disabling passkeys ends passkey sessions', dave_phone.whoami()['name'] is None)
        check('password login unchanged after disabling', Browser().password_login('dave', 'dave-pass1')['ok'] is True)
        enable()

        # --- Administrator helper.
        helper = [sys.executable, str(ROOT / 'scripts/asr-passkeys.py'), '--config', str(root / 'helper.json'), '--store', str(store_dir / 'passkeys.sqlite3')]
        out = subprocess.run(helper + ['status'], capture_output=True, text=True)
        check('helper reports disabled by default', out.returncode == 0 and 'Passkeys: disabled' in out.stdout, out)
        out = subprocess.run(helper + ['enable', '--origin', PLAIN_HTTP_ORIGIN], capture_output=True, text=True)
        check('helper refuses non-HTTPS origin', out.returncode == 2, out)
        out = subprocess.run(helper + ['enable', '--origin', 'https://192.0.2.1'], capture_output=True, text=True)
        check('helper refuses IP origin', out.returncode == 2, out)
        # Effective user, not $USER: sudo/setpriv runners can leave USER=root.
        web_user = pwd.getpwuid(os.geteuid()).pw_name
        out = subprocess.run(helper + ['enable', '--origin', ORIGIN, '--web-user', web_user], capture_output=True, text=True)
        check('helper enable exits cleanly', out.returncode == 0, out)
        written = json.loads((root / 'helper.json').read_text())
        check('helper enables with origin', out.returncode == 0 and written['enabled'] is True and written['origin'] == ORIGIN, (out, written))
        config_mode = stat.S_IMODE(os.stat(root / 'helper.json').st_mode)
        check('helper config is not world readable', config_mode == 0o640, oct(config_mode))
        out = subprocess.run(helper + ['list', '--user', 'dave'], capture_output=True, text=True)
        check('helper lists passkeys', out.returncode == 0 and 'dave\tTest key' in out.stdout, out)
        login(dave_phone, dave_made['key'])
        out = subprocess.run(helper + ['revoke', '--user', 'dave'], capture_output=True, text=True)
        check('helper revokes a user', out.returncode == 0 and 'Removed 1 passkey(s) and 1 session(s)' in out.stdout, out)
        check('helper revocation ends that session', dave_phone.whoami()['name'] is None)
        out = subprocess.run(helper + ['disable', '--web-user', 'asr-no-such-user'], capture_output=True, text=True)
        check('helper disables', out.returncode == 0 and json.loads((root / 'helper.json').read_text())['enabled'] is False, out)
        config_mode = stat.S_IMODE(os.stat(root / 'helper.json').st_mode)
        check('helper config is root-only without a web user', config_mode == 0o600, oct(config_mode))
    finally:
        server.terminate()
        server.wait(timeout=5)

print(f'asr passkeys self-test: {passed} checks passed')
