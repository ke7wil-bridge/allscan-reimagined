<?php
// UserModel.php class
// Author: David Gleason - AllScan.info

// Permissions definitions
// Read-Only users cannot execute any form actions but can see the Connection Status and Favorites Tables.
// Read-Modify users can execute all AllScan functions other than adding/editing additional user accounts.
// Full permission users can execute all AllScan functions and can add/edit Read-Only additional user accounts.
// Admin users can execute all AllScan functions but can add/edit only <= Full permission additional users.
// Superusers can create additional users with any permission level.
define('PERMISSION_NONE', 0);
define('PERMISSION_READ_ONLY', 2);
define('PERMISSION_READ_MODIFY', 4);
define('PERMISSION_FULL', 6);
define('PERMISSION_ADMIN', 10);
define('PERMISSION_SUPERUSER', 14);

// Optional passkey sessions (issue #434). Inert unless explicitly enabled,
// and absent when this model is used without the ASR include directory.
if(is_file(__DIR__ . '/asrPasskeys.php'))
	require_once(__DIR__ . '/asrPasskeys.php');
function asrPasskeyCookieToken() {
	return function_exists('asrPasskeyToken') ? asrPasskeyToken($_COOKIE['cpass'] ?? null) : null;
}

$cookieUseRootPath = false;
$cookieSameSiteOpt = 'Lax'; // None/Lax/Strict
$cookieHttpOnlyOpt = true;
$loginThrottleMaxFailures = 12;
$loginThrottleWindowSecs = 600;
$loginThrottleBlockSecs = 900;

// Opt-in only on a dedicated, trusted loopback HTTPS-proxy listener.
// Neither Host nor any forwarded HTTP header grants this policy.
function asrPrivateLoginEnabled() {
	return PHP_VERSION_ID >= 70300
		&& ($_SERVER['ASR_PRIVATE_LOGIN'] ?? '') === '1'
		&& in_array($_SERVER['SERVER_ADDR'] ?? '', ['127.0.0.1', '::1'], true)
		&& in_array($_SERVER['REMOTE_ADDR'] ?? '', ['127.0.0.1', '::1'], true);
}

function userPermission($u=null) {
	global $user;
	if(!$u) {
		if(empty($user))
			return PERMISSION_NONE;
		$u = $user;
	}
	return $u->permission ?? PERMISSION_NONE;
}

class UserModel {
const	TABLENAME = 'user';
public  $db;
public  $error;
private $permissionList = [
	PERMISSION_NONE			=> 'None (Login Disabled)',
	PERMISSION_READ_ONLY	=> 'Read Only',
	PERMISSION_READ_MODIFY	=> 'Read/Modify',
	PERMISSION_FULL			=> 'Full',
	PERMISSION_ADMIN		=> 'Admin',
	PERMISSION_SUPERUSER	=> 'Superuser'];

function __construct($db) {
	$this->db = $db;
}

function getUsers($where=null, $orderBy=null, $minPermission=PERMISSION_NONE) {
	if($minPermission > PERMISSION_NONE) {
		if($where)
			$where = "permission >= $minPermission AND ($where)";
		else
			$where = "permission >= $minPermission";
	}
	$users = $this->db->getRecords(self::TABLENAME, $where, $orderBy);
	$this->checkDbError(__METHOD__);
	if(!_count($users))
		return null;
	foreach($users as &$u) {
		// Validate last login date
		if($u->last_login < 1672964000) // Jan. 5, 23
			$u->last_login = 0;
		// Convert array parms
		$u->nodenums = csvToArray($u->nodenums);
	}
	unset($u);
	return $users;
}

function getUser($email, $minPermission=PERMISSION_NONE) {
	if(!$this->validateEmailAddress($email))
		return null;
	$where = "`email`='$email'";
	$users = $this->getUsers($where, null, $minPermission);
	if(is_array($users) && count($users))
		return($users[0]);
	return null;
}
function getUserById($user_id, $minPermission=PERMISSION_NONE) {
	if(!validDbID($user_id))
		return null;
	$where = "user.user_id=$user_id";
	$users = $this->getUsers($where, null, $minPermission);
	if(is_array($users) && count($users))
		return($users[0]);
	return null;
}
function add($u) {
	if(!$this->validateFields($u))
		return null;
	if($u->pass) {
		if(!$this->validatePassword($u->pass))
			return null;
	} else {
		// Generate passwd if none specified
		$u->pass = $this->generatePassword();
		msg("Generated password for user \"$u->name\": \"$u->pass\". User will not be able to login without this.");
	}
	$u->hash = password_hash($u->pass, PASSWORD_BCRYPT);
	checkIntVals($u, ['timezone_id', 'last_login']);
	// Convert arrays to csv
	$u->nodenums = arrayToCsv($u->nodenums);
	$cols = ['name', 'hash', 'email', 'location', 'nodenums', 'permission', 'timezone_id'];
	$vals = [$u->name, $u->hash, $u->email, $u->location, $u->nodenums, $u->permission, $u->timezone_id];
	$retval = $this->db->insertRow(self::TABLENAME, $cols, $vals);
	$this->checkDbError(__METHOD__);
	return $retval;
}
function update($u) {
	if(!validDbID($u->user_id))
		return null;
	if(!$this->validateFields($u))
		return null;
	$current = $this->getUserById($u->user_id);
	checkIntVals($u, ['timezone_id', 'last_login']);
	// Convert arrays to csv
	$u->nodenums = arrayToCsv($u->nodenums);
	$cols = ['name', 'email', 'location', 'nodenums', 'permission', 'timezone_id'];
	$vals = [$u->name, $u->email, $u->location, $u->nodenums, $u->permission, $u->timezone_id];
	// Permission changes revoke every private session, including a disable and
	// re-enable completed before an old token is presented to the validator.
	if($current && isset($current->auth_revision) && (int)$current->permission !== (int)$u->permission) {
		$cols[] = 'auth_revision';
		$vals[] = (int)$current->auth_revision + 1;
	}
	if($u->last_login) {
		$cols[] = 'last_login';
		$vals[] = $u->last_login;
	}
	if(!empty($u->pass)) {
		if($this->validatePassword($u->pass)) {
			$cols[] = 'hash';
			$vals[] = password_hash($u->pass, PASSWORD_BCRYPT);
		} else {
			unset($this->error);
		}
	}
	$retval = $this->db->updateRow(self::TABLENAME, $cols, $vals, "user_id=$u->user_id");
	$this->checkDbError(__METHOD__);
	return $retval;
}
function validateFields($u) {
	if(!$this->validateName($u->name))
		return null;
	if($u->email && !$this->validateEmailAddress($u->email))
		return null;
	if($u->location && !$this->validateLocation($u->location))
		return null;
	if(!empty($u->nodenums) && !$this->validateNodenums($u->nodenums))
		return null;
	return true;
}
function delete($u) {
	if(!validDbID($u->user_id))
		return null;
	$retval = $this->db->deleteRows(self::TABLENAME, "user_id=$u->user_id");
	// The JSON API returns its own success payload; do not render stock HTML.
	if($retval && !(defined('ASR_JSON_API') && ASR_JSON_API))
		okMsg("Deleted user OK");
	$this->checkDbError(__METHOD__);
	return $retval;
}

function getCount($where=null) {
	$retval = $this->db->getRecordCount(self::TABLENAME, $where);
	if(isset($this->db->error)) {
		$this->error = __METHOD__ .': '. $this->db->error;
		unset($this->db->error);
	}
	return $retval;
}

// Validate user login cookie. Not for processing login forms
function validate() {
	if(asrPrivateLoginEnabled())
		return $this->validatePrivateLogin();
	// A passkey session token is only ever checked against its server-side
	// record; it never falls through to the password cookie comparison.
	if(asrPasskeyCookieToken() !== null)
		return $this->validatePasskeySession();
	$u = arrayToObj($_COOKIE, ['name', 'cpass', 'lexp']);
	if(!isset($u->name) || !isset($u->cpass) || !$u->name || !$u->cpass)
		return null;
	if(!$this->validateName($u->name))
		return null;
	$users = $this->getUsers("name='$u->name'");
	if(!$users || $this->error)
		return null;
	foreach($users as $user) {
		if($user->permission <= PERMISSION_NONE) {
			$this->error = 'Access Denied (account is currently disabled)';
		} elseif($u->cpass === $this->cpass($user->hash)) {
			unset($this->error);
			break;
		}
		$this->error = 'Access Denied';
	}
	if(isset($this->error))
		return null;
	if(!isset($_GET['export']) && isset($_COOKIE['name']) && isset($_COOKIE['cpass'])) {
		// Periodically refresh cookies if expire in 15-35 days
		$age = ($u->lexp > 0) ? ($u->lexp - time()) / 86400.0 : 0;
		if($u->lexp <= 0 || ($age >= 15 && $age <= 35)) {
			$this->setLoginCookies($u->name, $u->cpass, true);
		}
	}
	$user->ip_addr = $_SERVER['REMOTE_ADDR'];
	if(!validIpAddr($user->ip_addr))
		$user->ip_addr = 'Unknown';
	// Update last login time / last IP Addr if changed
	$this->updateUserStats($user);
	return $user;
}

// Process login form submission
function validateLogin($name, $pass, $remember) {
	usleep(rand(20000,500000)); // Prevent response time hack
	$wait = $this->loginThrottleWait();
	if($wait > 0) {
		$this->error = 'Too many failed login attempts. Try again in ' . ceil($wait / 60) . ' minutes.';
		return false;
	}
	if(!$this->validateName($name)) {
		$this->error = 'Invalid Name / Call Sign';
		$this->recordLoginFailure($name);
		return false;
	}
	if(!$this->validatePassword($pass)) {
		$this->error = 'Invalid Password';
		$this->recordLoginFailure($name);
		return false;
	}
	$users = $this->getUsers("name='$name'");
	if($this->error)
		return false;
	if(!$users) {
		$this->error = 'Invalid Login Name';
		$this->recordLoginFailure($name);
		return false;
	}
	foreach($users as $u) {
		if($u->permission <= PERMISSION_NONE) {
			$this->error = 'Access Denied (account is currently disabled)';
		} elseif(password_verify($pass, $u->hash)) {
			unset($this->error);
			$user = $u;
			break;
		}
		$this->error = 'Access Denied';
	}
	if(isset($this->error)) {
		$this->recordLoginFailure($name);
		return false;
	}
	// Send cookies
	$this->clearLoginThrottle();
	if(asrPrivateLoginEnabled()) {
		try {
			$this->issuePrivateLogin($user);
		} catch (Throwable $e) {
			$this->error = 'Private login session storage unavailable';
			error_log('ASR private login: session issuance failed');
			return false;
		}
	} else {
		$this->setLoginCookies($user->name, $this->cpass($user->hash), $remember);
	}
	return true;
}

private function loginThrottleFile() {
	return sys_get_temp_dir() . '/allscan-login-throttle.json';
}

private function loginThrottleIp() {
	$ip = $_SERVER['REMOTE_ADDR'] ?? 'unknown';
	return validIpAddr($ip) ? $ip : 'unknown';
}

private function loginThrottleKey() {
	return hash('sha256', $this->loginThrottleIp());
}

private function loginThrottleMutate($callback) {
	$file = $this->loginThrottleFile();
	$dir = dirname($file);
	if(!is_dir($dir) || !is_writable($dir))
		return null;

	$fp = fopen($file, 'c+');
	if(!$fp)
		return null;
	flock($fp, LOCK_EX);
	rewind($fp);
	$raw = stream_get_contents($fp);
	$data = json_decode($raw ?: '{}', true);
	if(!is_array($data))
		$data = [];

	$now = time();
	foreach($data as $key => $entry) {
		$failures = $entry['failures'] ?? [];
		$blockedUntil = (int) ($entry['blocked_until'] ?? 0);
		if($blockedUntil <= $now && (!is_array($failures) || !count(array_filter($failures, fn($t) => $t >= $now - 86400))))
			unset($data[$key]);
	}

	$result = $callback($data, $now);
	ftruncate($fp, 0);
	rewind($fp);
	fwrite($fp, json_encode($data, JSON_UNESCAPED_SLASHES));
	fflush($fp);
	flock($fp, LOCK_UN);
	fclose($fp);
	return $result;
}

private function loginThrottleWait() {
	$key = $this->loginThrottleKey();
	return (int) ($this->loginThrottleMutate(function($data, $now) use ($key) {
		$blockedUntil = (int) ($data[$key]['blocked_until'] ?? 0);
		return max(0, $blockedUntil - $now);
	}) ?? 0);
}

private function clearLoginThrottle() {
	$key = $this->loginThrottleKey();
	$this->loginThrottleMutate(function(&$data) use ($key) {
		unset($data[$key]);
		return true;
	});
}

private function recordLoginFailure($name) {
	global $loginThrottleMaxFailures, $loginThrottleWindowSecs, $loginThrottleBlockSecs;
	$key = $this->loginThrottleKey();
	$ip = $this->loginThrottleIp();
	$safeName = preg_replace('/[^A-Za-z0-9 _.-]/', '', (string) $name) ?: '-';

	$this->loginThrottleMutate(function(&$data, $now) use ($key, $ip, $safeName, $loginThrottleMaxFailures, $loginThrottleWindowSecs, $loginThrottleBlockSecs) {
		$entry = $data[$key] ?? ['failures'=>[], 'blocked_until'=>0];
		$failures = is_array($entry['failures'] ?? null) ? $entry['failures'] : [];
		$failures = array_values(array_filter($failures, fn($t) => $t >= $now - $loginThrottleWindowSecs));
		$failures[] = $now;
		$entry['failures'] = $failures;
		if(count($failures) >= $loginThrottleMaxFailures)
			$entry['blocked_until'] = $now + $loginThrottleBlockSecs;
		$data[$key] = $entry;
		error_log("AllScan login failed: ip=$ip user=$safeName failures=" . count($failures));
		return true;
	});
}

// Store only token digests and domain-separated account fingerprints.
// Private tokens cannot authenticate through the ordinary ASR login path.
private function privateLoginDb() {
	$path = $_SERVER['ASR_PRIVATE_SESSION_DB'] ?? '';
	if(!is_string($path) || $path === '' || $path[0] !== '/' || basename($path) !== 'sessions.sqlite3')
		throw new RuntimeException('Private login store not configured');
	$dir = dirname($path);
	if(realpath($dir) !== $dir || !is_dir($dir) || (fileperms($dir) & 0077) !== 0 || is_link($path))
		throw new RuntimeException('Private login store permissions invalid');
	if(file_exists($path) && (!is_file($path) || (fileperms($path) & 0077) !== 0))
		throw new RuntimeException('Private login database permissions invalid');
	$oldMask = umask(0077);
	try {
		$db = new PDO('sqlite:' . $path, null, null, [PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION, PDO::ATTR_TIMEOUT=>3]);
		$db->exec('CREATE TABLE IF NOT EXISTS private_login (token TEXT PRIMARY KEY, name TEXT NOT NULL, account TEXT NOT NULL, expires INTEGER NOT NULL)');
	} finally {
		umask($oldMask);
	}
	if($this->db !== null) {
		$cols = $this->db->getColList(self::TABLENAME);
		if(!is_array($cols) || !empty($this->db->error))
			throw new RuntimeException('Account revision lookup failed');
		if(!in_array('auth_revision', $cols, true) && !$this->db->exec('ALTER TABLE user ADD COLUMN auth_revision INTEGER NOT NULL DEFAULT 0'))
			throw new RuntimeException('Account revision initialization failed');
		if(!$this->db->exec('CREATE TRIGGER IF NOT EXISTS asr_private_login_permission_revision AFTER UPDATE OF permission ON user WHEN OLD.permission <> NEW.permission BEGIN UPDATE user SET auth_revision=OLD.auth_revision+1 WHERE user_id=NEW.user_id; END'))
			throw new RuntimeException('Account revision trigger initialization failed');
	}
	return $db;
}

private function privateLoginToken() {
	$token = $_COOKIE['cpass'] ?? '';
	return is_string($token) && preg_match('/^asrp1[.][0-9a-f]{64}$/D', $token) ? $token : null;
}

private function privateAccountFingerprint($user) {
	return hash('sha256', 'asr-private-account-v2|' . (int)($user->user_id ?? 0) . '|' . $user->hash . '|' . (int)($user->auth_revision ?? 0));
}

private function privateLoginCookies($name, $token, $expires) {
	global $urlbase, $cookieUseRootPath;
	$opts = ['expires'=>$expires, 'path'=>$cookieUseRootPath ? '/' : "$urlbase/", 'samesite'=>'Lax', 'httponly'=>true, 'secure'=>true];
	foreach(['name'=>$name, 'cpass'=>$token, 'lexp'=>(string)$expires] as $key=>$value)
		if(!setcookie($key, $value, $opts))
			throw new RuntimeException('Could not set private login cookie');
}

private function issuePrivateLogin($user) {
	$db = $this->privateLoginDb();
	$now = time();
	$expires = $now + 365*86400;
	$token = 'asrp1.' . bin2hex(random_bytes(32));
	$cleanup = $db->prepare('DELETE FROM private_login WHERE expires <= ?');
	$cleanup->execute([$now]);
	$insert = $db->prepare('INSERT INTO private_login (token,name,account,expires) VALUES (?,?,?,?)');
	$insert->execute([hash('sha256',$token), $user->name, $this->privateAccountFingerprint($user), $expires]);
	$this->privateLoginCookies($user->name, $token, $expires);
	return $token;
}

private function validatePrivateLogin() {
	$token = $this->privateLoginToken();
	$name = $_COOKIE['name'] ?? '';
	if(!$token || !is_string($name) || !$this->validateName($name))
		return null;
	try {
		$db = $this->privateLoginDb();
		$digest = hash('sha256',$token);
		$now = time();
		$select = $db->prepare('SELECT name,account,expires FROM private_login WHERE token=? AND expires>?');
		$select->execute([$digest,$now]);
		$row = $select->fetch(PDO::FETCH_ASSOC);
		if(!$row || $row['name'] !== $name)
			return null;
		$users = $this->getUsers("name='$name'");
		if(!$users || !empty($this->error))
			return null;
		foreach($users as $user) {
			if($user->permission <= PERMISSION_NONE || !hash_equals($row['account'], $this->privateAccountFingerprint($user)))
				continue;
			// Server expiry is authoritative, not the client-supplied lexp.
			// A rolling session renews only after at least 30 days.
			if(!isset($_GET['export']) && (int)$row['expires'] <= $now + 335*86400) {
				$expires = $now + 365*86400;
				$update = $db->prepare('UPDATE private_login SET expires=? WHERE token=? AND expires>?');
				$update->execute([$expires,$digest,$now]);
				if($update->rowCount() !== 1)
					return null;
				$this->privateLoginCookies($name,$token,$expires);
			}
			$user->ip_addr = $_SERVER['REMOTE_ADDR'];
			if(!validIpAddr($user->ip_addr))
				$user->ip_addr = 'Unknown';
			$this->updateUserStats($user);
			return $user;
		}
		$delete = $db->prepare('DELETE FROM private_login WHERE token=?');
		$delete->execute([$digest]);
	} catch (Throwable $e) {
		error_log('ASR private login: session validation failed');
	}
	return null;
}

private function validatePasskeySession() {
	$user = asrPasskeySessionUser($this, $_COOKIE['cpass'] ?? null, $_COOKIE['name'] ?? '');
	if(!$user)
		return null;
	$user->ip_addr = $_SERVER['REMOTE_ADDR'];
	if(!validIpAddr($user->ip_addr))
		$user->ip_addr = 'Unknown';
	$this->updateUserStats($user);
	return $user;
}

function setLoginCookies($name, $cpass, $remember) {
	global $urlbase, $cookieSameSiteOpt, $cookieUseRootPath, $cookieHttpOnlyOpt;
	// If 'remember me' set, set cookie for 45 days, otherwise 8 hours
	$exp = time() + ($remember ? 45*86400 : 8*3600);
	$path = $cookieUseRootPath ? '/' : "$urlbase/"; // eg. /allscan/
	// PHP setcookie only supports opts array in >= v7.3.0
	if(PHP_VERSION_ID >= 70300) {
		// Secure only over HTTPS: on HTTP-only nodes it would stop the browser sending the cookie.
		$opts = ['expires'=>$exp, 'path'=>$path, 'samesite'=>$cookieSameSiteOpt, 'httponly'=>$cookieHttpOnlyOpt,
			'secure'=>strtolower((string)($_SERVER['HTTPS'] ?? '')) === 'on'];
		setcookie("name", $name, $opts);
		setcookie("cpass", $cpass, $opts);
		setcookie("lexp", $exp, $opts);
	} else {
		// For < 7.3 PHP versions SameSite parm can be appended to the path parm
		$path .= '; SameSite=' . $cookieSameSiteOpt . ($cookieHttpOnlyOpt ? '; HttpOnly' : '')
			. (strtolower((string)($_SERVER['HTTPS'] ?? '')) === 'on' ? '; Secure' : '');
		setcookie("name", $name, $exp, $path);
		setcookie("cpass", $cpass, $exp, $path);
		setcookie("lexp", $exp, $exp, $path);
    }
}

function logout() {
	if(asrPasskeyCookieToken() !== null) {
		asrPasskeyEndSession($_COOKIE['cpass']);
		return;
	}
	if(asrPrivateLoginEnabled()) {
		global $urlbase;
		if($token = $this->privateLoginToken()) {
			$db = $this->privateLoginDb();
			$delete = $db->prepare('DELETE FROM private_login WHERE token=?');
			$delete->execute([hash('sha256',$token)]);
		}
		foreach(array_unique(["$urlbase/", '/']) as $path) {
			$opts = ['expires'=>1, 'path'=>$path, 'samesite'=>'Lax', 'httponly'=>true, 'secure'=>true];
			foreach(['name','cpass','lexp'] as $key)
				setcookie($key, '', $opts);
		}
		return;
	}
	global $urlbase, $cookieSameSiteOpt, $cookieHttpOnlyOpt;
	if(PHP_VERSION_ID >= 70300) {
		$opts = ['expires'=>1, 'path'=>"$urlbase/", 'samesite'=>$cookieSameSiteOpt, 'httponly'=>$cookieHttpOnlyOpt];
		setcookie("name", '', $opts);
		setcookie("cpass", '', $opts);
		setcookie("lexp", '', $opts);
	} else {
		$path = "$urlbase/" . '; SameSite=' . $cookieSameSiteOpt . ($cookieHttpOnlyOpt ? '; HttpOnly' : '');
		setcookie("name", '', 1, $path);
		setcookie("cpass", '', 1, $path);
		setcookie("lexp", '', 1, $path);
	}
	// Temp TBR: Also clear cookies at old path (pre-v0.52)
	if($urlbase) {
		if(PHP_VERSION_ID >= 70300) {
			$opts = ['expires'=>1, 'path'=>"/", 'samesite'=>$cookieSameSiteOpt, 'httponly'=>$cookieHttpOnlyOpt];
			setcookie("name", '', $opts);
			setcookie("cpass", '', $opts);
			setcookie("lexp", '', $opts);
		} else {
			$path = '/' . '; SameSite=' . $cookieSameSiteOpt . ($cookieHttpOnlyOpt ? '; HttpOnly' : '');
			setcookie("name", '', 1, $path);
			setcookie("cpass", '', 1, $path);
			setcookie("lexp", '', 1, $path);
		}
	}
}

private function updateUserStats($user) {
	if(!isset($user) || !validDbID($user->user_id))
		return;
	$llChanged = (diffSecs($user->last_login) >= 3600);
	$ipChanged = ($user->ip_addr !== $user->last_ip_addr);
	if(!$llChanged && !$ipChanged)
		return true;

	$cols = ['last_login'];
	$vals = [time()];
	if($ipChanged) {
		$cols[] = 'last_ip_addr';
		$vals[] = $user->ip_addr;
	}
	$ret = $this->db->updateRow(self::TABLENAME, $cols, $vals, "user_id=$user->user_id");
	$this->checkDbError(__METHOD__);
	return $ret;
}

function getPermissionList($maxPermission=PERMISSION_READ_ONLY, $minPermission=PERMISSION_NONE) {
	$val = [];
	for($i=$minPermission; $i <= $maxPermission; $i++) {
		if(isset($this->permissionList[$i]))
			$val[$i] = $this->permissionList[$i];
	}
	return $val;
}
function getPermissionName($pval) {
	if($pval < PERMISSION_NONE)
		return null;
	if($pval > PERMISSION_SUPERUSER)
		$pval = PERMISSION_SUPERUSER;
	return $this->permissionList[$pval];
}
// Below called from Settings page
function changePassword($post) {
	global $user;
	if($post['pass'] !== $post['confirm']) {
		$this->error = 'Passwords do not match';
		return false;
	}
	if(!$this->validatePassword($post['pass']))
		return false;
	$user->pass = $post['pass'];
	$this->update($user);
	return !$this->checkDbError(__METHOD__);
}

function validateEmailAddress($email) {
	if(!validEmail($email)) {
		$this->error = 'Improperly formatted Email address';
		return false;
	}
	return true;
}
function validateName($name) {
	if(preg_match('/^[a-zA-Z0-9-. ]{2,24}$/', $name) != 1) {
		$this->error = 'Improperly formatted Name. Must be 2-24 Alphanumeric characters';
		return false;
	}
	return true;
}
function validateLocation($loc) {
	if(preg_match('|^[a-zA-Z0-9-.,/#& ]{2,64}$|', $loc) != 1) {
		$this->error = 'Improperly formatted Location. Must be 2-64 Alphanumeric characters';
		return false;
	}
	return true;
}
function validateNodenums($nodenums) {
	foreach($nodenums as $n) {
		if($n < 1 || $n >= 5000000) {
			$this->error = "Improperly formatted node list. '$n' is not a valid node number";
			return false;
		}
	}
	return true;
}
function validatePassword($p) {
	if(!$p || strlen($p) < 6 || preg_match('/^[a-zA-Z0-9~!@#$^&*,._-]{6,16}$/', $p) != 1) {
		$this->error = 'Invalid Password. Must be 6-16 printable ASCII characters';
		return false;
	}
	return true;
}
private function generatePassword($length=10) {
	$letters = '1234567890abcdefghijklmnopqrstuvwxyz1234567890ABCDEFGHIJKLMNOPQRSTUVWXYZ._-';
	$randomString = '';
	$len = strlen($letters);
	for($i=0; $i < $length; $i++)
		$randomString .= $letters[rand(0, $len-1)];
	return $randomString;
}
private function cpass($p) {
	return hash('sha256', $p);
}
function checkDbError($method, $extraTxt='') {
	if(isset($this->db->error)) {
		if($extraTxt !== '')
			$extraTxt = "($extraTxt)";
		$this->error = $method . $extraTxt . ': ' . $this->db->error;
		unset($this->db->error);
		return true;
	}
	return false;
}

}
