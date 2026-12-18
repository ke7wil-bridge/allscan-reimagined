<?php
// Optional WebAuthn passkey sign-in for AllScan Reimagined (issue #434).
//
// Passkeys are off unless /etc/allscan-reimagined/passkeys.json enables them
// with an explicit HTTPS origin. Username/password login is never changed by
// this file: it stays available whether passkeys are enabled or not, and is
// the recovery path for a lost or revoked passkey.
//
// Verification is deliberately narrow: ES256 (P-256) and RS256 credentials,
// user verification required, attestation not trusted ("none" conveyance),
// single-use server-side challenges, exact origin and RP ID hash checks,
// and signature counters checked for regression. Sessions are server-side
// records with a fixed seven-day lifetime that is never extended.

const ASR_PASSKEY_TOKEN_PREFIX = 'asrk1.';
const ASR_PASSKEY_SESSION_SECS = 604800;
const ASR_PASSKEY_CHALLENGE_SECS = 300;
const ASR_PASSKEY_MAX_FAILURES = 20;
const ASR_PASSKEY_FAILURE_WINDOW = 600;
const ASR_PASSKEY_MAX_CREDENTIALS = 20;
const ASR_PASSKEY_MAX_OPEN_CHALLENGES = 500;

class AsrPasskeyError extends RuntimeException {
	public $status;
	function __construct($message, $status = 400) {
		parent::__construct($message);
		$this->status = $status;
	}
}

function asrPasskeyNow() {
	return (int)($GLOBALS['asrPasskeyNow'] ?? time());
}

function asrPasskeyConfigPath() {
	return (string)($GLOBALS['asrPasskeyConfigPath'] ?? '/etc/allscan-reimagined/passkeys.json');
}

function asrPasskeyStorePath() {
	return (string)($GLOBALS['asrPasskeyStorePath'] ?? '/var/lib/allscan-reimagined/passkeys/passkeys.sqlite3');
}

// Returns null (feature off) unless every prerequisite is present. Any doubt
// disables passkeys rather than weakening them; password login is unaffected.
function asrPasskeyConfig() {
	if(PHP_VERSION_ID < 70300 || !function_exists('openssl_verify') || !class_exists('PDO')
		|| !in_array('sqlite', PDO::getAvailableDrivers(), true))
		return null;
	$path = asrPasskeyConfigPath();
	if(!is_file($path) || !is_readable($path))
		return null;
	$raw = file_get_contents($path, false, null, 0, 4097);
	$cfg = (is_string($raw) && strlen($raw) <= 4096) ? json_decode($raw, true) : null;
	if(!is_array($cfg) || ($cfg['enabled'] ?? false) !== true)
		return null;
	$origin = (string)($cfg['origin'] ?? '');
	if(!preg_match('#^https://([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*)(:([0-9]{1,5}))?$#D', $origin, $m))
		return null;
	$host = $m[1];
	if(filter_var($host, FILTER_VALIDATE_IP) || (isset($m[6]) && ((int)$m[6] < 1 || (int)$m[6] > 65535)))
		return null;
	$rpName = (string)($cfg['rpName'] ?? '');
	if(!preg_match('/^[A-Za-z0-9 ._()-]{1,64}$/D', $rpName))
		$rpName = 'AllScan Reimagined';
	return ['origin'=>$origin, 'rpId'=>$host, 'rpName'=>$rpName];
}

function asrPasskeyToken($value) {
	return (is_string($value) && preg_match('/^asrk1[.][0-9a-f]{64}$/D', $value)) ? $value : null;
}

function asrPasskeyB64($raw) {
	return rtrim(strtr(base64_encode($raw), '+/', '-_'), '=');
}

function asrPasskeyUnb64($value, $max = 65536) {
	if(!is_string($value) || $value === '' || strlen($value) > $max || !preg_match('/^[A-Za-z0-9_-]+$/D', $value))
		return null;
	$padded = strtr($value, '-_', '+/');
	$padded .= str_repeat('=', (4 - strlen($padded) % 4) % 4);
	$raw = base64_decode($padded, true);
	return ($raw === false || $raw === '') ? null : $raw;
}

function asrPasskeyDb() {
	$path = asrPasskeyStorePath();
	if($path === '' || $path[0] !== '/' || basename($path) !== 'passkeys.sqlite3')
		throw new RuntimeException('Passkey store not configured');
	$dir = dirname($path);
	if(realpath($dir) !== $dir || !is_dir($dir) || (fileperms($dir) & 0077) !== 0 || is_link($path))
		throw new RuntimeException('Passkey store permissions invalid');
	if(file_exists($path) && (!is_file($path) || (fileperms($path) & 0077) !== 0))
		throw new RuntimeException('Passkey database permissions invalid');
	$oldMask = umask(0077);
	try {
		$db = new PDO('sqlite:' . $path, null, null, [PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION, PDO::ATTR_TIMEOUT=>3]);
		$db->exec('CREATE TABLE IF NOT EXISTS user_handle (user_id INTEGER PRIMARY KEY, handle TEXT NOT NULL UNIQUE)');
		$db->exec('CREATE TABLE IF NOT EXISTS credential (id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, user_name TEXT NOT NULL, handle TEXT NOT NULL, public_key TEXT NOT NULL, alg INTEGER NOT NULL, sign_count INTEGER NOT NULL DEFAULT 0, label TEXT NOT NULL, created INTEGER NOT NULL, last_used INTEGER NOT NULL DEFAULT 0)');
		$db->exec('CREATE TABLE IF NOT EXISTS challenge (digest TEXT PRIMARY KEY, purpose TEXT NOT NULL, user_id INTEGER NOT NULL DEFAULT 0, account TEXT NOT NULL DEFAULT \'\', expires INTEGER NOT NULL)');
		$db->exec('CREATE TABLE IF NOT EXISTS session (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL, account TEXT NOT NULL, credential TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL)');
		$db->exec('CREATE TABLE IF NOT EXISTS failure (ip TEXT NOT NULL, at INTEGER NOT NULL)');
	} finally {
		umask($oldMask);
	}
	return $db;
}

// Shares the additive authentication revision used by private login. Any
// permission change (including disable then re-enable) advances it, which
// ends every passkey session for that account.
function asrPasskeyEnsureRevision($allscanDb) {
	$cols = $allscanDb->getColList('user');
	if(!is_array($cols) || !empty($allscanDb->error))
		throw new RuntimeException('Account revision lookup failed');
	if(!in_array('auth_revision', $cols, true) && !$allscanDb->exec('ALTER TABLE user ADD COLUMN auth_revision INTEGER NOT NULL DEFAULT 0'))
		throw new RuntimeException('Account revision initialization failed');
	if(!$allscanDb->exec('CREATE TRIGGER IF NOT EXISTS asr_private_login_permission_revision AFTER UPDATE OF permission ON user WHEN OLD.permission <> NEW.permission BEGIN UPDATE user SET auth_revision=OLD.auth_revision+1 WHERE user_id=NEW.user_id; END'))
		throw new RuntimeException('Account revision trigger initialization failed');
}

// Password changes, renames, deletion/recreation and permission changes all
// change this value and therefore end existing passkey sessions.
function asrPasskeyAccount($user) {
	return hash('sha256', 'asr-passkey-account-v1|' . (int)($user->user_id ?? 0) . '|' . (string)($user->name ?? '')
		. '|' . (string)($user->hash ?? '') . '|' . (int)($user->auth_revision ?? 0));
}

// ---------------------------------------------------------------- CBOR / COSE

function asrPasskeyCborLength($data, &$pos, $info) {
	if($info < 24)
		return $info;
	$sizes = [24=>1, 25=>2, 26=>4, 27=>8];
	if(!isset($sizes[$info]) || $pos + $sizes[$info] > strlen($data))
		throw new AsrPasskeyError('Passkey data is malformed.');
	$bytes = substr($data, $pos, $sizes[$info]);
	$pos += $sizes[$info];
	$value = 0;
	for($i = 0; $i < strlen($bytes); $i++) {
		if($value > 0x7fffff)
			throw new AsrPasskeyError('Passkey data is malformed.');
		$value = ($value << 8) | ord($bytes[$i]);
	}
	return $value;
}

// Minimal definite-length CBOR decoder for WebAuthn attestation objects and
// COSE keys. Byte and text strings both decode to PHP strings.
function asrPasskeyCbor($data, &$pos, $depth = 0) {
	if($depth > 8 || $pos >= strlen($data))
		throw new AsrPasskeyError('Passkey data is malformed.');
	$initial = ord($data[$pos++]);
	$major = $initial >> 5;
	$info = $initial & 0x1f;
	if($major === 7) {
		if($info === 20) return false;
		if($info === 21) return true;
		if($info === 22) return null;
		throw new AsrPasskeyError('Passkey data is malformed.');
	}
	$length = asrPasskeyCborLength($data, $pos, $info);
	switch($major) {
	case 0:
		return $length;
	case 1:
		return -1 - $length;
	case 2:
	case 3:
		if($length > strlen($data) - $pos)
			throw new AsrPasskeyError('Passkey data is malformed.');
		$value = substr($data, $pos, $length);
		$pos += $length;
		return $value;
	case 4:
		if($length > 64)
			throw new AsrPasskeyError('Passkey data is malformed.');
		$list = [];
		for($i = 0; $i < $length; $i++)
			$list[] = asrPasskeyCbor($data, $pos, $depth + 1);
		return $list;
	case 5:
		if($length > 64)
			throw new AsrPasskeyError('Passkey data is malformed.');
		$map = [];
		for($i = 0; $i < $length; $i++) {
			$key = asrPasskeyCbor($data, $pos, $depth + 1);
			if(!is_int($key) && !is_string($key))
				throw new AsrPasskeyError('Passkey data is malformed.');
			if(array_key_exists($key, $map))
				throw new AsrPasskeyError('Passkey data is malformed.');
			$map[$key] = asrPasskeyCbor($data, $pos, $depth + 1);
		}
		return $map;
	}
	throw new AsrPasskeyError('Passkey data is malformed.');
}

function asrPasskeyDer($tag, $body) {
	$length = strlen($body);
	if($length < 128) {
		$encoded = chr($length);
	} else {
		$bytes = ltrim(pack('N', $length), "\0");
		$encoded = chr(0x80 | strlen($bytes)) . $bytes;
	}
	return chr($tag) . $encoded . $body;
}

function asrPasskeyDerInt($bytes) {
	$bytes = ltrim($bytes, "\0");
	if($bytes === '' || (ord($bytes[0]) & 0x80))
		$bytes = "\0" . $bytes;
	return asrPasskeyDer(0x02, $bytes);
}

// Converts a COSE public key to PEM. Only ES256 and RS256 are accepted.
function asrPasskeyCoseToPem($cose) {
	if(!is_array($cose))
		throw new AsrPasskeyError('Unsupported passkey type.');
	$kty = $cose[1] ?? null;
	$alg = $cose[3] ?? null;
	if($kty === 2 && $alg === -7) {
		$x = $cose[-2] ?? null;
		$y = $cose[-3] ?? null;
		if(($cose[-1] ?? null) !== 1 || !is_string($x) || !is_string($y) || strlen($x) !== 32 || strlen($y) !== 32)
			throw new AsrPasskeyError('Unsupported passkey type.');
		$algorithm = asrPasskeyDer(0x30, "\x06\x07\x2a\x86\x48\xce\x3d\x02\x01" . "\x06\x08\x2a\x86\x48\xce\x3d\x03\x01\x07");
		$der = asrPasskeyDer(0x30, $algorithm . asrPasskeyDer(0x03, "\x00\x04" . $x . $y));
	} elseif($kty === 3 && $alg === -257) {
		$n = $cose[-1] ?? null;
		$e = $cose[-2] ?? null;
		if(!is_string($n) || !is_string($e) || strlen(ltrim($n, "\0")) < 256 || strlen($n) > 513 || strlen($e) < 1 || strlen($e) > 4)
			throw new AsrPasskeyError('Unsupported passkey type.');
		$algorithm = asrPasskeyDer(0x30, "\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x01\x01\x05\x00");
		$rsaKey = asrPasskeyDer(0x30, asrPasskeyDerInt($n) . asrPasskeyDerInt($e));
		$der = asrPasskeyDer(0x30, $algorithm . asrPasskeyDer(0x03, "\x00" . $rsaKey));
	} else {
		throw new AsrPasskeyError('Unsupported passkey type. Use a passkey that supports ES256 or RS256.');
	}
	$pem = "-----BEGIN PUBLIC KEY-----\n" . chunk_split(base64_encode($der), 64, "\n") . "-----END PUBLIC KEY-----\n";
	if(openssl_pkey_get_public($pem) === false)
		throw new AsrPasskeyError('Passkey public key is invalid.');
	return [$pem, $alg];
}

// ---------------------------------------------------------------- Verification

function asrPasskeyClientData($encoded, $type, $cfg) {
	$json = asrPasskeyUnb64($encoded, 8192);
	$data = is_string($json) ? json_decode($json, true) : null;
	if(!is_array($data) || ($data['type'] ?? null) !== $type)
		throw new AsrPasskeyError('Passkey verification failed.');
	if(($data['origin'] ?? null) !== $cfg['origin'] || ($data['crossOrigin'] ?? false) !== false)
		throw new AsrPasskeyError('Passkey verification failed.');
	$challenge = asrPasskeyUnb64($data['challenge'] ?? null, 128);
	if($challenge === null || strlen($challenge) !== 32)
		throw new AsrPasskeyError('Passkey verification failed.');
	return ['challenge'=>$challenge, 'hash'=>hash('sha256', $json, true)];
}

function asrPasskeyAuthData($authData, $cfg, $attested) {
	if(!is_string($authData) || strlen($authData) < 37)
		throw new AsrPasskeyError('Passkey verification failed.');
	if(!hash_equals(hash('sha256', $cfg['rpId'], true), substr($authData, 0, 32)))
		throw new AsrPasskeyError('Passkey verification failed.');
	$flags = ord($authData[32]);
	// User presence and user verification (PIN/biometric) are both required:
	// the passkey replaces the password for this sign-in.
	if(!($flags & 0x01) || !($flags & 0x04))
		throw new AsrPasskeyError('Passkey verification failed. Your device must verify you (PIN or biometric).');
	$result = ['flags'=>$flags, 'signCount'=>unpack('N', substr($authData, 33, 4))[1]];
	if(!$attested)
		return $result;
	if(!($flags & 0x40) || strlen($authData) < 55)
		throw new AsrPasskeyError('Passkey verification failed.');
	$idLength = unpack('n', substr($authData, 53, 2))[1];
	if($idLength < 16 || $idLength > 1023 || 55 + $idLength > strlen($authData))
		throw new AsrPasskeyError('Passkey verification failed.');
	$result['credentialId'] = substr($authData, 55, $idLength);
	$pos = 55 + $idLength;
	$result['cose'] = asrPasskeyCbor($authData, $pos);
	if($pos !== strlen($authData) && !($flags & 0x80))
		throw new AsrPasskeyError('Passkey verification failed.');
	return $result;
}

// ---------------------------------------------------------------- Store helpers

function asrPasskeyIpKey() {
	return hash('sha256', 'asr-passkey-ip|' . (string)($_SERVER['REMOTE_ADDR'] ?? ''));
}

function asrPasskeyCheckThrottle($db) {
	$now = asrPasskeyNow();
	$db->prepare('DELETE FROM failure WHERE at <= ?')->execute([$now - ASR_PASSKEY_FAILURE_WINDOW]);
	$count = $db->prepare('SELECT COUNT(*) FROM failure WHERE ip = ?');
	$count->execute([asrPasskeyIpKey()]);
	if((int)$count->fetchColumn() >= ASR_PASSKEY_MAX_FAILURES)
		throw new AsrPasskeyError('Too many failed passkey attempts. Try again later or sign in with your password.', 429);
}

function asrPasskeyRecordFailure($db) {
	$db->prepare('INSERT INTO failure (ip, at) VALUES (?, ?)')->execute([asrPasskeyIpKey(), asrPasskeyNow()]);
	error_log('ASR passkey: verification failed');
}

function asrPasskeyNewChallenge($db, $purpose, $userId = 0, $account = '') {
	$now = asrPasskeyNow();
	$db->prepare('DELETE FROM challenge WHERE expires <= ?')->execute([$now]);
	$open = $db->query('SELECT COUNT(*) FROM challenge')->fetchColumn();
	if((int)$open >= ASR_PASSKEY_MAX_OPEN_CHALLENGES)
		throw new AsrPasskeyError('Passkey sign-in is busy. Try again shortly.', 429);
	$challenge = random_bytes(32);
	$db->prepare('INSERT INTO challenge (digest, purpose, user_id, account, expires) VALUES (?, ?, ?, ?, ?)')
		->execute([hash('sha256', $challenge), $purpose, (int)$userId, (string)$account, $now + ASR_PASSKEY_CHALLENGE_SECS]);
	return asrPasskeyB64($challenge);
}

// A challenge is deleted as it is read, so every response can be used once.
function asrPasskeyConsumeChallenge($db, $purpose, $challenge) {
	$digest = hash('sha256', $challenge);
	$db->exec('BEGIN IMMEDIATE');
	try {
		$select = $db->prepare('SELECT purpose, user_id, account, expires FROM challenge WHERE digest = ?');
		$select->execute([$digest]);
		$row = $select->fetch(PDO::FETCH_ASSOC);
		$select->closeCursor();
		$db->prepare('DELETE FROM challenge WHERE digest = ?')->execute([$digest]);
		$db->exec('COMMIT');
	} catch(Throwable $e) {
		$db->exec('ROLLBACK');
		throw $e;
	}
	if(!$row || $row['purpose'] !== $purpose || (int)$row['expires'] <= asrPasskeyNow())
		throw new AsrPasskeyError('Passkey request expired. Try again.');
	return $row;
}

function asrPasskeyUserHandle($db, $userId) {
	$select = $db->prepare('SELECT handle FROM user_handle WHERE user_id = ?');
	$select->execute([(int)$userId]);
	$handle = $select->fetchColumn();
	if(is_string($handle) && $handle !== '')
		return $handle;
	$handle = asrPasskeyB64(random_bytes(32));
	$db->prepare('INSERT INTO user_handle (user_id, handle) VALUES (?, ?)')->execute([(int)$userId, $handle]);
	return $handle;
}

function asrPasskeyCookieOptions($expires, $path) {
	return ['expires'=>$expires, 'path'=>$path, 'samesite'=>'Lax', 'httponly'=>true, 'secure'=>true];
}

function asrPasskeyCookiePath() {
	global $urlbase, $cookieUseRootPath;
	return !empty($cookieUseRootPath) ? '/' : rtrim((string)$urlbase, '/') . '/';
}

function asrPasskeySetCookies($name, $token, $expires) {
	$opts = asrPasskeyCookieOptions($expires, asrPasskeyCookiePath());
	foreach(['name'=>$name, 'cpass'=>$token, 'lexp'=>(string)$expires] as $key=>$value)
		if(!setcookie($key, $value, $opts))
			throw new RuntimeException('Could not set passkey session cookie');
}

function asrPasskeyClearCookies() {
	foreach(array_unique([asrPasskeyCookiePath(), '/']) as $path) {
		$opts = asrPasskeyCookieOptions(1, $path);
		foreach(['name', 'cpass', 'lexp'] as $key)
			setcookie($key, '', $opts);
	}
}

// ---------------------------------------------------------------- Sessions

function asrPasskeyIssueSession($db, $user, $credentialId) {
	$now = asrPasskeyNow();
	$expires = $now + ASR_PASSKEY_SESSION_SECS;
	$token = ASR_PASSKEY_TOKEN_PREFIX . bin2hex(random_bytes(32));
	$db->prepare('DELETE FROM session WHERE expires <= ?')->execute([$now]);
	// Signing in again from the same browser replaces that browser's session
	// only. Other devices keep their own independent sessions.
	$previous = asrPasskeyToken($_COOKIE['cpass'] ?? null);
	if($previous)
		$db->prepare('DELETE FROM session WHERE token = ?')->execute([hash('sha256', $previous)]);
	$db->prepare('INSERT INTO session (token, user_id, name, account, credential, created, expires) VALUES (?, ?, ?, ?, ?, ?, ?)')
		->execute([hash('sha256', $token), (int)$user->user_id, (string)$user->name, asrPasskeyAccount($user), $credentialId, $now, $expires]);
	asrPasskeySetCookies((string)$user->name, $token, $expires);
	return $expires;
}

// Validates a passkey session cookie against the server record and the
// current account row. Never extends the session and never falls back to the
// password cookie path.
function asrPasskeySessionUser($userModel, $token, $name) {
	$token = asrPasskeyToken($token);
	if(!$token || !is_string($name) || !preg_match('/^[a-zA-Z0-9-. ]{2,24}$/D', $name) || !asrPasskeyConfig())
		return null;
	try {
		$db = asrPasskeyDb();
		$digest = hash('sha256', $token);
		$select = $db->prepare('SELECT s.user_id, s.name, s.account FROM session s JOIN credential c ON c.id = s.credential AND c.user_id = s.user_id WHERE s.token = ? AND s.expires > ?');
		$select->execute([$digest, asrPasskeyNow()]);
		$row = $select->fetch(PDO::FETCH_ASSOC);
		$select->closeCursor();
		if(!$row || $row['name'] !== $name)
			return null;
		$users = $userModel->getUsers("name='$name'");
		if(is_array($users) && empty($userModel->error)) {
			foreach($users as $user) {
				if((int)$user->user_id === (int)$row['user_id'] && (int)$user->permission > 0
					&& hash_equals($row['account'], asrPasskeyAccount($user)))
					return $user;
			}
		}
		$db->prepare('DELETE FROM session WHERE token = ?')->execute([$digest]);
	} catch(Throwable $e) {
		error_log('ASR passkey: session validation failed');
	}
	return null;
}

function asrPasskeyEndSession($token) {
	$token = asrPasskeyToken($token);
	if($token) {
		try {
			$db = asrPasskeyDb();
			$db->prepare('DELETE FROM session WHERE token = ?')->execute([hash('sha256', $token)]);
		} catch(Throwable $e) {
			error_log('ASR passkey: session removal failed');
		}
	}
	asrPasskeyClearCookies();
}

function asrPasskeyCurrentCredential($db) {
	$token = asrPasskeyToken($_COOKIE['cpass'] ?? null);
	if(!$token)
		return '';
	$select = $db->prepare('SELECT credential FROM session WHERE token = ?');
	$select->execute([hash('sha256', $token)]);
	return (string)($select->fetchColumn() ?: '');
}

// ---------------------------------------------------------------- API

function asrPasskeyLoggedIn($user) {
	return is_object($user) && isset($user->user_id) && preg_match('/^[1-9][0-9]{0,18}$/D', (string)$user->user_id)
		&& (int)($user->permission ?? 0) > 0;
}

function asrPasskeyRequest($cfg) {
	if(($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST')
		throw new AsrPasskeyError('Method not allowed.', 405);
	// Exact Origin and a custom header block cross-site form posts (CSRF).
	if(($_SERVER['HTTP_ORIGIN'] ?? '') !== $cfg['origin'] || ($_SERVER['HTTP_X_ASR_REQUESTED_WITH'] ?? '') !== 'passkey')
		throw new AsrPasskeyError('Passkeys are only available at the configured HTTPS address.', 403);
	if(stripos((string)($_SERVER['CONTENT_TYPE'] ?? ''), 'application/json') !== 0)
		throw new AsrPasskeyError('Invalid passkey request.', 415);
	$raw = file_get_contents('php://input', false, null, 0, 65537);
	if(!is_string($raw) || strlen($raw) > 65536)
		throw new AsrPasskeyError('Invalid passkey request.', 413);
	$input = json_decode($raw, true);
	if(!is_array($input))
		throw new AsrPasskeyError('Invalid passkey request.');
	return $input;
}

function asrPasskeyRequirePassword($db, $user, $input) {
	$password = $input['password'] ?? null;
	if(!is_string($password) || $password === '' || strlen($password) > 128
		|| !password_verify($password, (string)($user->hash ?? ''))) {
		asrPasskeyRecordFailure($db);
		throw new AsrPasskeyError('Enter your current account password to change passkeys.', 403);
	}
}

function asrPasskeyCredentialList($db, $user) {
	$current = asrPasskeyCurrentCredential($db);
	$select = $db->prepare('SELECT id, label, created, last_used FROM credential WHERE user_id = ? ORDER BY created');
	$select->execute([(int)$user->user_id]);
	$list = [];
	foreach($select->fetchAll(PDO::FETCH_ASSOC) as $row)
		$list[] = ['id'=>$row['id'], 'label'=>$row['label'], 'created'=>(int)$row['created'],
			'lastUsed'=>(int)$row['last_used'], 'current'=>$current !== '' && hash_equals($current, $row['id'])];
	return $list;
}

function asrPasskeyHandle($action, $userModel, $user) {
	try {
		$cfg = asrPasskeyConfig();
		if($action === 'passkey-status') {
			if(!$cfg)
				return [['ok'=>true, 'enabled'=>false], 200];
			$payload = ['ok'=>true, 'enabled'=>true, 'rpId'=>$cfg['rpId'], 'origin'=>$cfg['origin']];
			if(asrPasskeyLoggedIn($user)) {
				$db = asrPasskeyDb();
				$payload['credentials'] = asrPasskeyCredentialList($db, $user);
			}
			return [$payload, 200];
		}
		if(!$cfg)
			throw new AsrPasskeyError('Passkeys are not enabled on this node. Sign in with your password.', 404);
		$input = asrPasskeyRequest($cfg);
		$db = asrPasskeyDb();
		asrPasskeyCheckThrottle($db);
		switch($action) {
		case 'passkey-login-options':
			return [['ok'=>true, 'publicKey'=>[
				'challenge'=>asrPasskeyNewChallenge($db, 'login'),
				'rpId'=>$cfg['rpId'],
				'timeout'=>120000,
				'userVerification'=>'required',
				'allowCredentials'=>[],
			]], 200];
		case 'passkey-login':
			return asrPasskeyFinishLogin($db, $cfg, $userModel, $input);
		case 'passkey-stepup-options':
			return asrPasskeyStepUpOptions($db, $cfg, $userModel, $user, $input);
		case 'passkey-register-options':
			return asrPasskeyRegisterOptions($db, $cfg, $userModel, $user, $input);
		case 'passkey-register':
			return asrPasskeyFinishRegister($db, $cfg, $userModel, $user, $input);
		case 'passkey-revoke':
			return asrPasskeyRevoke($db, $user, $input);
		}
		throw new AsrPasskeyError('Unknown passkey action.', 404);
	} catch(AsrPasskeyError $e) {
		return [['ok'=>false, 'error'=>$e->getMessage()], $e->status];
	} catch(Throwable $e) {
		error_log('ASR passkey: service unavailable (' . get_class($e) . ')');
		return [['ok'=>false, 'error'=>'Passkey service is unavailable. Sign in with your password.'], 503];
	}
}

// Verifies one WebAuthn assertion for a challenge of the given purpose and
// returns the stored credential and its challenge. A step-up challenge is
// bound to one account; its passkey must belong to that account.
function asrPasskeyVerifyAssertion($db, $cfg, $input, $purpose) {
	$response = is_array($input['response'] ?? null) ? $input['response'] : [];
	$id = $input['id'] ?? null;
	if(asrPasskeyUnb64($id, 1400) === null)
		throw new AsrPasskeyError('Passkey verification failed.');
	$client = asrPasskeyClientData($response['clientDataJSON'] ?? null, 'webauthn.get', $cfg);
	$challenge = asrPasskeyConsumeChallenge($db, $purpose, $client['challenge']);
	$select = $db->prepare('SELECT * FROM credential WHERE id = ?');
	$select->execute([$id]);
	$credential = $select->fetch(PDO::FETCH_ASSOC);
	$select->closeCursor();
	if(!$credential)
		throw new AsrPasskeyError('This passkey is not registered on this node. Sign in with your password.');
	if($purpose !== 'login' && ((int)$challenge['user_id'] <= 0 || (int)$credential['user_id'] !== (int)$challenge['user_id']))
		throw new AsrPasskeyError('Use one of your own passkeys.', 403);
	$authData = asrPasskeyUnb64($response['authenticatorData'] ?? null, 4096);
	$auth = asrPasskeyAuthData($authData, $cfg, false);
	$signature = asrPasskeyUnb64($response['signature'] ?? null, 1024);
	if($signature === null || openssl_verify($authData . $client['hash'], $signature, $credential['public_key'], OPENSSL_ALGO_SHA256) !== 1)
		throw new AsrPasskeyError('Passkey verification failed.');
	$handle = $response['userHandle'] ?? null;
	if($handle !== null && $handle !== '' && (!is_string($handle) || !hash_equals($credential['handle'], $handle)))
		throw new AsrPasskeyError('Passkey verification failed.');
	// A counter that does not advance can indicate a cloned authenticator.
	// Synced passkeys report zero and are accepted.
	$stored = (int)$credential['sign_count'];
	if(($auth['signCount'] !== 0 || $stored !== 0) && $auth['signCount'] <= $stored)
		throw new AsrPasskeyError('Passkey verification failed.');
	$db->prepare('UPDATE credential SET sign_count = ?, last_used = ? WHERE id = ?')
		->execute([$auth['signCount'], asrPasskeyNow(), $credential['id']]);
	return [$credential, $challenge];
}

function asrPasskeyFinishLogin($db, $cfg, $userModel, $input) {
	try {
		list($credential) = asrPasskeyVerifyAssertion($db, $cfg, $input, 'login');
		$account = $userModel->getUserById((int)$credential['user_id']);
		if(!$account || (string)$account->name !== $credential['user_name'])
			throw new AsrPasskeyError('This passkey no longer matches an account on this node.', 403);
		if((int)$account->permission <= 0)
			throw new AsrPasskeyError('Access Denied (account is currently disabled)', 403);
		asrPasskeyEnsureRevision($userModel->db);
		$account = $userModel->getUserById((int)$credential['user_id']);
		$expires = asrPasskeyIssueSession($db, $account, $credential['id']);
		return [['ok'=>true, 'username'=>(string)$account->name, 'expiresAt'=>$expires], 200];
	} catch(AsrPasskeyError $e) {
		asrPasskeyRecordFailure($db);
		throw $e;
	}
}

// #594: an account that already has a passkey must confirm with one of them
// before adding another. The password stays the recovery path: removing a
// passkey still needs only the password, so a lost device never locks anyone
// out, and the owner notices when their own passkey stops working.
function asrPasskeyStepUpOptions($db, $cfg, $userModel, $user, $input) {
	if(!asrPasskeyLoggedIn($user))
		throw new AsrPasskeyError('Sign in before adding a passkey.', 403);
	asrPasskeyRequirePassword($db, $user, $input);
	$select = $db->prepare('SELECT id FROM credential WHERE user_id = ? ORDER BY created');
	$select->execute([(int)$user->user_id]);
	$existing = $select->fetchAll(PDO::FETCH_COLUMN);
	if(!$existing)
		return [['ok'=>true, 'required'=>false], 200];
	$current = $userModel->getUserById((int)$user->user_id);
	if(!$current || (int)$current->permission <= 0)
		throw new AsrPasskeyError('Account changed. Sign in again.', 403);
	return [['ok'=>true, 'required'=>true, 'publicKey'=>[
		'challenge'=>asrPasskeyNewChallenge($db, 'stepup', (int)$current->user_id, asrPasskeyAccount($current)),
		'rpId'=>$cfg['rpId'],
		'timeout'=>120000,
		'userVerification'=>'required',
		'allowCredentials'=>array_map(function($id) { return ['type'=>'public-key', 'id'=>$id]; }, $existing),
	]], 200];
}

function asrPasskeyRequireStepUp($db, $cfg, $current, $input) {
	$stepUp = is_array($input['stepUp'] ?? null) ? $input['stepUp'] : null;
	if($stepUp === null)
		throw new AsrPasskeyError('Confirm with one of your existing passkeys to add another.', 403);
	try {
		list(, $challenge) = asrPasskeyVerifyAssertion($db, $cfg, $stepUp, 'stepup');
	} catch(AsrPasskeyError $e) {
		asrPasskeyRecordFailure($db);
		throw $e;
	}
	if((int)$challenge['user_id'] !== (int)$current->user_id || !hash_equals($challenge['account'], asrPasskeyAccount($current)))
		throw new AsrPasskeyError('Account changed. Sign in again.', 403);
}

function asrPasskeyRegisterOptions($db, $cfg, $userModel, $user, $input) {
	if(!asrPasskeyLoggedIn($user))
		throw new AsrPasskeyError('Sign in before adding a passkey.', 403);
	asrPasskeyRequirePassword($db, $user, $input);
	$count = $db->prepare('SELECT id FROM credential WHERE user_id = ?');
	$count->execute([(int)$user->user_id]);
	$existing = $count->fetchAll(PDO::FETCH_COLUMN);
	if(count($existing) >= ASR_PASSKEY_MAX_CREDENTIALS)
		throw new AsrPasskeyError('This account already has the maximum number of passkeys. Remove one first.', 409);
	asrPasskeyEnsureRevision($userModel->db);
	$current = $userModel->getUserById((int)$user->user_id);
	if(!$current || (int)$current->permission <= 0)
		throw new AsrPasskeyError('Account changed. Sign in again.', 403);
	if($existing)
		asrPasskeyRequireStepUp($db, $cfg, $current, $input);
	$handle = asrPasskeyUserHandle($db, (int)$current->user_id);
	return [['ok'=>true, 'publicKey'=>[
		'challenge'=>asrPasskeyNewChallenge($db, 'register', (int)$current->user_id, asrPasskeyAccount($current)),
		'rp'=>['id'=>$cfg['rpId'], 'name'=>$cfg['rpName']],
		'user'=>['id'=>$handle, 'name'=>(string)$current->name, 'displayName'=>(string)$current->name],
		'pubKeyCredParams'=>[['type'=>'public-key', 'alg'=>-7], ['type'=>'public-key', 'alg'=>-257]],
		'timeout'=>120000,
		'attestation'=>'none',
		'authenticatorSelection'=>['residentKey'=>'required', 'requireResidentKey'=>true, 'userVerification'=>'required'],
		'excludeCredentials'=>array_map(function($id) { return ['type'=>'public-key', 'id'=>$id]; }, $existing),
	]], 200];
}

function asrPasskeyFinishRegister($db, $cfg, $userModel, $user, $input) {
	if(!asrPasskeyLoggedIn($user))
		throw new AsrPasskeyError('Sign in before adding a passkey.', 403);
	try {
		$response = is_array($input['response'] ?? null) ? $input['response'] : [];
		$client = asrPasskeyClientData($response['clientDataJSON'] ?? null, 'webauthn.create', $cfg);
		$challenge = asrPasskeyConsumeChallenge($db, 'register', $client['challenge']);
		$current = $userModel->getUserById((int)$user->user_id);
		if(!$current || (int)$current->permission <= 0 || (int)$challenge['user_id'] !== (int)$current->user_id
			|| !hash_equals($challenge['account'], asrPasskeyAccount($current)))
			throw new AsrPasskeyError('Account changed. Sign in again.', 403);
		$attestation = asrPasskeyUnb64($response['attestationObject'] ?? null, 32768);
		if($attestation === null)
			throw new AsrPasskeyError('Passkey verification failed.');
		$pos = 0;
		$object = asrPasskeyCbor($attestation, $pos);
		if(!is_array($object) || $pos !== strlen($attestation) || !is_string($object['authData'] ?? null) || !is_string($object['fmt'] ?? null))
			throw new AsrPasskeyError('Passkey verification failed.');
		// Attestation conveyance is "none": the authenticator's make and model
		// are not trusted or recorded, only the credential key it created.
		$auth = asrPasskeyAuthData($object['authData'], $cfg, true);
		$id = asrPasskeyB64($auth['credentialId']);
		if(($input['id'] ?? null) !== $id)
			throw new AsrPasskeyError('Passkey verification failed.');
		list($pem, $alg) = asrPasskeyCoseToPem($auth['cose']);
		$label = trim((string)($input['label'] ?? ''));
		if($label === '')
			$label = 'Passkey';
		if(!preg_match('/^[A-Za-z0-9 ._()\'-]{1,48}$/D', $label))
			throw new AsrPasskeyError('Name the passkey with 1-48 letters, numbers, spaces or . _ - ( ) \'.');
		$exists = $db->prepare('SELECT 1 FROM credential WHERE id = ?');
		$exists->execute([$id]);
		if($exists->fetchColumn())
			throw new AsrPasskeyError('This passkey is already registered.', 409);
		$db->prepare('INSERT INTO credential (id, user_id, user_name, handle, public_key, alg, sign_count, label, created, last_used) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)')
			->execute([$id, (int)$current->user_id, (string)$current->name, asrPasskeyUserHandle($db, (int)$current->user_id),
				$pem, $alg, $auth['signCount'], $label, asrPasskeyNow()]);
		error_log('ASR passkey: credential added for user_id=' . (int)$current->user_id);
		return [['ok'=>true, 'credentials'=>asrPasskeyCredentialList($db, $current)], 200];
	} catch(AsrPasskeyError $e) {
		if($e->status !== 409)
			asrPasskeyRecordFailure($db);
		throw $e;
	}
}

function asrPasskeyRevoke($db, $user, $input) {
	if(!asrPasskeyLoggedIn($user))
		throw new AsrPasskeyError('Sign in before removing a passkey.', 403);
	asrPasskeyRequirePassword($db, $user, $input);
	$id = $input['credentialId'] ?? null;
	if(asrPasskeyUnb64($id, 1400) === null)
		throw new AsrPasskeyError('Choose a passkey to remove.');
	$db->exec('BEGIN IMMEDIATE');
	try {
		$delete = $db->prepare('DELETE FROM credential WHERE id = ? AND user_id = ?');
		$delete->execute([$id, (int)$user->user_id]);
		$removed = $delete->rowCount();
		// Removing a passkey also ends every session that it created.
		if($removed)
			$db->prepare('DELETE FROM session WHERE credential = ?')->execute([$id]);
		$db->exec('COMMIT');
	} catch(Throwable $e) {
		$db->exec('ROLLBACK');
		throw $e;
	}
	if(!$removed)
		throw new AsrPasskeyError('That passkey is not registered to your account.', 404);
	error_log('ASR passkey: credential removed for user_id=' . (int)$user->user_id);
	return [['ok'=>true, 'credentials'=>asrPasskeyCredentialList($db, $user)], 200];
}
