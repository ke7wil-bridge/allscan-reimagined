<?php
// AllScan Reimagined Settings controller
$asrSettingsFunctionsOnly = defined('ASR_SETTINGS_FUNCTIONS_ONLY') && ASR_SETTINGS_FUNCTIONS_ONLY;
if(!$asrSettingsFunctionsOnly)
	require_once('../include/common.php');
$html = $asrSettingsFunctionsOnly ? null : new Html();
$msg = [];

define('ASR_SETTINGS_FILE', '/etc/allscan-reimagined/config.json');
define('ASR_SECRETS_FILE', '/etc/allscan-reimagined/secrets.json');
define('SAVE_REIMAGINED_SETTINGS', 'Save Reimagined Settings');
define('ASR_MAX_BRIDGES', 100);
define('ASR_MAX_CUSTOM_YSF_REFLECTORS', 32);
define('ASR_MAX_APPROVED_DESTINATIONS', 256);
define('ASR_ROLLBACK_HELPER', '/usr/local/sbin/allscan-reimagined-rollback');
define('ASR_YSF_BRIDGE_HELPER', '/usr/local/sbin/allscan-reimagined-ysf-bridge-control');
define('ASR_BRIDGE_LIFECYCLE_HELPER', '/usr/local/sbin/allscan-reimagined-bridge-lifecycle');
define('ASR_TIMER_CONTROL_HELPER', '/usr/local/sbin/allscan-reimagined-timer-control');
define('ASR_BRIDGE_SETUP_HELPER', '/usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py');
define('ASR_MAX_YSF_HOSTS_UPLOAD_BYTES', 2000000);
define('ASR_ROLLBACK_CONFIRMATION', 'ROLLBACK_SELECTED_VERSION');

function asrSettingsWebPath($path = '') {
	global $urlbase;
	$base = rtrim((string) $urlbase, '/');
	$suffix = ltrim((string) $path, '/');
	return $suffix === '' ? $base . '/' : $base . '/' . $suffix;
}

function asrSettingsConnectAnnouncementChoice($value, $default) {
	$value = is_string($value) ? strtolower(trim($value)) : $default;
	return in_array($value, ['', 'off', 'on'], true) ? $value : $default;
}

function asrSettingsDefaultConfig() {
	return [
		'headerTitle' => '{CALLSIGN} | Node {NODE}',
		'headerLogo' => asrSettingsWebPath('asr-logo-bright-r-tight.png'),
		'brandByline' => 'by KE7WIL',
		'footerLogo' => asrSettingsWebPath('asr-logo-bright-r-tight.png'),
		'requireLogin' => true,
		'maintainFriendlyNames' => false,
		'announceStartupBridgeSummary' => false,
		'announceNoConnectedBridges' => false,
		'connectAnnouncements' => ['main' => '', 'bridges' => 'off'],
		'lowPowerMode' => false,
		'filterServiceStations' => true,
		'filteredStations' => [],
		'dmrId' => '',
		'bridges' => [],
	];
}

function asrSettingsReadSecrets() {
	if(!is_readable(ASR_SECRETS_FILE))
		return [];
	$data = json_decode((string) file_get_contents(ASR_SECRETS_FILE), true);
	return is_array($data) ? $data : [];
}

function asrSettingsUploadDir() {
	global $wwwroot, $asdir;
	return rtrim($wwwroot, '/') . '/' . trim($asdir, '/') . '/asr-user-content';
}

function asrSettingsUploadUrl() {
	global $urlbase;
	return rtrim($urlbase, '/') . '/asr-user-content';
}

function asrSettingsReadConfig() {
	$defaults = asrSettingsDefaultConfig();
	if(!is_readable(ASR_SETTINGS_FILE))
		return $defaults;
	$data = json_decode((string) file_get_contents(ASR_SETTINGS_FILE), true);
	if(!is_array($data))
		return $defaults;
	$config = array_merge($defaults, $data);
	foreach(['headerLogo', 'footerLogo'] as $key) {
		$config[$key] = asrRebaseLegacyWebPath(
			$config[$key] ?? '',
			'asr-logo-bright-r-tight.png'
		);
	}
	return $config;
}

function asrSettingsCleanText($value, $maxLen) {
	$value = trim((string) $value);
	$value = preg_replace('/[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]/', '', $value);
	if(strlen($value) > $maxLen)
		$value = substr($value, 0, $maxLen);
	return $value;
}

function asrSettingsCleanFilteredStations($value, &$error = '') {
	$values = preg_split('/[\s,]+/', strtoupper((string) $value), -1, PREG_SPLIT_NO_EMPTY) ?: [];
	$result = [];
	foreach($values as $station) {
		$station = trim($station);
		if(!preg_match('/^[A-Z0-9][A-Z0-9_.\/-]{0,14}$/D', $station)) {
			$error = 'Filtered stations must use 1–15 characters: A-Z, 0-9, _, ., /, or -.';
			return [];
		}
		$result[$station] = true;
		if(count($result) > 64) {
			$error = 'No more than 64 custom filtered stations may be saved.';
			return [];
		}
	}
	return array_keys($result);
}

function asrSettingsCleanLogo($value) {
	global $urlbase;
	$value = asrSettingsCleanText($value, 160);
	if($value === '')
		return asrSettingsWebPath('asr-logo-bright-r-tight.png');
	$value = asrRebaseLegacyWebPath($value);
	$localPrefix = preg_quote(rtrim((string) $urlbase, '/'), '#');
	if($localPrefix !== '' && preg_match('#^' . $localPrefix . '/[A-Za-z0-9._/\-]+(\?v=[0-9]+)?$#', $value))
		return $value;
	if(preg_match('#^https?://[A-Za-z0-9._~:/?#\[\]@!$&\'()*+,;=%-]+$#', $value))
		return $value;
	return null;
}

function asrSettingsHandleLogoUpload(&$error) {
	if(empty($_FILES['headerLogoUpload']) || !is_array($_FILES['headerLogoUpload']))
		return '';
	if((int) ($_FILES['headerLogoUpload']['error'] ?? UPLOAD_ERR_NO_FILE) === UPLOAD_ERR_NO_FILE)
		return '';
	if((int) $_FILES['headerLogoUpload']['error'] !== UPLOAD_ERR_OK) {
		$error = (int) $_FILES['headerLogoUpload']['error'] === UPLOAD_ERR_INI_SIZE
			? 'Header logo is too large for this node. Use a smaller image.' : 'Header logo upload failed.';
		return null;
	}
	if((int) ($_FILES['headerLogoUpload']['size'] ?? 0) > 8 * 1024 * 1024) {
		$error = 'Header logo must be 8 MB or smaller.';
		return null;
	}
	$tmp = (string) ($_FILES['headerLogoUpload']['tmp_name'] ?? '');
	$info = @getimagesize($tmp);
	if(!$info || empty($info['mime'])) {
		$error = 'Header logo must be a PNG, JPEG, or WebP image.';
		return null;
	}
	$ext = '';
	if($info['mime'] === 'image/png') $ext = 'png';
	elseif($info['mime'] === 'image/jpeg') $ext = 'jpg';
	elseif($info['mime'] === 'image/webp') $ext = 'webp';
	else {
		$error = 'Header logo must be a PNG, JPEG, or WebP image.';
		return null;
	}
	$uploadDir = asrSettingsUploadDir();
	if(!is_dir($uploadDir) && !mkdir($uploadDir, 0775, true)) {
		$error = 'Could not create the ASR upload directory.';
		return null;
	}
	$target = $uploadDir . '/header-logo.' . $ext;
	if(!move_uploaded_file($tmp, $target)) {
		$error = 'Could not save the uploaded header logo.';
		return null;
	}
	@chmod($target, 0664);
	foreach(['png', 'jpg', 'webp'] as $oldExt) {
		$old = $uploadDir . '/header-logo.' . $oldExt;
		if($old !== $target && file_exists($old)) @unlink($old);
	}
	// The version makes browsers fetch the new image instead of showing the cached old one.
	return asrSettingsUploadUrl() . '/header-logo.' . $ext . '?v=' . time();
}

function asrSettingsCleanBridgeId($value) {
	$value = strtolower(asrSettingsCleanText($value, 32));
	$value = preg_replace('/[^a-z0-9_-]/', '', $value);
	if(!preg_match('/^[a-z][a-z0-9_-]{1,31}$/', $value))
		return '';
	return $value;
}

function asrSettingsSupportedBridgeModes() {
	return ['dmr', 'ysf', 'zello', 'p25', 'nxdn', 'm17', 'beacon', 'dstar'];
}

function asrSettingsBridgeMode($bridge) {
	$candidates = [
		is_array($bridge) ? ($bridge['mode'] ?? '') : '',
		is_array($bridge) ? ($bridge['id'] ?? '') : '',
	];
	foreach($candidates as $candidate) {
		$compact = preg_replace('/[^a-z0-9]/', '', strtolower((string)$candidate));
		foreach(asrSettingsSupportedBridgeModes() as $mode) {
			if(strpos($compact, $mode) === 0)
				return $mode;
		}
	}
	return 'dmr';
}

function asrSettingsNewBridgeId($mode, $cardType, $seen) {
	$base = $mode . ($cardType === 'standard' ? '' : '_net');
	if(!isset($seen[$base])) return $base;
	for($suffix = 2; $suffix <= ASR_MAX_BRIDGES; $suffix++) {
		$candidate = $base . '_' . $suffix;
		if(!isset($seen[$candidate])) return $candidate;
	}
	return '';
}

function asrSettingsDesignatorIsAllowed($value, $mode) {
	$number = (int)$value;
	if(!preg_match('/^[0-9]{1,5}$/D', (string)$value) || $number < 11 || $number > 65534)
		return false;
	$reserved = $mode === 'p25' ? [20, 9999, 10999] : [20, 9999];
	return !in_array($number, $reserved, true);
}

function asrSettingsApprovedDesignators($value, &$error, $label, $mode) {
	$tokens = preg_split('/[\s,]+/', trim((string)$value), -1, PREG_SPLIT_NO_EMPTY);
	$tokens = is_array($tokens) ? array_values(array_unique($tokens)) : [];
	if(count($tokens) > ASR_MAX_APPROVED_DESTINATIONS) {
		$error = "$label supports at most " . ASR_MAX_APPROVED_DESTINATIONS . ' approved destinations.';
		return [];
	}
	foreach($tokens as $token) {
		if(!asrSettingsDesignatorIsAllowed($token, $mode)) {
			$error = "$label approved destinations must be valid 11-65534 designators and cannot use reserved disconnect/control values.";
			return [];
		}
	}
	return $tokens;
}

function asrSettingsApprovedDesignatorsText($destinations) {
	return implode(', ', array_map('strval', is_array($destinations) ? $destinations : []));
}

function asrSettingsParseM17Destinations($value, &$error, $label) {
	$lines = preg_split('/\R/', trim((string)$value), -1, PREG_SPLIT_NO_EMPTY);
	$lines = is_array($lines) ? array_values(array_map('trim', $lines)) : [];
	if(count($lines) > ASR_MAX_APPROVED_DESTINATIONS) {
		$error = "$label supports at most " . ASR_MAX_APPROVED_DESTINATIONS . ' approved destinations.';
		return [];
	}
	$result = [];
	$seen = [];
	foreach($lines as $line) {
		$parts = array_map('trim', explode('|', $line));
		if(count($parts) !== 4) {
			$error = "$label destinations must use REFLECTOR | HOST | PORT | MODULE, one per line.";
			return [];
		}
		[$reflector, $host, $port, $module] = $parts;
		$reflector = strtoupper($reflector);
		$module = strtoupper($module);
		if(!preg_match('/^M17-[A-Z0-9]{3}$/D', $reflector)
			|| !preg_match('/^[A-Za-z0-9.-]{1,253}$/D', $host)
			|| !preg_match('/^[0-9]{1,5}$/D', $port)
			|| (int)$port < 1 || (int)$port > 65535
			|| !preg_match('/^[A-Z]$/D', $module)) {
			$error = "$label has an invalid reflector, host, port, or module.";
			return [];
		}
		$key = $reflector . '|' . $module;
		if(isset($seen[$key])) {
			$error = "$label repeats $reflector module $module.";
			return [];
		}
		$seen[$key] = true;
		$result[] = ['reflector' => $reflector, 'host' => $host, 'port' => (int)$port, 'module' => $module, 'encrypted' => false];
	}
	return $result;
}

function asrSettingsM17DestinationsText($destinations) {
	$lines = [];
	foreach(is_array($destinations) ? $destinations : [] as $target) {
		if(!is_array($target)) continue;
		$lines[] = implode(' | ', [
			(string)($target['reflector'] ?? ''),
			(string)($target['host'] ?? ''),
			(string)($target['port'] ?? ''),
			(string)($target['module'] ?? ''),
		]);
	}
	return implode("\n", $lines);
}

function asrSettingsParseCustomYsfReflectors($value, &$error, $bridgeId) {
	$value = str_replace(["\r\n", "\r"], "\n", (string)$value);
	$lines = array_values(array_filter(array_map('trim', explode("\n", $value)), function($line) {
		return $line !== '';
	}));
	if(count($lines) > ASR_MAX_CUSTOM_YSF_REFLECTORS) {
		$error = "YSF Net Bridge \"$bridgeId\" supports at most " . ASR_MAX_CUSTOM_YSF_REFLECTORS . ' custom reflectors.';
		return [];
	}
	$reflectors = [];
	$seenIds = [];
	$seenNames = [];
	foreach($lines as $index => $line) {
		$parts = array_map('trim', explode('|', $line));
		if(count($parts) < 4 || count($parts) > 5) {
			$error = 'Each custom YSF reflector must use: NAME | 5-DIGIT ID | HOSTNAME OR IP | PORT | OPTIONAL DESCRIPTION.';
			return [];
		}
		$name = strtoupper(preg_replace('/\s+/', ' ', asrSettingsCleanText($parts[0], 16)));
		$id = asrSettingsCleanText($parts[1], 5);
		$host = asrSettingsCleanText($parts[2], 253);
		$portText = asrSettingsCleanText($parts[3], 5);
		$description = asrSettingsCleanText($parts[4] ?? 'Custom ASR reflector', 120);
		$validIp = filter_var($host, FILTER_VALIDATE_IP) !== false;
		$validHost = preg_match('/(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/D', $host) === 1;
		$port = ctype_digit($portText) ? (int)$portText : 0;
		if(!preg_match('/^[A-Z0-9][A-Z0-9 _.-]{0,15}$/D', $name) || preg_match('/^[0-9]{5}$/D', $name)) {
			$error = "Custom YSF reflector line " . ($index + 1) . ' has an invalid name.';
			return [];
		}
		if(!preg_match('/^[0-9]{5}$/D', $id) || $id === '00000') {
			$error = "Custom YSF reflector \"$name\" needs a five-digit ID other than 00000.";
			return [];
		}
		if((!$validIp && !$validHost) || preg_match('/[;\x00-\x20\/\\\\\[\]@]/', $host)) {
			$error = "Custom YSF reflector \"$name\" has an invalid hostname or IP address.";
			return [];
		}
		if($port < 1 || $port > 65535) {
			$error = "Custom YSF reflector \"$name\" needs a port from 1 through 65535.";
			return [];
		}
		if($description === '' || strpos($description, ';') !== false) {
			$error = "Custom YSF reflector \"$name\" has an invalid description.";
			return [];
		}
		$nameKey = strtolower($name);
		if(isset($seenIds[$id]) || isset($seenNames[$nameKey])) {
			$error = 'Custom YSF reflector names and IDs must be unique within each bridge.';
			return [];
		}
		$seenIds[$id] = true;
		$seenNames[$nameKey] = true;
		$reflectors[] = [
			'id' => $id,
			'name' => $name,
			'host' => $host,
			'port' => $port,
			'description' => $description,
		];
	}
	return $reflectors;
}

function asrSettingsCustomYsfReflectorsText($reflectors) {
	$lines = [];
	foreach(is_array($reflectors) ? $reflectors : [] as $reflector) {
		if(!is_array($reflector)) continue;
		$lines[] = implode(' | ', [
			(string)($reflector['name'] ?? ''),
			(string)($reflector['id'] ?? ''),
			(string)($reflector['host'] ?? ''),
			(string)($reflector['port'] ?? ''),
			(string)($reflector['description'] ?? 'Custom ASR reflector'),
		]);
	}
	return implode("\n", $lines);
}

function asrSettingsValidateCustomYsfCatalog($bridges, &$error) {
	$error = '';
	foreach((array)$bridges as $bridge) {
		if(!is_array($bridge) || ($bridge['cardType'] ?? '') !== 'ysf_net' || empty($bridge['ysfCustomReflectors'])) continue;
		$path = (string)($bridge['ysfHostsPath'] ?? '');
		if($path === '' || !is_file($path) || is_link($path) || !is_readable($path) || filesize($path) > 2097152) continue;
		$byId = [];
		$byName = [];
		foreach(file($path, FILE_IGNORE_NEW_LINES) ?: [] as $line) {
			if($line === '' || $line[0] === '#') continue;
			$fields = explode(';', $line);
			if(count($fields) < 5) continue;
			$id = trim($fields[0]);
			$name = strtoupper(trim(preg_replace('/\s+/', ' ', $fields[1])));
			if(!preg_match('/^[0-9]{5}$/D', $id) || $name === '') continue;
			$byId[$id] = $name;
			$byName[strtolower($name)][] = $id;
		}
		foreach($bridge['ysfCustomReflectors'] as $custom) {
			if(!is_array($custom)) continue;
			$id = (string)($custom['id'] ?? '');
			$name = strtoupper((string)($custom['name'] ?? ''));
			$host = strtolower((string)($custom['host'] ?? ''));
			$localOverride = in_array($host, ['127.0.0.1','localhost','::1'], true);
			// The YSF Net wizard stores its own reflector as a custom entry and also
			// writes it into the hosts file. Same ID and same name is that entry
			// (not a duplicate), same as the YSF controller's merge rule.
			if(isset($byId[$id]) && strtoupper($byId[$id]) === $name) continue;
			if(isset($byId[$id]) && !$localOverride) {
				$error = "Custom YSF reflector \"$name\" duplicates installed reflector ID $id. Remove the custom entry and use catalog destination $id.";
				return false;
			}
			$nameIds = $byName[strtolower($name)] ?? [];
			if(!empty($nameIds)) {
				$error = "Custom YSF reflector \"$name\" duplicates the installed catalog. Remove the custom entry and use catalog destination " . implode(', ', $nameIds) . '.';
				return false;
			}
		}
	}
	return true;
}

function asrSettingsDefaultBridgeTitle($id) {
	switch($id) {
		case 'dmr': return 'DMR Bridge';
		case 'dmr_net': return 'DMR Net Bridge';
		case 'ysf': return 'YSF Bridge';
		case 'ysf_net': return 'YSF Net Bridge';
		case 'zello': return 'Zello Bridge';
		case 'beacon': return 'Beacon Bridge';
		case 'p25': return 'P25 Bridge';
		case 'm17': return 'M17 Bridge';
		case 'nxdn': return 'NXDN Bridge';
		case 'dstar': return 'D-Star Bridge';
	}
	return strtoupper(substr($id, 0, 1)) . substr($id, 1) . ' Bridge';
}

function asrSettingsDefaultModeTitle($mode, $cardType) {
	$label = strtoupper($mode);
	if($mode === 'zello') $label = 'Zello';
	if($mode === 'beacon') $label = 'Beacon';
	if($mode === 'dstar') $label = 'D-Star';
	return $label . ($cardType === 'standard' ? ' Bridge' : ' Net Bridge');
}

function asrSettingsDefaultDetailTitle($mode) {
	if($mode === 'zello') return 'Recent Talkers';
	if($mode === 'p25' || $mode === 'nxdn' || $mode === 'm17') return 'Linked Clients';
	return 'Connected Clients';
}

function asrSettingsInstanceSlug($id) {
	$slug = strtolower(preg_replace('/[^a-z0-9]+/', '_', (string)$id));
	return trim($slug, '_');
}

function asrSettingsDerivedDigitalResources($mode, $id) {
	$instance = asrSettingsInstanceSlug($id);
	if($mode === 'p25' || $mode === 'nxdn') {
		$prefix = $mode === 'p25' ? 'P25' : 'NXDN';
		$service = strtolower($prefix) . 'gateway-' . $instance . '.service';
		return [
			'instance' => $instance,
			'gatewayConfig' => '/opt/' . $prefix . 'Gateway_' . $instance . '/' . $prefix . 'Gateway.ini',
			'gatewayService' => $service,
			'mmdvmService' => 'mmdvm_bridge_' . $instance . '.service',
			'analogBridgeService' => 'analog_bridge_' . $instance . '.service',
			'emulatorService' => $mode === 'nxdn' ? 'md380-emu-' . $instance . '.service' : '',
			'mqttName' => $mode . '_gateway_' . $instance,
			'mmdvmMqttName' => $mode . '_mmdvm_' . $instance,
		];
	}
	return ['instance' => $instance];
}

function asrSettingsDerivedM17Ports($id) {
	$base = 17100 + ((int)sprintf('%u', crc32((string)$id)) % 190) * 10;
	return ['bind' => $base, 'usrpRx' => $base + 1, 'usrpTx' => $base + 2];
}

function asrSettingsApprovedDmrTalkgroups($value, &$error, $label) {
	$tokens = preg_split('/[\s,]+/', trim((string)$value), -1, PREG_SPLIT_NO_EMPTY);
	$tokens = is_array($tokens) ? array_values(array_unique($tokens)) : [];
	if(count($tokens) > ASR_MAX_APPROVED_DESTINATIONS) {
		$error = "$label supports at most " . ASR_MAX_APPROVED_DESTINATIONS . ' approved talkgroups.';
		return [];
	}
	foreach($tokens as $token) {
		if(!preg_match('/^[0-9]{1,8}$/D', $token) || (int)$token < 1 || (int)$token > 16777215 || (int)$token === 4000) {
			$error = "$label approved talkgroups must be 1-16777215 and cannot use disconnect TG 4000.";
			return [];
		}
	}
	return $tokens;
}

function asrSettingsApprovedYsfTargets($value, &$error, $label) {
	$lines = preg_split('/\R/', trim((string)$value), -1, PREG_SPLIT_NO_EMPTY);
	$lines = is_array($lines) ? array_values(array_unique(array_map('trim', $lines))) : [];
	if(count($lines) > ASR_MAX_APPROVED_DESTINATIONS) {
		$error = "$label supports at most " . ASR_MAX_APPROVED_DESTINATIONS . ' approved reflectors.';
		return [];
	}
	foreach($lines as $line) {
		if(!preg_match('/^(?:[0-9]{5}|[A-Za-z0-9][A-Za-z0-9 _.-]{0,79})$/D', $line) || $line === '00000') {
			$error = "$label approved reflectors must be exact reflector names or five-digit IDs, one per line.";
			return [];
		}
	}
	return $lines;
}

function asrSettingsClientPayloadHasSupportedShape($payload) {
	if(!is_array($payload)) return false;
	if(array_is_list($payload)) return true;
	foreach($payload as $value) {
		if(is_array($value)) return true;
	}
	return false;
}

// Read legacy installer gains before introducing generic dashboard controls.
// This avoids resetting an existing +5 dB DMR bridge to zero on first edit.
function asrSettingsBridgeGainValue($bridge, $direction) {
    $incoming = $direction === 'in';
    $mode = strtolower((string)($bridge['mode'] ?? ''));
    // Prefer the protocol's installer-authoritative field, which may have
    // changed independently of the generic Settings panel since its last save.
    $specific = [
        'dmr' => ['dmrToAslGainDb', 'aslToDmrGainDb'],
        'p25' => ['digitalToAslGainDb', 'aslToDigitalGainDb'],
        'nxdn' => ['digitalToAslGainDb', 'aslToDigitalGainDb'],
        'ysf' => ['digitalToAslGainDb', 'aslToDigitalGainDb'],
        'm17' => ['digitalToAslGainDb', 'aslToDigitalGainDb'],
        'dstar' => ['digitalToAslGainDb', 'aslToDigitalGainDb'],
        'zello' => ['zelloToAslGainDb', 'aslToZelloGainDb'],
    ];
    $keys = [];
    if(isset($specific[$mode])) $keys[] = $specific[$mode][$incoming ? 0 : 1];
    $keys[] = $incoming ? 'gainInDb' : 'gainOutDb';
    $keys = array_merge($keys, $incoming
        ? ['dmrToAslGainDb', 'digitalToAslGainDb', 'zelloToAslGainDb']
        : ['aslToDmrGainDb', 'aslToDigitalGainDb', 'aslToZelloGainDb']);
    foreach($keys as $key) {
        if(isset($bridge[$key]) && is_numeric($bridge[$key]) && is_finite((float)$bridge[$key]))
            return (float)$bridge[$key];
    }
    return 0.0;
}

// Browsers (and PHP's max_input_vars=1000) cannot carry a long bridge list as
// one field per setting, so the page sends the rows as one JSON field and
// this puts them back. Anything cut off or inconsistent is refused whole.
function asrSettingsExpandBridgeRowsPost(&$error) {
	$raw = $_POST['bridgeRowsJson'] ?? null;
	if($raw === null) {
		$limit = (int) ini_get('max_input_vars');
		$posted = 0;
		$stack = [$_POST];
		while($stack) {
			$item = array_pop($stack);
			foreach($item as $value) {
				if(is_array($value)) $stack[] = $value; else $posted++;
			}
		}
		if($limit > 0 && $posted >= $limit - 3) {
			$error = 'The page sent more settings than the server accepts in one request, so part of the form was cut off. Reload the page and try again. No settings were saved.';
			return false;
		}
		if(isset($_POST['bridgeRowsExpected']) && (int) $_POST['bridgeRowsExpected'] !== count((array) ($_POST['bridgeId'] ?? []))) {
			$error = 'The bridge list that arrived does not match the one on the page. Reload the page and try again. No settings were saved.';
			return false;
		}
		return true;
	}
	$data = is_string($raw) && strlen($raw) <= 8388608 ? json_decode($raw, true, 6) : null;
	if(!is_array($data) || !isset($data['rows']) || !is_int($data['rows']) || !isset($data['fields']) || !is_array($data['fields'])) {
		$error = 'The bridge list could not be read. Reload the page and try again. No settings were saved.';
		return false;
	}
	$ids = $data['fields']['bridgeId'] ?? [];
	if(!is_array($ids) || count($ids) !== $data['rows'] || $data['rows'] < 0 || $data['rows'] > ASR_MAX_BRIDGES) {
		$error = $data['rows'] > ASR_MAX_BRIDGES
			? 'A maximum of ' . ASR_MAX_BRIDGES . ' bridge cards is supported. Remove extra bridge cards before saving. No settings were saved.'
			: 'The bridge list that arrived does not match the one on the page. Reload the page and try again. No settings were saved.';
		return false;
	}
	foreach($data['fields'] as $name => $values) {
		if(!is_string($name) || !preg_match('/^bridge[A-Za-z0-9]+$/D', $name) || !is_array($values) || !array_is_list($values) || count($values) > $data['rows']) {
			$error = 'The bridge list could not be read. Reload the page and try again. No settings were saved.';
			return false;
		}
		foreach($values as $value) {
			if(!is_string($value)) {
				$error = 'The bridge list could not be read. Reload the page and try again. No settings were saved.';
				return false;
			}
		}
		$_POST[$name] = $values;
	}
	unset($_POST['bridgeRowsJson']);
	return true;
}

function asrSettingsInstallLimitError($payload) {
	$config = asrSettingsReadConfig();
	return asrSettingsInstallLimitErrorFor(is_array($config['bridges'] ?? null) ? $config['bridges'] : [], $payload);
}

function asrSettingsInstallLimitErrorFor($bridges, $payload) {
	if(count($bridges) < ASR_MAX_BRIDGES) return '';
	$id = asrSettingsCleanBridgeId(is_array($payload) ? ($payload['bridgeId'] ?? '') : '');
	foreach($bridges as $bridge) {
		if($id !== '' && is_array($bridge) && asrSettingsCleanBridgeId($bridge['id'] ?? '') === $id) return '';
	}
	return 'A maximum of ' . ASR_MAX_BRIDGES . ' bridge cards is supported. Remove a bridge card before adding another. Nothing was installed.';
}

function asrSettingsBridgeRowsFromPost(&$error, $existingBridges = [], $localNode = '') {
	if(!asrSettingsExpandBridgeRowsPost($error)) return [];
	$ids = $_POST['bridgeId'] ?? [];
	$modes = $_POST['bridgeMode'] ?? [];
	$nodes = $_POST['bridgeNode'] ?? [];
	$titles = $_POST['bridgeTitle'] ?? [];
	$gainInValues = $_POST['bridgeGainInDb'] ?? [];
	$gainOutValues = $_POST['bridgeGainOutDb'] ?? [];
	$details = $_POST['bridgeDetailTitle'] ?? [];
	$friendlyNames = $_POST['bridgeFriendlyName'] ?? [];
	$clientSources = $_POST['bridgeClientSource'] ?? [];
	$clientUrls = $_POST['bridgeClientUrl'] ?? [];
	$clientUsernames = $_POST['bridgeClientUsername'] ?? [];
	$cardTypes = $_POST['bridgeCardType'] ?? [];
	$abinfoPaths = $_POST['bridgeAbinfoPath'] ?? [];
	$dvswitchScripts = $_POST['bridgeDvswitchScript'] ?? [];
	$analogConfigs = $_POST['bridgeAnalogConfig'] ?? [];
	$ysfGatewayConfigs = $_POST['bridgeYsfGatewayConfig'] ?? [];
	$mmdvmConfigs = $_POST['bridgeMmdvmConfig'] ?? [];
	$ysfGatewayServices = $_POST['bridgeYsfGatewayService'] ?? [];
	$mmdvmServices = $_POST['bridgeMmdvmService'] ?? [];
	$analogBridgeServices = $_POST['bridgeAnalogBridgeService'] ?? [];
	$emulatorServices = $_POST['bridgeEmulatorService'] ?? [];
	$ysfHostsPaths = $_POST['bridgeYsfHostsPath'] ?? [];
	$ysfCustomReflectorTexts = $_POST['bridgeYsfCustomReflectors'] ?? [];
	$allowTuneValues = $_POST['bridgeAllowTune'] ?? [];
	$fixedRecoveryValues = $_POST['bridgeFixedRecovery'] ?? [];
	$permissionValues = $_POST['bridgePermission'] ?? [];
	$backendModeValues = $_POST['bridgeBackendMode'] ?? [];
	$instanceValues = $_POST['bridgeInstance'] ?? [];
	$gatewayConfigValues = $_POST['bridgeGatewayConfig'] ?? [];
	$gatewayServiceValues = $_POST['bridgeGatewayService'] ?? [];
	$digitalMmdvmServiceValues = $_POST['bridgeDigitalMmdvmService'] ?? [];
	$digitalAnalogServiceValues = $_POST['bridgeDigitalAnalogService'] ?? [];
	$digitalEmulatorServiceValues = $_POST['bridgeDigitalEmulatorService'] ?? [];
	$mqttNameValues = $_POST['bridgeMqttName'] ?? [];
	$mmdvmMqttNameValues = $_POST['bridgeMmdvmMqttName'] ?? [];
	$fixedDestinationValues = $_POST['bridgeFixedDestination'] ?? [];
	$approvedDestinationValues = $_POST['bridgeApprovedDestinations'] ?? [];
	$m17CallsignValues = $_POST['bridgeM17Callsign'] ?? [];
	$m17BindPortValues = $_POST['bridgeM17BindPort'] ?? [];
	$m17UsrpRxPortValues = $_POST['bridgeM17UsrpRxPort'] ?? [];
	$m17UsrpTxPortValues = $_POST['bridgeM17UsrpTxPort'] ?? [];
	$m17ReflectorValues = $_POST['bridgeM17Reflector'] ?? [];
	$m17HostValues = $_POST['bridgeM17Host'] ?? [];
	$m17PortValues = $_POST['bridgeM17Port'] ?? [];
	$m17ModuleValues = $_POST['bridgeM17Module'] ?? [];
	$passwords = $_POST['bridgeClientPassword'] ?? [];
	$bridges = [];
	$seen = [];
	$seenNodes = [];
	$seenUnifiedNetNodes = [];
	$seenControlPaths = [];
	$existingById = [];
	if(is_array($existingBridges)) {
		foreach($existingBridges as $existingBridge) {
			if(!is_array($existingBridge))
				continue;
			$existingId = asrSettingsCleanBridgeId($existingBridge['id'] ?? '');
			if($existingId !== '')
				$existingById[$existingId] = $existingBridge;
		}
	}
	$count = max(count($ids), count($modes), count($nodes), count($titles), count($details), count($friendlyNames), count($clientSources), count($clientUrls), count($clientUsernames), count($cardTypes), count($abinfoPaths), count($dvswitchScripts), count($analogConfigs), count($ysfGatewayConfigs), count($mmdvmConfigs), count($ysfGatewayServices), count($mmdvmServices), count($analogBridgeServices), count($emulatorServices), count($ysfHostsPaths), count($ysfCustomReflectorTexts), count($allowTuneValues), count($fixedRecoveryValues), count($permissionValues), count($backendModeValues), count($instanceValues), count($gatewayConfigValues), count($gatewayServiceValues), count($digitalMmdvmServiceValues), count($digitalAnalogServiceValues), count($digitalEmulatorServiceValues), count($mqttNameValues), count($mmdvmMqttNameValues), count($fixedDestinationValues), count($approvedDestinationValues), count($m17CallsignValues), count($m17BindPortValues), count($m17UsrpRxPortValues), count($m17UsrpTxPortValues), count($m17ReflectorValues), count($m17HostValues), count($m17PortValues), count($m17ModuleValues), count($passwords));
	if($count > ASR_MAX_BRIDGES) {
		$error = 'A maximum of ' . ASR_MAX_BRIDGES . ' bridge cards is supported. Remove extra bridge cards before saving. No settings were saved.';
		return [];
	}

	for($i = 0; $i < $count; $i++) {
		$rawId = asrSettingsCleanText($ids[$i] ?? '', 32);
		$rawMode = strtolower(asrSettingsCleanText($modes[$i] ?? '', 12));
        $existingGain = $existingById[asrSettingsCleanBridgeId($ids[$i] ?? '')] ?? [];
        $gainIn = (string)($gainInValues[$i] ?? asrSettingsBridgeGainValue($existingGain, 'in'));
        $gainOut = (string)($gainOutValues[$i] ?? asrSettingsBridgeGainValue($existingGain, 'out'));
        foreach ([$gainIn, $gainOut] as $gainValue) {
            if (!is_numeric($gainValue) || !is_finite((float)$gainValue) || (float)$gainValue < -20 || (float)$gainValue > 12) {
                $error = 'Bridge audio gains must be between -20 and +12 dB.';
                return [];
            }
        }

		$rawNode = asrSettingsCleanText($nodes[$i] ?? '', 10);
		$rawTitle = asrSettingsCleanText($titles[$i] ?? '', 80);
		$rawDetail = asrSettingsCleanText($details[$i] ?? '', 80);
		$rawFriendlyName = asrSettingsCleanText($friendlyNames[$i] ?? '', 80);
		$rawClientSource = asrSettingsCleanText($clientSources[$i] ?? 'auto', 20);
		$rawClientUrl = asrSettingsCleanText($clientUrls[$i] ?? '', 220);
		$rawClientUsername = asrSettingsCleanText($clientUsernames[$i] ?? '', 80);
		$rawCardType = asrSettingsCleanText($cardTypes[$i] ?? 'standard', 20);
		$rawAbinfoPath = asrSettingsCleanText($abinfoPaths[$i] ?? '', 180);
		$rawDvswitchScript = asrSettingsCleanText($dvswitchScripts[$i] ?? '', 220);
		$rawAnalogConfig = asrSettingsCleanText($analogConfigs[$i] ?? '', 220);
		$rawYsfGatewayConfig = asrSettingsCleanText($ysfGatewayConfigs[$i] ?? '', 220);
		$rawMmdvmConfig = asrSettingsCleanText($mmdvmConfigs[$i] ?? '', 220);
		$rawYsfGatewayService = asrSettingsCleanText($ysfGatewayServices[$i] ?? '', 80);
		$rawMmdvmService = asrSettingsCleanText($mmdvmServices[$i] ?? '', 80);
		$rawAnalogBridgeService = asrSettingsCleanText($analogBridgeServices[$i] ?? '', 80);
		$rawEmulatorService = asrSettingsCleanText($emulatorServices[$i] ?? '', 80);
		$rawYsfHostsPath = asrSettingsCleanText($ysfHostsPaths[$i] ?? '', 220);
		$rawYsfCustomReflectors = (string)($ysfCustomReflectorTexts[$i] ?? '');
		$rawAllowTune = asrSettingsCleanText($allowTuneValues[$i] ?? '0', 4);
		$rawFixedRecovery = asrSettingsCleanText($fixedRecoveryValues[$i] ?? '0', 4);
		$rawPermission = asrSettingsCleanText($permissionValues[$i] ?? '', 20);
		$rawBackendMode = asrSettingsCleanText($backendModeValues[$i] ?? '', 20);
		$rawInstance = asrSettingsCleanText($instanceValues[$i] ?? '', 40);
		$rawGatewayConfig = asrSettingsCleanText($gatewayConfigValues[$i] ?? '', 220);
		$rawGatewayService = asrSettingsCleanText($gatewayServiceValues[$i] ?? '', 80);
		$rawDigitalMmdvmService = asrSettingsCleanText($digitalMmdvmServiceValues[$i] ?? '', 80);
		$rawDigitalAnalogService = asrSettingsCleanText($digitalAnalogServiceValues[$i] ?? '', 80);
		$rawDigitalEmulatorService = asrSettingsCleanText($digitalEmulatorServiceValues[$i] ?? '', 80);
		$rawMqttName = asrSettingsCleanText($mqttNameValues[$i] ?? '', 80);
		$rawMmdvmMqttName = asrSettingsCleanText($mmdvmMqttNameValues[$i] ?? '', 80);
		$rawFixedDestination = asrSettingsCleanText($fixedDestinationValues[$i] ?? '', 12);
		$rawApprovedDestinations = (string)($approvedDestinationValues[$i] ?? '');
		$rawM17Callsign = strtoupper(asrSettingsCleanText($m17CallsignValues[$i] ?? '', 9));
		$rawM17BindPort = asrSettingsCleanText($m17BindPortValues[$i] ?? '', 5);
		$rawM17UsrpRxPort = asrSettingsCleanText($m17UsrpRxPortValues[$i] ?? '', 5);
		$rawM17UsrpTxPort = asrSettingsCleanText($m17UsrpTxPortValues[$i] ?? '', 5);
		$rawM17Reflector = strtoupper(asrSettingsCleanText($m17ReflectorValues[$i] ?? '', 7));
		$rawM17Host = asrSettingsCleanText($m17HostValues[$i] ?? '', 253);
		$rawM17Port = asrSettingsCleanText($m17PortValues[$i] ?? '', 5);
		$rawM17Module = strtoupper(asrSettingsCleanText($m17ModuleValues[$i] ?? '', 1));
		if($rawMode === '' && $rawId !== '') $rawMode = asrSettingsBridgeMode(['id' => $rawId]);
		if($rawId === '' && $rawNode === '' && $rawTitle === '' && $rawDetail === '' && $rawFriendlyName === '' && $rawClientUrl === '' && $rawClientUsername === '')
			continue;

		if(!in_array($rawMode, asrSettingsSupportedBridgeModes(), true)) {
			$error = 'Choose a supported Digital Mode: DMR, YSF, Zello, P25, NXDN, M17, D-Star, or Beacon.';
			return [];
		}
		if(!in_array($rawCardType, ['standard', 'net', 'dmr_net', 'ysf_net', 'p25_net', 'nxdn_net', 'm17_net'], true))
			$rawCardType = 'standard';
		$rawCardType = $rawCardType === 'standard' ? 'standard' : $rawMode . '_net';
		if(in_array($rawMode, ['zello','beacon','dstar'], true) && $rawCardType !== 'standard') {
			$error = 'This mode supports a Standard Bridge card only.';
			return [];
		}
		$id = asrSettingsCleanBridgeId($rawId);
		if($id !== '' && asrSettingsBridgeMode(['id' => $id]) !== $rawMode) $id = '';
		if($id === $rawMode && $rawCardType !== 'standard') $id = '';
		if($id === '') {
			$reservedIds = $seen + array_fill_keys(array_keys($existingById), true);
			$id = asrSettingsNewBridgeId($rawMode, $rawCardType, $reservedIds);
		}
		if($id === '') {
			$error = 'ASR could not create a unique internal ID for this bridge card.';
			return [];
		}
		if(isset($seen[$id])) {
			$error = "Internal bridge ID \"$id\" is listed more than once.";
			return [];
		}
		if(!preg_match('/^[0-9]{3,10}$/', $rawNode)) {
			$error = "Bridge \"$id\" needs a 3-10 digit node number.";
			return [];
		}
		// Allow existing legacy assignments to be saved unchanged, never a new Standard 1999.
		$priorNode = $existingById[$id] ?? [];
		if($rawMode === 'beacon' && ($id !== 'beacon' || ($priorNode['mode'] ?? '') !== 'beacon'
			|| (string)($priorNode['node'] ?? '') !== $rawNode)) {
			$error = 'Use the Beacon setup wizard to install or change its private transport.';
			return [];
		}
		// D-Star needs the stick relay, gateway and node the wizard installs.
		// A saved D-Star bridge may change number through the renumber step on Save.
		if($rawMode === 'dstar' && ($priorNode['mode'] ?? '') !== 'dstar') {
			$error = 'Use + Add Bridge to install a D-Star bridge.';
			return [];
		}
		if(ltrim($rawNode, '0') === '1999' && $rawCardType === 'standard'
			&& !(ltrim((string)($priorNode['node'] ?? ''), '0') === '1999' && ($priorNode['cardType'] ?? 'standard') === 'standard')) {
			$error = 'Node 1999 is reserved for the Unified Net Bridge. Choose another Standard Bridge node.';
			return [];
		}
		$isUnifiedNetNode = $rawNode === '1999' && $rawCardType !== 'standard'
			&& in_array($rawMode, ['dmr','ysf','p25','nxdn','m17'], true);
		if(isset($seenNodes[$rawNode]) && !($isUnifiedNetNode && !empty($seenUnifiedNetNodes[$rawNode]))) {
			$error = "Node $rawNode is already assigned to bridge \"{$seenNodes[$rawNode]}\".";
			return [];
		}
		if($rawClientSource === 'disabled') $rawClientSource = 'auto';
		if(!in_array($rawClientSource, ['auto', 'local_json', 'http_api'], true))
			$rawClientSource = 'auto';
		if($rawClientSource === 'local_json') {
			if($rawClientUrl === '' || $rawClientUrl[0] !== '/' || strpos($rawClientUrl, '..') !== false) {
				$error = "Bridge \"$id\" needs an absolute local JSON path without parent-directory traversal.";
				return [];
			}
			// Runtime client rosters are ephemeral and may not exist in the web
			// container. Do not block unrelated settings saves on collector health.
			// The absolute-path and traversal checks above still apply.

		} elseif($rawClientSource === 'http_api') {
			$parts = parse_url($rawClientUrl);
			if(!is_array($parts) || !in_array(strtolower((string)($parts['scheme'] ?? '')), ['http', 'https'], true) || empty($parts['host'])) {
				$error = "Bridge \"$id\" needs a complete HTTP or HTTPS client-status URL.";
				return [];
			}
		} else {
			$rawClientUrl = '';
			$rawClientUsername = '';
		}

		$isNextDigitalMode = in_array($rawMode, ['p25', 'nxdn', 'm17'], true);
		$existingForMode = is_array($existingById[$id] ?? null) ? $existingById[$id] : [];
		if($rawCardType !== 'standard' && $rawBackendMode === '') $rawBackendMode = 'managed';
		if($rawBackendMode === '' && $rawCardType === 'standard' && $isNextDigitalMode) {
			$rawBackendMode = in_array((string)($existingForMode['backendMode'] ?? ''), ['display_only', 'managed'], true)
				? (string)$existingForMode['backendMode']
				: ((isset($existingForMode['bridgePermission']) || isset($existingForMode['instance']) || isset($existingForMode['m17Callsign'])) ? 'managed' : 'display_only');
		}
		if(!$isNextDigitalMode) $rawBackendMode = 'managed';
		if(!in_array($rawBackendMode, ['display_only', 'managed'], true)) {
			$error = "Choose Display only or Managed backend for " . asrSettingsDefaultModeTitle($rawMode, $rawCardType) . '.';
			return [];
		}

		$derived = asrSettingsDerivedDigitalResources($rawMode, $id);
		if(in_array($rawMode, ['p25', 'nxdn'], true) && $rawBackendMode === 'managed') {
			if($rawInstance === '') $rawInstance = (string)$derived['instance'];
			if($rawGatewayConfig === '') $rawGatewayConfig = (string)$derived['gatewayConfig'];
			if($rawGatewayService === '') $rawGatewayService = (string)$derived['gatewayService'];
			if($rawDigitalMmdvmService === '') $rawDigitalMmdvmService = (string)$derived['mmdvmService'];
			if($rawDigitalAnalogService === '') $rawDigitalAnalogService = (string)$derived['analogBridgeService'];
			if($rawMode === 'nxdn' && $rawDigitalEmulatorService === '') $rawDigitalEmulatorService = (string)$derived['emulatorService'];
			if($rawMode === 'p25') $rawDigitalEmulatorService = '';
			if($rawMqttName === '') $rawMqttName = (string)$derived['mqttName'];
			if($rawMmdvmMqttName === '') $rawMmdvmMqttName = (string)$derived['mmdvmMqttName'];
		}
		if($rawMode === 'm17' && $rawBackendMode === 'managed') {
			$ports = asrSettingsDerivedM17Ports($id);
			if($rawM17BindPort === '') $rawM17BindPort = (string)$ports['bind'];
			if($rawM17UsrpRxPort === '') $rawM17UsrpRxPort = (string)$ports['usrpRx'];
			if($rawM17UsrpTxPort === '') $rawM17UsrpTxPort = (string)$ports['usrpTx'];
		}
		$approvedDestinations = [];
		if($rawCardType === 'dmr_net') {
			if(!in_array($rawPermission, ['self_owned', 'approved'], true)) {
				$error = "DMR Net Bridge \"$id\" requires confirmed permission.";
				return [];
			}
			$approvedDestinations = asrSettingsApprovedDmrTalkgroups($rawApprovedDestinations, $error, "DMR Net Bridge \"$id\"");
			if($error !== '') return [];
			$managedDmrRuntime = !empty($existingForMode['managedNetControl'])
				&& ($existingForMode['backendMode'] ?? '') === 'managed'
				&& ($existingForMode['managedTargetFile'] ?? '') === "/opt/allscan-reimagined-bridges/$id/tgif-run/net-target";
			if(!$managedDmrRuntime) {
				if($existingForMode === [] && $rawAbinfoPath === '' && $rawDvswitchScript === '' && $rawAnalogConfig === '') {
					// #903: a Settings page opened before this Net Bridge was removed still posts its row.
					$error = 'This Settings page is out of date. Refresh it and try again.';
					return [];
				}
				if(!preg_match('#^/tmp/ABInfo_[0-9]{2,5}\.json$#D', $rawAbinfoPath)) {
					$error = "DMR Net Bridge \"$id\" needs an ABInfo path such as /tmp/ABInfo_12345.json.";
					return [];
				}
				if(!preg_match('#^/opt/MMDVM_Bridge[A-Za-z0-9_-]+/dvswitch\.sh$#D', $rawDvswitchScript)) {
					$error = "DMR Net Bridge \"$id\" needs its own dedicated /opt/MMDVM_Bridge.../dvswitch.sh path.";
					return [];
				}
				if(!preg_match('#^/opt/Analog_Bridge[A-Za-z0-9_-]+/Analog_Bridge\.ini$#D', $rawAnalogConfig)) {
					$error = "DMR Net Bridge \"$id\" needs its own dedicated Analog_Bridge.ini path.";
					return [];
				}
				foreach([$rawAbinfoPath, $rawDvswitchScript, $rawAnalogConfig] as $controlPath) {
					if(isset($seenControlPaths[$controlPath])) {
						$error = "DMR control path \"$controlPath\" is already used by bridge \"{$seenControlPaths[$controlPath]}\".";
						return [];
					}
					$seenControlPaths[$controlPath] = $id;
				}
			}
		}
		if($rawCardType === 'ysf_net') {
			if(!in_array($rawPermission, ['self_owned', 'approved'], true)) {
				$error = "YSF Net Bridge \"$id\" requires confirmed permission.";
				return [];
			}
			$approvedDestinations = asrSettingsApprovedYsfTargets($rawApprovedDestinations, $error, "YSF Net Bridge \"$id\"");
			if($error !== '') return [];
			$customYsfReflectors = asrSettingsParseCustomYsfReflectors($rawYsfCustomReflectors, $error, $id);
			if($error !== '') return [];
			if(!preg_match('#^/opt/YSFGateway_([A-Za-z0-9_-]+)/YSFGateway\.ini$#D', $rawYsfGatewayConfig, $gatewayMatch)) {
				$error = "YSF Net Bridge \"$id\" needs its dedicated /opt/YSFGateway_.../YSFGateway.ini path.";
				return [];
			}
			if(!preg_match('#^/opt/MMDVM_Bridge_([A-Za-z0-9_-]+)/MMDVM_Bridge\.ini$#D', $rawMmdvmConfig, $mmdvmMatch)) {
				$error = "YSF Net Bridge \"$id\" needs its dedicated /opt/MMDVM_Bridge_.../MMDVM_Bridge.ini path.";
				return [];
			}
			if(strcasecmp($gatewayMatch[1], $mmdvmMatch[1]) !== 0) {
				$error = "YSF Net Bridge \"$id\" Gateway and MMDVM instance names must match.";
				return [];
			}
			foreach([
				'YSF Gateway' => $rawYsfGatewayService,
				'MMDVM Bridge' => $rawMmdvmService,
			] as $serviceLabel => $serviceName) {
				if(!preg_match('/^[a-z0-9][a-z0-9@_.-]{0,79}\.service$/D', $serviceName)) {
					$error = "YSF Net Bridge \"$id\" needs a valid $serviceLabel service name.";
					return [];
				}
			}
			foreach([$rawAnalogBridgeService, $rawEmulatorService] as $optionalService) {
				if($optionalService !== '' && !preg_match('/^[a-z0-9][a-z0-9@_.-]{0,79}\.service$/D', $optionalService)) {
					$error = "YSF Net Bridge \"$id\" has an invalid optional service name.";
					return [];
				}
			}
			if($rawYsfHostsPath !== '' && !preg_match('#^/var/lib/mmdvm/[A-Za-z0-9_.-]*YSF[A-Za-z0-9_.-]*Hosts[A-Za-z0-9_.-]*$#D', $rawYsfHostsPath)) {
				$error = "YSF Net Bridge \"$id\" has an invalid YSF hosts path.";
				return [];
			}
			if(!empty($customYsfReflectors) && $rawYsfHostsPath === '') {
				$error = "YSF Net Bridge \"$id\" needs its updater-owned YSF Hosts Path before custom reflectors can be added.";
				return [];
			}
			foreach([
				$rawYsfGatewayConfig,
				$rawMmdvmConfig,
				$rawYsfGatewayService,
				$rawMmdvmService,
				$rawAnalogBridgeService,
				$rawEmulatorService,
			] as $controlResource) {
				if($controlResource === '') continue;
				$resourceKey = strtolower($controlResource);
				if(isset($seenControlPaths[$resourceKey])) {
					$error = "YSF path or service \"$controlResource\" is already used by bridge \"{$seenControlPaths[$resourceKey]}\".";
					return [];
				}
				$seenControlPaths[$resourceKey] = $id;
			}
		}
		$managedNewDigital = $isNextDigitalMode && $rawBackendMode === 'managed';
		if($managedNewDigital) {
			if(!in_array($rawPermission, ['self_owned', 'approved'], true)) {
				$error = asrSettingsDefaultModeTitle($rawMode, $rawCardType) . ' requires confirmed permission: Self-owned target or Target owner approved.';
				return [];
			}
			if($rawMode === 'm17') {
				$approvedDestinations = asrSettingsParseM17Destinations($rawApprovedDestinations, $error, "M17 bridge \"$id\"");
				if($error !== '') return [];
				// #342: the saved Net target is not a new allowlist entry just because
				// Settings re-posted it during a card reorder.
				$unchangedM17Target = ($existingForMode['cardType'] ?? '') === 'm17_net'
					&& (string)($existingForMode['m17Reflector'] ?? '') === $rawM17Reflector
					&& (string)($existingForMode['m17Host'] ?? '') === $rawM17Host
					&& (string)($existingForMode['m17Port'] ?? '') === $rawM17Port
					&& (string)($existingForMode['m17Module'] ?? '') === $rawM17Module;
				if($rawCardType === 'm17_net' && !$unchangedM17Target && $rawM17Reflector !== '' && $rawM17Host !== '' && $rawM17Port !== '' && $rawM17Module !== '') {
					$selectedM17 = asrSettingsParseM17Destinations("$rawM17Reflector | $rawM17Host | $rawM17Port | $rawM17Module", $error, "M17 bridge \"$id\"");
					if($error !== '') return [];
					foreach($selectedM17 as $selectedTarget)
						if(!in_array($selectedTarget, $approvedDestinations, true)) $approvedDestinations[] = $selectedTarget;
				}
				foreach([$rawM17BindPort, $rawM17UsrpRxPort, $rawM17UsrpTxPort] as $port) {
					if(!preg_match('/^[0-9]{1,5}$/D', $port) || (int)$port < 1 || (int)$port > 65535) {
						$error = "M17 bridge \"$id\" needs valid, dedicated UDP ports.";
						return [];
					}
					$collisionKey = 'udp:' . $port;
					if(isset($seenControlPaths[$collisionKey])) {
						$error = "M17 bridge \"$id\" shares UDP port $port with bridge \"{$seenControlPaths[$collisionKey]}\".";
						return [];
					}
					$seenControlPaths[$collisionKey] = $id;
				}
				if(!preg_match('/^[A-Z0-9][A-Z0-9.\/-]{2,8}$/D', $rawM17Callsign)
					|| !preg_match('/[A-Z]/', $rawM17Callsign)
					|| !preg_match('/[0-9]/', $rawM17Callsign)) {
					$error = "M17 bridge \"$id\" needs a valid M17 callsign.";
					return [];
				}
				$callsignKey = 'm17-callsign:' . $rawM17Callsign;
				if(isset($seenControlPaths[$callsignKey])) {
					// Existing duplicate callsigns must not block unrelated settings edits.
					// Reject new duplicates or changes that introduce a collision.
					$otherId = $seenControlPaths[$callsignKey];
					$grandfathered = strtoupper((string)($existingById[$id]['m17Callsign'] ?? '')) === $rawM17Callsign
						&& strtoupper((string)($existingById[$otherId]['m17Callsign'] ?? '')) === $rawM17Callsign;
					if(!$grandfathered) {
						$error = "M17 callsign $rawM17Callsign is already used by bridge \"{$otherId}\".";
						return [];
					}
				}
				$seenControlPaths[$callsignKey] = $id;
				if($rawCardType === 'standard' && ($rawM17Reflector === '' || $rawM17Host === '' || $rawM17Port === '' || $rawM17Module === '')) {
					$error = "M17 Standard Bridge \"$id\" needs its approved fixed reflector, host, port, and module.";
					return [];
				}
				if($rawCardType === 'standard') {
					$fixedM17 = asrSettingsParseM17Destinations(
						$rawM17Reflector . ' | ' . $rawM17Host . ' | ' . $rawM17Port . ' | ' . $rawM17Module,
						$error,
						"M17 Standard Bridge \"$id\" fixed destination"
					);
					if($error !== '' || count($fixedM17) !== 1) return [];
					$rawM17Reflector = $fixedM17[0]['reflector'];
					$rawM17Host = $fixedM17[0]['host'];
					$rawM17Port = (string)$fixedM17[0]['port'];
					$rawM17Module = $fixedM17[0]['module'];
				}
			} else {
				if(!preg_match('/^[a-z0-9][a-z0-9_-]{0,39}$/D', $rawInstance)) {
					$error = strtoupper($rawMode) . " bridge \"$id\" needs a dedicated gateway instance name.";
					return [];
				}
				$modeDirectory = $rawMode === 'p25' ? 'P25Gateway_' : 'NXDNGateway_';
				$modeFile = $rawMode === 'p25' ? 'P25Gateway.ini' : 'NXDNGateway.ini';
				if($rawGatewayConfig !== '/opt/' . $modeDirectory . $rawInstance . '/' . $modeFile) {
					$error = strtoupper($rawMode) . " bridge \"$id\" needs its dedicated /opt/$modeDirectory.../$modeFile path.";
					return [];
				}
				$gatewayPrefix = $rawMode === 'p25' ? 'p25gateway' : 'nxdngateway';
				$allowedGatewayServices = [
					$gatewayPrefix . '-' . $rawInstance . '.service',
					$gatewayPrefix . '_' . $rawInstance . '.service',
					$gatewayPrefix . '@' . $rawInstance . '.service',
				];
				if(!in_array($rawGatewayService, $allowedGatewayServices, true)) {
					$error = strtoupper($rawMode) . " bridge \"$id\" Gateway service must match its dedicated instance.";
					return [];
				}
				foreach([$rawDigitalMmdvmService, $rawDigitalAnalogService] as $serviceName) {
					if(!preg_match('/^[a-z0-9][a-z0-9@_.-]{0,79}\.service$/D', $serviceName)) {
						$error = strtoupper($rawMode) . " bridge \"$id\" needs valid dedicated service names.";
						return [];
					}
				}
				if($rawDigitalEmulatorService !== '' && !preg_match('/^[a-z0-9][a-z0-9@_.-]{0,79}\.service$/D', $rawDigitalEmulatorService)) {
					$error = strtoupper($rawMode) . " bridge \"$id\" has an invalid emulator service name.";
					return [];
				}
				if(!preg_match('/^[a-z0-9][a-z0-9_.-]{0,79}$/D', $rawMqttName)) {
					$error = strtoupper($rawMode) . " bridge \"$id\" needs a unique local MQTT name.";
					return [];
				}
				if(!preg_match('/^[a-z0-9][a-z0-9_.-]{0,79}$/D', $rawMmdvmMqttName)
					|| $rawMmdvmMqttName === $rawMqttName) {
					$error = strtoupper($rawMode) . " bridge \"$id\" needs a separate, unique MMDVM activity MQTT name.";
					return [];
				}
				foreach([$rawGatewayConfig, $rawGatewayService, $rawDigitalMmdvmService, $rawDigitalAnalogService, $rawDigitalEmulatorService, 'mqtt:' . $rawMqttName, 'mqtt:' . $rawMmdvmMqttName] as $resource) {
					if($resource === '') continue;
					$resourceKey = strtolower($resource);
					if(isset($seenControlPaths[$resourceKey])) {
						$error = strtoupper($rawMode) . " bridge \"$id\" shares a path, service, or MQTT name with bridge \"{$seenControlPaths[$resourceKey]}\".";
						return [];
					}
					$seenControlPaths[$resourceKey] = $id;
				}
				$approvedDestinations = asrSettingsApprovedDesignators($rawApprovedDestinations, $error, strtoupper($rawMode) . " bridge \"$id\"", $rawMode);
				if($error !== '') return [];
				if($rawCardType !== 'standard' && asrSettingsDesignatorIsAllowed($rawFixedDestination, $rawMode))
					$approvedDestinations = array_values(array_unique(array_merge($approvedDestinations, [$rawFixedDestination])));
				if($rawCardType === 'standard' && !asrSettingsDesignatorIsAllowed($rawFixedDestination, $rawMode)) {
					$error = strtoupper($rawMode) . " Standard Bridge \"$id\" needs an approved fixed destination.";
					return [];
				}
			}
		}

		$seen[$id] = true;
		if(!isset($seenNodes[$rawNode])) $seenNodes[$rawNode] = $id;
		if($isUnifiedNetNode) $seenUnifiedNetNodes[$rawNode] = true;
		$bridge = [
			'id' => $id,
			'mode' => $rawMode,
			'node' => $rawNode,
			'title' => $rawTitle !== '' ? $rawTitle : asrSettingsDefaultModeTitle($rawMode, $rawCardType),
			'detailTitle' => $rawCardType === 'standard'
				? ($rawDetail !== '' ? $rawDetail : asrSettingsDefaultDetailTitle($rawMode))
				: '',
			'friendlyName' => $rawFriendlyName,
            'gainInDb' => (float)$gainIn,
            'gainOutDb' => (float)$gainOut,
			'clientSource' => $rawCardType === 'standard' ? $rawClientSource : 'auto',
			'clientUrl' => $rawCardType === 'standard' ? $rawClientUrl : '',
			'clientUsername' => $rawCardType === 'standard' ? $rawClientUsername : '',
			'cardType' => $rawCardType,
			'fixedBridgeRecovery' => $rawMode !== 'beacon' && $rawCardType === 'standard' && $rawFixedRecovery === '1',
			'backendMode' => $rawCardType === 'standard' && $isNextDigitalMode ? $rawBackendMode : 'managed',
			'abinfoPath' => $rawCardType === 'dmr_net' ? $rawAbinfoPath : '',
			'dvswitchScript' => $rawCardType === 'dmr_net' ? $rawDvswitchScript : '',
			'analogConfig' => $rawCardType === 'dmr_net' ? $rawAnalogConfig : '',
			'allowTune' => $rawCardType === 'ysf_net' && $rawAllowTune === '1',
			'ysfGatewayConfig' => $rawCardType === 'ysf_net' ? $rawYsfGatewayConfig : '',
			'mmdvmConfig' => $rawCardType === 'ysf_net' ? $rawMmdvmConfig : '',
			'ysfGatewayService' => $rawCardType === 'ysf_net' ? $rawYsfGatewayService : '',
			'mmdvmService' => $rawCardType === 'ysf_net' ? $rawMmdvmService : '',
			'analogBridgeService' => $rawCardType === 'ysf_net' ? $rawAnalogBridgeService : '',
			'emulatorService' => $rawCardType === 'ysf_net' ? $rawEmulatorService : '',
			'ysfHostsPath' => $rawCardType === 'ysf_net' ? $rawYsfHostsPath : '',
			'ysfCustomReflectors' => $rawCardType === 'ysf_net' ? $customYsfReflectors : [],
			'commandTransport' => $rawCardType === 'ysf_net' ? 'remote_command' : '',
		];
		if($rawCardType === 'dmr_net' || $rawCardType === 'ysf_net') {
			$bridge['bridgePermission'] = $rawPermission;
			$bridge['approvedDestinations'] = $approvedDestinations;
			$bridge['fixedDestination'] = $rawFixedDestination;
			if($rawCardType === 'dmr_net') $bridge['tgifTalkgroup'] = $rawFixedDestination;
		}
		if($managedNewDigital && in_array($rawMode, ['p25', 'nxdn'], true)) {
			$mqttPort = 1883;
			$existingSetupMqttPort = $existingForMode['setupPorts']['mqtt'] ?? null;
			$existingMqttPort = $existingForMode['mqttPort'] ?? null;
			if(is_numeric($existingSetupMqttPort) && (int)$existingSetupMqttPort >= 1 && (int)$existingSetupMqttPort <= 65535)
				$mqttPort = (int)$existingSetupMqttPort;
			elseif(is_numeric($existingMqttPort) && (int)$existingMqttPort >= 1 && (int)$existingMqttPort <= 65535)
				$mqttPort = (int)$existingMqttPort;
			$bridge = array_merge($bridge, [
				'digitalMode' => $rawMode,
				'bridgeRole' => $rawCardType === 'standard' ? 'standard' : 'net',
				'instance' => $rawInstance,
				'gatewayConfig' => $rawGatewayConfig,
				'gatewayService' => $rawGatewayService,
				'mmdvmService' => $rawDigitalMmdvmService,
				'analogBridgeService' => $rawDigitalAnalogService,
				'emulatorService' => $rawMode === 'nxdn' ? $rawDigitalEmulatorService : '',
				'mqttHost' => '127.0.0.1',
				'mqttPort' => $mqttPort,
				'mqttName' => $rawMqttName,
				'mmdvmMqttName' => $rawMmdvmMqttName,
				'bridgePermission' => $rawPermission,
				'fixedDestination' => $rawFixedDestination,
				'approvedDestinations' => $rawCardType === 'standard' ? [] : $approvedDestinations,
				'allowTune' => $rawCardType !== 'standard',
			]);
		}
		if($managedNewDigital && $rawMode === 'm17') {
			$bridge = array_merge($bridge, [
				'bridgePermission' => $rawPermission,
				'm17Callsign' => $rawM17Callsign,
				'm17BindAddress' => '0.0.0.0',
				'm17BindPort' => (int)$rawM17BindPort,
				'm17UsrpBindAddress' => '127.0.0.1',
				'm17UsrpRxPort' => (int)$rawM17UsrpRxPort,
				'm17UsrpRemoteAddress' => '127.0.0.1',
				'm17UsrpTxPort' => (int)$rawM17UsrpTxPort,
				'm17AudioQualified' => false,
				'm17QualificationState' => 'not_qualified',
				'm17Reflector' => $rawM17Reflector,
				'm17Host' => $rawM17Host,
				'm17Port' => (int)$rawM17Port,
				'm17Module' => $rawM17Module,
				'm17Encrypted' => false,
				'approvedDestinations' => $rawCardType === 'm17_net' ? $approvedDestinations : [],
				'allowTune' => $rawCardType === 'm17_net',
			]);
		}
		// Preserve installer-owned/runtime metadata that Settings does not expose.
		// Editable fields above remain authoritative.
		// A save must not erase what the installer recorded: the form has no field for these on any card
		// except a YSF Net Bridge, so a blank here means "nothing posted", not "cleared".
		if(isset($existingById[$id]) && is_array($existingById[$id]) && $rawCardType !== 'ysf_net') {
			foreach(array('mmdvmService', 'analogBridgeService', 'emulatorService', 'ysfGatewayService', 'ysfGatewayConfig', 'mmdvmConfig', 'ysfHostsPath') as $keepKey) {
				$keepOld = $existingById[$id][$keepKey] ?? '';
				if(is_string($keepOld) && $keepOld !== '' && (string)($bridge[$keepKey] ?? '') === '') $bridge[$keepKey] = $keepOld;
			}
		}
		if(isset($existingById[$id]) && is_array($existingById[$id]))
			$bridge = array_replace($existingById[$id], $bridge);
        // Keep installer-owned gain fields aligned with the dashboard values.
        // Do not overwrite existing installer values from legacy forms that omit gains.
        if(array_key_exists($i, $gainInValues) || array_key_exists($i, $gainOutValues)) {
            $mapping = [
                'dmr' => ['dmrToAslGainDb', 'aslToDmrGainDb'],
                'p25' => ['digitalToAslGainDb', 'aslToDigitalGainDb'],
                'nxdn' => ['digitalToAslGainDb', 'aslToDigitalGainDb'],
                'ysf' => ['digitalToAslGainDb', 'aslToDigitalGainDb'],
                'm17' => ['digitalToAslGainDb', 'aslToDigitalGainDb'],
                'dstar' => ['digitalToAslGainDb', 'aslToDigitalGainDb'],
                'zello' => ['zelloToAslGainDb', 'aslToZelloGainDb'],
            ];
            if(isset($mapping[$rawMode])) {
                [$incomingKey, $outgoingKey] = $mapping[$rawMode];
                $bridge[$incomingKey] = (float)$gainIn;
                $bridge[$outgoingKey] = (float)$gainOut;
            }
        }
		if($rawCardType === 'dmr_net') unset($bridge['linkAlias']);
		$bridges[] = $bridge;
	}
	return $bridges;
}

function asrSettingsWriteSecrets($secrets, &$error) {
	$dir = dirname(ASR_SECRETS_FILE);
	if(!is_dir($dir)) {
		$error = "$dir does not exist.";
		return false;
	}
	$json = json_encode($secrets, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES);
	if($json === false) {
		$error = 'Could not encode Reimagined secrets.';
		return false;
	}
	$tmp = ASR_SECRETS_FILE . '.tmp.' . getmypid();
	if(file_put_contents($tmp, $json . PHP_EOL) === false) {
		$error = 'Could not write temporary secrets file.';
		return false;
	}
	@chmod($tmp, 0640);
	if(!rename($tmp, ASR_SECRETS_FILE)) {
		@unlink($tmp);
		$error = 'Could not replace secrets file.';
		return false;
	}
	@chmod(ASR_SECRETS_FILE, 0640);
	return true;
}

function asrSettingsPreserveManualHolds(array $config, array $current): array {
	// The manual link control owns this field. A Settings form may have
	// loaded before a disconnect/reconnect, so use the latest saved value
	// for the same Standard bridge identity and never transfer it to Net.
	$prior = [];
	foreach((array)($current['bridges'] ?? []) as $row) {
		if(!is_array($row) || ($row['cardType'] ?? 'standard') !== 'standard') continue;
		$id = (string)($row['id'] ?? '');
		if($id === '') continue;
		$prior[$id][] = $row;
	}
	if(!is_array($config['bridges'] ?? null)) return $config;
	foreach($config['bridges'] as &$row) {
		if(!is_array($row)) continue;
		unset($row['manualDisconnect']);
		if(($row['cardType'] ?? 'standard') !== 'standard') continue;
		$matches = $prior[(string)($row['id'] ?? '')] ?? [];
		if(count($matches) !== 1) continue;
		$old = $matches[0];
		if((string)($old['node'] ?? '') === (string)($row['node'] ?? '')
			&& (string)($old['mode'] ?? '') === (string)($row['mode'] ?? '')
			&& is_bool($old['manualDisconnect'] ?? null))
			$row['manualDisconnect'] = $old['manualDisconnect'];
	}
	unset($row);
	return $config;
}

// #342: qualification is runtime-owned, never supplied by the Settings form.
function asrSettingsPreserveM17Qualification(array $config, array $current): array {
    $prior = [];
    foreach((array)($current['bridges'] ?? []) as $row) {
        if(is_array($row)) $prior[(string)($row['id'] ?? '')][] = $row;
    }
    if(!is_array($config['bridges'] ?? null)) return $config;
    foreach($config['bridges'] as &$row) {
        if(!is_array($row)) continue;
        foreach(array_keys($row) as $key) {
            if($key === 'm17AudioQualified' || str_starts_with($key, 'm17Qualification')) unset($row[$key]);
        }
        if(($row['mode'] ?? '') !== 'm17' || ($row['backendMode'] ?? '') !== 'managed') continue;
        $row['m17AudioQualified'] = false;
        $row['m17QualificationState'] = 'not_qualified';
        $matches = $prior[(string)($row['id'] ?? '')] ?? [];
        if(count($matches) !== 1 || ($current['node'] ?? '') != ($config['node'] ?? '')) continue;
        $old = $matches[0];
        // Compare all audio-path identity, socket, permission, target and gain fields.
        $fields = ['id','mode','node','cardType','backendMode','bridgePermission',
            'm17Callsign','m17BindAddress','m17BindPort','m17UsrpBindAddress',
            'm17UsrpRxPort','m17UsrpRemoteAddress','m17UsrpTxPort','m17Reflector',
            'm17Host','m17Port','m17Module','m17Encrypted','approvedDestinations'];
        foreach($fields as $key) {
            if(($row[$key] ?? null) != ($old[$key] ?? null)) continue 2;
        }
        foreach(['digitalToAslGainDb','aslToDigitalGainDb'] as $key) {
            if((float)($row[$key] ?? 0) !== (float)($old[$key] ?? 0)) continue 2;
        }
        foreach($old as $key => $value) {
            if($key === 'm17AudioQualified' || str_starts_with($key, 'm17Qualification')) $row[$key] = $value;
        }
    }
    unset($row);
    return $config;
}

function asrSettingsWriteConfig(&$config, &$error) {
	$dir = dirname(ASR_SETTINGS_FILE);
	if(!is_dir($dir)) {
		$error = "$dir does not exist.";
		return false;
	}
	$lock = @fopen($dir, 'r');
	if($lock === false || !flock($lock, LOCK_EX | LOCK_NB)) {
		if(is_resource($lock)) fclose($lock);
		$error = 'Bridge link control or another Settings save is active. Retry.';
		return false;
	}
	try {
		if(file_exists($dir . '/zello-retire-pending.json') || is_link($dir . '/zello-retire-pending.json') || asrSettingsZelloPendingOnHost()) {
			$error = 'Isolated Zello retirement is incomplete. Administrator recovery is required before saving Settings.';
			return false;
		}
		if(is_file(ASR_SETTINGS_FILE)) {
			$current = json_decode((string) @file_get_contents(ASR_SETTINGS_FILE), true);
			if(!is_array($current)) {
				$error = 'Current Settings could not be read safely.';
				return false;
			}
			if(!asrSettingsProtectIsolatedZello($current['bridges'] ?? [], $config['bridges'] ?? [], $error)) return false;
            $currentNet = asrSettingsNetRows($current['bridges'] ?? []);
            $nextNet = asrSettingsNetRows($config['bridges'] ?? []);
            $nextNetIds = array_column($nextNet, 'id');
            $removedNet = array_filter($currentNet, static fn($netRow) => !in_array($netRow['id'] ?? '', $nextNetIds, true));
            if($removedNet) {
                // Managed DMR Net rows only; node 1999 and the mode selection
                // stay while any Net row remains and go with the last one.
                $activeNetwork = asrSettingsActiveDmrNetwork($currentNet, $current['netBridgeDmrNetwork'] ?? '');
                $activeSurvives = count(array_filter($nextNet,
                    static fn($netRow) => ($netRow['cardType'] ?? '') === 'dmr_net'
                        && strtolower((string)($netRow['dmrNetwork'] ?? 'tgif')) === $activeNetwork)) > 0;
                if(!asrSettingsAllManagedDmrNet($removedNet)
                    || ($current['netBridgeMode'] ?? '') !== 'dmr' || ($nextNet && !$activeSurvives)) {
                    $error = 'Net Bridge selection changed or shared retirement is not qualified. Reload Settings.';
                    return false;
                }
                if(!$nextNet) { unset($config['netBridgeMode']); unset($config['netBridgeDmrNetwork']); }
            }
			$config = asrSettingsPreserveManualHolds($config, $current);
			$config = asrSettingsPreserveM17Qualification($config, $current);
		}
		$json = json_encode($config, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES);
		if($json === false) {
			$error = 'Could not encode Settings.';
			return false;
		}
		$tmp = ASR_SETTINGS_FILE . '.tmp.' . getmypid();
		if(file_put_contents($tmp, $json . PHP_EOL) === false) {
			$error = 'Could not write temporary settings file. Check /etc/allscan-reimagined permissions.';
			return false;
		}
		@chmod($tmp, 0664);
		if(!rename($tmp, ASR_SETTINGS_FILE)) {
			@unlink($tmp);
			$error = 'Could not replace settings file. Check /etc/allscan-reimagined permissions.';
			return false;
		}
		@chmod(ASR_SETTINGS_FILE, 0664);
		return true;
	} finally {
		flock($lock, LOCK_UN);
		fclose($lock);
	}
}

function asrSettingsH($value) {
	return htmlspecialchars((string) $value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
}

function asrSettingsModernSection() {
	$allowed = ['account', 'home', 'appearance', 'bridges', 'lookup', 'access', 'system', 'scheduling'];
	$section = strtolower(trim((string)($_GET['section'] ?? 'home')));
	if($section === 'integrations') $section = 'lookup';
	return in_array($section, $allowed, true) ? $section : 'home';
}

function asrSettingsModernHidden($category, $activeSection) {
	if(!defined('ASR_SETTINGS_MODERN_UI') || !ASR_SETTINGS_MODERN_UI)
		return '';
	return $category === $activeSection ? '' : ' hidden';
}

function asrSettingsModernNav($activeSection) {
	if(!defined('ASR_SETTINGS_MODERN_UI') || !ASR_SETTINGS_MODERN_UI)
		return;
	$items = [
		'home' => ['Settings Home', 'Overview and common tasks'],
		'appearance' => ['Appearance & Display', 'Branding, filters, and node display'],
		'bridges' => ['Bridges', 'Digital bridges, Unified Net Bridge, clients, and diagnostics'],
		'lookup' => ['Lookup & Map', 'QRZ lookup and map settings'],
		'access' => ['Access & Administration', 'Login policy and administrator tools'],
		'system' => ['System & Recovery', 'Updates, backups, and rollback'],
		'scheduling' => ['Scheduling', 'AllStar connections and systemd timers'],
	];
	echo '<nav class="asr-settings-nav" aria-label="Settings categories">';
	echo '<div class="asr-settings-nav-heading"><strong>Settings</strong><span>Choose a task</span></div>';
	$accountClass = $activeSection === 'account' ? ' class="asr-settings-nav-account is-active" aria-current="page"' : ' class="asr-settings-nav-account"';
	echo '<a' . $accountClass . ' href="?section=account"><strong>My Account</strong><span>Profile, nodes, timezone, ASR Assist, and password</span></a>';
	if(!adminUser()) {
		echo '<a href="?section=appearance"' . ($activeSection === 'appearance' ? ' aria-current="page"' : '') . '><strong>Appearance &amp; Display</strong><span>Personal display preferences</span></a>';
		echo '</nav>';
		return;
	}
	foreach($items as $key => $item) {
		$class = $key === $activeSection ? ' class="is-active" aria-current="page"' : '';
		echo '<a' . $class . ' href="?section=' . asrSettingsH($key) . '"><strong>' . asrSettingsH($item[0]) . '</strong><span>' . asrSettingsH($item[1]) . '</span></a>';
	}
	echo '</nav>';
}

function asrSettingsAccountCsrfToken($user) {
	$userId = isset($user->user_id) ? (string) $user->user_id : '';
	$loginSecret = (string) ($_COOKIE['cpass'] ?? '');
	if($userId === '' || $loginSecret === '')
		return '';
	return hash_hmac('sha256', 'asr-settings-account-v1|' . $userId, $loginSecret);
}

function asrSettingsAccountPostValid($user) {
	$token = asrSettingsAccountCsrfToken($user);
	$posted = $_POST['asrAccountCsrf'] ?? '';
	return ($_SERVER['REQUEST_METHOD'] ?? '') === 'POST'
		&& asrSettingsRollbackPostIsSameOrigin(true)
		&& $token !== '' && is_string($posted) && hash_equals($token, $posted);
}

function asrSettingsAssistantAssets() {
	$html = @file_get_contents(dirname(__DIR__) . '/assistant-settings.html');
	if(!is_string($html) || !preg_match_all('/<(script|link)\b[^>]*>/i', $html, $tags, PREG_SET_ORDER)) return;
	foreach($tags as $tag) {
		if(!preg_match('/(?:src|href)="([A-Za-z0-9_\/.\-]+\/assets\/[A-Za-z0-9_.\-]+\.(?:js|css))"/', $tag[0], $url)) continue;
		$u = asrSettingsH($url[1]);
		if(strtolower($tag[1]) === 'script') echo '<script type="module" src="' . $u . '"></script>';
		elseif(stripos($tag[0], 'modulepreload') !== false) echo '<link rel="modulepreload" href="' . $u . '">';
		else echo '<link rel="stylesheet" href="' . $u . '">';
	}
}

function asrSettingsRenderAccount($userModel, &$user) {
	global $timezoneDef;
	$updateSettings = 'Update Settings';
	$changePassword = 'Change Password';
	$post = arrayToObj($_POST, ['name', 'email', 'location', 'nodenums', 'permission', 'timezone_id', 'pass', 'confirm']);
	$post->nodenums = isset($post->nodenums) ? parseIntList($post->nodenums) : [];
	$post->permission = isset($post->permission) ? (int)$post->permission : userPermission();
	$submit = (string)($_POST['Submit'] ?? '');
	$accountMessage = '';
	$accountError = '';
	$passwordError = '';
	$accountCsrf = asrSettingsAccountCsrfToken($user);
	if(in_array($submit, [$updateSettings, $changePassword], true) && !asrSettingsAccountPostValid($user)) {
		$message = 'The account security confirmation was invalid. Reload this page and try again.';
		if($submit === $changePassword) $passwordError = $message;
		else $accountError = $message;
	} elseif($submit === $updateSettings) {
		if((int)$post->permission !== (int)userPermission()) {
			$accountError = 'Your permission level cannot be changed from My Account.';
		} elseif(!$userModel->validateFields($post)) {
			$accountError = (string)$userModel->error;
			unset($userModel->error);
		} else {
			$newUser = $user;
			$newUser->name = $post->name;
			$newUser->email = $post->email;
			$newUser->location = $post->location;
			$newUser->nodenums = $post->nodenums;
			$newUser->permission = $post->permission;
			$newUser->timezone_id = $post->timezone_id;
			if($userModel->update($newUser) === null) {
				$accountError = 'Account settings could not be saved: ' . (string)$userModel->error;
				unset($userModel->error);
			} else {
				$accountMessage = 'Account settings saved.';
				$user = $userModel->getUserById($user->user_id);
			}
		}
	} elseif($submit === $changePassword) {
		if(!$userModel->validatePassword($post->pass)) {
			$passwordError = (string)$userModel->error;
			unset($userModel->error);
		} elseif(!$userModel->changePassword($_POST)) {
			$passwordError = (string)$userModel->error;
		} else {
			$accountMessage = 'Password changed.';
		}
	}
	pageInit();
	h1('Settings');
	if($accountMessage !== '') okMsg($accountMessage);
	if(isset($userModel->error)) errMsg($userModel->error);
	$permissionName = $userModel->getPermissionName(userPermission());
	?>
	<div class="asr-settings-modern-shell" data-settings-category="account">
		<?php asrSettingsModernNav('account'); ?>
		<main class="asr-settings-modern-content">
			<header class="asr-settings-page-intro"><p class="asr-settings-eyebrow">Personal settings</p><h2>My Account</h2><p>Update your profile, managed nodes, time zone, or password.</p></header>
			<form id="editUserForm" class="asr-account-flat-form" method="post" action="?section=account">
				<input type="hidden" name="asrAccountCsrf" value="<?php echo asrSettingsH($accountCsrf); ?>">
				<?php if($accountError !== ''): ?><p class="error"><?php echo asrSettingsH($accountError); ?></p><?php endif; ?>
				<section><header><h3>Profile</h3><p>Your operator identity and optional contact details.</p></header><div class="asr-account-grid">
					<label><span>Name / Call Sign</span><input name="name" type="text" value="<?php echo asrSettingsH($user->name ?? ''); ?>" required></label>
					<label><span>Email</span><input name="email" type="email" value="<?php echo asrSettingsH($user->email ?? ''); ?>"></label>
					<label><span>Location</span><input name="location" type="text" value="<?php echo asrSettingsH($user->location ?? ''); ?>"></label>
				</div></section>
				<section><header><h3>Nodes &amp; Permissions</h3><p>Nodes you manage and your current access level.</p></header><div class="asr-account-grid">
					<label><span>Managed Node Numbers</span><input name="nodenums" type="text" value="<?php echo asrSettingsH(implode(' ', $user->nodenums ?? [])); ?>"><small>Separate multiple AllStar node numbers with spaces.</small></label>
					<label><span>Permission</span><input type="text" value="<?php echo asrSettingsH($permissionName); ?>" readonly><small>An authorized administrator changes permissions in Users.</small></label>
					<input name="permission" type="hidden" value="<?php echo (int)userPermission(); ?>">
				</div></section>
				<section><header><h3>Preferences</h3><p>Times throughout AllScan use this time zone.</p></header><label><span>Time Zone</span><select name="timezone_id">
				<?php foreach($timezoneDef as $timezoneId=>$timezoneLabel): ?><option value="<?php echo (int)$timezoneId; ?>"<?php echo (int)$timezoneId === (int)$user->timezone_id ? ' selected' : ''; ?>><?php echo asrSettingsH($timezoneLabel); ?></option><?php endforeach; ?>
				</select></label></section>
				<div class="asr-account-actions"><button type="submit" name="Submit" value="<?php echo asrSettingsH($updateSettings); ?>">Save Account Settings</button></div>
			</form>
			<form id="changePassForm" class="asr-account-flat-form" method="post" action="?section=account"><input type="hidden" name="asrAccountCsrf" value="<?php echo asrSettingsH($accountCsrf); ?>"><section><header><h3>Security</h3><p>Choose a 6–16 character password for this account.</p></header>
				<?php if($passwordError !== ''): ?><p class="error"><?php echo asrSettingsH($passwordError); ?></p><?php endif; ?>
				<div class="asr-account-grid"><label><span>New Password</span><input name="pass" type="password" autocomplete="new-password" required></label><label><span>Confirm New Password</span><input name="confirm" type="password" autocomplete="new-password" required></label></div></section>
				<div class="asr-account-actions"><button type="submit" name="Submit" value="<?php echo asrSettingsH($changePassword); ?>">Change Password</button></div>
			</form>
			<?php if(function_exists('asrPasskeyConfig') && asrPasskeyConfig() !== null): ?>
			<section class="asr-account-flat-form asr-account-passkeys"><header><h3>Passkeys</h3><p>Sign in with Face ID, Touch ID, Windows Hello or a security key instead of a password. Your password always keeps working.</p></header>
			<div class="asr-account-actions"><a class="asr-settings-help-button" href="<?php echo asrSettingsH(asrSettingsWebPath('') . '?passkeys=1'); ?>">Manage Passkeys</a></div></section>
			<?php endif; ?>
			<section id="asr-assist" class="asr-account-flat-form asr-account-assistant"><header><h3>ASR Assist</h3><p>Voice, microphone and, for admins, the on/off switch and answer options.</p></header>
			<div id="asr-assistant-root"><p>Loading ASR Assist settings…</p></div><?php asrSettingsAssistantAssets(); ?></section>
		</main>
	</div>
	<script src="<?php echo asrSettingsH(asrSettingsWebPath('js/asr-settings-modern.js') . '?v=' . rawurlencode(ASR_REIMAGINED_VERSION_LABEL) . '-account-pref'); ?>"></script>
	<?php
	asExit();
}

function asrSettingsRollbackCsrfToken($user) {
	$userId = isset($user->user_id) ? (string) $user->user_id : '';
	$loginSecret = (string) ($_COOKIE['cpass'] ?? '');
	if($userId === '' || $loginSecret === '')
		return '';
	return hash_hmac('sha256', 'asr-settings-rollback-v1|' . $userId, $loginSecret);
}

function asrSettingsSaveCsrfToken($user) {
	$userId = isset($user->user_id) ? (string) $user->user_id : '';
	$loginSecret = (string) ($_COOKIE['cpass'] ?? '');
	if($userId === '' || $loginSecret === '')
		return '';
	return hash_hmac('sha256', 'asr-settings-save-v1|' . $userId, $loginSecret);
}

// The ASR web tree runs without PHP sessions (AllScan authenticates by its
// login cookie), so scheduling uses the same keyed per-user token as the
// other settings forms instead of a $_SESSION value that is never saved.
function asrSettingsScheduleCsrfToken($user) {
	$userId = isset($user->user_id) ? (string) $user->user_id : '';
	$loginSecret = (string) ($_COOKIE['cpass'] ?? '');
	if($userId === '' || $loginSecret === '')
		return '';
	return hash_hmac('sha256', 'asr-settings-schedule-v1|' . $userId, $loginSecret);
}

// The web SAPI's PHP_BINARY is empty (mod_php) or php-fpm, never the CLI the
// scheduler runner needs; resolve a real CLI binary instead.
function asrSettingsPhpCliBinary() {
	$candidates = [];
	if(PHP_SAPI === 'cli' && PHP_BINARY !== '') $candidates[] = PHP_BINARY;
	$candidates[] = PHP_BINDIR . '/php' . PHP_MAJOR_VERSION . '.' . PHP_MINOR_VERSION;
	$candidates[] = PHP_BINDIR . '/php';
	$candidates[] = '/usr/bin/php';
	foreach($candidates as $candidate) {
		if(is_string($candidate) && $candidate !== '' && @is_file($candidate) && @is_executable($candidate))
			return $candidate;
	}
	return '';
}

function asrSettingsSchedulePostValid($token) {
	$posted = is_string($_POST['asrScheduleCsrf'] ?? null) ? $_POST['asrScheduleCsrf'] : '';
	return $token !== '' && $posted !== '' && asrSettingsRollbackPostIsSameOrigin(true) && hash_equals($token, $posted);
}

// Reverse proxy support is opt-in through a root-controlled host allowlist.
// A direct remote client cannot use a forwarded header to assert TLS.
// Lines of a root-owned, non-writable regular file, or null when the file is
// missing or unsafe. Used for the proxy trust lists below.
function asrSettingsRootOwnedLines(string $path): ?array {
	$info = @lstat($path);
	if(!is_array($info) || ($info['mode'] & 0170000) !== 0100000
		|| $info['uid'] !== 0 || ($info['mode'] & 0022) !== 0
		|| $info['size'] > 8192)
		return null;
	$lines = @file($path, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES);
	return is_array($lines) ? $lines : null;
}

function asrSettingsRequestScheme(array $server, ?array $trustedHosts = null, ?array $trustedProxies = null): string {
	if(!empty($server['HTTPS']) && strtolower((string) $server['HTTPS']) !== 'off')
		return 'https';
	if(($server['HTTP_X_FORWARDED_PROTO'] ?? '') !== 'https')
		return 'http';
	$remote = (string) ($server['REMOTE_ADDR'] ?? '');
	if(!in_array($remote, ['127.0.0.1', '::1'], true)) {
		// Docker publishes the Tailscale Serve target through the bridge, so the
		// proxy arrives from the container gateway. Only exact addresses in the
		// root-owned file are trusted; never a range, never a client header.
		if($trustedProxies === null)
			$trustedProxies = asrSettingsRootOwnedLines('/etc/allscan-reimagined-trusted-proxies');
		if(!is_array($trustedProxies) || $remote === '' || !filter_var($remote, FILTER_VALIDATE_IP))
			return 'http';
		$listed = false;
		foreach($trustedProxies as $proxy) {
			if(is_string($proxy) && hash_equals(strtolower(trim($proxy)), strtolower($remote)))
				$listed = true;
		}
		if(!$listed)
			return 'http';
	}
	if($trustedHosts === null) {
		$trustedHosts = asrSettingsRootOwnedLines('/etc/allscan-reimagined-trusted-loopback-tls-hosts');
		if(!is_array($trustedHosts))
			return 'http';
	}
	$host = strtolower(trim((string) ($server['HTTP_HOST'] ?? '')));
	if(!preg_match('/^[a-z0-9][a-z0-9.-]*(?::[0-9]+)?$/D', $host))
		return 'http';
	foreach($trustedHosts as $trusted) {
		if(is_string($trusted) && hash_equals(strtolower(trim($trusted)), $host))
			return 'https';
	}
	return 'http';
}

function asrSettingsRollbackPostIsSameOrigin($requireSource = false) {
	$fetchSite = strtolower(trim((string) ($_SERVER['HTTP_SEC_FETCH_SITE'] ?? '')));
	if($fetchSite !== '' && !in_array($fetchSite, ['same-origin', 'none'], true))
		return false;

	$source = trim((string) ($_SERVER['HTTP_ORIGIN'] ?? ''));
	if($source === '')
		$source = trim((string) ($_SERVER['HTTP_REFERER'] ?? ''));
	if($source === '')
		return !$requireSource || $fetchSite === 'same-origin';

	$normalizeOrigin = function ($value) {
		$parts = parse_url((string) $value);
		if(!is_array($parts))
			return '';
		$scheme = strtolower((string) ($parts['scheme'] ?? ''));
		$host = strtolower((string) ($parts['host'] ?? ''));
		if(!in_array($scheme, ['http', 'https'], true) || $host === '')
			return '';
		$port = isset($parts['port']) ? (int) $parts['port'] : ($scheme === 'https' ? 443 : 80);
		return $scheme . '://' . $host . ':' . $port;
	};
	$requestScheme = asrSettingsRequestScheme($_SERVER);
	$requestOrigin = $normalizeOrigin($requestScheme . '://' . trim((string) ($_SERVER['HTTP_HOST'] ?? '')));
	$sourceOrigin = $normalizeOrigin($source);
	return $sourceOrigin !== '' && $requestOrigin !== '' && hash_equals($requestOrigin, $sourceOrigin);
}


// Encrypted archive inspection is intentionally read-only and unprivileged.
// Never send an archive passphrase in a URL, argument list, response or log.
function asrSettingsBackupInspectorPath() {
    foreach(['/opt/allscan-reimagined/current/scripts/asr-config-export.py',
             '/opt/asr-source/scripts/asr-config-export.py'] as $path) {
        $info = @lstat($path);
        if(is_array($info) && ($info['mode'] & 0170000) === 0100000 && $info['uid'] === 0
            && ($info['mode'] & 0022) === 0 && is_readable($path)) return $path;
    }
    return '';
}

function asrSettingsBackupTransportKeyPath() {
    // Keep the transport identity outside the web-writable Settings directory.
    $directory = '/etc/allscan-reimagined-backup-transport';
    $parent = @lstat($directory);
    if(!is_array($parent) || ($parent['mode'] & 0170000) !== 0040000 || $parent['uid'] !== 0
        || ($parent['mode'] & 0027) !== 0) return '';
    $path = $directory . '/key.pem';
    $info = @lstat($path);
    if(!is_array($info) || ($info['mode'] & 0170000) !== 0100000 || $info['uid'] !== 0
        || $info['nlink'] !== 1 || ($info['mode'] & 0027) !== 0 || $info['size'] < 1600 || $info['size'] > 8192
        || !is_readable($path)) return '';
    return $path;
}

function asrSettingsBackupTransportPublicKey() {
    $path = asrSettingsBackupTransportKeyPath();
    if($path === '' || !function_exists('openssl_pkey_get_private')) return null;
    $private = @openssl_pkey_get_private('file://' . $path);
    if($private === false) return null;
    $details = @openssl_pkey_get_details($private);
    if(!is_array($details) || ($details['bits'] ?? 0) < 2048 || !is_array($details['rsa'] ?? null)
        || !is_string($details['rsa']['n'] ?? null) || !is_string($details['rsa']['e'] ?? null)) return null;
    $encode = static fn($bytes) => rtrim(strtr(base64_encode($bytes), '+/', '-_'), '=');
    return ['modulus'=>$encode($details['rsa']['n']), 'exponent'=>$encode($details['rsa']['e'])];
}

// HTTP forms submit only RSA ciphertext. This prevents passive disclosure of
// passphrases, but unauthenticated HTTP cannot resist active page/key replacement.
function asrSettingsBackupDecryptEnvelope($encoded, &$error) {
    $error = '';
    if(!is_string($encoded) || strlen($encoded) < 300 || strlen($encoded) > 16384
        || !preg_match('/^[A-Za-z0-9_\-.,]+$/D', $encoded)) {
        $error = 'The protected backup passphrase was invalid. Reload Settings and try again.';
        return null;
    }
    $blocks = explode('.', $encoded);
    if(count($blocks) < 1 || count($blocks) > 26) {
        $error = 'The protected backup passphrase was invalid. Reload Settings and try again.';
        return null;
    }
    $path = asrSettingsBackupTransportKeyPath();
    $private = $path !== '' && function_exists('openssl_private_decrypt')
        ? @openssl_pkey_get_private('file://' . $path) : false;
    if($private === false) {
        $error = 'Browser passphrase protection is unavailable. Use HTTPS or the local backup utility.';
        return null;
    }
    $payload = '';
    $transaction = null;
    $total = count($blocks);
    foreach($blocks as $index=>$block) {
        $raw = base64_decode(strtr($block, '-_', '+/'), true);
        $plain = '';
        if(!is_string($raw) || !@openssl_private_decrypt($raw, $plain, $private, OPENSSL_PKCS1_OAEP_PADDING)) {
            $error = 'The protected backup passphrase was invalid. Reload Settings and try again.';
            return null;
        }
        if(!preg_match('/^ASR1\|([A-Za-z0-9_-]{22})\|([0-9]{1,2})\|([0-9]{1,2})\|/D', $plain, $match)
            || (int)$match[2] !== $index + 1 || (int)$match[3] !== $total
            || ($transaction !== null && !hash_equals($transaction, $match[1]))) {
            $error = 'The protected backup passphrase was invalid. Reload Settings and try again.';
            return null;
        }
        $transaction = $match[1];
        $payload .= substr($plain, strlen($match[0]));
        if(strlen($payload) > 4096) {
            $error = 'The protected backup passphrase was invalid. Reload Settings and try again.';
            return null;
        }
    }
    $secrets = json_decode($payload, true);
    return is_array($secrets) ? $secrets : null;
}

function asrSettingsBackupPostedSecrets($plain, $envelope, $https, $action, $user, &$error) {
    $secrets = is_string($envelope) && $envelope !== ''
        ? asrSettingsBackupDecryptEnvelope($envelope, $error) : ($https ? $plain : null);
    if(!is_array($secrets) || !hash_equals($action, (string)($secrets['asrAction'] ?? ''))) {
        if($error === '') $error = 'HTTP backup requests require browser passphrase protection. Reload Settings and try again.';
        return null;
    }
    $required = $action === 'create-encrypted-backup'
        ? ['asrAction','backupCreatePassphrase','backupCreateRepeat']
        : ['asrAction','backupInspectPassphrase'];
    $allowed = array_merge($required, ['adminPassword']);
    foreach($required as $name) {
        if(!array_key_exists($name, $secrets) || !is_string($secrets[$name])) {
            $error = 'The protected backup passphrase was invalid. Reload Settings and try again.';
            return null;
        }
    }
    foreach($secrets as $name=>$value) {
        if(!in_array($name, $allowed, true)
            || !is_string($value) || strlen($value) > 1024) {
            $error = 'The protected backup passphrase was invalid. Reload Settings and try again.';
            return null;
        }
    }
    if(!$https && (!isset($secrets['adminPassword']) || !isset($user->hash)
        || !password_verify($secrets['adminPassword'], (string)$user->hash))) {
        $error = 'Administrator password confirmation failed.';
        return null;
    }
    unset($secrets['adminPassword']);
    return $secrets;
}

function asrSettingsInspectBackupUpload($upload, $password, &$error, $displayPreview = false) {
    $error = '';
    if(!is_array($upload) || ($upload['error'] ?? UPLOAD_ERR_NO_FILE) !== UPLOAD_ERR_OK
        || !is_string($upload['tmp_name'] ?? null) || !is_uploaded_file($upload['tmp_name'])
        || !is_int($upload['size'] ?? null) || $upload['size'] < 1 || $upload['size'] > 8 * 1024 * 1024
        || !is_string($password) || strlen($password) < 1 || strlen($password) > 1024) {
        $error = 'Choose an encrypted ASR backup (maximum 8 MB, subject to server upload limits) and enter its passphrase.';
        return null;
    }
    $helper = asrSettingsBackupInspectorPath();
    if($helper === '' || !function_exists('proc_open') || !is_executable('/usr/bin/python3') || !is_executable('/usr/bin/timeout')) {
        $error = 'Backup inspection is unavailable on this installation. Use the local backup utility.';
        return null;
    }
    $lock = @fopen($helper, 'r');
    if(!$lock || !flock($lock, LOCK_EX | LOCK_NB)) {
        if(is_resource($lock)) fclose($lock);
        $error = 'Another backup inspection is active. Try again.';
        return null;
    }
    $process = null;
    $pipes = [];
    try {
        $process = @proc_open(['/usr/bin/timeout', '--kill-after=2', '20', '/usr/bin/python3', $helper,
            $displayPreview ? '--preview-display-upload' : '--inspect-upload', $upload['tmp_name']], [0=>['pipe','r'],1=>['pipe','w'],2=>['file','/dev/null','a']], $pipes);
        if(!is_resource($process)) {
            $error = 'Backup inspection could not start.';
            return null;
        }
        $written = @fwrite($pipes[0], $password);
        fclose($pipes[0]);
        unset($pipes[0]);
        $output = stream_get_contents($pipes[1], 16385);
        fclose($pipes[1]);
        unset($pipes[1]);
        $code = proc_close($process);
        $process = null;
        $result = is_string($output) && strlen($output) <= 16384 ? json_decode($output, true) : null;
        if($written !== strlen($password) || $code !== 0 || !is_array($result)
            || ($result['ok'] ?? false) !== true || ($result['encrypted'] ?? false) !== true
            || ($result['restoreSupported'] ?? true) !== false) {
            $error = 'Backup could not be validated. Check the passphrase, archive and encryption dependency.';
            return null;
        }
        return $result;
    } catch(Throwable $ignored) {
        $error = 'Backup inspection failed.';
        return null;
    } finally {
        foreach($pipes as $pipe) if(is_resource($pipe)) fclose($pipe);
        if(is_resource($process)) { proc_terminate($process); proc_close($process); }
        flock($lock, LOCK_UN);
        fclose($lock);
    }
}


function asrSettingsBackupDownload($password, $confirmation, $selected, &$error) {
    $error = '';
    if(!is_string($password) || !is_string($confirmation) || strlen($password) < 16
        || strlen($password) > 1024 || !hash_equals($password, $confirmation)
        || !is_array($selected) || count($selected) > 16) {
        $error = 'Enter and repeat a strong backup passphrase of at least 16 characters.';
        return null;
    }
    $helper = asrSettingsBackupInspectorPath();
    if($helper === '' || !function_exists('proc_open') || !is_executable('/usr/bin/python3') || !is_executable('/usr/bin/timeout')) {
        $error = 'Backup creation is unavailable on this installation. Use the local backup utility.';
        return null;
    }
    $command = ['/usr/bin/timeout', '--kill-after=2', '30', '/usr/bin/python3', $helper, '--export-download'];
    $seen = [];
    foreach($selected as $name) {
        if(!is_string($name) || !preg_match('/^favorites[A-Za-z0-9_.\-\[\]]{0,100}\.ini$/iD', $name)
            || isset($seen[$name])) {
            $error = 'Invalid Favorites selection.';
            return null;
        }
        $seen[$name] = true;
        $command[] = '--favorite=' . $name;
    }
    $lock = @fopen($helper, 'r');
    if(!$lock || !flock($lock, LOCK_EX | LOCK_NB)) {
        if(is_resource($lock)) fclose($lock);
        $error = 'Another backup operation is active. Try again.';
        return null;
    }
    $process = null;
    $pipes = [];
    try {
        $process = @proc_open($command, [0=>['pipe','r'],1=>['pipe','w'],2=>['file','/dev/null','a']], $pipes);
        if(!is_resource($process)) {
            $error = 'Backup creation could not start.';
            return null;
        }
        $written = @fwrite($pipes[0], $password);
        fclose($pipes[0]);
        unset($pipes[0]);
        $output = stream_get_contents($pipes[1], 8 * 1024 * 1024 + 1);
        fclose($pipes[1]);
        unset($pipes[1]);
        $code = proc_close($process);
        $process = null;
        if($written !== strlen($password) || $code !== 0 || !is_string($output)
            || strlen($output) < 54 || strlen($output) > 8 * 1024 * 1024
            || substr($output, 0, 10) !== "ASRBACKUP\x02") {
            $error = 'Encrypted backup could not be created. Check file access, passphrase, archive size and encryption dependency.';
            return null;
        }
        return $output;
    } catch(Throwable $ignored) {
        $error = 'Encrypted backup creation failed.';
        return null;
    } finally {
        foreach($pipes as $pipe) if(is_resource($pipe)) fclose($pipe);
        if(is_resource($process)) { proc_terminate($process); proc_close($process); }
        flock($lock, LOCK_UN);
        fclose($lock);
    }
}

function asrSettingsBackupFavoriteNames() {
    $names = [];
    foreach(glob('/etc/allscan/favorites*.ini') ?: [] as $path) {
        $name = basename($path);
        if(preg_match('/^favorites[A-Za-z0-9_.\-\[\]]{0,100}\.ini$/iD', $name)
            && !is_link($path) && is_file($path) && is_readable($path))
            $names[] = $name;
    }
    sort($names, SORT_NATURAL | SORT_FLAG_CASE);
    return array_slice($names, 0, 16);
}


// Restore only the three display preferences accepted by the Python preview.
// This is the ordinary Settings permission boundary, not a privileged helper.
function asrSettingsBackupWriteExclusive($path, $bytes, $mode) {
    $oldUmask = umask(0077);
    try { $handle = @fopen($path, 'x+b'); }
    finally { umask($oldUmask); }
    if(!is_resource($handle)) return false;
    $ok = false;
    try {
        $ok = @fwrite($handle, $bytes) === strlen($bytes) && @fflush($handle)
            && function_exists('fsync') && @chmod($path, $mode) && @fsync($handle);
        return $ok;
    } finally {
        fclose($handle);
        if(!$ok) @unlink($path);
    }
}

function asrSettingsApplyBackupDisplay($plan, $confirmation, &$error, $settingsFile = ASR_SETTINGS_FILE) {
    $error = '';
    $preferences = $plan['preferences'] ?? null;
    $expected = $plan['expectedConfigSha256'] ?? null;
    $digest = $plan['confirmation'] ?? null;
    if(($plan['scope'] ?? '') !== 'display-preferences-only' || !is_string($confirmation)
        || !is_string($digest) || !preg_match('/^[a-f0-9]{64}$/D', $digest) || !hash_equals($digest, $confirmation)
        || !is_string($expected) || !preg_match('/^[a-f0-9]{64}$/D', $expected)
        || !is_array($preferences) || count($preferences) > 3) {
        $error = 'Restore confirmation expired or invalid. Preview the archive again.';
        return false;
    }
    foreach($preferences as $key=>$value) {
        if($key === 'headerTitle') {
            if(!is_string($value) || strlen($value) < 1 || strlen($value) > 100 || preg_match('/[\x00-\x1F\x7F]/', $value)) {
                $error = 'Invalid backup title.';
                return false;
            }
        } elseif(!in_array($key, ['maintainFriendlyNames','lowPowerMode'], true) || !is_bool($value)) {
            $error = 'Unsupported restore preference.';
            return false;
        }
    }
    $dir = dirname($settingsFile);
    $lock = is_link($dir) ? false : @fopen($dir, 'r');
    if(!$lock || !flock($lock, LOCK_EX | LOCK_NB)) {
        if(is_resource($lock)) fclose($lock);
        $error = 'Another Settings operation is active. Retry.';
        return false;
    }
    $temporary = '';
    try {
        if(file_exists($dir . '/zello-retire-pending.json') || is_link($dir . '/zello-retire-pending.json') || asrSettingsZelloPendingOnHost()) {
            $error = 'Bridge lifecycle recovery is pending. Restore is disabled.';
            return false;
        }
        clearstatcache(true, $settingsFile);
        $before = @lstat($settingsFile);
        if(!is_array($before) || ($before['mode'] & 0170000) !== 0100000 || $before['nlink'] !== 1
            || ($before['mode'] & 07002) !== 0 || $before['size'] > 16 * 1024 * 1024) {
            $error = 'Current Settings file is not safe to restore.';
            return false;
        }
        $raw = @file_get_contents($settingsFile, false, null, 0, 16 * 1024 * 1024 + 1);
        if(!is_string($raw) || !hash_equals($expected, hash('sha256', $raw))) {
            $error = 'Current Settings changed. Preview the backup again.';
            return false;
        }
        $config = json_decode($raw);
        if(!is_object($config)) {
            $error = 'Current Settings could not be read.';
            return false;
        }
        if(!$preferences) return true;
        foreach($preferences as $key=>$value) $config->{$key} = $value;
        $encoded = json_encode($config, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES);
        if(!is_string($encoded)) {
            $error = 'Could not encode restored Settings.';
            return false;
        }
        $nonce = bin2hex(random_bytes(12));
        $safety = $dir . '/config-before-display-restore-' . $nonce . '.json';
        if(!asrSettingsBackupWriteExclusive($safety, $raw, 0600) || !@fsync($lock)) {
            $error = 'Could not create a private safety copy. No settings restored.';
            return false;
        }
        $staged = $dir . '/.asr-display-restore-' . $nonce;
        if(!asrSettingsBackupWriteExclusive($staged, $encoded . PHP_EOL, $before['mode'] & 0777)) {
            $error = 'Could not stage the restored Settings.';
            return false;
        }
        $temporary = $staged;
        clearstatcache(true, $temporary);
        if(filegroup($temporary) !== $before['gid'] && !@chgrp($temporary, $before['gid'])) {
            $error = 'Could not preserve the Settings group.';
            return false;
        }
        clearstatcache(true, $settingsFile);
        $after = @lstat($settingsFile);
        if(!is_array($after) || $after['dev'] !== $before['dev'] || $after['ino'] !== $before['ino']
            || $after['uid'] !== $before['uid'] || $after['gid'] !== $before['gid']
            || $after['mode'] !== $before['mode'] || !hash_equals($expected, (string)@hash_file('sha256', $settingsFile))) {
            $error = 'Settings changed during restore. Preview the backup again.';
            return false;
        }
        if(!@rename($temporary, $settingsFile)) {
            $error = 'Could not replace Settings. Original and safety copy retained.';
            return false;
        }
        $temporary = '';
        if(!@fsync($lock)) $error = 'Restored settings were replaced, but disk durability could not be confirmed. The safety copy is retained.';
        return true;
    } finally {
        if($temporary !== '') @unlink($temporary);
        flock($lock, LOCK_UN);
        fclose($lock);
    }
}

function asrSettingsRunRollbackHelper($operation, $id, &$error) {
	$error = '';
	if(!function_exists('exec')) {
		$error = 'Rollback: Unavailable. This installation cannot run rollback commands.';
		return null;
	}
	if(!is_executable(ASR_ROLLBACK_HELPER)) {
		$error = 'Rollback: Unavailable. The ASR update tools are missing, usually after an interrupted update. To repair, run this once on the node: sudo bash /opt/allscan-reimagined/current/scripts/asr-reapply.sh';
		return null;
	}

	if($operation === 'list') {
		$command = 'sudo -n ' . escapeshellarg(ASR_ROLLBACK_HELPER) . ' --list-json 2>/dev/null';
	} elseif($operation === 'queue' && preg_match('/^\d{8}-\d{6}$/D', (string) $id)) {
		$command = 'sudo -n ' . escapeshellarg(ASR_ROLLBACK_HELPER) . ' --queue-rollback ' . escapeshellarg((string) $id) . ' 2>/dev/null';
	} else {
		$error = 'Invalid rollback request.';
		return null;
	}

	$output = [];
	$status = 1;
	exec($command, $output, $status);
	$json = implode("\n", $output);
	if(strlen($json) > 1048576) {
		$error = 'The rollback service returned too much data.';
		return null;
	}
	$data = json_decode($json, true);
	if($status !== 0 || !is_array($data) || empty($data['ok'])) {
		$error = 'The rollback service could not complete the request.';
		if(is_array($data) && isset($data['error']) && is_string($data['error'])) {
			$detail = asrSettingsCleanText($data['error'], 180);
			if($detail !== '')
				$error .= ' ' . $detail;
		}
		return null;
	}
	return $data;
}

function asrSettingsBridgeLifecyclePreviews(&$error) {
	$error = '';
	if(!function_exists('exec') || !is_executable(ASR_BRIDGE_LIFECYCLE_HELPER)) {
		$error = 'Bridge ownership information is unavailable. Saved bridge deletion is disabled.';
		return ['available' => false, 'bridges' => []];
	}
	$output = [];
	$status = 1;
	exec('sudo -n ' . escapeshellarg(ASR_BRIDGE_LIFECYCLE_HELPER) . ' preview-all 2>/dev/null', $output, $status);
	$json = implode("\n", $output);
	if(strlen($json) > 262144) {
		$error = 'Bridge ownership information was too large to display safely.';
		return ['available' => false, 'bridges' => []];
	}
	$data = json_decode($json, true);
	if($status !== 0 || !is_array($data) || empty($data['ok']) || !is_array($data['bridges'] ?? null)) {
		$error = 'Bridge ownership information is temporarily unavailable. ASR will not assume it owns an external bridge stack.';
		return ['available' => false, 'bridges' => []];
	}
	$result = [];
	foreach($data['bridges'] as $id => $preview) {
		$cleanId = asrSettingsCleanBridgeId($id);
		if($cleanId === '' || !is_array($preview) || empty($preview['owned']))
			continue;
		$creationId = strtolower((string)($preview['creationId'] ?? ''));
		$digest = strtolower((string)($preview['manifestDigest'] ?? ''));
		$token = strtolower((string)($preview['deletionToken'] ?? ''));
		if(!preg_match('/^[a-f0-9]{32}$/D', $creationId)
			|| !preg_match('/^[a-f0-9]{64}$/D', $digest)
			|| !preg_match('/^[a-f0-9]{64}$/D', $token)
			|| !is_array($preview['resources'] ?? null)
			|| !is_array($preview['willNotTouch'] ?? null)) {
			$error = 'Bridge ownership information was incomplete. Saved bridge deletion is disabled.';
			return ['available' => false, 'bridges' => []];
		}
		$resources = [];
		foreach(array_slice($preview['resources'], 0, 64) as $resource) {
			$clean = asrSettingsCleanText($resource, 140);
			if($clean !== '') $resources[] = $clean;
		}
		$willNotTouch = [];
		foreach(array_slice($preview['willNotTouch'], 0, 16) as $resource) {
			$clean = asrSettingsCleanText($resource, 140);
			if($clean !== '') $willNotTouch[] = $clean;
		}
		if(empty($resources) || empty($willNotTouch)) {
			$error = 'Bridge ownership information had no exact resource list. Saved bridge deletion is disabled.';
			return ['available' => false, 'bridges' => []];
		}
		$result[$cleanId] = [
			'bridgeId' => $cleanId,
			'creationId' => $creationId,
			'manifestDigest' => $digest,
			'deletionToken' => $token,
			'owned' => true,
			'resources' => $resources,
			'willNotTouch' => $willNotTouch,
		];
	}
	return ['available' => true, 'bridges' => $result];
}

// The independent profile has a dedicated service, credential store and
// UID-scoped firewall table. Generic card removal cannot retire them.
function asrSettingsProtectIsolatedZello($existingBridges, $nextBridges, &$error) {
	$next = [];
	foreach((array)$nextBridges as $bridge) {
		if(is_array($bridge)) $next[(string)($bridge['id'] ?? '')][] = $bridge;
	}
	foreach((array)$existingBridges as $before) {
		if(!is_array($before) || ($before['zelloRuntimeProfile'] ?? '') !== 'external-isolated-v1') continue;
		$id = (string)($before['id'] ?? '');
		if(count($next[$id] ?? []) !== 1) {
			$error = 'Isolated Zello removal requires its dedicated service and firewall cleanup.';
			return false;
		}
		$after = $next[$id][0];
		foreach(['zelloRuntimeProfile','node','mode','cardType','backendMode','clientSource','clientUrl','clientUsername','zelloChannel','instance'] as $key) {
			if((string)($after[$key] ?? '') !== (string)($before[$key] ?? '')) {
				$error = 'Isolated Zello runtime settings require a qualified service reconfiguration. No settings were saved.';
				return false;
			}
		}
		if((float)asrSettingsBridgeGainValue($after, 'in') !== (float)asrSettingsBridgeGainValue($before, 'in')
			|| (float)asrSettingsBridgeGainValue($after, 'out') !== (float)asrSettingsBridgeGainValue($before, 'out')
			|| ($after['setupPorts'] ?? []) != ($before['setupPorts'] ?? [])) {
			$error = 'Isolated Zello runtime settings require a qualified service reconfiguration. No settings were saved.';
			return false;
		}
	}
	return true;
}

// #127: only the sole, registered managed DMR Net runtime has a qualified
// retirement path here. Never remove an active shared doorway under other modes.
function asrSettingsNetRows($bridges) {
    return array_values(array_filter((array)$bridges, static fn($row) => is_array($row)
        && (in_array(($row['cardType'] ?? ''), ['dmr_net','ysf_net','p25_net','nxdn_net','m17_net'], true)
            || (string)($row['node'] ?? '') === '1999')));
}

function asrSettingsAllManagedDmrNet($rows) {
    foreach((array)$rows as $r) {
        if(!is_array($r) || ($r['cardType'] ?? '') !== 'dmr_net' || ($r['mode'] ?? '') !== 'dmr'
            || ($r['backendMode'] ?? '') !== 'managed' || ($r['managedNetControl'] ?? false) !== true
            || (string)($r['node'] ?? '') !== '1999') return false;
    }
    return true;
}

function asrSettingsBridgeLabel($bridge) {
    $title = trim((string)(is_array($bridge) ? ($bridge['title'] ?? '') : ''));
    return $title !== '' ? $title : (is_array($bridge) ? (string)($bridge['id'] ?? 'a bridge') : 'a bridge');
}

// Empty string when this saved Net row may be removed; otherwise the plain
// reason. Only managed DMR Net rows are qualified (each DMR network is its own
// row on the shared node 1999). Node 1999 itself stays while any Net row
// remains and goes with the last one, which the lifecycle helper enforces.
// Short plain reason shown next to a Remove button that is switched off.
function asrSettingsNetRemovalShort($why) {
	if($why === '') return '';
	if(strpos($why, 'Select DMR as the Net Bridge mode') === 0) return 'Switch the Net Bridge to DMR first.';
	if(strpos($why, 'Switch the Net Bridge to another network first') === 0) return 'Switch to another network first.';
	if(strpos($why, 'is not supported yet') !== false) return 'Can’t be removed here yet.';
	if(strpos($why, 'cannot prove') !== false) return 'ASR did not create this one, so it stays.';
	return 'Can’t be removed right now.';
}

// Name of the DMR network that currently owns the shared Net Bridge. A blank saved
// value means TGIF when several DMR networks exist, otherwise the only one.
function asrSettingsActiveDmrNetwork($bridges, $activeNetwork) {
    $active = strtolower(trim((string)$activeNetwork));
    if($active !== '') return $active;
    $dmr = array_values(array_filter((array)$bridges, static fn($r) => is_array($r) && ($r['cardType'] ?? '') === 'dmr_net'));
    if(count($dmr) === 1) return strtolower((string)($dmr[0]['dmrNetwork'] ?? 'tgif'));
    return 'tgif';
}

// The active DMR network runs the shared node 1999, so it can only be removed with
// the last Net row of any mode. Other (inactive) DMR networks can go at any time.
function asrSettingsNetActiveRemovalProblem($existingBridges, $remainingBridges, $row, $activeNetwork) {
    if(!is_array($row) || ($row['cardType'] ?? '') !== 'dmr_net') return '';
    if(strtolower((string)($row['dmrNetwork'] ?? 'tgif')) !== asrSettingsActiveDmrNetwork($existingBridges, $activeNetwork)) return '';
    foreach(asrSettingsNetRows($remainingBridges) as $other) {
        if(($other['id'] ?? '') !== ($row['id'] ?? ''))
            return 'Switch the Net Bridge to another network first, or remove all the Net networks together. Nothing was changed.';
    }
    return '';
}

function asrSettingsNetRemovalProblem($existingBridges, $nextBridges, $row, $previews) {
    $label = asrSettingsBridgeLabel($row);
    $qualified = static fn($r) => is_array($r) && ($r['cardType'] ?? '') === 'dmr_net' && ($r['mode'] ?? '') === 'dmr'
        && ($r['backendMode'] ?? '') === 'managed' && ($r['managedNetControl'] ?? false) === true
        && (string)($r['node'] ?? '') === '1999';
    if(!$qualified($row))
        return 'Removing “' . $label . '” is not supported yet. Only DMR Net Bridge networks can be removed here; YSF, P25, NXDN and M17 Net Bridges stay. Nothing was saved.';
    if(empty($previews[(string)($row['id'] ?? '')]['owned']))
        return 'ASR cannot prove it created “' . $label . '”, so it will not remove it. Nothing was saved.';
    return '';
}

function asrSettingsSoleNetDmr($bridges) {
    $net = asrSettingsNetRows($bridges);
    return count($net) === 1 && ($net[0]['id'] ?? '') === 'dmr_tgif_net'
        && ($net[0]['cardType'] ?? '') === 'dmr_net' && ($net[0]['mode'] ?? '') === 'dmr'
        && ($net[0]['backendMode'] ?? '') === 'managed' && ($net[0]['managedNetControl'] ?? false) === true
        && (string)($net[0]['node'] ?? '') === '1999';
}

/**
 * DMR server lists shown in Add Bridge (#877), checked 2026-12-27. Lists go out of date, so the form always offers
 * "Other / enter my own". Sources:
 * FreeDMR https://www.freedmr.uk/index.php/freedmr-hosts/ ; System X https://freestar.network/systemx-dmr/ ;
 * AmComm https://wiki.amcomm.network/en/servers (passwords from the Pi-Star DMR_Hosts.txt file) ;
 * ADN https://adn.systems/ (43 servers, hosts from the Pi-Star DMR_Hosts.txt file) ;
 * DMR+ IPSC2: the Pi-Star DMR_Hosts.txt file, NOT a list published by DMR+ itself.
 * Passwords are the networks' published public passwords. TGIF has no published list and none is
 * invented. VKDMR: its hotspot guide (https://barc.org.au/assets/dmr/VKDMR%20Hotspot%20Setup%20v1.4.pdf) points hotspots to
 * hot.vkdmr.com; the port and the public password come from the Pi-Star DMR_Hosts.txt file (same address as "DMR+_IPSC2-Australia-DMO"). No BrandMeister server may ever be listed (the self-test checks this).
 */
function asrSettingsDmrServerCatalog() {
	return array(
		'freedmr' => array(
			array('label' => 'Australia 3', 'host' => 'hot.vkfreedmr.org', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Australia OZ DMR', 'host' => 'australia.oz-dmr.network', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Australia VK44', 'host' => 'srv-dmr1.vk44.net', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Brasil', 'host' => 'freedmr.network365.com.br', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Bulgaria', 'host' => 'fdmrbg.ddns.net', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'EU', 'host' => 'freedmreu.gb7fr.org.uk', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'France', 'host' => 'alpes-grenoble.ovh', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Germany', 'host' => '178.254.30.151', 'port' => 62031, 'password' => 'passw0rd'), // NOSONAR public master server address
			array('label' => 'Greece', 'host' => 'dmr.freedmr.gr', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Italy', 'host' => 'hotspots.freedmr.it', 'port' => 62031, 'password' => 'PASSWORD'),
			array('label' => 'Italy Calabria', 'host' => 'freedmr.italynetwork.org', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Italy Sicily 1', 'host' => 'freedmrsicily1.duckdns.org', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Macedonia', 'host' => 'free.dmr.net.mk', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Maroc', 'host' => 'free.dmr-maroc.com', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Mexico', 'host' => 'freedmr.xe1e.net', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'New Zealand', 'host' => 'freedmr.dvnz.nz', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Nicaragua', 'host' => 'bridge.gremnic.org', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Norway', 'host' => 'norway.freedmr.no', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Reunion Island', 'host' => 'vmi946983.contaboserver.net', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Sardinia', 'host' => 'freedmr-sardegna.ns0.it', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Sweden', 'host' => '2401.freedmrsweden.se', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Turkey', 'host' => 'dashboard.tracadana.org.tr', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'United Kingdom', 'host' => 'hotspot.uk.freedmr.link', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'United Kingdom CYMRU', 'host' => 'cy.freedmr.cymru', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'United Kingdom OZ DMR', 'host' => 'england.oz-dmr.network', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'United Kingdom Scotland', 'host' => 'freedmr.m0xfn.radio', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'USA Central', 'host' => 'usacentral.ddns.net', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'USA Florida', 'host' => 'freedmr.dvswitch.org', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'USA Los Angeles', 'host' => 'socal-freedmr.ddns.net', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'USA New England', 'host' => '155.138.154.33', 'port' => 62031, 'password' => 'passw0rd'), // NOSONAR public master server address
			array('label' => 'USA San Francisco', 'host' => 'us-sf.freedmr.cc', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'USA South East', 'host' => 'usasoutheast.net', 'port' => 62031, 'password' => 'passw0rd'),
		),
		'vkdmr' => array(
			array('label' => 'VKDMR hotspots', 'host' => 'hot.vkdmr.com', 'port' => 55555, 'password' => 'PASSWORD'),
		),
		'dmrplus' => array(
			array('label' => 'Australia', 'host' => '43.245.72.66', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Australia (DMO)', 'host' => '43.245.72.67', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Australia (VKDMR, HAMNET)', 'host' => '44.136.160.146', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Austria', 'host' => '89.185.97.36', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Austria (DMO)', 'host' => '89.185.97.34', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Austria (M-Link)', 'host' => '89.185.97.38', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Brazil', 'host' => '191.252.103.40', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Bulgaria', 'host' => '77.85.192.92', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Bulgaria (hotspots)', 'host' => '185.80.0.40', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Canada (MOTOTRBO, HAMNET)', 'host' => '44.31.14.13', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Canada (repeaters, HAMNET)', 'host' => '44.31.14.12', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Central America', 'host' => '194.164.167.181', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Denmark', 'host' => '77.243.53.206', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'France (France 3)', 'host' => '135.125.205.227', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Germany (DB0FEU)', 'host' => '80.152.206.180', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Germany (DMR DL)', 'host' => '5.28.41.138', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Germany (hotspots)', 'host' => '91.132.144.235', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Germany (North)', 'host' => '176.10.105.252', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Germany (repeaters)', 'host' => '152.89.107.65', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Greece (DMO 2)', 'host' => '62.38.92.101', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Greece (DMO)', 'host' => '159.173.142.247', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Greece (repeaters)', 'host' => '195.251.201.214', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Italy (Digital Italia)', 'host' => '145.239.75.155', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Mexico', 'host' => '167.88.169.17', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Moldova', 'host' => '91.211.48.135', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Netherlands', 'host' => '185.94.244.38', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Netherlands (HAMNET)', 'host' => '44.52.120.20', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'New Zealand', 'host' => '125.236.213.71', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'New Zealand (HAMNET)', 'host' => '44.136.160.151', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'New Zealand (hotspots)', 'host' => '182.255.91.35', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Poland', 'host' => '88.220.250.55', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Portugal', 'host' => '164.68.117.231', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Region not stated (CLAND)', 'host' => '209.225.101.170', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Region not stated (DMR Gateway)', 'host' => '183.98.162.13', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Region not stated (DOMREP)', 'host' => '172.105.158.111', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Region not stated (HamCloud)', 'host' => '137.226.79.122', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Romania', 'host' => '82.79.68.4', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'South Korea', 'host' => '112.169.124.96', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Spain', 'host' => '117.55.230.159', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Spain (Andalucía)', 'host' => '57.131.25.19', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Spain (Catalonia)', 'host' => '212.227.84.193', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Spain (EA3)', 'host' => '80.211.132.91', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Spain (EA4)', 'host' => '80.211.226.37', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Spain (EA5)', 'host' => '212.227.87.198', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Spain (hotspots)', 'host' => '212.237.3.141', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Sweden', 'host' => '46.59.68.211', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Switzerland', 'host' => '195.225.116.246', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Switzerland (DMO)', 'host' => '195.225.116.251', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'United Kingdom', 'host' => '172.237.116.153', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'Uruguay', 'host' => '113.20.7.188', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'USA', 'host' => '62.146.230.148', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'USA (AmComm)', 'host' => '45.33.17.82', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'USA (Chicago)', 'host' => '207.148.14.103', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'USA (Illinois)', 'host' => '74.91.115.138', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'USA (Minnesota)', 'host' => '173.20.7.139', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'USA (New England)', 'host' => '45.76.167.203', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'USA (New York)', 'host' => '192.241.175.221', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'USA (Ozarks)', 'host' => '45.33.126.247', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
			array('label' => 'USA (Texas)', 'host' => '155.138.244.37', 'port' => 55555, 'password' => 'PASSWORD'), // NOSONAR public master server address
		),
		'systemx' => array(
			array('label' => 'Europe', 'host' => 'europe.freestar.network', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Greece', 'host' => 'gr.freestar.network', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Mexico', 'host' => 'mx.freestar.network', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'New Zealand', 'host' => 'nzdmr.freestar.network', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Spain', 'host' => 'es.freestar.network', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'United Kingdom (CQ-UK)', 'host' => 'dmr.cq-uk.uk', 'port' => 62031, 'password' => 'cqukdmr'),
			array('label' => 'United Kingdom (England, Apollo)', 'host' => 'apollo.dmr.uk.pe', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'United Kingdom (London)', 'host' => 'dmr.freestar.network', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'USA (California)', 'host' => 'california.freestar.network', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'USA (Ohio)', 'host' => 'digital.irn.radio', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'USA (Silicon Valley)', 'host' => 'usa.freestar.network', 'port' => 62031, 'password' => 'passw0rd'),
		),
		'amcomm' => array(
			array('label' => 'USA — Alabama (3101)', 'host' => '3101.amcomm.network', 'port' => 62031, 'password' => 'Passw0rd'),
			array('label' => 'USA — Alabama Hotspot (31011)', 'host' => '31011.amcomm.network', 'port' => 62031, 'password' => 'Passw0rd'),
			array('label' => 'USA — Arkansas (31051)', 'host' => '31051.amcomm.network', 'port' => 62031, 'password' => 'Passw0rd'),
			array('label' => 'USA — Atlanta (3102)', 'host' => '3102.amcomm.network', 'port' => 62031, 'password' => 'Passw0rd'),
			array('label' => 'USA — Chicago (3103)', 'host' => '3103.amcomm.network', 'port' => 62031, 'password' => 'Passw0rd'),
			array('label' => 'USA — Dallas (3104)', 'host' => '3104.amcomm.network', 'port' => 62031, 'password' => 'Passw0rd'),
			array('label' => 'USA — Los Angeles CA (3105)', 'host' => '3105.amcomm.network', 'port' => 62031, 'password' => 'Passw0rd'),
			array('label' => 'USA — Miami FL (3106)', 'host' => '3106.amcomm.network', 'port' => 62031, 'password' => 'Passw0rd'),
			array('label' => 'USA — New Jersey (3108)', 'host' => '3108.amcomm.network', 'port' => 62031, 'password' => 'Passw0rd'),
			array('label' => 'USA — Seattle (31010)', 'host' => '31010.amcomm.network', 'port' => 62031, 'password' => 'Passw0rd'),
			array('label' => 'USA — Washington DC (3109)', 'host' => '3109.amcomm.network', 'port' => 62031, 'password' => 'Passw0rd'),
		),
		'adn' => array(
			array('label' => 'Andorra (2131)', 'host' => '2131.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Belgium (2061)', 'host' => '2061.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Brazil (7241)', 'host' => '7241.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Bulgaria (2841)', 'host' => '2841.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Bulgaria (2842)', 'host' => '2842.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Chile (7301)', 'host' => '7301.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Chile (7302)', 'host' => '7302.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Colombia (7321)', 'host' => '7321.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Costa Rica (7121)', 'host' => '7121.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Cuba (3681)', 'host' => '3681.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Dominican Republic (3701)', 'host' => '3701.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Ecuador (7401)', 'host' => '7401.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'El Salvador (7061)', 'host' => '7061.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Estonia (2481)', 'host' => '2481.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'France Digital (2082)', 'host' => '2082.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'France Francophonie (2081)', 'host' => '2081.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'France Limousin (2087)', 'host' => '2087.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Greece (2021)', 'host' => '2021.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Greece Hellas Node (2022)', 'host' => '2022.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Italy (2221)', 'host' => '2221.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Italy Multi Net (2224)', 'host' => '2224.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Italy Sardinia (2223)', 'host' => '2223.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Italy Sud (2222)', 'host' => '2222.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Macedonia (2941)', 'host' => '2941.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Mexico (3341)', 'host' => '3341.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Morocco (6041)', 'host' => '6041.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Nicaragua (7101)', 'host' => '7101.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Panama (7141)', 'host' => '7141.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Poland (2601)', 'host' => '2601.adn.systems', 'port' => 55580, 'password' => 'passw0rd'),
			array('label' => 'Portugal (2681)', 'host' => '2681.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Reunion (6471)', 'host' => '6471.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Spain (2141)', 'host' => '2141.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Spain (2142)', 'host' => '2142.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Switzerland (2280)', 'host' => '2280.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Switzerland (2281)', 'host' => '2281.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Switzerland (2283)', 'host' => '2283.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Thailand (5201)', 'host' => '5201.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Turkey (2861)', 'host' => '2861.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'USA Central (3103)', 'host' => '3103.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'USA East (3102)', 'host' => '3102.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'USA South (3104)', 'host' => '3104.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'USA West (3105)', 'host' => '3105.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
			array('label' => 'Venezuela (7341)', 'host' => '7341.adn.systems', 'port' => 62031, 'password' => 'passw0rd'),
		),
	);
}

function asrSettingsValidateDeletionPlan($existingBridges, $nextBridges, $rawConfirmations, $lifecycle, &$error, $activeNetwork = '') {
	$error = '';
	$existing = [];
	foreach((array)$existingBridges as $bridge) {
		$id = is_array($bridge) ? asrSettingsCleanBridgeId($bridge['id'] ?? '') : '';
		if($id !== '') $existing[$id] = $bridge;
	}
	$remaining = [];
	foreach((array)$nextBridges as $bridge) {
		$id = is_array($bridge) ? asrSettingsCleanBridgeId($bridge['id'] ?? '') : '';
		if($id !== '') $remaining[$id] = true;
	}
	$missing = array_values(array_diff(array_keys($existing), array_keys($remaining)));
	sort($missing, SORT_STRING);
	foreach($missing as $id) {
		if(($existing[$id]['zelloRuntimeProfile'] ?? '') === 'external-isolated-v1') {
			$error = 'Isolated Zello removal requires its dedicated service and firewall cleanup. Settings removal is disabled until that operation is qualified.';
			return null;
		}
	}
	if(!is_string($rawConfirmations) || strlen($rawConfirmations) > 65536) {
		$error = 'Bridge deletion confirmations were invalid.';
		return null;
	}
	$confirmations = json_decode($rawConfirmations === '' ? '[]' : $rawConfirmations, true);
	if(!is_array($confirmations) || count($confirmations) > ASR_MAX_BRIDGES) {
		$error = 'Bridge deletion confirmations were invalid.';
		return null;
	}
	$byId = [];
	foreach($confirmations as $confirmation) {
		if(!is_array($confirmation)) { $error = 'Bridge deletion confirmations were invalid.'; return null; }
		$id = asrSettingsCleanBridgeId($confirmation['bridgeId'] ?? '');
		if($id === '' || isset($byId[$id])) { $error = 'Bridge deletion confirmations were invalid.'; return null; }
		$byId[$id] = $confirmation;
	}
	$confirmed = array_keys($byId);
	sort($confirmed, SORT_STRING);
	$unconfirmed = array_values(array_diff($missing, $confirmed));
	if($unconfirmed) {
		$names = array_map(static fn($mid) => '“' . asrSettingsBridgeLabel($existing[$mid]) . '”', array_slice($unconfirmed, 0, 6));
		$error = 'Settings did not receive ' . implode(', ', $names) . (count($unconfirmed) > 6 ? ' and ' . (count($unconfirmed) - 6) . ' more' : '')
			. ' and no removal was confirmed for ' . (count($unconfirmed) === 1 ? 'it' : 'them') . ', so nothing was saved and nothing was removed. '
			. 'Every removed saved bridge must have one exact deletion confirmation. Reload Settings and try again.';
		return null;
	}
	if($confirmed !== $missing) {
		$error = 'Every removed saved bridge must have one exact deletion confirmation. Reload Settings and try again.';
		return null;
	}
	if(!empty($missing) && empty($lifecycle['available'])) {
		$error = 'Bridge ownership is unknown, so saved bridge deletion is disabled.';
		return null;
	}
	$previews = is_array($lifecycle['bridges'] ?? null) ? $lifecycle['bridges'] : [];
	$queue = [];
	foreach($missing as $id) {
        if(asrSettingsNetRows([$existing[$id]])) {
            $netProblem = asrSettingsNetRemovalProblem($existingBridges, $nextBridges, $existing[$id], $previews);
            if($netProblem === '') $netProblem = asrSettingsNetActiveRemovalProblem($existingBridges, $nextBridges, $existing[$id], $activeNetwork);
            if($netProblem !== '') { $error = $netProblem; return null; }
        }
		$confirmation = $byId[$id];
		if(isset($previews[$id])) {
			$preview = $previews[$id];
			$expected = [
				'bridgeId' => $id,
				'creationId' => $preview['creationId'],
				'manifestDigest' => $preview['manifestDigest'],
				'deletionToken' => $preview['deletionToken'],
			];
			foreach($expected as $key => $value) {
				if(!isset($confirmation[$key]) || !is_string($confirmation[$key]) || !hash_equals((string)$value, $confirmation[$key])) {
					$error = 'A managed bridge deletion confirmation is missing, forged, or stale.';
					return null;
				}
			}
			$queue[] = $expected;
		} elseif(!empty($confirmation['owned'])) {
			$error = 'An external bridge deletion was incorrectly marked as ASR-owned.';
			return null;
		}
	}
	return ['missingIds' => $missing, 'queue' => $queue];
}

function asrSettingsValidateOwnedBridgeMutations($existingBridges, $nextBridges, $postedIds, $lifecycle, &$error) {
	$error = '';
	if(!asrSettingsProtectIsolatedZello($existingBridges, $nextBridges, $error)) return false;
	$previews = is_array($lifecycle['bridges'] ?? null) ? $lifecycle['bridges'] : [];
	$existing = [];
	foreach((array)$existingBridges as $bridge) {
		$id = is_array($bridge) ? asrSettingsCleanBridgeId($bridge['id'] ?? '') : '';
		if($id !== '') $existing[$id] = $bridge;
	}
	if(isset($existing['beacon']) && ($existing['beacon']['mode'] ?? '') === 'beacon') {
		$matches = array_values(array_filter((array)$nextBridges, static fn($row) => is_array($row) && ($row['id'] ?? '') === 'beacon'));
		if(count($matches) !== 1 || ($matches[0]['mode'] ?? '') !== 'beacon'
			|| (string)($matches[0]['node'] ?? '') !== (string)$existing['beacon']['node']
			|| ($matches[0]['cardType'] ?? 'standard') !== 'standard') {
			$error = 'Beacon removal or transport changes require its dedicated lifecycle controls. If you just installed Beacon, reload Settings before saving.';
			return false;
		}
	}
	foreach((array)$postedIds as $index => $postedId) {
		$id = asrSettingsCleanBridgeId($postedId);
		$isolatedZello = ($existing[$id]['zelloRuntimeProfile'] ?? '') === 'external-isolated-v1';
		$mustLock = $isolatedZello || isset($previews[$id]) || empty($lifecycle['available']);
		if($id === '' || !$mustLock || !isset($existing[$id]) || !isset($nextBridges[$index])) continue;
		$before = $existing[$id];
		$after = $nextBridges[$index];
		$beforeRole = (($before['cardType'] ?? 'standard') === 'standard') ? 'standard' : 'net';
		$afterRole = (($after['cardType'] ?? 'standard') === 'standard') ? 'standard' : 'net';
		$beforeBackend = (string)($before['backendMode'] ?? 'managed');
		$afterBackend = (string)($after['backendMode'] ?? 'managed');
		if((string)($after['id'] ?? '') !== $id
			|| asrSettingsBridgeMode($before) !== asrSettingsBridgeMode($after)
			|| $beforeRole !== $afterRole
			|| $beforeBackend !== $afterBackend) {
			$error = 'A managed ASR-owned bridge cannot change Digital Mode, role, or backend in place. Delete and save it with the ownership confirmation, then add the replacement card.';
			return false;
		}
	}
	return true;
}

// The active Net DMR network owns shared node 1999, so it is queued last: the
// other Net rows are then already pending removal when it is checked.
function asrSettingsOrderDeletionQueue($queue, $existingBridges, $activeNetwork) {
	$activeNetwork = strtolower($activeNetwork);
	$isActive = static function($request) use ($existingBridges, $activeNetwork) {
		foreach($existingBridges as $row) {
			if(!is_array($row) || ($row['id'] ?? '') !== ($request['bridgeId'] ?? '')) continue;
			if(($row['cardType'] ?? '') !== 'dmr_net') return false;
			return $activeNetwork === '' ? count(asrSettingsNetRows($existingBridges)) === 1
				: strtolower((string)($row['dmrNetwork'] ?? 'tgif')) === $activeNetwork;
		}
		return false;
	};
	usort($queue, static fn($a, $b) => ((int)$isActive($a)) <=> ((int)$isActive($b)));
	return $queue;
}

function asrSettingsQueueBridgeDeletion($request, &$error) {
	$error = '';
	if(!function_exists('proc_open') || !is_executable(ASR_BRIDGE_LIFECYCLE_HELPER)) {
		$error = 'Bridge deletion cannot be queued because the lifecycle service is unavailable.';
		return false;
	}
	$payload = json_encode($request, JSON_UNESCAPED_SLASHES);
	if(!is_string($payload) || strlen($payload) > 65536) { $error = 'Bridge deletion request was too large.'; return false; }
	$process = proc_open(
		['sudo', '-n', ASR_BRIDGE_LIFECYCLE_HELPER, 'queue-deletion'],
		[['pipe', 'r'], ['pipe', 'w'], ['pipe', 'w']], $pipes
	);
	if(!is_resource($process)) { $error = 'Bridge deletion could not start.'; return false; }
	fwrite($pipes[0], $payload);
	fclose($pipes[0]);
	$output = stream_get_contents($pipes[1]); fclose($pipes[1]);
	$detail = stream_get_contents($pipes[2]); fclose($pipes[2]);
	$status = proc_close($process);
	$data = is_string($output) && strlen($output) <= 262144 ? json_decode($output, true) : null;
	if($status !== 0 || !is_array($data) || empty($data['ok']) || empty($data['queued'])) {
		$error = 'The bridge was not removed, and nothing was changed.';
		if(is_array($data) && is_string($data['error'] ?? null)) $detail = $data['error'];
		$detail = asrSettingsCleanText($detail, 180);
		if($detail !== '') $error .= ' ' . $detail;
		return false;
	}
	return true;
}

function asrSettingsBridgeLifecycleFailureSummary() {
	if(!function_exists('exec') || !is_executable(ASR_BRIDGE_LIFECYCLE_HELPER))
		return '';
	$output = [];
	$status = 1;
	exec('sudo -n ' . escapeshellarg(ASR_BRIDGE_LIFECYCLE_HELPER) . ' status 2>/dev/null', $output, $status);
	$data = json_decode(implode("\n", $output), true);
	if(!is_array($data) || empty($data['pending']) || !is_array($data['results'] ?? null))
		return '';
	$remaining = [];
	foreach($data['results'] as $result) {
		if(!is_array($result) || !empty($result['ok'])) continue;
		foreach((array)($result['remaining'] ?? []) as $message) {
			$clean = asrSettingsCleanText($message, 180);
			if($clean !== '') $remaining[] = $clean;
			if(count($remaining) >= 5) break 2;
		}
	}
	return empty($remaining) ? '' : ' Deleted-bridge cleanup still needs attention: ' . implode(' ', $remaining);
}

function asrSettingsRunYsfCatalogHelper($operation, $bridgeId, $content, &$error) {
	$error = '';
	$bridgeId = asrSettingsCleanBridgeId($bridgeId);
	if($bridgeId === '') {
		$error = 'Select a saved YSF Net Bridge before importing a reflector list.';
		return null;
	}
	if(!is_executable(ASR_YSF_BRIDGE_HELPER)) {
		$error = 'YSF reflector-list management is not installed yet.';
		return null;
	}
	if($operation === 'status') {
		if(!function_exists('exec')) {
			$error = 'YSF reflector-list status is unavailable because command execution is disabled.';
			return null;
		}
		$output = [];
		$status = 1;
		$command = 'sudo -n ' . escapeshellarg(ASR_YSF_BRIDGE_HELPER)
			. ' --catalog-status ' . escapeshellarg($bridgeId) . ' 2>/dev/null';
		exec($command, $output, $status);
		$json = implode("\n", $output);
	} elseif($operation === 'import') {
		if(!function_exists('proc_open')) {
			$error = 'YSF reflector-list import is unavailable because command execution is disabled.';
			return null;
		}
		if(!is_string($content) || $content === '' || strlen($content) > ASR_MAX_YSF_HOSTS_UPLOAD_BYTES) {
			$error = 'Choose a non-empty YSFHosts.txt file no larger than 2 MB.';
			return null;
		}
		$descriptors = [
			0 => ['pipe', 'r'],
			1 => ['pipe', 'w'],
			2 => ['pipe', 'w'],
		];
		$command = 'sudo -n ' . escapeshellarg(ASR_YSF_BRIDGE_HELPER)
			. ' --import-hosts ' . escapeshellarg($bridgeId);
		$process = proc_open($command, $descriptors, $pipes);
		if(!is_resource($process)) {
			$error = 'The YSF reflector-list import service could not start.';
			return null;
		}
		$offset = 0;
		$contentLength = strlen($content);
		while($offset < $contentLength) {
			$written = @fwrite($pipes[0], substr($content, $offset));
			if($written === false || $written === 0)
				break;
			$offset += $written;
		}
		fclose($pipes[0]);
		$json = (string)stream_get_contents($pipes[1]);
		$stderr = (string)stream_get_contents($pipes[2]);
		fclose($pipes[1]);
		fclose($pipes[2]);
		$status = proc_close($process);
		if($offset !== $contentLength) {
			$error = 'The complete YSFHosts.txt file could not be sent to the import service.';
			return null;
		}
		if(strlen($stderr) > 65536)
			$stderr = substr($stderr, 0, 65536);
	} else {
		$error = 'Invalid YSF reflector-list request.';
		return null;
	}
	if(strlen($json) > 65536) {
		$error = 'The YSF reflector-list service returned too much data.';
		return null;
	}
	$data = json_decode($json, true);
	if($status !== 0 || !is_array($data) || empty($data['ok'])) {
		$error = 'The YSF reflector-list request failed.';
		if(is_array($data) && isset($data['error']) && is_string($data['error'])) {
			$detail = asrSettingsCleanText($data['error'], 220);
			if($detail !== '')
				$error .= ' ' . $detail;
		}
		return null;
	}
	return $data;
}

function asrSettingsReadYsfHostsUpload($bridgeId, &$error) {
	$error = '';
	$key = 'ysfHostsUpload_' . asrSettingsCleanBridgeId($bridgeId);
	$file = $_FILES[$key] ?? null;
	if(!is_array($file) || (int)($file['error'] ?? UPLOAD_ERR_NO_FILE) === UPLOAD_ERR_NO_FILE) {
		$error = 'Choose the downloaded YSFHosts.txt file before importing.';
		return null;
	}
	if((int)($file['error'] ?? UPLOAD_ERR_NO_FILE) !== UPLOAD_ERR_OK) {
		$error = 'The YSFHosts.txt upload failed.';
		return null;
	}
	$size = (int)($file['size'] ?? 0);
	if($size < 1 || $size > ASR_MAX_YSF_HOSTS_UPLOAD_BYTES) {
		$error = 'YSFHosts.txt must be non-empty and no larger than 2 MB.';
		return null;
	}
	$tmp = (string)($file['tmp_name'] ?? '');
	if($tmp === '' || !is_uploaded_file($tmp)) {
		$error = 'The uploaded YSFHosts.txt file could not be verified.';
		return null;
	}
	$content = file_get_contents($tmp);
	if(!is_string($content) || strlen($content) !== $size) {
		$error = 'The uploaded YSFHosts.txt file could not be read completely.';
		return null;
	}
	return $content;
}

function asrSettingsContainerUpdateMode() {
	return strtolower(trim((string) getenv('ASR_UPDATE_MODE'))) === 'container';
}

// Docker/container nodes go back through the container updater (the same one the
// dashboard's Update ASR dialog uses), not the native-install rollback helper.
function asrSettingsContainerRollbackOffer(&$error) {
	$error = '';
	$helper = '/usr/local/sbin/allscan-reimagined-updater';
	if(!function_exists('exec') || !is_executable($helper)) {
		$error = 'Going back is not available: the container update tools are missing. Ask the node administrator to re-apply the ASR host tools.';
		return null;
	}
	$output = [];
	$status = 1;
	exec('timeout 10 sudo -n ' . escapeshellarg($helper) . ' --check-json 2>/dev/null', $output, $status);
	$data = json_decode(implode("\n", $output), true);
	if($status !== 0 || !is_array($data) || empty($data['ok'])) {
		$error = 'Going back is not available right now: the update service did not answer. Try again in a minute.';
		return null;
	}
	$info = isset($data['rollback']) && is_array($data['rollback']) ? $data['rollback'] : [];
	if(empty($info['available'])) {
		$reason = isset($info['reason']) && is_string($info['reason']) ? asrSettingsCleanText($info['reason'], 180) : '';
		$error = 'Going back is not available: ' . ($reason !== '' ? $reason : 'no earlier version is saved.');
		return null;
	}
	$version = isset($info['toVersion']) && is_string($info['toVersion']) ? $info['toVersion'] : '';
	if(!preg_match('/^[0-9]+\.[0-9]+\.[0-9]+(?:-(?:alpha|beta|rc)\.[0-9]+(?:\.[0-9]+)*)?$/D', $version)) {
		$error = 'Going back is not available: the saved version could not be read.';
		return null;
	}
	return ['label' => $version];
}

function asrSettingsRollbackCandidates($currentVersion, &$error) {
	$data = asrSettingsRunRollbackHelper('list', '', $error);
	if(!$data)
		return [];
	return asrSettingsFilterRollbackCandidates($data, $currentVersion);
}

function asrSettingsFilterRollbackCandidates($data, $currentVersion) {
	$rows = isset($data['backups']) && is_array($data['backups']) ? $data['backups'] : [];
	usort($rows, function ($a, $b) {
		return strcmp((string) ($b['id'] ?? ''), (string) ($a['id'] ?? ''));
	});

	$currentKey = strtolower(trim((string) ($data['current_version'] ?? $currentVersion)));
	$seenVersions = [];
	$candidates = [];
	foreach($rows as $row) {
		if(!is_array($row))
			continue;
		$id = (string) ($row['id'] ?? '');
		$version = trim((string) ($row['version'] ?? ''));
		$label = trim((string) ($row['label'] ?? ''));
		$createdAt = trim((string) ($row['createdAt'] ?? ($row['created_at'] ?? '')));
		if(!preg_match('/^\d{8}-\d{6}$/D', $id))
			continue;
		if($version === '' || strlen($version) > 80 || preg_match('/[\x00-\x1F\x7F]/', $version))
			continue;

		$versionKey = strtolower($version);
		$backend = (string) ($row['backendVersion'] ?? '');
		if($versionKey === $currentKey) {
			// Only the privileged helper may identify a distinct stock rollback target.
			if(!preg_match('/^v[0-9]+\.[0-9]+$/D', $backend))
				continue;
			$versionKey .= ':' . $backend;
		}
		if(isset($seenVersions[$versionKey]))
			continue;
		$seenVersions[$versionKey] = true;

		$label = asrSettingsCleanText($label, 140);
		$createdAt = asrSettingsCleanText($createdAt, 80);
		if($label === '')
			$label = $version . ($createdAt !== '' ? ' — ' . $createdAt : '');
		$candidates[] = [
			'id' => $id,
			'version' => $version,
			'label' => $label,
			'createdAt' => $createdAt,
		];
		if(count($candidates) >= 5)
			break;
	}
	return $candidates;
}

function asrSettingsSourceOption($source, $value, $label) {
	return '<option value="' . asrSettingsH($value) . '"' . ($source === $value ? ' selected' : '') . '>' . asrSettingsH($label) . '</option>';
}

function asrSettingsBridgeOrderControls($deleteDisabled = false, $showRemove = true, $netRemoveReason = null) {
?>
	<div class="asr-bridge-panel-actions">
		<button class="asr-bridge-drag-handle" type="button" draggable="true" aria-label="Drag bridge to reorder" title="Drag bridge to reorder"><span aria-hidden="true">↕</span> Drag</button>
		<button class="asr-bridge-move-up" type="button" aria-label="Move bridge up" title="Move bridge up"><span aria-hidden="true">↑</span> Up</button>
		<button class="asr-bridge-move-down" type="button" aria-label="Move bridge down" title="Move bridge down"><span aria-hidden="true">↓</span> Down</button>
		<?php if($showRemove): ?><button class="asr-bridge-delete" type="button"<?php echo $deleteDisabled ? ' disabled title="Remove is unavailable: ASR cannot yet verify who manages this bridge. Open the card for details."' : ''; ?>>Remove</button><?php elseif($netRemoveReason !== null): ?><button class="asr-net-remove-all asr-bridge-delete-style" type="button"<?php echo $netRemoveReason !== '' ? ' disabled title="' . asrSettingsH($netRemoveReason) . '"' : ' title="Remove the whole Net Bridge"'; ?>>Remove</button><?php else: ?><button class="asr-bridge-open-removal" type="button" title="Zello is removed with its own safety check. This opens it.">Remove</button><?php endif; ?>
	</div>
<?php
}

function asrSettingsRenderTgifAccount($title = 'TGIF Account') {
	?>
	<div class="asr-dmr-tgif-settings">
		<div class="asr-bridge-section-copy">
			<strong><?php echo asrSettingsH($title); ?></strong>
			<span>An administrator signs in once for this node. ASR uses that server-side session to show current TGIF users to every authorized dashboard viewer; it does not change the bridge destination.</span>
		</div>
		<div class="asr-tgif-card-status" data-tgif-status aria-live="polite">Checking TGIF account status...</div>
		<details class="asr-progressive-details asr-tgif-configuration">
			<summary><span class="asr-disclosure-chevron">&gt;</span> Configure TGIF</summary>
			<div class="asr-bridge-fields-grid asr-tgif-card-fields">
				<label><span>Callsign <small class="asr-field-requirement">Required</small></span><input data-tgif-callsign type="text" autocomplete="username" autocapitalize="characters" maxlength="10" placeholder="KE7WIL"><small>Your TGIF account callsign.</small></label>
				<label><span>TGIF Password <small class="asr-field-requirement">Required to sign in</small></span><input data-tgif-password type="password" autocomplete="current-password" maxlength="128"><small>Sent only to TGIF for this sign-in and never saved by ASR.</small></label>
				<label><span>Session Talkgroup <small class="asr-field-requirement">Required</small></span><input data-tgif-talkgroup type="text" inputmode="numeric" pattern="[1-9][0-9]{0,7}" maxlength="8" placeholder="86753"><small>The TGIF talkgroup whose active sessions ASR should display.</small></label>
			</div>
			<div class="asr-tgif-captcha" data-tgif-captcha-wrap hidden>
				<img data-tgif-captcha-image alt="TGIF CAPTCHA" referrerpolicy="no-referrer">
				<label><span>CAPTCHA text</span><input data-tgif-captcha type="text" autocomplete="off" autocapitalize="none" maxlength="32" placeholder="all lower case"></label>
			</div>
			<div class="asr-tgif-card-actions">
				<button type="button" class="asr-primary-action" data-tgif-login>Sign In and Save TGIF Session</button>
				<button type="button" data-tgif-logout>Sign Out</button>
			</div>
		</details>
		<p class="asr-bridge-section-note">This node-wide session is separate from the bridge card save. Root-only TGIF session cookies persist across node reboots until an administrator signs out or TGIF expires them.</p>
	</div>
	<?php
}


function asrSettingsBridgePanel($bridge = [], $bridgePasswords = [], $ysfCatalogStatuses = [], $lifecycle = [], $unifiedNetMode = false, $netRemovalAllowed = false) {
	$modernUi = defined('ASR_SETTINGS_MODERN_UI') && ASR_SETTINGS_MODERN_UI;	$id = (string)($bridge['id'] ?? '');
	$mode = asrSettingsBridgeMode($bridge);
	$source = (string)($bridge['clientSource'] ?? 'auto');
	if($source === 'disabled') $source = 'auto';
	$cardType = (string)($bridge['cardType'] ?? 'standard');
	$cardRole = $cardType === 'standard' ? 'standard' : 'net';
	$permission = (string)($bridge['bridgePermission'] ?? '');
	$backendMode = (string)($bridge['backendMode'] ?? '');
	$isNewDigitalMode = in_array($mode, ['p25', 'nxdn', 'm17'], true);
	if($backendMode === '') $backendMode = $isNewDigitalMode && $cardType === 'standard'
		? (!empty($bridge['bridgePermission']) ? 'managed' : 'display_only')
		: 'managed';
	$approvedDestinationText = $mode === 'm17'
		? asrSettingsM17DestinationsText($bridge['approvedDestinations'] ?? [])
		: ($mode === 'ysf'
			? implode("\n", array_map('strval', (array)($bridge['approvedDestinations'] ?? [])))
			: asrSettingsApprovedDesignatorsText($bridge['approvedDestinations'] ?? []));
	$passwordPlaceholder = !empty($bridgePasswords[$id]) ? 'Saved - leave blank to keep existing' : '';
	$panelTitle = (string)($bridge['title'] ?? '');
	$ysfCatalog = is_array($ysfCatalogStatuses[$id] ?? null) ? $ysfCatalogStatuses[$id] : [];
	$lifecyclePreviews = is_array($lifecycle['bridges'] ?? null) ? $lifecycle['bridges'] : [];
	$ownershipAvailable = !empty($lifecycle['available']);
	$lifecyclePreview = is_array($lifecyclePreviews[$id] ?? null) ? $lifecyclePreviews[$id] : [];
	$isAsrOwned = $id !== '' && !empty($lifecyclePreview['owned']);
	$isolatedZello = ($bridge['zelloRuntimeProfile'] ?? '') === 'external-isolated-v1';
	$lockLifecycleShape = $isolatedZello || $mode === 'beacon' || $isAsrOwned || ($id !== '' && !$ownershipAvailable);
	$ownershipState = $id === '' ? 'new' : ($isAsrOwned ? 'owned' : ($ownershipAvailable ? 'external' : 'unknown'));
	if($isolatedZello || $mode === 'beacon') $ownershipState = 'unknown';
	$deletePreviewJson = json_encode($lifecyclePreview, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
	if(!is_string($deletePreviewJson)) $deletePreviewJson = '{}';
	$directDmrEdit = [
		'bridgeId' => $id,
		'title' => (string)($bridge['title'] ?? ''),
		'bridgeNode' => (string)($bridge['node'] ?? ''),
		'callsign' => (string)($bridge['dmrCallsign'] ?? ''),
		'digitalId' => (string)($bridge['dmrId'] ?? ''),
		'destination' => (string)($bridge['fixedDestination'] ?? ''),
		'network' => (string)($bridge['dmrNetwork'] ?? 'tgif'),
		'options' => (string)($bridge['dmrOptions'] ?? ''),
		'host' => (string)($bridge['dmrMasterHost'] ?? 'tgif.network'),
		'port' => (string)($bridge['dmrMasterPort'] ?? '62031'),
		'essid' => (string)($bridge['tgifEssid'] ?? ''),
		'timeslot' => (string)($bridge['dmrTimeslot'] ?? '2'),
				'dmrToAslGainDb' => (string)($bridge['dmrToAslGainDb'] ?? '0'),
		'aslToDmrGainDb' => (string)($bridge['aslToDmrGainDb'] ?? '0'),
	];
	$directDmrEditJson = json_encode($directDmrEdit, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
	if(!is_string($directDmrEditJson)) $directDmrEditJson = '{}';
	if($panelTitle === '') $panelTitle = $id !== '' ? strtoupper($id) . ' Bridge' : 'New Digital Bridge';
	$modeLabel = $mode === 'beacon' ? 'Beacon' : ($mode === 'zello' ? 'Zello' : ($mode === 'dstar' ? 'D-Star' : strtoupper($mode)));
	$modePurpose = [
		'dmr' => 'Connects an AllStar bridge node to DMR. A Standard bridge normally uses a fixed destination; a Net Bridge lets authorized operators change talkgroups.',
		'ysf' => 'Connects an AllStar bridge node to YSF. A Standard bridge stays on its configured reflector; a Net Bridge provides controlled reflector selection.',
		'p25' => 'Connects an AllStar bridge node to a P25 reflector or talkgroup. Managed control requires an installed P25 gateway backend.',
		'nxdn' => 'Connects an AllStar bridge node to an NXDN reflector or talkgroup. Managed control requires an installed NXDN gateway backend.',
		'm17' => 'Connects an AllStar bridge node to an M17 reflector and module. Managed control requires a qualified M17 audio path.',
		'zello' => 'Displays the installed Zello bridge and recent or currently transmitting Zello identities. ASR does not manage Zello account sign-in here.',
		'dstar' => 'Connects an AllStar bridge node to a D-Star reflector through a USB AMBE stick. To change the reflector or stick, run + Add Bridge again with the same D-Star choice.',
	][$mode] ?? 'Connects a private AllStar bridge node to a digital network.';
	$clientTabLabel = $mode === 'zello' ? 'Recent Talkers' : ($mode === 'dmr' && strtolower((string)($bridge['dmrNetwork'] ?? 'tgif')) === 'tgif' ? 'TGIF Sessions' : 'Client Data');
?>
	<div class="<?php echo $unifiedNetMode ? 'asr-net-mode-settings-row' : 'asr-bridge-settings-row asr-bridge-order-item is-collapsed'; ?>" data-saved-bridge-id="<?php echo asrSettingsH($id); ?>" data-ownership-state="<?php echo asrSettingsH($ownershipState); ?>" data-delete-preview="<?php echo asrSettingsH($deletePreviewJson); ?>">
		<?php if(!$unifiedNetMode): ?>
		<div class="asr-bridge-panel-header">
			<button class="asr-bridge-toggle" type="button" aria-expanded="false">
				<?php if($modernUi): ?><span class="asr-settings-toggle-icon" aria-hidden="true">&gt;</span><?php endif; ?>
				<span class="asr-bridge-toggle-copy">
					<strong class="asr-bridge-panel-name"><?php echo asrSettingsH($panelTitle); ?></strong>
					<span class="asr-bridge-panel-summary">Node <?php echo asrSettingsH($bridge['node'] ?? 'not set'); ?> · <?php echo $modernUi ? 'Select to configure this bridge.' : 'Bridge card, Connection Status name, and optional connected-client source.'; ?></span>
				</span>
				<?php if(!$modernUi): ?><span class="asr-settings-toggle-icon" aria-hidden="true">+</span><?php endif; ?>
			</button>
			<?php asrSettingsBridgeOrderControls($ownershipState === 'unknown' && $mode !== 'beacon', !$isolatedZello); ?>
		</div>
		<?php else: ?>
            <div class="asr-bridge-panel-header">
                <strong class="asr-bridge-panel-name"><?php echo asrSettingsH($modeLabel); ?> Net Bridge</strong>
                <button type="button" class="asr-bridge-delete"<?php echo (!$netRemovalAllowed || !$isAsrOwned) ? ' disabled title="Removal is not available for this Net bridge. See the note below."' : ''; ?>>Remove <?php echo asrSettingsH($modeLabel); ?> Net Bridge and Managed Resources</button>
            </div>
            <p class="asr-settings-inline-note"><?php echo ($netRemovalAllowed && $isAsrOwned) ? 'Disconnect Net DMR first. Confirm removal, then Save All Bridge Changes. Other bridges are preserved.' : 'Removal is not supported for this Net bridge: ASR must own it, and only DMR Net networks can be removed.'; ?></p>
		<?php endif; ?>

		<div class="asr-bridge-panel-body">
		<?php if($ownershipState === 'unknown' && !$unifiedNetMode && !$isolatedZello && $mode !== 'beacon'): ?>
		<p class="asr-settings-inline-note asr-bridge-removal-reason">Remove is unavailable right now: ASR cannot yet verify who manages this bridge, so it will not offer to delete it. Reload Settings. If this stays, the bridge's saved settings may have been changed outside ASR.</p>
		<?php endif; ?>
		<?php if($isolatedZello): ?>
            <p class="asr-bridge-section-note">Isolated Zello: use the dedicated removal preview to remove and reinstall this bridge. Display names and card order can still be changed.</p>
            <button type="button" data-zello-retire-preview>Check Removal</button>
            <button type="button" data-zello-retire-apply hidden disabled>Remove Zello Bridge</button>
            <pre data-zello-retire-output hidden role="status" style="white-space:pre-wrap"></pre>
        <?php endif; ?>
		<?php if($mode === 'beacon'): ?>
		<div class="asr-bridge-panel-section">
			<?php
                // The optional read-only timer publishes a bounded, non-secret cache.
                $beaconUpdateCache = '/run/allscan-reimagined-beacon-update-check/status.json';
                $beaconUpdateLabels = [
                    'current' => 'Installed runtime matches the published artifact.',
                    'artifact_changed' => 'Published artifact differs; review the official update.',
                    'not_installed' => 'Beacon runtime is not installed.',
                    'upstream_unavailable' => 'Official update source unavailable.',
                    'invalid_manifest' => 'Official update manifest could not be validated.',
                    'unsupported_architecture' => 'Architecture is not supported.',
                    'local_read_failed' => 'Installed runtime could not be read.',
                ];
                $beaconUpdateRaw = @file_get_contents($beaconUpdateCache, false, null, 0, 4097);
                $beaconUpdateData = is_string($beaconUpdateRaw) && strlen($beaconUpdateRaw) <= 4096 ? json_decode($beaconUpdateRaw, true) : null;
                $beaconUpdateStatus = 'No scheduled check result. The optional systemd timer may not be enabled.';
                $beaconUpdateCode = is_array($beaconUpdateData) ? ($beaconUpdateData['status'] ?? null) : null;
                $beaconUpdateTime = is_array($beaconUpdateData) ? ($beaconUpdateData['checked_at'] ?? null) : null;
                if(is_string($beaconUpdateCode) && isset($beaconUpdateLabels[$beaconUpdateCode])
                    && is_string($beaconUpdateTime) && strlen($beaconUpdateTime) <= 40
                    && ($beaconUpdateStamp = strtotime($beaconUpdateTime)) !== false
                    && $beaconUpdateStamp <= time() + 60) {
                    $beaconUpdateStatus = $beaconUpdateLabels[$beaconUpdateCode] . ' Checked ' . gmdate('Y-m-d H:i', $beaconUpdateStamp) . ' UTC.';
                    if(time() - $beaconUpdateStamp > 26 * 3600) $beaconUpdateStatus = 'Stale result — ' . $beaconUpdateStatus;
                }
                $beaconAutomaticStatus = 'No guarded automatic update has run.';
                $beaconAutomaticRaw = @file_get_contents('/run/allscan-reimagined-beacon-runtime-update/status.json', false, null, 0, 4097);
                $beaconAutomaticData = is_string($beaconAutomaticRaw) && strlen($beaconAutomaticRaw) <= 4096 ? json_decode($beaconAutomaticRaw, true) : null;
                $beaconAutomaticLabels = [
                    'current'=>'Installed runtime is current', 'updated'=>'Update completed and verified',
                    'rolled_back'=>'Candidate failed verification; rollback completed',
                    'recovered_old'=>'Interrupted transaction recovered to the prior runtime',
                    'maintenance_blocked'=>'Waiting for complete maintenance admission',
                    'release_review_required'=>'Waiting for exact release compatibility approval',
                    'retry_deferred'=>'Last attempt at this release was rolled back; it will be retried after 24 hours',
                    'no_candidate'=>'No fresh changed artifact is eligible',
                    'recovery_required'=>'Manual recovery required', 'checksum_failed'=>'Candidate checksum failed',
                    'backup_failed'=>'Verified backup failed', 'preflight_failed'=>'Update preflight failed',
                    'health_or_version_blocked'=>'Runtime health or version gate refused the update',
                    'unsafe_path'=>'Unsafe runtime or state path refused', 'busy'=>'Another update transaction is active',
                ];
                $beaconAutomaticCode = is_array($beaconAutomaticData) ? ($beaconAutomaticData['status'] ?? null) : null;
                if(is_string($beaconAutomaticCode) && isset($beaconAutomaticLabels[$beaconAutomaticCode]))
                    $beaconAutomaticStatus = $beaconAutomaticLabels[$beaconAutomaticCode] . '.';
            ?>
            <p class="asr-bridge-section-note" data-beacon-scheduled-update-status><strong>Scheduled update check:</strong> <?php echo asrSettingsH($beaconUpdateStatus); ?> This check never installs updates.</p>
            <p class="asr-bridge-section-note" data-beacon-automatic-update-status><strong>Guarded automatic update:</strong> <?php echo asrSettingsH($beaconAutomaticStatus); ?> Automatic evaluation defaults to enabled on new installations; disable the timer in Scheduling to opt out immediately. Updates use QSO One's keyless updater (no link key) and always need fresh maintenance admission; a failed update is rolled back.</p>
            <a class="asr-action-button" data-beacon-automatic-update-control href="?section=scheduling&amp;scope=system&amp;timer=<?php echo is_file('/etc/systemd/system/netoholics-beacon-runtime-update.timer') ? 'netoholics-beacon-runtime-update.timer' : 'allscan-reimagined-beacon-runtime-update.timer'; ?>">Manage guarded Beacon update schedule</a>
			<button type="button" class="asr-action-button" data-beacon-lifecycle="check">Check Beacon Status</button>
			<button type="button" class="asr-action-button" data-beacon-lifecycle="update">Update Beacon runtime</button>
			<button type="button" class="asr-action-button" data-beacon-lifecycle="remove">Remove Beacon</button>
			<label><span>Beacon update key or official install command</span><input data-beacon-update-key type="password" maxlength="512" autocomplete="new-password" autocapitalize="off" spellcheck="false"><small>For an update, copy command #1 from your QSO One room → Linked systems → AllStar, or paste your authorized key. The field is masked and cleared when submitted. No key is needed for removal.</small></label>
			<p data-beacon-lifecycle-result role="status" style="white-space:pre-line">Check Beacon Status first. For runtime updates, keep Beacon connected and idle; disconnect all other AllStar and bridge links. For removal, Beacon may be intentionally disconnected and idle; leave its local private-node link connected. An adopted external runtime can only be detached here, not uninstalled. Runtime changes are available only on qualified hosts.</p>
		</div>
		<?php endif; ?>

		<div class="asr-bridge-panel-section asr-card-basics-section" data-bridge-tab-label="Basics">
			<div class="asr-bridge-section-copy">
				<strong><?php echo asrSettingsH($modeLabel); ?> bridge basics</strong>
				<span><?php echo asrSettingsH($modePurpose); ?> Configure the private AllStar node that carries audio for this bridge.</span>
			</div>
			<div class="asr-bridge-fields-grid asr-bridge-card-grid">
				<?php if($lockLifecycleShape): ?><input name="bridgeMode[]" type="hidden" value="<?php echo asrSettingsH($mode); ?>"><?php endif; ?>
				<label><span>Digital Mode <small class="asr-field-requirement">Required</small></span><select name="bridgeMode[]"<?php echo $lockLifecycleShape ? ' disabled title="Delete and save this managed bridge before changing its Digital Mode."' : ''; ?>>
					<?php echo asrSettingsSourceOption($mode, 'dmr', 'DMR'); ?>
					<?php echo asrSettingsSourceOption($mode, 'ysf', 'YSF'); ?>
					<?php echo asrSettingsSourceOption($mode, 'zello', 'Zello'); ?>
					<?php if($mode === 'beacon') echo asrSettingsSourceOption($mode, 'beacon', 'Beacon'); ?>
					<?php echo asrSettingsSourceOption($mode, 'p25', 'P25'); ?>
					<?php echo asrSettingsSourceOption($mode, 'nxdn', 'NXDN'); ?>
					<?php echo asrSettingsSourceOption($mode, 'm17', 'M17'); ?>
					<?php if($mode === 'dstar') echo asrSettingsSourceOption($mode, 'dstar', 'D-Star'); ?>
				</select><small>The radio network or digital protocol used by this bridge.</small></label>
				<?php if($lockLifecycleShape): ?><input name="bridgeCardType[]" type="hidden" value="<?php echo asrSettingsH($cardRole); ?>"><?php endif; ?>
				<label><span>Bridge Role <small class="asr-field-requirement">Required</small></span><select name="bridgeCardType[]"<?php echo $lockLifecycleShape ? ' disabled title="Delete and save this managed bridge before changing its role."' : ''; ?>>
					<?php echo asrSettingsSourceOption($cardRole, 'standard', 'Standard Bridge'); ?>
					<?php if(!in_array($mode, ['zello','beacon'], true)): ?><?php echo asrSettingsSourceOption($cardRole, 'net', 'Net Bridge'); ?><?php endif; ?>
				</select><small>Standard represents one fixed or externally managed bridge. Net Bridge is the selectable digital bridge role; the Unified Net Bridge shares private transport node 1999 across DMR, YSF, P25, NXDN, and M17.</small></label>
				<input name="bridgeId[]" type="hidden" value="<?php echo asrSettingsH($id); ?>">
				<label><span>Bridge AllStar Node <small class="asr-field-requirement">Required</small></span><input name="bridgeNode[]"<?php echo $isolatedZello ? ' readonly' : ''; ?> type="text" inputmode="numeric" placeholder="1001" value="<?php echo asrSettingsH($bridge['node'] ?? ''); ?>"><small>The private local AllStar transport assigned to this bridge—not your main node, talkgroup, reflector, or displayed talker identity.<?php if(!empty($id) && !$isolatedZello && $mode !== 'beacon' && ($bridge['managedNetControl'] ?? false) !== true && ($bridge['cardType'] ?? '') !== 'dmr_net'): ?> Changing this number on a saved bridge renumbers it everywhere when you save: AllStar restarts briefly and its links are restored.<?php endif; ?></small></label>
				<label><span>Dashboard Name <small class="asr-field-requirement">Optional</small></span><input name="bridgeTitle[]" type="text" placeholder="New Digital Bridge" value="<?php echo asrSettingsH($bridge['title'] ?? ''); ?>"><small>The name operators see on the Bridges dashboard. Leave blank while adding a card to keep the draft label until you choose its mode.</small></label>
                <label><span>Bridge → AllStar gain (dB)</span><input name="bridgeGainInDb[]" type="number"<?php echo $isolatedZello ? ' readonly' : ''; ?> min="-20" max="12" step="0.5" value="<?php echo asrSettingsH(asrSettingsBridgeGainValue($bridge, 'in')); ?>"><?php if(!$isolatedZello): ?><button type="button" onclick="this.parentNode.querySelector('input').value='0'">Reset to 0 dB</button><?php endif; ?><small>Saved per bridge. Apply the bridge setup to activate gain changes.</small></label>
                <label><span>AllStar → Bridge gain (dB)</span><input name="bridgeGainOutDb[]" type="number"<?php echo $isolatedZello ? ' readonly' : ''; ?> min="-20" max="12" step="0.5" value="<?php echo asrSettingsH(asrSettingsBridgeGainValue($bridge, 'out')); ?>"><?php if(!$isolatedZello): ?><button type="button" onclick="this.parentNode.querySelector('input').value='0'">Reset to 0 dB</button><?php endif; ?></label>
				<label><span>Connection Status Name <small class="asr-field-requirement">Optional</small></span><input name="bridgeFriendlyName[]" type="text" placeholder="Same as Dashboard Name" value="<?php echo asrSettingsH($bridge['friendlyName'] ?? ''); ?>"><small>Used in connection summaries and announcements. Leave blank to reuse the dashboard name.</small></label>
			</div>
		</div>

		<div class="asr-bridge-panel-section asr-backend-choice-section" data-bridge-tab-label="Basics"<?php echo $isNewDigitalMode && $cardType === 'standard' ? '' : ' hidden'; ?>>
			<div class="asr-bridge-section-copy"><strong>How ASR manages this bridge</strong><span>Choose Display only when the bridge was installed outside ASR or is being monitored only. Choose Managed only when the ASR backend installer has provisioned and qualified its runtime.</span></div>
			<?php if($lockLifecycleShape): ?><input name="bridgeBackendMode[]" type="hidden" value="<?php echo asrSettingsH($backendMode); ?>"><?php endif; ?>
			<label><span>Backend</span><select name="bridgeBackendMode[]"<?php echo $lockLifecycleShape ? ' disabled title="Delete and save this managed bridge before changing its backend."' : ''; ?>>
				<?php echo asrSettingsSourceOption($backendMode, 'display_only', 'Display only - no backend controls'); ?>
				<?php echo asrSettingsSourceOption($backendMode, 'managed', 'Managed - use installed backend controls'); ?>
			</select><small>Display only never starts, stops, or retunes the external service. Managed enables controls only after backend checks pass.</small></label>
		</div>

		<div class="asr-bridge-panel-section asr-destination-permission-section" data-bridge-tab-label="Controls &amp; Permissions"<?php echo ($cardRole === 'net' || ($isNewDigitalMode && $backendMode === 'managed')) ? '' : ' hidden'; ?>>
			<div class="asr-bridge-section-copy"><strong>Destination permission</strong><span>ASR exposes destination controls only for reflectors or talkgroups you own, or whose owner has explicitly approved this bridge.</span></div>
			<div class="asr-bridge-fields-grid">
				<label><span>Bridge Permission</span><select name="bridgePermission[]">
					<?php echo asrSettingsSourceOption($permission, '', 'Choose confirmed permission'); ?>
					<?php echo asrSettingsSourceOption($permission, 'self_owned', 'Self-owned target'); ?>
					<?php echo asrSettingsSourceOption($permission, 'approved', 'Target owner approved'); ?>
				</select><small>Select only after the target owner has authorized the bridge.</small></label>
				<label class="asr-ysf-allow-tune-field"<?php echo $cardRole === 'net' && $mode === 'ysf' ? '' : ' hidden'; ?>><span>Dashboard Reflector Controls <small class="asr-field-requirement">Required choice</small></span><select name="bridgeAllowTune[]">
					<?php echo asrSettingsSourceOption(!empty($bridge['allowTune']) ? '1' : '0', '0', 'Disabled'); ?>
					<?php echo asrSettingsSourceOption(!empty($bridge['allowTune']) ? '1' : '0', '1', 'Enabled'); ?>
				</select><small>Enable only after the dedicated YSF Net gateway and its reflector list are installed and verified.</small></label>
				<label class="asr-digital-fixed-field asr-numeric-fixed-field"><span>Fixed Destination <small class="asr-field-requirement">Required for managed Standard</small></span><input name="bridgeFixedDestination[]" inputmode="numeric" type="text" placeholder="10200" value="<?php echo asrSettingsH($bridge['fixedDestination'] ?? ''); ?>"><small>The P25 or NXDN talkgroup/reflector designator this Standard bridge stays connected to.</small></label>
				<label class="asr-m17-field asr-digital-fixed-field"><span>Fixed M17 Reflector <small class="asr-field-requirement">Required</small></span><input name="bridgeM17Reflector[]" type="text" placeholder="M17-WIL" value="<?php echo asrSettingsH($bridge['m17Reflector'] ?? ''); ?>"><small>The published M17-XXX reflector name.</small></label>
				<label class="asr-m17-field asr-digital-fixed-field"><span>Fixed M17 Host <small class="asr-field-requirement">Required</small></span><input name="bridgeM17Host[]" type="text" placeholder="" value="<?php echo asrSettingsH($bridge['m17Host'] ?? ''); ?>"><small>Hostname or IP supplied by the reflector operator.</small></label>
				<label class="asr-m17-field asr-digital-fixed-field"><span>Fixed M17 Port <small class="asr-field-requirement">Required</small></span><input name="bridgeM17Port[]" inputmode="numeric" type="text" placeholder="17000" value="<?php echo asrSettingsH($bridge['m17Port'] ?? ''); ?>"><small>UDP port published for the reflector.</small></label>
				<label class="asr-m17-field asr-digital-fixed-field"><span>Fixed M17 Module <small class="asr-field-requirement">Required</small></span><input name="bridgeM17Module[]" type="text" maxlength="1" placeholder="A" value="<?php echo asrSettingsH($bridge['m17Module'] ?? ''); ?>"><small>One-letter room on the reflector.</small></label>
				<label class="asr-m17-field"><span>M17 Callsign <small class="asr-field-requirement">Required</small></span><input name="bridgeM17Callsign[]" type="text" placeholder="KE7WIL" maxlength="9" value="<?php echo asrSettingsH($bridge['m17Callsign'] ?? ''); ?>"><small>The callsign the M17 gateway sends to the reflector.</small></label>
				<label class="asr-approved-destinations-field"<?php echo $cardRole === 'net' && !in_array($mode, ['dmr', 'ysf'], true) ? '' : ' hidden'; ?>><span>Saved Net Defaults <small class="asr-field-requirement">Optional</small></span><textarea name="bridgeApprovedDestinations[]" rows="4" placeholder="One default destination per line"><?php echo asrSettingsH($approvedDestinationText); ?></textarea><small>These seed the initial destination; they do not restrict operator-entered targets. P25/NXDN use numbers; M17 uses REFLECTOR | HOST | PORT | MODULE for endpoint overrides.</small></label>			</div>
			<p class="asr-bridge-section-note asr-approved-destination-help">All Net Bridge modes accept operator-entered valid destinations. Saved P25/NXDN numbers are defaults, not allowlists. M17 reflector/module destinations are resolved through the validated catalog; use REFLECTOR | HOST | PORT | MODULE here only for private or local endpoint overrides. Destination permission remains the operator's responsibility.</p>
		</div>

		<div class="asr-bridge-panel-section asr-backend-readiness-section" data-bridge-tab-label="Status">
			<div class="asr-bridge-section-copy"><strong>Bridge status and ownership</strong><span>This page checks the installed bridge service, its AllStar link, and whether ASR has current client or talker data. It also explains which parts ASR is allowed to manage.</span></div>
			<div class="asr-backend-readiness" data-bridge-readiness-id="<?php echo asrSettingsH($id); ?>" data-backend-mode="<?php echo asrSettingsH($backendMode); ?>">
				<strong><?php echo $backendMode === 'display_only' ? 'Monitoring only' : 'Checking bridge services'; ?></strong>
				<span><?php echo $backendMode === 'display_only' ? 'ASR can display this bridge but will not start, stop, or retune its externally installed service.' : 'Save the bridge first. ASR will then report whether the required service and AllStar link can be verified.'; ?></span>
			</div>
			<div class="asr-bridge-ownership <?php echo $ownershipState === 'owned' ? 'is-owned' : ($ownershipState === 'unknown' ? 'is-unknown' : 'is-external'); ?>">
				<strong><?php echo $isolatedZello ? 'ASR isolated runtime' : ($ownershipState === 'owned' ? 'Managed by ASR' : ($ownershipState === 'unknown' ? 'Management state unavailable' : 'Installed outside ASR')); ?></strong>
				<span><?php echo $isolatedZello
					? 'Use Check Removal to verify the dedicated shutdown and owned-resource cleanup. Generic card deletion remains disabled.'
					: ($ownershipState === 'owned'
					? 'ASR may operate this bridge and can remove only the dedicated resources recorded in its ownership manifest.'
					: ($ownershipState === 'unknown'
						? 'ASR cannot safely determine whether it owns the runtime. Removal remains disabled until the ownership record can be checked.'
						: 'ASR can display status, but it will not start, stop, retune, or delete the external bridge service. Removing the card removes ASR metadata only.')); ?></span>
			</div>
		</div>


		<?php if(($bridge['architecture'] ?? '') === 'direct-dvswitch' && $backendMode === 'managed' && $isAsrOwned): ?>
		<div class="asr-bridge-panel-section asr-standard-dmr-edit" data-bridge-tab-label="Edit DMR"<?php echo ($cardType === 'standard' && $mode === 'dmr') ? '' : ' hidden'; ?>>			<div class="asr-bridge-section-copy"><strong>Managed direct DMR runtime</strong><span>Edit the DMR identity, talkgroup, timeslot, audio gains, or master endpoint through the same validated preview and rollback workflow used to install it.</span></div>
			<button type="button" data-edit-direct-dmr="<?php echo asrSettingsH($directDmrEditJson); ?>">Edit managed DMR runtime</button>
			<p class="asr-bridge-section-note">Leave the hotspot key or password blank to keep it when the DMR ID and ESSID are unchanged. Changing the identity requires the matching replacement key<?php echo strtolower((string)($bridge['dmrNetwork'] ?? 'tgif')) === 'tgif' ? ' and a fresh TGIF authentication check' : ''; ?>.</p>
			</div>
		<?php endif; ?>

		<div class="asr-bridge-panel-section asr-standard-dmr-tgif" data-bridge-tab-label="TGIF Account" data-dmr-network="<?php echo asrSettingsH(strtolower((string)($bridge['dmrNetwork'] ?? 'tgif'))); ?>"<?php echo ($cardType === 'standard' && $mode === 'dmr' && strtolower((string)($bridge['dmrNetwork'] ?? 'tgif')) === 'tgif') ? '' : ' hidden'; ?>>
			<?php asrSettingsRenderTgifAccount(); ?>
		</div>


		<div class="asr-bridge-panel-section asr-standard-bridge-settings" data-bridge-tab-label="Link Recovery"<?php echo $cardType === 'standard' ? '' : ' hidden'; ?>>
			<div class="asr-bridge-section-copy">
				<strong>Fixed Bridge Recovery</strong>
				<span>Optional. Keeps this Standard Bridge linked to the main AllStar node.</span>
			</div>
			<input name="bridgeFixedRecovery[]" type="hidden" value="<?php echo !empty($bridge['fixedBridgeRecovery']) && $cardType === 'standard' ? '1' : '0'; ?>">
			<label class="asr-settings-check">
				<input data-fixed-recovery-checkbox type="checkbox" value="1"<?php echo !empty($bridge['fixedBridgeRecovery']) && $cardType === 'standard' ? ' checked' : ''; ?>>
				<span>Automatically restore this fixed bridge link if it drops</span>
			</label>
			<p class="asr-bridge-section-note">ASR checks only the configured local bridge node. If Asterisk already maintains it as a native permanent link, ASR recognizes that and does not create a second recovery loop. Net Bridges are never managed here.</p>
		</div>

		<div class="asr-bridge-panel-section asr-dmr-net-settings" data-bridge-tab-label="Advanced"<?php echo $cardType === 'dmr_net' ? '' : ' hidden'; ?>>
			<?php if($cardType === 'dmr_net' && $id !== ''): ?>
			<div class="asr-dmr-security-maintenance" data-dmr-security-maintenance data-bridge-id="<?php echo asrSettingsH($id); ?>">
				<div class="asr-bridge-section-copy"><strong>DMR / TGIF Security</strong><span>Replace either TGIF credential without reinstalling the bridge. Leave the other field blank to keep its saved value.</span></div>
				<p class="asr-bridge-section-note"><strong>TGIF device DMR ID/ESSID:</strong> <code><?php echo asrSettingsH(preg_match('/^[0-9]{6,9}$/D', (string)($bridge['dmrNetworkId'] ?? '')) ? (string)$bridge['dmrNetworkId'] : 'Unavailable - reinstall the DMR Net Bridge'); ?></code>. Create the Static TG token for this exact device in TGIF Self Care; do not create a new ESSID unless another live device already uses it.</p>
				<label><span>TGIF hotspot key</span><input data-dmr-hotspot-key type="password" maxlength="128" autocomplete="new-password" placeholder="Leave blank to keep the saved key"><small>Copy the current Hotspot Security Key from TGIF Security. Saving a replacement briefly restarts only the DMR bridge.</small></label>
				<label><span>TGIF Static TG API token</span><input data-dmr-static-token type="password" maxlength="4096" autocomplete="new-password" placeholder="Paste the long TGIFSTG1 secret"><small>Paste the complete one-time secret beginning with TGIFSTG1, not the short hexadecimal Token ID. ASR stores it root-only and never displays it again.</small></label>
				<p class="asr-bridge-section-note">TGIF does not permit protected destinations such as 9, 777, 4000, 9990, or 31000 through the Static TG API. Test with an authorized ordinary talkgroup.</p>
				<button type="button" data-dmr-security-update>Save and verify DMR security</button>
				<p data-dmr-security-status role="status"></p>
			</div>
			<?php endif; ?>
			<details class="asr-progressive-details asr-advanced-details">
			<summary>Advanced Details</summary>
			<div class="asr-bridge-section-copy">
				<strong>DMR backend resources</strong>
				<span>Installer-managed paths and the generated internal link alias. MQTT secrets are never shown.</span>
			</div>
			<div class="asr-bridge-fields-grid">
				<label><span>Internal Link Alias</span><input type="text" readonly value="<?php echo asrSettingsH($bridge['linkAlias'] ?? 'Generated when saved'); ?>"><small>Generated by ASR; shown only for installer diagnostics.</small></label>
				<label><span>ABInfo Path</span><input name="bridgeAbinfoPath[]" data-expert-field type="text" readonly placeholder="/tmp/ABInfo_12345.json" value="<?php echo asrSettingsH($bridge['abinfoPath'] ?? ''); ?>"><small>Normally leave unchanged. The DMR runtime writes current state here.</small></label>
				<label><span>DVSwitch Script</span><input name="bridgeDvswitchScript[]" data-expert-field type="text" readonly placeholder="/opt/MMDVM_Bridge_DMRNet/dvswitch.sh" value="<?php echo asrSettingsH($bridge['dvswitchScript'] ?? ''); ?>"><small>Normally leave unchanged. ASR uses this installed script for destination changes.</small></label>
				<label><span>Analog Bridge Config</span><input name="bridgeAnalogConfig[]" data-expert-field type="text" readonly placeholder="/opt/Analog_Bridge_DMRNet/Analog_Bridge.ini" value="<?php echo asrSettingsH($bridge['analogConfig'] ?? ''); ?>"><small>Normally leave unchanged. This identifies the dedicated audio bridge instance.</small></label>
			</div>
			<button class="asr-expert-edit-button" type="button">Expert Edit</button>
			<p class="asr-bridge-section-note">The bridge installer must first provision and validate the dedicated AllStar node, internal ASR link identity, ABInfo path, DVSwitch script, Analog Bridge config, ports, and services. Connect changes the talkgroup for everyone using this bridge. Controls are shown only to logged-in operators with node-control permission.</p>
			</details>
		</div>

		<div class="asr-bridge-panel-section asr-ysf-net-settings" data-bridge-tab-label="Advanced"<?php echo $cardType === 'ysf_net' ? '' : ' hidden'; ?>>
			<details class="asr-progressive-details asr-advanced-details">
			<summary>Advanced Details</summary>
			<div class="asr-bridge-section-copy">
				<strong>YSF Net Controls</strong>
				<span>The dashboard accepts an exact reflector name or five-digit ID, verifies the Gateway link, and then links the dedicated AllStar node.</span>
			</div>
			<div class="asr-bridge-fields-grid">
				<label><span>YSF Gateway Config</span><input name="bridgeYsfGatewayConfig[]" data-expert-field type="text" readonly placeholder="/opt/YSFGateway_YSFNet/YSFGateway.ini" value="<?php echo asrSettingsH($bridge['ysfGatewayConfig'] ?? ''); ?>"><small>Normally leave the installer-provided configuration path unchanged.</small></label>
				<label><span>MMDVM Bridge Config</span><input name="bridgeMmdvmConfig[]" data-expert-field type="text" readonly placeholder="/opt/MMDVM_Bridge_YSFNet/MMDVM_Bridge.ini" value="<?php echo asrSettingsH($bridge['mmdvmConfig'] ?? ''); ?>"><small>Normally leave the dedicated MMDVM configuration path unchanged.</small></label>
				<label><span>YSF Gateway Service</span><input name="bridgeYsfGatewayService[]" data-expert-field type="text" readonly placeholder="ysfgateway_ysfnet.service" value="<?php echo asrSettingsH($bridge['ysfGatewayService'] ?? ''); ?>"><small>Installed system service; change only when your installer used another unit.</small></label>
				<label><span>MMDVM Bridge Service</span><input name="bridgeMmdvmService[]" data-expert-field type="text" readonly placeholder="mmdvm_bridge_ysfnet.service" value="<?php echo asrSettingsH($bridge['mmdvmService'] ?? ''); ?>"><small>Installed system service; normally leave unchanged.</small></label>
				<label><span>Analog Bridge Service</span><input name="bridgeAnalogBridgeService[]" data-expert-field type="text" readonly placeholder="analog_bridge_ysfnet.service" value="<?php echo asrSettingsH($bridge['analogBridgeService'] ?? ''); ?>"><small>Installed audio service; normally leave unchanged.</small></label>
				<label><span>Emulator Service</span><input name="bridgeEmulatorService[]" data-expert-field type="text" readonly placeholder="md380-emu-ysfnet.service" value="<?php echo asrSettingsH($bridge['emulatorService'] ?? ''); ?>"><small>Installed codec service; normally leave unchanged.</small></label>
				<label><span>YSF Hosts Path</span><input name="bridgeYsfHostsPath[]" data-expert-field type="text" readonly placeholder="/var/lib/mmdvm/YSFHosts.txt" value="<?php echo asrSettingsH($bridge['ysfHostsPath'] ?? ''); ?>"><small>Reflector catalog used by this dedicated gateway.</small></label>
				<label class="asr-ysf-custom-reflectors"><span>Custom Reflectors <small class="asr-field-requirement">Optional</small></span><textarea name="bridgeYsfCustomReflectors[]" rows="4" placeholder="US-CUSTOM-TEST | 12345 | ysf.example.net | 42000 | My YSF Reflector"><?php echo asrSettingsH(asrSettingsCustomYsfReflectorsText($bridge['ysfCustomReflectors'] ?? [])); ?></textarea><small>Add only a reflector missing from the imported list, using NAME | ID | HOST | PORT | DESCRIPTION.</small></label>
			</div>
			<button class="asr-expert-edit-button" type="button">Expert Edit</button>
			<div class="asr-ysf-catalog-import">
				<strong>YSF Reflector List</strong>
				<?php if(($ysfCatalog['state'] ?? '') === 'valid'): ?>
					<p><?php echo (int)($ysfCatalog['count'] ?? 0); ?> valid reflectors · List date <?php echo asrSettingsH((string)($ysfCatalog['importedAt'] ?? 'unknown')); ?></p>
				<?php elseif(($ysfCatalog['state'] ?? '') === 'no_valid_list'): ?>
					<p>No valid YSF reflector list is installed. Dashboard YSF destination controls remain unavailable until a valid list is imported.</p>
				<?php else: ?>
					<p>YSF reflector-list status is unavailable. Save and apply this bridge configuration before importing a list.</p>
				<?php endif; ?>
				<?php if($id !== ''): ?>
					<label><span>Import YSFHosts.txt</span><input name="ysfHostsUpload_<?php echo asrSettingsH($id); ?>" type="file" accept=".txt,text/plain"></label>
					<button type="submit" name="ysfImportBridgeId" value="<?php echo asrSettingsH($id); ?>">Import reflector list</button>
				<?php else: ?>
					<p>Save this bridge card before importing its reflector list.</p>
				<?php endif; ?>
			</div>
			<p class="asr-bridge-section-note">Download <strong>YSF Plain Text</strong> from <a href="https://hostfiles.refcheck.radio/" target="_blank" rel="noopener noreferrer">RefCheck</a>, then import the downloaded YSFHosts.txt file here. Importing the reflector list does not save other unsaved Settings changes. ASR validates it before replacing the prior list. Re-import after RefCheck adds a reflector that your current list does not contain. Enter one custom reflector per line as NAME | 5-DIGIT ID | HOSTNAME OR IP | PORT | OPTIONAL DESCRIPTION. Custom entries are merged into a separate root-owned effective catalog. Enable controls only after the dedicated bridge stack is verified. The fixed/home YSF Bridge must remain a separate Standard Bridge.</p>
			</details>
		</div>

		<div class="asr-bridge-panel-section asr-next-digital-settings" data-bridge-tab-label="Advanced"<?php echo $isNewDigitalMode ? '' : ' hidden'; ?>>
			<details class="asr-progressive-details asr-advanced-details">
			<summary>Advanced Details</summary>
			<div class="asr-bridge-section-copy"><strong>Installer-generated backend resources</strong><span>These values are derived from the mode and internal instance. They are read-only and never include MQTT credentials.</span></div>
			<div class="asr-bridge-fields-grid">
				<label class="asr-digital-instance-field"><span>Gateway Instance</span><input name="bridgeInstance[]" type="text" readonly value="<?php echo asrSettingsH($bridge['instance'] ?? ''); ?>"><small>Generated internal name for this dedicated gateway.</small></label>
				<label class="asr-digital-instance-field"><span>Gateway Config</span><input name="bridgeGatewayConfig[]" type="text" readonly value="<?php echo asrSettingsH($bridge['gatewayConfig'] ?? ''); ?>"><small>Generated configuration path; read-only.</small></label>
				<label class="asr-digital-instance-field"><span>Gateway Service</span><input name="bridgeGatewayService[]" type="text" readonly value="<?php echo asrSettingsH($bridge['gatewayService'] ?? ''); ?>"><small>System service checked by Status; read-only.</small></label>
				<label class="asr-digital-instance-field"><span>MMDVM Service</span><input name="bridgeDigitalMmdvmService[]" type="text" readonly value="<?php echo asrSettingsH($bridge['mmdvmService'] ?? ''); ?>"><small>Dedicated network bridge service; read-only.</small></label>
				<label class="asr-digital-instance-field"><span>Analog Bridge Service</span><input name="bridgeDigitalAnalogService[]" type="text" readonly value="<?php echo asrSettingsH($bridge['analogBridgeService'] ?? ''); ?>"><small>Dedicated AllStar audio service; read-only.</small></label>
				<label class="asr-digital-instance-field asr-nxdn-emulator-field"><span>Emulator Service (NXDN only)</span><input name="bridgeDigitalEmulatorService[]" type="text" readonly value="<?php echo asrSettingsH($bridge['emulatorService'] ?? ''); ?>"><small>Codec service required by this NXDN runtime; read-only.</small></label>
				<label class="asr-digital-instance-field"><span>Local MQTT Topic Name</span><input name="bridgeMqttName[]" type="text" readonly value="<?php echo asrSettingsH($bridge['mqttName'] ?? ''); ?>"><small>Generated local status topic; credentials remain hidden.</small></label>
				<label class="asr-digital-instance-field"><span>MMDVM Activity MQTT Topic Name</span><input name="bridgeMmdvmMqttName[]" type="text" readonly value="<?php echo asrSettingsH($bridge['mmdvmMqttName'] ?? ''); ?>"><small>Generated activity topic used for talker state.</small></label>
				<label class="asr-m17-field"><span>M17 UDP Port</span><input name="bridgeM17BindPort[]" inputmode="numeric" type="text" readonly value="<?php echo asrSettingsH($bridge['m17BindPort'] ?? ''); ?>"><small>Installer-assigned local port; normally leave unchanged.</small></label>
				<label class="asr-m17-field"><span>USRP Receive Port</span><input name="bridgeM17UsrpRxPort[]" inputmode="numeric" type="text" readonly value="<?php echo asrSettingsH($bridge['m17UsrpRxPort'] ?? ''); ?>"><small>Installer-assigned incoming audio port; read-only.</small></label>
				<label class="asr-m17-field"><span>USRP Transmit Port</span><input name="bridgeM17UsrpTxPort[]" inputmode="numeric" type="text" readonly value="<?php echo asrSettingsH($bridge['m17UsrpTxPort'] ?? ''); ?>"><small>Installer-assigned outgoing audio port; read-only.</small></label>
			</div>
			<p class="asr-bridge-section-note asr-m17-field"><strong>M17 live audio: <?php echo !empty($bridge['m17AudioQualified']) ? 'Verified' : 'Pending'; ?></strong>. This result is read-only. Managed startup verifies the software and Codec2 path; live keyed two-way audio qualification remains separate.</p>
			<p class="asr-bridge-section-note">Authenticated MQTT credentials and ACLs are checked by the backend helper but are never displayed or stored in Settings.</p>
			</details>
		</div>

		<div class="asr-bridge-panel-section asr-connected-client-settings" data-bridge-tab-label="<?php echo asrSettingsH($clientTabLabel); ?>"<?php echo $cardRole === 'standard' && $mode !== 'dmr' ? '' : ' hidden'; ?>>
			<details class="asr-progressive-details asr-connected-client-details">
			<summary><?php echo $mode === 'zello' ? 'Recent Zello Talker Source' : 'Client Data Source'; ?></summary>
			<div class="asr-bridge-section-copy">
				<strong><?php echo $mode === 'zello' ? 'Recent or active Zello talkers' : $modeLabel . ' client data'; ?></strong>
				<span><?php echo $mode === 'zello'
					? 'This is not a list of signed-in Zello users. Auto-detect reports the identity currently transmitting, or recent talker data when the installed bridge exposes it. ASR does not kick or disconnect Zello accounts.'
					: 'Auto-detect reads the installed reflector runtime for current links or clients. Choose a custom source only when your bridge exposes compatible current JSON data elsewhere.'; ?></span>
			</div>
			<div class="asr-bridge-client-source">
				<label><span>Client/Talker Source</span><select name="bridgeClientSource[]">
					<?php echo asrSettingsSourceOption($source, 'auto', 'Auto-detect'); ?>
					<?php echo asrSettingsSourceOption($source, 'local_json', 'Custom local JSON / file'); ?>
					<?php echo asrSettingsSourceOption($source, 'http_api', 'Custom HTTP API'); ?>
				</select><small>Auto-detect is correct for supported local bridge runtimes.</small></label>
				<label class="asr-custom-client-source-field"<?php echo in_array($source, ['local_json', 'http_api'], true) ? '' : ' hidden'; ?>><span>URL / Path <small class="asr-field-requirement">Required for Custom</small></span><input name="bridgeClientUrl[]" type="text" placeholder="<?php echo asrSettingsH(dirname(asrSettingsUploadDir()) . '/connected-clients.json'); ?>" value="<?php echo asrSettingsH($bridge['clientUrl'] ?? ''); ?>"><small>A readable local JSON file or HTTPS endpoint that returns current records.</small></label>
				<label class="asr-custom-client-source-field asr-http-client-source-field"<?php echo $source === 'http_api' ? '' : ' hidden'; ?>><span>Username <small class="asr-field-requirement">Optional</small></span><input name="bridgeClientUsername[]" type="text" autocomplete="username" value="<?php echo asrSettingsH($bridge['clientUsername'] ?? ''); ?>"><small>Use only when the custom HTTP endpoint requires Basic authentication.</small></label>
				<label class="asr-custom-client-source-field asr-http-client-source-field"<?php echo $source === 'http_api' ? '' : ' hidden'; ?>><span>Password / Token <small class="asr-field-requirement">Optional</small></span><input name="bridgeClientPassword[]" type="password" autocomplete="new-password" placeholder="<?php echo asrSettingsH($passwordPlaceholder); ?>"><small>Leave blank to keep the saved secret. ASR never displays it again.</small></label>
			</div>
			<p class="asr-bridge-section-note">Custom sources must return current JSON data. ASR checks the path or URL, data shape, freshness, and availability before showing it as current. Most installations should leave Auto-detect selected.</p>
			</details>
		</div>

		<div class="asr-bridge-panel-section asr-bridge-advanced-section" data-bridge-tab-label="Advanced">
			<details class="asr-progressive-details asr-advanced-details">
				<summary><span class="asr-disclosure-chevron">&gt;</span> Technical bridge identity</summary>
				<div class="asr-bridge-section-copy"><strong>Internal bridge details</strong><span>These identifiers help diagnostics and installers match this card to its backend. They do not change radio behavior.</span></div>
				<dl class="asr-bridge-technical-identity"><dt>Bridge ID</dt><dd><code><?php echo asrSettingsH($id !== '' ? $id : 'assigned when saved'); ?></code></dd><dt>Digital mode</dt><dd><?php echo asrSettingsH(strtoupper($mode)); ?></dd><?php if($cardType === 'dmr_net'): ?><dt>TGIF DMR ID/ESSID</dt><dd><code><?php echo asrSettingsH((string)($bridge['dmrNetworkId'] ?? 'unavailable')); ?></code></dd><?php endif; ?><dt>Configuration ownership</dt><dd><?php echo asrSettingsH($ownershipState === 'owned' ? 'ASR managed' : ($ownershipState === 'unknown' ? 'Unable to determine' : 'External or display only')); ?></dd></dl>
			</details>
			<label><span>Client/Talker Heading <small class="asr-field-requirement">Optional</small></span><input name="bridgeDetailTitle[]" type="text" placeholder="Use the mode-specific default" value="<?php echo asrSettingsH($bridge['detailTitle'] ?? ''); ?>"><small>Advanced display-only override for the dashboard heading. It does not change what data the bridge supplies.</small></label>
		</div>
		</div>
	</div>
<?php
}

function asrSettingsUnifiedNetBridgePanel($bridges, $activeMode, $bridgePasswords = [], $ysfCatalogStatuses = [], $lifecycle = [], $activeNetwork = '') {
	$byMode = [];
	$modeLabels = ['dmr'=>'DMR','ysf'=>'YSF','p25'=>'P25','nxdn'=>'NXDN','m17'=>'M17'];
	$rowsByMode = [];
	foreach((array)$bridges as $bridge) {
		if(!is_array($bridge)) continue;
		$byMode[asrSettingsBridgeMode($bridge)] = $bridge;
		$rowsByMode[asrSettingsBridgeMode($bridge)][] = $bridge;
	}
	$installedLabels = array_values(array_intersect_key($modeLabels, $byMode));
?>
	<div class="asr-unified-net-bridge-settings asr-bridge-order-item">
		<?php
			$netProblems = [];
			foreach((array)$bridges as $netCheck) {
				if(!is_array($netCheck)) continue;
				$why = $activeMode !== 'dmr'
					? 'Select DMR as the Net Bridge mode before removing it. Nothing was changed.'
					: asrSettingsNetRemovalProblem($bridges, $bridges, $netCheck, is_array($lifecycle['bridges'] ?? null) ? $lifecycle['bridges'] : []);
				if($why !== '') $netProblems[] = $why;
			}
			$netRemoveReason = $netProblems ? $netProblems[0] : '';
			?>
		<div class="asr-unified-net-bridge-header"><span><strong class="asr-bridge-panel-name">Net Bridge</strong><span>Shared node 1999 · <?php echo asrSettingsH(implode(' · ', $installedLabels)); ?><?php echo isset($byMode[$activeMode]) ? ' · Active: ' . asrSettingsH(strtoupper($activeMode)) : ''; ?></span></span><?php asrSettingsBridgeOrderControls(false, false, $netRemoveReason); ?>
		</div>
		<div class="asr-net-remove-actions" style="margin:8px 0"><button type="button" class="asr-net-remove-all asr-bridge-delete-style"<?php echo $netRemoveReason !== '' ? ' disabled title="' . asrSettingsH($netRemoveReason) . '"' : ''; ?>>Remove Net Bridge</button></div>
		<?php if($netRemoveReason !== ''): ?><p class="asr-settings-inline-note asr-bridge-removal-reason">Remove Net Bridge is unavailable: <?php echo asrSettingsH($netRemoveReason); ?></p><?php endif; ?>
		<p class="asr-settings-inline-note">One private transport is shared by the installed modes. Only the selected dashboard mode runs; each installed mode keeps its own destination.</p>
		<div class="asr-net-bridge-reset" data-net-bridge-reset>
			<button type="button" data-net-bridge-reset-button>Reset Net Bridge runtime</button>
			<span data-net-bridge-reset-status role="status">Disconnects the current digital session, restarts only the Net Bridge services, and restores node 1999. Saved modes, credentials, and other bridges are preserved.</span>
		</div>
		<?php foreach($modeLabels as $mode => $label): if(empty($rowsByMode[$mode])) continue; ?>
		<?php foreach($rowsByMode[$mode] as $netRow): $netTitle = count($rowsByMode[$mode]) > 1 ? trim((string)($netRow['title'] ?? '')) : ''; ?>
		<?php $rowWhy = $activeMode !== 'dmr' ? 'Select DMR as the Net Bridge mode before removing it. Nothing was changed.' : asrSettingsNetRemovalProblem($bridges, $bridges, $netRow, is_array($lifecycle['bridges'] ?? null) ? $lifecycle['bridges'] : []); if($rowWhy === '' && $activeMode === 'dmr') $rowWhy = asrSettingsNetActiveRemovalProblem($bridges, $bridges, $netRow, $activeNetwork); ?>
		<details class="asr-net-mode-settings"><summary><span><?php echo $netTitle !== '' ? asrSettingsH($netTitle) : $label . ' configuration'; ?></span> <button type="button" class="asr-net-row-remove asr-bridge-delete-style"<?php echo $rowWhy !== '' ? ' disabled title="' . asrSettingsH($rowWhy) . '"' : ''; ?>>Remove</button><?php if($rowWhy !== ''): ?> <small class="asr-net-row-remove-reason"><?php echo asrSettingsH(asrSettingsNetRemovalShort($rowWhy)); ?></small><?php endif; ?></summary>
			<?php asrSettingsBridgePanel($netRow, $bridgePasswords, $ysfCatalogStatuses, $lifecycle, true,
                $activeMode === 'dmr' && $rowWhy === ''); ?>
		</details>
		<?php endforeach; ?>
		<?php endforeach; ?>
	</div>
<?php
}
function asrSettingsM17SetupPayload(&$error) {
	$error = '';
	$payload = [
		'bridgeId' => asrSettingsCleanBridgeId($_POST['setupBridgeId'] ?? ''),
		'bridgePath' => strtolower(asrSettingsCleanText($_POST['setupBridgePath'] ?? 'standard', 12)),
		'title' => asrSettingsCleanText($_POST['setupTitle'] ?? '', 80),
		'bridgeNode' => trim((string)($_POST['setupBridgeNode'] ?? '')),
		'bridgeRole' => strtolower(asrSettingsCleanText($_POST['setupBridgeRole'] ?? 'standard', 12)),
		'callsign' => strtoupper(asrSettingsCleanText($_POST['setupCallsign'] ?? '', 9)),
		'reflector' => strtoupper(asrSettingsCleanText($_POST['setupReflector'] ?? '', 7)),
		'host' => asrSettingsCleanText($_POST['setupHost'] ?? '', 253),
		'port' => (int)($_POST['setupPort'] ?? 0),
		'module' => strtoupper(asrSettingsCleanText($_POST['setupModule'] ?? '', 1)),
	];
    [$gainIn, $gainOut] = asrSettingsSavedBridgeGains($payload['bridgeId']);
    $payload['digitalToAslGainDb'] = $gainIn;
    $payload['aslToDigitalGainDb'] = $gainOut;
	if(!in_array($payload['bridgeRole'], ['standard', 'net'], true)) $error = 'Select Standard Bridge or Net Bridge.';
	elseif($payload['bridgeId'] === '') $error = 'Bridge ID must begin with a letter and use only lowercase letters, numbers, _ or -.';
	elseif($payload['title'] === '') $error = 'Bridge title is required.';
	elseif(!preg_match('/^[A-Z0-9][A-Z0-9.\/-]{2,8}$/D', $payload['callsign']) || !preg_match('/[A-Z]/', $payload['callsign']) || !preg_match('/[0-9]/', $payload['callsign'])) $error = 'Enter a valid M17 callsign.';
	elseif(!preg_match('/^M17-[A-Z0-9]{3}$/D', $payload['reflector'])) $error = 'Reflector must use the M17-XXX format.';
	elseif($payload['host'] === '' || preg_match('/\s/', $payload['host'])) $error = 'Enter a valid M17 reflector hostname or address.';
	elseif($payload['port'] < 1 || $payload['port'] > 65535) $error = 'M17 reflector port must be 1-65535.';
	elseif(!preg_match('/^[A-Z]$/D', $payload['module'])) $error = 'M17 module must be A-Z.';
	$planDigest = strtolower(asrSettingsCleanText($_POST['setupPlanDigest'] ?? '', 64));
	if($planDigest !== '') {
		if(!preg_match('/^[a-f0-9]{64}$/D', $planDigest)) $error = 'The M17 installation preview is invalid; preview again.';
		else $payload['planDigest'] = $planDigest;
	}
	return $payload;
}

// USB AMBE sticks a D-Star bridge can use: stable /dev/serial/by-id names.
function asrSettingsAmbeSticks() {
	static $cached = null;
	if(is_array($cached)) return $cached;
	$sticks = [];
	$directory = '/dev/serial/by-id';
	$names = [];
	if(@filetype('/run/allscan-reimagined-host/bridge-setup.sock') === 'socket') {
		// Docker: the stick is plugged into the host, where the bridge runs.
		$listError = '';
		$listed = asrSettingsRunBridgeSetup('ambe-sticks', new stdClass(), $listError);
		foreach((is_array($listed) && is_array($listed['sticks'] ?? null)) ? $listed['sticks'] : [] as $path) {
			if(is_string($path) && strpos($path, $directory . '/') === 0) $names[] = substr($path, strlen($directory) + 1);
		}
	} else {
		$names = @scandir($directory);
		if(!is_array($names)) $names = [];
	}
	foreach($names as $name) {
		if(!preg_match('/^[A-Za-z0-9_.:+-]{1,200}$/D', $name)) continue;
		$sticks[] = $directory . '/' . $name;
	}
	$cached = $sticks;
	return $sticks;
}

function asrSettingsDStarSetupPayload(&$error) {
	$error = '';
	$payload = [
		'bridgeId' => asrSettingsCleanBridgeId($_POST['setupBridgeId'] ?? ''),
		'title' => asrSettingsCleanText($_POST['setupTitle'] ?? '', 80),
		'bridgeNode' => trim((string)($_POST['setupBridgeNode'] ?? '')),
		'callsign' => strtoupper(asrSettingsCleanText($_POST['setupCallsign'] ?? '', 10)),
		'module' => strtoupper(asrSettingsCleanText($_POST['setupDstarModule'] ?? 'B', 1)),
		'reflector' => strtoupper(asrSettingsCleanText($_POST['setupReflector'] ?? '', 9)),
		'reflectorModule' => strtoupper(asrSettingsCleanText($_POST['setupModule'] ?? '', 1)),
		'host' => asrSettingsCleanText($_POST['setupHost'] ?? '', 253),
		'ambeDevice' => asrSettingsCleanText($_POST['setupAmbeDevice'] ?? '', 230),
		'ambeSpeed' => asrSettingsCleanText($_POST['setupAmbeSpeed'] ?? 'auto', 6),
	];
	[$gainIn, $gainOut] = asrSettingsSavedBridgeGains($payload['bridgeId']);
	$payload['digitalToAslGainDb'] = $gainIn;
	$payload['aslToDigitalGainDb'] = $gainOut;
	if($payload['bridgeNode'] === '') unset($payload['bridgeNode']);
	if($payload['bridgeId'] === '') $error = 'Bridge ID must begin with a letter and use only lowercase letters, numbers, _ or -.';
	elseif($payload['title'] === '') $error = 'Bridge title is required.';
	elseif(!preg_match('/^[A-Z0-9]{3,7}$/D', $payload['callsign']) || !preg_match('/[A-Z]/', $payload['callsign']) || !preg_match('/[0-9]/', $payload['callsign'])) $error = 'Set your station callsign (3 to 7 letters and digits) in Settings first.';
	elseif(!preg_match('/^(XRF|XLX|DCS|REF)[0-9A-Z]{3}$/D', $payload['reflector'])) $error = 'Enter a D-Star reflector such as XLX307, XRF757, DCS006 or REF030.';
	elseif(!preg_match('/^[A-Z]$/D', $payload['reflectorModule'])) $error = 'Enter the reflector module as one letter, such as C.';
	elseif(!preg_match('/^[A-FH-Z]$/D', $payload['module'])) $error = 'The bridge module must be one letter other than G.';
	elseif($payload['host'] === '' || preg_match('/\s/', $payload['host'])) $error = "Enter the reflector's address (host name or IP).";
	elseif(!in_array($payload['ambeDevice'], asrSettingsAmbeSticks(), true)) $error = 'Plug in the USB AMBE stick and pick it from the list.';
	elseif(!in_array($payload['ambeSpeed'], ['auto', '460800', '230400'], true)) $error = 'Choose the AMBE stick speed.';
	$planDigest = strtolower(asrSettingsCleanText($_POST['setupPlanDigest'] ?? '', 64));
	if($planDigest !== '') {
		if(!preg_match('/^[a-f0-9]{64}$/D', $planDigest)) $error = 'The installation preview is invalid; preview again.';
		else $payload['planDigest'] = $planDigest;
	}
	return $payload;
}

function asrSettingsDigitalSetupPayload($mode, &$error) {
	$error = '';
	if(!in_array($mode, ['p25', 'nxdn', 'ysf'], true)) { $error = 'Unsupported digital bridge type.'; return []; }
	$payload = [
		'bridgeId' => asrSettingsCleanBridgeId($_POST['setupBridgeId'] ?? ''),
		'title' => asrSettingsCleanText($_POST['setupTitle'] ?? '', 80),
		'bridgeNode' => trim((string)($_POST['setupBridgeNode'] ?? '')),
		'bridgeRole' => strtolower(asrSettingsCleanText($_POST['setupBridgeRole'] ?? 'standard', 12)),
		'callsign' => strtoupper(asrSettingsCleanText($_POST['setupCallsign'] ?? '', 10)),
		'digitalId' => (int)($_POST['setupDigitalId'] ?? 0),
		'destination' => (int)($_POST['setupDestination'] ?? 0),
		'host' => asrSettingsCleanText($_POST['setupHost'] ?? '', 253),
		'port' => (int)($_POST['setupPort'] ?? 0),
	];
    [$gainIn, $gainOut] = asrSettingsSavedBridgeGains($payload['bridgeId']);
    $payload['digitalToAslGainDb'] = $gainIn;
    $payload['aslToDigitalGainDb'] = $gainOut;
	if(!in_array($payload['bridgeRole'], ['standard', 'net'], true)) $error = 'Select Standard Bridge or Net Bridge.';
	elseif($payload['bridgeId'] === '') $error = 'Bridge ID must begin with a letter and use only lowercase letters, numbers, _ or -.';
	elseif($payload['title'] === '') $error = 'Bridge title is required.';
	elseif($payload['callsign'] !== 'SCRATCH' && (!preg_match('/^[A-Z0-9]{3,10}$/D', $payload['callsign']) || !preg_match('/[A-Z]/', $payload['callsign']) || !preg_match('/[0-9]/', $payload['callsign']))) $error = 'Enter a valid station callsign.';
	elseif($payload['digitalId'] < 1 || $payload['digitalId'] > 9999999) $error = 'Enter a valid 1-7 digit digital ID.';
	elseif($payload['destination'] < 11 || $payload['destination'] > 65534) $error = 'Enter a supported destination.';
	elseif($mode === 'ysf' && $payload['destination'] < 10000) $error = 'YSF destination must have five digits.';
	elseif($payload['host'] === '' || preg_match('/\s/', $payload['host'])) $error = 'Enter a valid reflector hostname or address.';
	elseif($payload['port'] < 1 || $payload['port'] > 65535) $error = 'Reflector port must be 1-65535.';
	$planDigest = strtolower(asrSettingsCleanText($_POST['setupPlanDigest'] ?? '', 64));
	if($planDigest !== '') {
		if(!preg_match('/^[a-f0-9]{64}$/D', $planDigest)) $error = 'The installation preview is invalid; preview again.';
		else $payload['planDigest'] = $planDigest;
	}
	return $payload;
}


function asrSettingsSavedDmrGains($bridgeId) {
    foreach((array)(asrSettingsReadConfig()['bridges'] ?? []) as $bridge) {
        if(!is_array($bridge) || ($bridge['id'] ?? '') !== $bridgeId) continue;
        return [asrSettingsBridgeGainValue($bridge, 'in'), asrSettingsBridgeGainValue($bridge, 'out')];
    }
    return [0.0, 0.0];
}

function asrSettingsIsSupportedBridge($bridge) {
	return is_array($bridge) && in_array(strtolower((string)($bridge['mode'] ?? asrSettingsBridgeMode($bridge))), asrSettingsSupportedBridgeModes(), true);
}

function asrSettingsDmrSetupPayload($requireSecret, &$error) {
	$error = '';
	$authMode = strtolower(asrSettingsCleanText($_POST['setupTgifAuthMode'] ?? 'legacy', 12));
	$hotspotEssid = trim((string)($_POST['setupTgifEssid'] ?? ''));
	$stationCallsign = (string) (asrSettingsReadConfig()['callsign'] ?? '');
	if($stationCallsign === 'SCRATCH')
		$stationCallsign = (string) ($_POST['setupCallsign'] ?? '');
	$payload = [
		'bridgeId' => asrSettingsCleanBridgeId($_POST['setupBridgeId'] ?? ''),
		'bridgePath' => strtolower(asrSettingsCleanText($_POST['setupBridgePath'] ?? 'standard', 12)),
		'title' => asrSettingsCleanText($_POST['setupTitle'] ?? '', 80),
		'bridgeNode' => trim((string)($_POST['setupBridgeNode'] ?? '')),
		'bridgeRole' => strtolower(asrSettingsCleanText($_POST['setupBridgeRole'] ?? 'standard', 12)),
		'callsign' => strtoupper(asrSettingsCleanText($stationCallsign ?: ($_POST['setupCallsign'] ?? ''), 10)),
		'digitalId' => (int)($_POST['setupDigitalId'] ?? 0),
		'destination' => (int)($_POST['setupDestination'] ?? 0),
		'network' => strtolower(asrSettingsCleanText($_POST['setupDmrNetwork'] ?? 'tgif', 24)),
		'host' => asrSettingsCleanText($_POST['setupHost'] ?? 'tgif.network', 253),
		'port' => (int)($_POST['setupPort'] ?? 62031),
		'timeslot' => (int)($_POST['setupDmrTimeslot'] ?? 2),
		'colorCode' => 1, // fixed: color code only matters on RF, not on a network bridge
		'dmrToAslGainDb' => (float)($_POST['setupDmrToAslGainDb'] ?? asrSettingsSavedDmrGains(asrSettingsCleanBridgeId($_POST['setupBridgeId'] ?? ''))[0]),
		'aslToDmrGainDb' => (float)($_POST['setupAslToDmrGainDb'] ?? asrSettingsSavedDmrGains(asrSettingsCleanBridgeId($_POST['setupBridgeId'] ?? ''))[1]),
		'authMode' => $authMode,
		'hotspotEssid' => $hotspotEssid,
		'networkUsername' => asrSettingsCleanText($_POST['setupDmrUsername'] ?? '', 80),
	];
	// #123: each DMR bridge names its network. Blank host on TGIF keeps the
	// TGIF master; other networks must name their own master.
	$dmrNetwork = $payload['network'] !== '' ? $payload['network'] : 'tgif';
	$payload['network'] = $dmrNetwork;
	$onTgif = $dmrNetwork === 'tgif';
	if($onTgif && $payload['host'] === '') $payload['host'] = 'tgif.network';
	$dmrOptions = trim((string)($_POST['setupDmrOptions'] ?? ''));
	// VKDMR has one server: fill in its address and port, and the DMR+/VKDMR options, when the form sent none (Standard or Net).
	if($dmrNetwork === 'vkdmr' && ($payload['host'] === '' || $payload['host'] === 'tgif.network')) { $payload['host'] = 'hot.vkdmr.com'; $payload['port'] = 55555; }
	if($dmrOptions === '' && in_array($dmrNetwork, ['dmrplus', 'vkdmr'], true)) $dmrOptions = 'StartRef=4000;RelinkTime=15;UserLink=1;';
	if($dmrOptions !== '') $payload['dmrOptions'] = substr($dmrOptions, 0, 300);
	$password = (string)($_POST['setupTgifPassword'] ?? '');
	$managedEdit = false;
	if(($_POST['setupManagedEdit'] ?? '') === '1') foreach((array)(asrSettingsReadConfig()['bridges'] ?? []) as $candidate) if(is_array($candidate) && ($candidate['id'] ?? '') === $payload['bridgeId'] && ($candidate['architecture'] ?? '') === 'direct-dvswitch') { $managedEdit = true; break; }
	if($requireSecret && ($authMode === 'secured' || !$onTgif) && $password !== '') $payload['tgifPassword'] = $password;
	if($error === '' && !$managedEdit && $payload['bridgeId'] !== '') foreach((array)(asrSettingsReadConfig()['bridges'] ?? []) as $candidate) if(is_array($candidate) && ($candidate['id'] ?? '') === $payload['bridgeId']) { $error = 'That network is already on your Net Bridge. Use Edit DMR on its card to change it.'; break; }
	if($error !== '') { /* protocol validation already supplied an actionable error */ }
	elseif($payload['bridgePath'] !== 'standard') $error = 'Unsupported bridge path; select Standard Bridge or Net Bridge.';
	elseif(!in_array($payload['bridgeRole'], ['standard', 'net'], true)) $error = 'Select Standard Bridge or Net Bridge.';
	elseif($payload['bridgeId'] === '') $error = 'Bridge ID must begin with a letter and use only lowercase letters, numbers, _ or -.';
	elseif($payload['title'] === '') $error = 'Bridge title is required.';
	elseif($onTgif && !in_array($authMode, ['legacy', 'secured'], true)) $error = 'Select a valid TGIF DMR connection method.';
	elseif(!preg_match('/^[a-z][a-z0-9_-]{1,23}$/D', $dmrNetwork)) $error = 'Select a valid DMR network.';
	elseif($dmrOptions !== '' && (strlen($dmrOptions) > 300 || !preg_match('/^[A-Za-z][A-Za-z0-9_]{0,23}=[A-Za-z0-9_.,:#*+-]{0,64}(;[A-Za-z][A-Za-z0-9_]{0,23}=[A-Za-z0-9_.,:#*+-]{0,64}){0,15};?$/D', $dmrOptions))) $error = 'DMR network options must be KEY=VALUE pairs separated by semicolons.';
	elseif($payload['callsign'] === '') $error = 'The node callsign is not configured.';
	elseif($payload['digitalId'] < 1 || $payload['digitalId'] > 9999999) $error = 'Enter a valid 1-7 digit DMR ID.';
	elseif($hotspotEssid !== '' && (!ctype_digit($hotspotEssid) || (int)$hotspotEssid < 1 || (int)$hotspotEssid > 99)) $error = 'Enter a TGIF hotspot ESSID from 1 to 99.';
	elseif($payload['digitalId'] <= 999999 && $hotspotEssid !== '') $error = 'Six-digit repeater DMR IDs must not use a TGIF hotspot ESSID.';
	elseif(!($payload['bridgeRole'] === 'net' && $payload['destination'] === 0) && ($payload['destination'] < 1 || $payload['destination'] > 16777215 || $payload['destination'] === 4000)) $error = 'Enter a valid DMR talkgroup other than 4000.';
	elseif($payload['bridgePath'] === 'standard' && ($payload['host'] === '' || preg_match('/\s/', $payload['host']))) $error = $onTgif ? 'Enter a valid TGIF master hostname.' : 'Enter the DMR network master hostname.';
	elseif($payload['bridgePath'] === 'standard' && ($payload['port'] < 1 || $payload['port'] > 65535)) $error = 'Enter a valid DMR master port.';
	elseif($payload['bridgePath'] === 'standard' && !in_array($payload['timeslot'], [1,2], true)) $error = 'DMR timeslot must be 1 or 2.';
	elseif($payload['bridgePath'] === 'standard' && (!is_finite($payload['dmrToAslGainDb']) || $payload['dmrToAslGainDb'] < -20 || $payload['dmrToAslGainDb'] > 12 || !is_finite($payload['aslToDmrGainDb']) || $payload['aslToDmrGainDb'] < -20 || $payload['aslToDmrGainDb'] > 12)) $error = 'DMR audio gains must be between -20 and +12 dB.';
	elseif($requireSecret && $onTgif && $authMode === 'secured' && ((!$managedEdit && $password === '') || strlen($password) > 128 || preg_match('/[\x00-\x1F\x7F]/', $password))) $error = 'Enter a valid TGIF hotspot key (1-128 characters; control characters are not allowed).';
	elseif($requireSecret && !$onTgif && (strlen($password) > 128 || preg_match('/[\x00-\x1F\x7F]/', $password))) $error = 'Enter a valid DMR network password (up to 128 characters; control characters are not allowed).';
	$planDigest = strtolower(asrSettingsCleanText($_POST['setupPlanDigest'] ?? '', 64));
	if($planDigest !== '') {
		if(!preg_match('/^[a-f0-9]{64}$/D', $planDigest)) $error = 'The DMR installation preview is invalid; preview again.';
		else $payload['planDigest'] = $planDigest;
	}
	return $payload;
}


function asrSettingsSavedBridgeGains($bridgeId) {
    $config = asrSettingsReadConfig();
    foreach((array)($config['bridges'] ?? []) as $bridge) {
        if(!is_array($bridge) || ($bridge['id'] ?? '') !== $bridgeId) continue;
        return [asrSettingsBridgeGainValue($bridge, 'in'), asrSettingsBridgeGainValue($bridge, 'out')];
    }
    return [0.0, 0.0];
}

// Treat pasted vendor commands as credential input, never executable shell.
function asrSettingsBeaconLinkKey($input, &$error) {
    $error = '';
    if(!is_string($input) || strlen($input) > 512) {
        $error = 'Enter your Beacon link key or the official QSO One install command.';
        return '';
    }
    $input = trim($input, " \t");
    if($input === '') return '';
    $keyPattern = 'QL1-[0-9]{3,10}-[A-Za-z0-9_-]{12,128}';
    if(preg_match('/^(' . $keyPattern . ')$/D', $input, $match)) return $match[1];
    if(preg_match('#^curl[ \t]+-fsSL[ \t]+https://tiles\.qso1\.net/beacon-link/install\.sh[ \t]*\|[ \t]*(?:sudo[ \t]+)?sh[ \t]+-s[ \t]+--[ \t]+(' . $keyPattern . ')(?:[ \t]+-panel[ \t]+asr)?$#D', $input, $match)) return $match[1];
    $error = 'Paste only your Beacon key or the official QSO One AllStar install command.';
    return '';
}

function asrSettingsBeaconDefaultTitle(array $config) {
    foreach((array)($config['bridges'] ?? []) as $bridge) {
        if(!is_array($bridge) || ($bridge['id'] ?? '') !== 'beacon' || ($bridge['mode'] ?? '') !== 'beacon') continue;
        $title = asrSettingsCleanText($bridge['title'] ?? '', 80);
        if($title !== '') return $title;
    }
    return 'Beacon Bridge';
}

function asrSettingsBeaconSetupPayload($install, &$error) {
	$error = '';
	$node = trim((string)($_POST['setupBridgeNode'] ?? ''));
	$title = asrSettingsCleanText($_POST['setupTitle'] ?? '', 80);
	$payload = ['bridgeNode' => $node === '' ? '1977' : $node, 'title' => $title === '' ? asrSettingsBeaconDefaultTitle(asrSettingsReadConfig()) : $title];
	if(!preg_match('/^[0-9]{4}$/D', $payload['bridgeNode']) || (int)$payload['bridgeNode'] < 1001 || (int)$payload['bridgeNode'] > 1998)
		$error = 'Choose a private node from 1001 to 1998.';
	if($install) {
		$digest = (string)($_POST['setupPlanDigest'] ?? '');
		$key = asrSettingsBeaconLinkKey($_POST['setupBeaconLinkKey'] ?? '', $keyError);
		if(!preg_match('/^[a-f0-9]{64}$/D', $digest)) $error = 'Check Setup again before installing Beacon.';
		elseif($keyError !== '') $error = $keyError;
		$payload['planDigest'] = $digest;
		$payload['linkKey'] = $key;
		$payload['allowRestart'] = ($_POST['setupBeaconRestartApproved'] ?? '') === '1';
		$payload['vendorDownloadApproved'] = ($_POST['setupBeaconDownloadApproved'] ?? '') === '1';
	}
	return $payload;
}

function asrSettingsZelloSetupPayload($requireSecret, &$error) {
	$error = '';
	$payload = [
		'bridgeId' => asrSettingsCleanBridgeId($_POST['setupBridgeId'] ?? ''),
		'title' => asrSettingsCleanText($_POST['setupTitle'] ?? '', 80),
		'bridgeNode' => trim((string)($_POST['setupBridgeNode'] ?? '')),
		'username' => asrSettingsCleanText($_POST['setupZelloUsername'] ?? '', 80),
		'channel' => asrSettingsCleanText($_POST['setupZelloChannel'] ?? '', 120),
		'issuer' => asrSettingsCleanText($_POST['setupZelloIssuer'] ?? '', 160),
		'wsEndpoint' => asrSettingsCleanText($_POST['setupZelloWsEndpoint'] ?? 'wss://zello.io/ws', 253),
	];
    // Saved bridge controls are authoritative for the Zello setup preview/install.
    [$gainIn, $gainOut] = asrSettingsSavedBridgeGains($payload['bridgeId']);
    $payload['zelloToAslGainDb'] = $gainIn;
    $payload['aslToZelloGainDb'] = $gainOut;
	if($requireSecret) {
		$payload['password'] = (string)($_POST['setupZelloPassword'] ?? '');
		$payload['privateKey'] = (string)($_POST['setupZelloPrivateKey'] ?? '');
	}
	if($payload['bridgeId'] === '') $error = 'Bridge ID must begin with a letter and use only lowercase letters, numbers, _ or -.';
	elseif($payload['title'] === '' || $payload['username'] === '' || $payload['channel'] === '' || $payload['issuer'] === '') $error = 'Zello username, channel and issuer are required.';
	elseif(!preg_match('#^wss://[^\s/@:]+(?:\.[^\s/@:]+)*(?::[0-9]+)?(?:/[^\s]*)?$#D', $payload['wsEndpoint'])) $error = 'Enter a valid Zello wss:// WebSocket endpoint.';
	elseif($requireSecret && ($payload['password'] === '' || strlen($payload['password']) > 256)) $error = 'Enter the Zello account password.';
	elseif($requireSecret && (strlen($payload['privateKey']) > 16384 || !str_contains($payload['privateKey'], 'PRIVATE KEY-----'))) $error = 'Paste the Zello developer private key in PEM format.';
	$planDigest = strtolower(asrSettingsCleanText($_POST['setupPlanDigest'] ?? '', 64));
	if($planDigest !== '') {
		if(!preg_match('/^[a-f0-9]{64}$/D', $planDigest)) $error = 'The Zello installation preview is invalid; preview again.';
		else $payload['planDigest'] = $planDigest;
	}
	return $payload;
}


function asrSettingsNetBridgeSetupPayload($requireSecret, &$error) {
	$error = '';
	$num = static fn($name) => trim((string)($_POST[$name] ?? ''));
	$text = static fn($name, $limit = 253) => asrSettingsCleanText($_POST[$name] ?? '', $limit);
	$allowedModes = ['dmr','ysf','p25','nxdn','m17'];
	$postedModes = (array)($_POST['setupNetModes'] ?? []);
	$stringModes = array_values(array_filter($postedModes, 'is_string'));
	$selectedModes = array_values(array_unique(array_filter($stringModes, static fn($mode) => in_array($mode, $allowedModes, true))));
	$allModePayloads = [
		'dmr' => ['hotspotEssid' => $num('setupNetTgifEssid'), 'authMode' => $text('setupTgifAuthMode', 16), 'tgifPassword' => $requireSecret ? (string)($_POST['setupTgifPassword'] ?? '') : '', 'tgifStaticToken' => $requireSecret ? (string)($_POST['setupTgifStaticToken'] ?? '') : ''],
		'ysf' => ['destination' => $num('setupNetYsfDestination'), 'name' => $text('setupNetYsfName', 80), 'host' => $text('setupNetYsfHost'), 'port' => $num('setupNetYsfPort')],
		'p25' => ['destination' => $num('setupNetP25Destination'), 'host' => $text('setupNetP25Host'), 'port' => $num('setupNetP25Port')],
		'nxdn' => ['destination' => $num('setupNetNxdnDestination'), 'identity' => $num('setupNetDigitalId'), 'host' => $text('setupNetNxdnHost'), 'port' => $num('setupNetNxdnPort')],
		'm17' => ['reflector' => strtoupper($text('setupNetM17Reflector', 7)), 'host' => $text('setupNetM17Host'), 'port' => $num('setupNetM17Port'), 'module' => strtoupper($text('setupNetM17Module', 1))],
	];
	$payload = [
		'callsign' => strtoupper($text('setupCallsign', 10)),
		'digitalId' => (int)($_POST['setupDigitalId'] ?? 0),
		'mainNode' => $num('setupMainNode'),
		'modes' => array_intersect_key($allModePayloads, array_flip($selectedModes)),
	];
	if(!preg_match('/^[A-Z0-9]{3,10}$/D', $payload['callsign'])) $error = 'Enter a valid station callsign.';
	elseif(!$selectedModes) $error = 'Select at least one Net Bridge mode.';
	elseif(count($postedModes) !== count($stringModes) || array_diff($stringModes, $allowedModes)) $error = 'Select only supported Net Bridge modes.';
	elseif(array_diff($selectedModes, ['m17']) && ($payload['digitalId'] < 1 || $payload['digitalId'] > 9999999)) $error = 'Enter a valid DMR ID.';
	elseif(!preg_match('/^[0-9]{3,10}$/D', $payload['mainNode'])) $error = 'The main AllStar node is invalid.';
	elseif(isset($payload['modes']['dmr']) && !preg_match('/^[1-9][0-9]?$/D', $payload['modes']['dmr']['hotspotEssid'])) $error = 'Enter the dedicated TGIF hotspot ESSID (1-99) for this Net Bridge.';
	elseif(isset($payload['modes']['ysf']) && !preg_match('/^[0-9]{5}$/D', $payload['modes']['ysf']['destination'])) $error = 'Enter a five-digit YSF reflector ID.';
	elseif(isset($payload['modes']['p25']) && !preg_match('/^[1-9][0-9]{0,7}$/D', $payload['modes']['p25']['destination'])) $error = 'Enter a valid P25 destination.';
	elseif(isset($payload['modes']['nxdn']) && !preg_match('/^[1-9][0-9]{0,7}$/D', $payload['modes']['nxdn']['destination'])) $error = 'Enter a valid NXDN destination.';
	elseif(isset($payload['modes']['m17']) && !preg_match('/^M17-[A-Z0-9]{3}$/D', $payload['modes']['m17']['reflector'])) $error = 'Enter an M17 reflector such as M17-WIL.';
	elseif(isset($payload['modes']['dmr']) && $payload['modes']['dmr']['authMode'] !== 'secured') $error = 'DMR Net Bridge requires a secured TGIF connection.';
	elseif(isset($payload['modes']['dmr']) && $requireSecret && $payload['modes']['dmr']['authMode'] === 'secured' && ($payload['modes']['dmr']['tgifPassword'] === '' || strlen($payload['modes']['dmr']['tgifPassword']) > 128 || preg_match('/[\x00-\x1F\x7F]/', $payload['modes']['dmr']['tgifPassword']))) $error = 'Enter a valid TGIF hotspot key.';
	elseif(isset($payload['modes']['dmr']) && $requireSecret && !preg_match('/^TGIFSTG1\.[A-F0-9]{16}\.[A-F0-9]{16}\.[A-Za-z0-9_-]{16,4096}$/D', $payload['modes']['dmr']['tgifStaticToken'])) $error = 'Paste the complete TGIF Static TG secret beginning with TGIFSTG1, not the short hexadecimal Token ID.';
	foreach(['ysf','p25','nxdn','m17'] as $mode) {
		if($error !== '') break;
		if(!isset($payload['modes'][$mode])) continue;
		if($payload['modes'][$mode]['host'] === '' || !preg_match('/^[1-9][0-9]{0,4}$/D', $payload['modes'][$mode]['port']) || (int)$payload['modes'][$mode]['port'] > 65535)
			$error = strtoupper($mode) . ' needs a valid host and port.';
	}
	if($error === '' && isset($payload['modes']['m17']) && !preg_match('/^[A-Z]$/D', $payload['modes']['m17']['module'])) $error = 'Enter an M17 module A-Z.';
	$planDigest = strtolower($text('setupPlanDigest', 64));
	if($planDigest !== '') {
		if(!preg_match('/^[a-f0-9]{64}$/D', $planDigest)) $error = 'The Net Bridge installation preview is invalid; preview again.';
		else $payload['planDigest'] = $planDigest;
	}
	return $payload;
}

function asrSettingsDmrSecurityPayload(&$error) {
	$error = '';
	$payload = [
		'bridgeId' => asrSettingsCleanBridgeId($_POST['bridgeId'] ?? ''),
		'tgifPassword' => (string)($_POST['tgifPassword'] ?? ''),
		'tgifStaticToken' => (string)($_POST['tgifStaticToken'] ?? ''),
	];
	if($payload['bridgeId'] === '') $error = 'The installed DMR Net Bridge was not identified.';
	elseif($payload['tgifPassword'] === '' && $payload['tgifStaticToken'] === '') $error = 'Enter a replacement TGIF hotspot key or Static TG API token.';
	elseif($payload['tgifPassword'] !== '' && (strlen($payload['tgifPassword']) > 128 || preg_match('/[^\x21-\x7E]/', $payload['tgifPassword']))) $error = 'Enter a valid TGIF hotspot key.';
	elseif($payload['tgifStaticToken'] !== '' && !preg_match('/^TGIFSTG1\.[A-F0-9]{16}\.[A-F0-9]{16}\.[A-Za-z0-9_-]{16,4096}$/D', $payload['tgifStaticToken'])) $error = 'Paste the complete TGIF Static TG secret beginning with TGIFSTG1, not the short hexadecimal Token ID.';
	return $payload;
}

function asrSettingsNetBridgeResetPayload(&$error) {
	$error = '';
	$confirmation = asrSettingsCleanText($_POST['confirmation'] ?? '', 32);
	if($confirmation !== 'RESET NET BRIDGE') $error = 'Net Bridge reset confirmation is invalid.';
	return ['confirmation' => $confirmation];
}

// Issue 866: changing the number of a saved bridge. Returns the moves
// {bridgeId: newNode}, or null with a plain $error when one is not allowed.
function asrSettingsRenumberMoves($existingBridges, $nextBridges, &$error) {
	$error = '';
	$before = [];
	foreach((array)$existingBridges as $row) {
		if(is_array($row) && (string)($row['id'] ?? '') !== '') $before[(string)$row['id']] = $row;
	}
	$moves = [];
	foreach((array)$nextBridges as $row) {
		$id = is_array($row) ? (string)($row['id'] ?? '') : '';
		if($id === '' || !isset($before[$id])) continue;
		$old = (string)($before[$id]['node'] ?? '');
		$new = (string)($row['node'] ?? '');
		if($old === $new) continue;
		$label = asrSettingsBridgeLabel($before[$id]);
		$mode = asrSettingsBridgeMode($before[$id]);
		if(($before[$id]['cardType'] ?? 'standard') !== 'standard' || $old === '1999') {
			$error = '“' . $label . '”: the Net Bridge number is fixed at 1999. Nothing was saved.';
			return null;
		}
		if(!in_array($mode, ['dmr','ysf','p25','nxdn','m17','dstar'], true)) {
			$error = '“' . $label . '”: ' . ($mode === 'zello' ? 'Zello cannot be renumbered here. Remove it and install it again on the new number.'
				: ($mode === 'beacon' ? 'Use the Beacon setup wizard to change the Beacon number.' : 'this bridge type cannot be renumbered yet.'))
				. ' Nothing was saved.';
			return null;
		}
		$moves[$id] = $new;
	}
	return $moves;
}

// Plan, then apply, in one helper call each. Returns true when nothing to do or done.
function asrSettingsApplyRenumber($moves, &$error) {
	$error = '';
	if(!$moves) return true;
	$plan = asrSettingsRunBridgeSetup('bridge-renumber-plan', ['moves' => $moves], $error);
	if(!is_array($plan) || empty($plan['ok']) || !is_string($plan['digest'] ?? null)) {
		if($error === '') $error = 'The new bridge numbers could not be checked.';
		$error .= ' Nothing was saved.';
		return false;
	}
	$done = asrSettingsRunBridgeSetup('bridge-renumber', ['moves' => $moves, 'planDigest' => $plan['digest']], $error);
	if(!is_array($done) || empty($done['ok'])) {
		if($error === '') $error = 'The bridge numbers were not changed.';
		return false;
	}
	return true;
}

// Zello on a Docker node needs host support (issue #891). The host installer
// writes a root-owned capability file once its broker can run Zello; until
// then (or on an older host) the choice stays greyed out.
function asrSettingsZelloUnavailable() {
	if(@filetype('/run/allscan-reimagined-host/bridge-setup.sock') !== 'socket') return false;
	$path = '/etc/allscan-reimagined/host-capabilities.json';
	$info = @stat($path);
	if(!is_array($info) || is_link($path) || ($info['mode'] & 0170000) !== 0100000 || (int)$info['uid'] !== 0
		|| ($info['mode'] & 0022) !== 0 || (int)$info['size'] > 4096) return true;
	$data = json_decode((string)@file_get_contents($path), true);
	return !(is_array($data) && (int)($data['zello'] ?? 0) >= 1);
}

// Docker nodes: the install and removal journals stay root-only on the host, out
// of the web container's sight. The host broker answers a plain yes/no (never the
// journal's contents). Fails closed: an unreadable answer counts as unfinished.
function asrSettingsZelloPendingOnHost() {
	if(@filetype('/run/allscan-reimagined-host/bridge-setup.sock') !== 'socket') return false;
	$helper = '/usr/local/sbin/allscan-reimagined-zello-dashboard';
	if(!is_executable($helper) || asrSettingsZelloUnavailable()) return false;
	$caps = json_decode((string)@file_get_contents('/etc/allscan-reimagined/host-capabilities.json'), true);
	if(!is_array($caps) || (int)($caps['zelloPending'] ?? 0) < 1) return false; // older host: cannot ask
	$output = [];
	$code = 1;
	@exec('sudo -n ' . escapeshellarg($helper) . ' --pending 2>/dev/null', $output, $code);
	if($code !== 0) return true;
	return trim(implode("\n", $output)) !== 'no';
}

function asrSettingsRunBridgeSetup($action, $payload, &$error, &$diagnostic = null) {
	$error = '';
	if(strpos((string)$action, 'zello-') === 0 && asrSettingsZelloUnavailable()) {
		$error = 'Zello is not available on Docker nodes yet. Nothing was installed or changed.';
		$diagnostic = ['stage' => 'zello_unavailable_on_docker'];
		return null;
	}
	$diagnostic = ['stage' => 'privileged_helper_not_executed'];
	$allowed = ['m17-plan', 'm17-install', 'p25-plan', 'p25-install', 'nxdn-plan', 'nxdn-install', 'ysf-plan', 'ysf-install', 'dstar-plan', 'dstar-install', 'ambe-sticks', 'dmr-plan', 'dmr-install', 'dmr-diagnose', 'zello-plan', 'zello-install', 'zello-retire-plan', 'zello-retire', 'beacon-plan', 'beacon-install', 'beacon-lifecycle', 'net-bridge-plan', 'net-bridge-install', 'net-bridge-reset', 'dmr-security-update', 'bridge-renumber-plan', 'bridge-renumber'];	if(!in_array($action, $allowed, true)) { $error = 'Unsupported bridge setup action.'; return null; }
	if(!function_exists('proc_open') || !is_executable(ASR_BRIDGE_SETUP_HELPER)) { $error = 'Bridge setup helper is not installed.'; return null; }
	$hostSocket = '/run/allscan-reimagined-host/bridge-setup.sock';
	$command = @filetype($hostSocket) === 'socket'
		? [ASR_BRIDGE_SETUP_HELPER, $action]
		: ['sudo', '-n', ASR_BRIDGE_SETUP_HELPER, $action];
	$process = proc_open($command, [
		0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w'],
	], $pipes);
	if(!is_resource($process)) { $error = 'Bridge setup helper could not be started.'; return null; }
	$diagnostic = ['stage' => 'privileged_helper_started'];
	fwrite($pipes[0], json_encode($payload, JSON_UNESCAPED_SLASHES));
	fclose($pipes[0]);
	$output = stream_get_contents($pipes[1]); fclose($pipes[1]);
	$stderr = stream_get_contents($pipes[2]); fclose($pipes[2]);
	$status = proc_close($process);
	$data = json_decode((string)$output, true);
	if(!is_array($data)) $data = json_decode((string)$stderr, true);
	if($status !== 0 || !is_array($data)) {
		$error = asrSettingsCleanText($data['error'] ?? 'Bridge setup helper failed.', 240);
		$diagnostic = is_array($data['diagnostic'] ?? null) ? $data['diagnostic'] : ['stage' => 'privileged_helper_failure'];
		return null;
	}
	$diagnostic = ['stage' => $action === 'dmr-diagnose' ? 'diagnostic_collection_complete' : 'privileged_helper_completed'];
	return $data;
}

function asrSettingsRunTimerControl($arguments, &$error) {
	$error = '';
	if(!is_array($arguments) || !function_exists('proc_open') || !is_executable(ASR_TIMER_CONTROL_HELPER)) {
		$error = 'Systemd timer administration is not installed.';
		return null;
	}
	$command = ['sudo', '-n', ASR_TIMER_CONTROL_HELPER];
	foreach($arguments as $argument) {
		if(!is_string($argument) || strlen($argument) > 500 || strpos($argument, "\0") !== false) {
			$error = 'Invalid timer administration argument.';
			return null;
		}
		$command[] = $argument;
	}
	$process = @proc_open($command, [0=>['pipe','r'],1=>['pipe','w'],2=>['pipe','w']], $pipes);
	if(!is_resource($process)) { $error = 'Timer administration helper could not be started.'; return null; }
	fclose($pipes[0]);
	$output = stream_get_contents($pipes[1]); fclose($pipes[1]);
	$stderr = stream_get_contents($pipes[2]); fclose($pipes[2]);
	$status = proc_close($process);
	$data = json_decode((string)$output, true);
	if(!is_array($data)) $data = json_decode((string)$stderr, true);
	if($status !== 0 || !is_array($data) || empty($data['ok'])) {
		$error = asrSettingsCleanText($data['error'] ?? 'Timer administration failed.', 500);
		return null;
	}
	return $data['data'] ?? [];
}

function asrSettingsScheduleFavorites() {
	$result = [];
	require_once(dirname(__DIR__) . '/include/scheduleUtils.php');
	require_once(dirname(__DIR__) . '/include/asrFavorites.php');
	foreach(asrFavoritesFiles('/etc/allscan', dirname(__DIR__)) as $path)
		$result += schedFavoritesFromLines((array)@file($path, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES));
	ksort($result, SORT_NATURAL);
	return $result;
}

if(defined('ASR_SETTINGS_FUNCTIONS_ONLY') && ASR_SETTINGS_FUNCTIONS_ONLY)
	return;

asInit($msg);
$db = dbInit();
$userCnt = checkTables($db, $msg);
if(!$userCnt)
	redirect('user/');
$cfgModel = new CfgModel($db);
$userModel = new UserModel($db);
$user = $userModel->validate();
if(empty($user) || !isset($user->user_id) || !validDbID($user->user_id))
	redirect('user/');
$modernSettings = defined('ASR_SETTINGS_MODERN_UI') && ASR_SETTINGS_MODERN_UI;
$modernSettingsSection = $modernSettings ? asrSettingsModernSection() : '';
if($modernSettings && $modernSettingsSection === 'account')
	asrSettingsRenderAccount($userModel, $user);
if(!$modernSettings || $modernSettingsSection !== 'appearance' || adminUser()) {
    if(!adminUser()) asExit('Admin permission required.');
} else {
    pageInit();
    h1('Settings');
    ?>
    <div class="asr-settings-modern-shell" data-settings-category="appearance">
        <?php asrSettingsModernNav('appearance'); ?>
        <main class="asr-settings-modern-content">
            <header class="asr-settings-page-intro"><h2>Appearance &amp; Display</h2><p>Personal display preferences.</p></header>
            <section class="asr-settings-section" data-settings-section="header">
                <h3>Header</h3>
                <label class="asr-settings-check asr-option-row">
                    <input id="asrStickyHeader" type="checkbox" checked disabled>
                    <span><strong>Enable Sticky Header</strong><small>Keep the dashboard header visible while scrolling. Saved to your account only.</small><small id="asrStickyHeaderStatus" role="status"></small></span>
                </label>
            </section>
        </main>
    </div>
    <script src="<?php echo asrSettingsH(asrSettingsWebPath('js/asr-settings-modern.js') . '?v=' . rawurlencode(ASR_REIMAGINED_VERSION_LABEL) . '-account-pref'); ?>"></script>
    <?php
    asExit();
    return;
}
// Reuse the upstream scheduler's validation and storage contract. All writes
// require the existing authenticated ASR administrator session and CSRF token.
$asrScheduleCsrf = '';
$asrScheduleFeedback = '';
$asrScheduleError = '';
$asrScheduleDryRun = '';
$asrTimerFeedback = '';
$asrTimerError = '';
if($modernSettings && $modernSettingsSection === 'scheduling') {
    require_once('../include/scheduleUtils.php');
    schedSetTimezone();
    $asrScheduleCsrf = asrSettingsScheduleCsrfToken($user);
    if($_SERVER['REQUEST_METHOD'] === 'POST' && isset($_POST['asrScheduleOperation'])) {
        if(!asrSettingsSchedulePostValid($asrScheduleCsrf)) {
            $asrScheduleError = 'Invalid scheduling security token.';
        } else {
            $asrEntries = schedLoad();
            // A scheduling edit must never silently rewrite an upstream schedule
            // containing destructive actions, even when the request only toggles it.
            $asrOperation = (string)$_POST['asrScheduleOperation'];
            if($asrOperation === 'scheduler-enable' || $asrOperation === 'scheduler-disable') {
                // Same contract as stock AllScan's Cfgs page: change the cron
                // entry first, then save the cfg, and undo the cron change if
                // the cfg cannot be saved.
                $asrEnable = $asrOperation === 'scheduler-enable';
                $asrCronError = '';
                if(!schedCronSync($asrEnable, $asrCronError)) {
                    $asrScheduleError = 'Scheduler could not be ' . ($asrEnable ? 'enabled' : 'disabled') . ': ' . $asrCronError;
                } else {
                    $asrPrevious = $gCfg[schedulerEnabled] ?? 0;
                    $gCfg[schedulerEnabled] = $asrEnable ? 1 : 0;
                    $gCfgUpdated[schedulerEnabled] = time();
                    $cfgModel->saveCfgs();
                    if($cfgModel->error) {
                        $gCfg[schedulerEnabled] = $asrPrevious;
                        $asrUndoError = '';
                        schedCronSync(!empty($asrPrevious), $asrUndoError);
                        $asrScheduleError = 'Scheduler setting could not be saved: ' . asrSettingsCleanText($cfgModel->error, 200);
                    } else {
                        $asrScheduleFeedback = $asrEnable
                            ? 'Scheduler enabled. Enabled schedules now run at their set times.'
                            : 'Scheduler disabled. Schedules are kept but will not run.';
                    }
                }
            } elseif($asrOperation === 'preview' || $asrOperation === 'test-fire') {
				$runner = realpath('../_tools/runSchedule.php');
				if(!$runner || !is_executable($runner)) $asrScheduleError = 'Native scheduler runner is unavailable.';
				else {
					// Under Apache (mod_php/FPM) PHP_BINARY is empty or not the CLI;
					// proc_open() then throws a ValueError that @ cannot suppress.
					$phpCli = asrSettingsPhpCliBinary();
					$asrRunnerArgs = ['--preview'];
					if($asrOperation === 'test-fire') {
						// Pass the ID from the saved schedule file, never the posted value.
						$asrPostedId = is_string($_POST['id'] ?? null) ? $_POST['id'] : '';
						$asrTestId = '';
						foreach($asrEntries as $asrSavedEntry) {
							$asrSavedId = is_array($asrSavedEntry) ? (string)($asrSavedEntry['id'] ?? '') : '';
							if(preg_match('/^[a-f0-9]{8}$/D', $asrSavedId) && hash_equals($asrSavedId, $asrPostedId)) { $asrTestId = $asrSavedId; break; }
						}
						if($asrTestId === '') { $asrScheduleError = 'Schedule not found.'; $phpCli = ''; }
						$asrRunnerArgs = ['--test-id=' . $asrTestId];
					}
					$process = false;
					if($phpCli !== '') {
						try { $process = @proc_open(array_merge([$phpCli, $runner], $asrRunnerArgs), [0=>['pipe','r'],1=>['pipe','w'],2=>['pipe','w']], $pipes); }
						catch(\Throwable $e) { $process = false; }
					}
					if(!is_resource($process)) { if($asrScheduleError === '') $asrScheduleError = 'Could not start the scheduler runner.'; }
					else {
						fclose($pipes[0]); $stdout = stream_get_contents($pipes[1]); fclose($pipes[1]);
						$stderr = stream_get_contents($pipes[2]); fclose($pipes[2]); $status = proc_close($process);
						if($status !== 0) $asrScheduleError = asrSettingsCleanText($stderr ?: 'Scheduler runner failed.', 500);
						else $asrScheduleDryRun = trim($stdout) ?: ($asrOperation === 'test-fire' ? 'Test run finished.' : 'Nothing is scheduled in the next 24 hours.');
					}
				}
            } elseif($asrOperation === 'add' || $asrOperation === 'edit') {
                if($asrOperation === 'add' && count($asrEntries) >= SCHED_MAX_ENTRIES) $asrScheduleError = 'Maximum schedules reached.';
                else {
                    $asrInput = [];
                    foreach(['action', 'node', 'time', 'days', 'perm', 'autodisc', 'duration', 'clearblock'] as $field)
                        $asrInput[$field] = is_string($_POST[$field] ?? null) ? trim($_POST[$field]) : '';
                    // Retain scalar days for older clients; reject an empty or malformed weekday selection.
                    if(isset($_POST['scheduleDaysPresent'])) {
                        $asrDays = $_POST['scheduleDays'] ?? null;
                        if($_POST['scheduleDaysPresent'] !== '1' || !is_array($asrDays) || !$asrDays || count($asrDays) > 7
                            || count(array_filter($asrDays, static fn($day) => is_string($day) && preg_match('/^[0-6]$/D', $day))) !== count($asrDays)) {
                            $asrScheduleError = 'Select at least one valid weekday.';
                        } else {
                            $asrInput['days'] = implode(',', array_values($asrDays));
                        }
                    }
                    $asrEntry = $asrScheduleError === '' ? schedValidate($asrInput, $asrScheduleError) : false;
                    if($asrEntry !== false) {
                        // ASR deliberately disallows upstream's disconnect-all shortcuts.
                        if($asrEntry['node'] === '0' || !empty($asrEntry['autodisc'])) $asrScheduleError = 'Disconnect-all and disconnect-first are unsafe and unavailable in ASR.';
                        elseif($asrOperation === 'add') $asrEntries[] = $asrEntry;
                        else {
                            $asrId = is_string($_POST['id'] ?? null) ? $_POST['id'] : '';
                            if(!preg_match('/^[a-f0-9]{8}$/D', $asrId)) $asrScheduleError = 'Invalid schedule ID.';
                            $asrFound = false;
                            foreach($asrEntries as $i => $old) {
                                if(!is_array($old) || !hash_equals((string)($old['id'] ?? ''), $asrId)) continue;
                                $asrEntry['id'] = $asrId;
                                $asrEntry['enabled'] = !empty($old['enabled']);
                                $asrEntries[$i] = $asrEntry;
                                $asrFound = true;
                                break;
                            }
                            if(!$asrFound) $asrScheduleError = 'Schedule not found.';
                        }
                    }
                }
            } elseif($asrOperation === 'toggle' || $asrOperation === 'delete') {
                $asrId = is_string($_POST['id'] ?? null) ? $_POST['id'] : '';
                if(!preg_match('/^[a-f0-9]{8}$/D', $asrId)) $asrScheduleError = 'Invalid schedule ID.';
                $asrFound = false;
                foreach($asrEntries as $i => $entry) {
                    if(!is_array($entry) || !hash_equals((string)($entry['id'] ?? ''), $asrId)) continue;
                    if($asrOperation === 'toggle' && empty($entry['enabled']) && (($entry['node'] ?? '') === '0' || !empty($entry['autodisc']))) {
                        $asrScheduleError = 'Unsafe upstream schedule cannot be enabled in ASR.';
                        $asrFound = true;
                        break;
                    }
                    $asrFound = true;
                    if($asrOperation === 'delete') unset($asrEntries[$i]);
                    else $asrEntries[$i]['enabled'] = empty($entry['enabled']);
                    break;
                }
                if(!$asrFound) $asrScheduleError = 'Schedule not found.';
            } else $asrScheduleError = 'Unsupported schedule operation.';
            if($asrScheduleError === '' && !in_array($asrOperation, ['preview', 'test-fire', 'scheduler-enable', 'scheduler-disable'], true)) {
                if(schedSave(array_values($asrEntries), $asrScheduleError)) {
                    $asrScheduleFeedback = 'Schedule saved.';
                }
            }
        }
    }
	if($_SERVER['REQUEST_METHOD'] === 'POST' && isset($_POST['asrTimerOperation'])) {
		if(!asrSettingsSchedulePostValid($asrScheduleCsrf)) {
			$asrTimerError = 'Invalid timer security token.';
		} else {
			$operation = is_string($_POST['asrTimerOperation'] ?? null) ? $_POST['asrTimerOperation'] : '';
			$unit = is_string($_POST['timerUnit'] ?? null) ? trim($_POST['timerUnit']) : '';
			$scope = $_POST['timerScope'] ?? '';
			if(!is_string($scope) || !in_array($scope, ['system','user'], true)) $asrTimerError = 'Invalid timer scope.';
			$actor = asrSettingsCleanText($user->name ?? 'administrator', 80);
			$args = [];
			if(in_array($operation, ['preview','apply'], true)) {
				$args = [$operation, '--scope', $scope, '--unit', $unit,
					'--schedule-type', trim((string)($_POST['timerScheduleType'] ?? 'calendar')),
					'--schedule', trim((string)($_POST['timerSchedule'] ?? '')),
					'--service', trim((string)($_POST['timerService'] ?? '')), '--description', trim((string)($_POST['timerDescription'] ?? '')),
					'--actor', $actor];
				if(!empty($_POST['timerPersistent'])) $args[] = '--persistent';
				if($operation === 'apply') array_push($args, '--confirm', trim((string)($_POST['timerConfirmation'] ?? '')));
			} elseif(in_array($operation, ['preview-override','override'], true)) {
				$args = [$operation, '--scope', $scope, '--unit', $unit,
					'--schedule-type', trim((string)($_POST['timerScheduleType'] ?? 'calendar')),
					'--schedule', trim((string)($_POST['timerSchedule'] ?? '')), '--actor', $actor];
				if(!empty($_POST['timerPersistent'])) $args[] = '--persistent';
				if($operation === 'override') array_push($args, '--confirm', trim((string)($_POST['timerConfirmation'] ?? '')));
			} elseif($operation === 'action') {
				$args = ['action', '--scope', $scope, '--unit', $unit, '--action', trim((string)($_POST['timerAction'] ?? '')),
					'--confirm', trim((string)($_POST['timerConfirmation'] ?? '')), '--actor', $actor];
			} elseif($operation === 'delete') {
				$args = ['delete', '--scope', $scope, '--unit', $unit, '--confirm', trim((string)($_POST['timerConfirmation'] ?? '')), '--actor', $actor];
			} elseif($operation === 'rollback') {
				$args = ['rollback', '--scope', $scope, '--unit', $unit, '--backup', trim((string)($_POST['timerBackup'] ?? '')),
					'--confirm', trim((string)($_POST['timerConfirmation'] ?? '')), '--actor', $actor];
			} else $asrTimerError = 'Unsupported timer operation.';
			if($asrTimerError === '') {
				$result = asrSettingsRunTimerControl($args, $asrTimerError);
				if($result !== null) {
					$asrTimerFeedback = in_array($operation, ['preview','preview-override'], true)
						? "Preview validated. Confirmation: " . ($result['confirmation'] ?? '') . "\n\n" . ($result['definition'] ?? '')
						: 'Timer operation completed. Backup: ' . ($result['backup'] ?? $result['safetyBackup'] ?? 'not applicable');
				}
			}
		}
	}
}


$config = asrSettingsReadConfig();
$secrets = asrSettingsReadSecrets();
$setupCallsignDefault = strtoupper(asrSettingsCleanText($config['callsign'] ?? '', 10));
$setupDmrIdDefault = (int)($config['dmrId'] ?? 0);
$setupMainNodeDefault = preg_match('/^[0-9]{3,10}$/D', (string)($config['node'] ?? '')) ? (string)$config['node'] : '';
$setupNetDefaults = ['dmr'=>[], 'ysf'=>[], 'p25'=>[], 'nxdn'=>[], 'm17'=>[]];
foreach((array)($config['bridges'] ?? []) as $configuredBridge) {
	if(!is_array($configuredBridge) || !in_array(($configuredBridge['cardType'] ?? ''), ['dmr_net','ysf_net','p25_net','nxdn_net','m17_net'], true)) continue;
	$mode = asrSettingsBridgeMode($configuredBridge);
	$setupNetDefaults[$mode] = $configuredBridge;
}
$setupExistingNetModes = array_values(array_filter(array_keys($setupNetDefaults), static fn($mode) => !empty($setupNetDefaults[$mode])));
if($setupDmrIdDefault < 1 || $setupDmrIdDefault > 9999999) {
	foreach((array)($config['bridges'] ?? []) as $configuredBridge) {
		$candidateDmrId = (int)($configuredBridge['dmrId'] ?? $configuredBridge['digitalId'] ?? 0);
		if($candidateDmrId >= 1 && $candidateDmrId <= 9999999) { $setupDmrIdDefault = $candidateDmrId; break; }
	}
}
$currentAsrVersion = defined('ASR_REIMAGINED_VERSION_LABEL') ? ASR_REIMAGINED_VERSION_LABEL : 'Current ASR version';
$rollbackListError = '';
$rollbackContainerMode = asrSettingsContainerUpdateMode();
$rollbackContainerOffer = null;
if($rollbackContainerMode) {
	// The updater check takes a few seconds: only run it when this section is shown.
	if(!$modernSettings || $modernSettingsSection === 'system')
		$rollbackContainerOffer = asrSettingsContainerRollbackOffer($rollbackListError);
	$rollbackCandidates = [];
} else {
	$rollbackCandidates = asrSettingsRollbackCandidates($currentAsrVersion, $rollbackListError);
}
$rollbackCandidateById = [];
foreach($rollbackCandidates as $candidate)
	$rollbackCandidateById[$candidate['id']] = $candidate;
$rollbackCsrfToken = asrSettingsRollbackCsrfToken($user);
$saveCsrfToken = asrSettingsSaveCsrfToken($user);
$bridgeSetupAvailable = function_exists('proc_open') && is_executable(ASR_BRIDGE_SETUP_HELPER);
$bridgeLifecycleError = '';
$bridgeLifecyclePreviews = asrSettingsBridgeLifecyclePreviews($bridgeLifecycleError);














$submit = $_POST['Submit'] ?? null;
$settingsSaveRequested = (string)($_POST['settingsAction'] ?? '') === 'save-settings' || $submit === SAVE_REIMAGINED_SETTINGS;
$asrAction = $_POST['asrAction'] ?? null;
$ysfImportBridgeId = trim((string)($_POST['ysfImportBridgeId'] ?? ''));

$backupInspection = null;
$backupInspectionError = '';
$backupDisplayPlan = null;
$backupRestoreSuccess = '';
$backupRequestIsHttps = asrSettingsRequestScheme($_SERVER) === 'https';
$backupTransportPublicKey = asrSettingsBackupTransportPublicKey();
$backupInspectionAvailable = asrSettingsBackupInspectorPath() !== '' && function_exists('proc_open')
    && ($backupRequestIsHttps || is_array($backupTransportPublicKey));

if($asrAction === 'create-encrypted-backup') {
    header('Cache-Control: no-store');
    $token = is_string($_POST['backupCreateCsrf'] ?? null) ? $_POST['backupCreateCsrf'] : '';
    $plainSecrets = ['asrAction'=>(string)$asrAction,
        'backupCreatePassphrase'=>$_POST['backupCreatePassphrase'] ?? null,
        'backupCreateRepeat'=>$_POST['backupCreateRepeat'] ?? null];
    $secretEnvelope = $_POST['backupSecretEnvelope'] ?? null;
    unset($_POST['backupCreatePassphrase'], $_POST['backupCreateRepeat'],
        $_POST['backupSecretEnvelope'], $_POST['adminPassword']);
    if(($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST' || !$backupInspectionAvailable
        || !asrSettingsRollbackPostIsSameOrigin(true) || $saveCsrfToken === ''
        || !hash_equals($saveCsrfToken, $token)) {
        $backupInspectionError = 'Backup creation requires an authorized same-origin administrator request. Reload Settings and try again.';
    } else {
        $secrets = asrSettingsBackupPostedSecrets($plainSecrets, $secretEnvelope,
            $backupRequestIsHttps, (string)$asrAction, $user, $backupInspectionError);
        $password = $secrets['backupCreatePassphrase'] ?? null;
        $confirmation = $secrets['backupCreateRepeat'] ?? null;
        $download = is_string($password) && is_string($confirmation)
            ? asrSettingsBackupDownload($password, $confirmation, $_POST['backupFavorites'] ?? [], $backupInspectionError) : null;
        if(is_string($download)) {
            if(headers_sent()) {
                $backupInspectionError = 'Download response could not be started. No backup was saved on the server.';
            } else {
                header('Content-Type: application/octet-stream');
                header('Content-Disposition: attachment; filename="asr-config-' . gmdate('Ymd-His') . '.asrb"');
                header('X-Content-Type-Options: nosniff');
                header('Content-Length: ' . strlen($download));
                echo $download;
                exit;
            }
        }
        unset($download);
    }
    unset($plainSecrets, $secretEnvelope, $secrets, $password, $confirmation);
    $settingsSaveRequested = false;
    $ysfImportBridgeId = '';
}

if(in_array($asrAction, ['inspect-encrypted-backup', 'preview-display-backup', 'restore-display-backup'], true)) {
    // This dedicated action never falls through to ordinary Settings writes.
    header('Cache-Control: no-store');
    $token = is_string($_POST['backupInspectCsrf'] ?? null) ? $_POST['backupInspectCsrf'] : '';
    $plainSecrets = ['asrAction'=>(string)$asrAction,
        'backupInspectPassphrase'=>$_POST['backupInspectPassphrase'] ?? null];
    $secretEnvelope = $_POST['backupSecretEnvelope'] ?? null;
    unset($_POST['backupInspectPassphrase'], $_POST['backupSecretEnvelope'], $_POST['adminPassword']);
    if(($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST' || !$backupInspectionAvailable
        || !asrSettingsRollbackPostIsSameOrigin(true) || $saveCsrfToken === ''
        || !hash_equals($saveCsrfToken, $token)) {
        $backupInspectionError = 'Backup inspection requires an authorized same-origin administrator request. Reload Settings and try again.';
    } else {
        $secrets = asrSettingsBackupPostedSecrets($plainSecrets, $secretEnvelope,
            $backupRequestIsHttps, (string)$asrAction, $user, $backupInspectionError);
        $password = $secrets['backupInspectPassphrase'] ?? null;
        if($password !== null && $asrAction === 'inspect-encrypted-backup') {
            $backupInspection = asrSettingsInspectBackupUpload($_FILES['backupInspectArchive'] ?? null, $password, $backupInspectionError);
        } elseif($password !== null) {
            $backupDisplayPlan = asrSettingsInspectBackupUpload($_FILES['backupInspectArchive'] ?? null, $password, $backupInspectionError, true);
            if(is_array($backupDisplayPlan) && $asrAction === 'restore-display-backup') {
                if(($_POST['backupDisplayConfirmed'] ?? '') !== '1') {
                    $backupInspectionError = 'Confirm the restore consequences before applying.';
                } elseif(asrSettingsApplyBackupDisplay($backupDisplayPlan, $_POST['backupDisplayDigest'] ?? null, $backupInspectionError)) {
                    $backupRestoreSuccess = 'Display preferences restored. Bridge definitions, credentials, access and service settings were not changed.';
                    if($backupInspectionError !== '') { $backupRestoreSuccess .= ' ' . $backupInspectionError; $backupInspectionError = ''; }
                    $backupDisplayPlan = null;
                    $config = asrSettingsReadConfig();
                }
            }
        }
    }
    unset($plainSecrets, $secretEnvelope, $secrets, $password);
    $settingsSaveRequested = false;
    $ysfImportBridgeId = '';
}


$bridgeSetupActions = ['m17-plan', 'm17-install', 'p25-plan', 'p25-install', 'nxdn-plan', 'nxdn-install', 'ysf-plan', 'ysf-install', 'dstar-plan', 'dstar-install', 'dmr-plan', 'dmr-install', 'dmr-diagnose', 'zello-plan', 'zello-install', 'zello-retire-plan', 'zello-retire', 'beacon-plan', 'beacon-install', 'beacon-lifecycle', 'net-bridge-plan', 'net-bridge-install', 'net-bridge-reset', 'dmr-security-update'];if(in_array($asrAction, $bridgeSetupActions, true)) {
	header('Content-Type: application/json; charset=utf-8');
	if(str_starts_with((string)$asrAction, 'beacon-')) header('Cache-Control: no-store');
	$postedToken = (string)($_POST['settingsSaveCsrf'] ?? '');
	$requestId = asrSettingsCleanText($_POST['setupRequestId'] ?? '', 48);
	if(!preg_match('/^[a-zA-Z0-9._:-]{8,48}$/D', $requestId)) $requestId = 'server-' . bin2hex(random_bytes(8));
	$diagnostic = ['requestId' => $requestId, 'stage' => 'api_request_received'];
	$error = '';
	if(($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST' || !asrSettingsRollbackPostIsSameOrigin(true) || $saveCsrfToken === '' || !hash_equals($saveCsrfToken, $postedToken)) {
		$error = 'Bridge setup request was not authorized.';
		$diagnostic['stage'] = 'api_authorization_failure';
		$result = null;
	} else {
		$mode = $asrAction === 'dmr-security-update' ? 'dmr_security' : ($asrAction === 'dmr-diagnose' ? 'dmr_diagnose' : ($asrAction === 'net-bridge-reset' ? 'net_bridge_reset' : (str_starts_with((string)$asrAction, 'net-bridge-') ? 'net_bridge' : explode('-', (string)$asrAction, 2)[0])));
		if($mode === 'dmr_security') $payload = asrSettingsDmrSecurityPayload($error);
		elseif($mode === 'dmr_diagnose') $payload = ['bridgeId' => asrSettingsCleanBridgeId($_POST['setupBridgeId'] ?? '')];
		elseif($mode === 'net_bridge_reset') $payload = asrSettingsNetBridgeResetPayload($error);
		elseif($mode === 'net_bridge') $payload = asrSettingsNetBridgeSetupPayload(str_ends_with((string)$asrAction, '-install'), $error);
		elseif($mode === 'm17') $payload = asrSettingsM17SetupPayload($error);		elseif($mode === 'dmr') $payload = asrSettingsDmrSetupPayload(str_ends_with((string)$asrAction, '-install'), $error);
		elseif(in_array($asrAction, ['zello-retire-plan','zello-retire'], true)) {
            $payload = ['bridgeId'=>'zello'];
            if($asrAction === 'zello-retire') {
                $payload['planDigest'] = (string)($_POST['setupPlanDigest'] ?? '');
                $payload['confirmation'] = (string)($_POST['confirmation'] ?? '');
                if(!preg_match('/^[a-f0-9]{64}$/D', $payload['planDigest']) || $payload['confirmation'] !== 'REMOVE ZELLO')
                    $error = 'Zello removal confirmation or preview is invalid.';
            }
        }
		elseif($mode === 'zello') $payload = asrSettingsZelloSetupPayload(str_ends_with((string)$asrAction, '-install'), $error);
		elseif($asrAction === 'beacon-lifecycle') {
			$payload = ['operation'=>(string)($_POST['beaconOperation'] ?? ''), 'planDigest'=>(string)($_POST['setupPlanDigest'] ?? ''),
				'allowRestart'=>($_POST['setupBeaconRestartApproved'] ?? '') === '1',
				'vendorDownloadApproved'=>($_POST['setupBeaconDownloadApproved'] ?? '') === '1'];
            if($payload['operation'] === 'update') {
                $payload['linkKey'] = asrSettingsBeaconLinkKey($_POST['setupBeaconLinkKey'] ?? '', $error);
                if($error === '' && $payload['linkKey'] === '') $error = 'Enter your authorized Beacon link key to update.';
            }
		}
		elseif($mode === 'beacon') $payload = asrSettingsBeaconSetupPayload($asrAction === 'beacon-install', $error);
		elseif($mode === 'dstar') $payload = asrSettingsDStarSetupPayload($error);
		else $payload = asrSettingsDigitalSetupPayload($mode, $error);
		if($error === '' && str_ends_with((string)$asrAction, '-install')) $error = asrSettingsInstallLimitError($payload);
		$helperDiagnostic = null;
		$payload['_requestId'] = $requestId;
		$result = $error === '' ? asrSettingsRunBridgeSetup($asrAction, $payload, $error, $helperDiagnostic) : null;
		if($error !== '' && $helperDiagnostic === null) $diagnostic['stage'] = 'configuration_validation_failure';
		elseif(is_array($helperDiagnostic)) $diagnostic = array_merge($diagnostic, $helperDiagnostic);
		// Guided provisioning writes the canonical bridge title directly into
		// config.json, bypassing the normal Settings save path.  Reconcile the
		// private-node database immediately so a recycled node number cannot keep
		// the previous bridge's Connection Status identity until a later save.
		if($result !== null && str_ends_with((string)$asrAction, '-install')
			&& is_executable('/usr/local/sbin/allscan-reimagined-friendly-names'))
			@shell_exec('/usr/local/sbin/allscan-reimagined-friendly-names --once 2>/dev/null');
		if($result !== null && in_array($mode, ['dmr','net_bridge'], true) && (int)($payload['digitalId'] ?? 0) > 0 && str_ends_with((string)$asrAction, '-install')) {			$persistConfig = asrSettingsReadConfig();
			$persistConfig['dmrId'] = (int)$payload['digitalId'];
			$persistError = '';
			if(!asrSettingsWriteConfig($persistConfig, $persistError)) { $error = 'Bridge installed, but ASR could not remember the DMR ID: ' . $persistError; $result = null; }
			else {
				// The rewrite above leaves config.json owned by the web user.
				// Root bridge helpers (the Standard bridge status collector
				// among them) ignore a non-root config, so every standard card
				// showed "monitoring temporarily unavailable" until some later
				// reapply. Queue the same reapply a Settings save uses; it
				// restores root ownership within seconds.
				$dockerReapply = '/usr/local/sbin/allscan-reimagined-docker-reapply';
				@exec(is_executable($dockerReapply)
					? 'sudo -n ' . escapeshellarg($dockerReapply) . ' >/dev/null 2>&1'
					: 'sudo -n /usr/bin/systemctl restart allscan-reimagined-reapply-delayed.timer >/dev/null 2>&1');
			}
		}

	}
	if($result === null) {
		http_response_code(400);
		echo json_encode(['ok' => false, 'error' => $error, 'diagnostic' => $diagnostic], JSON_UNESCAPED_SLASHES);
	} else {
		echo json_encode(['ok' => true, 'result' => $result, 'diagnostic' => $diagnostic], JSON_UNESCAPED_SLASHES);
	}
	exit;
}

if(in_array($asrAction, ['inspect-encrypted-backup', 'create-encrypted-backup', 'preview-display-backup', 'restore-display-backup'], true)) {
    // Dedicated backup operation result is rendered below.
} elseif($ysfImportBridgeId !== '') {
	$postedToken = (string)($_POST['ysfImportCsrf'] ?? '');
	if(($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
		$ysfImportError = 'YSF reflector-list import requires a POST request.';
	} elseif(!asrSettingsRollbackPostIsSameOrigin()) {
		$ysfImportError = 'YSF reflector-list import was blocked because the request did not come from this node.';
	} elseif($rollbackCsrfToken === '' || $postedToken === '' || !hash_equals($rollbackCsrfToken, $postedToken)) {
		$ysfImportError = 'The YSF reflector-list import confirmation was invalid. Reload this page and try again.';
	} else {
		$uploadError = '';
		$content = asrSettingsReadYsfHostsUpload($ysfImportBridgeId, $uploadError);
		if($content === null) {
			$ysfImportError = $uploadError;
		} else {
			$helperError = '';
			$result = asrSettingsRunYsfCatalogHelper('import', $ysfImportBridgeId, $content, $helperError);
			if(!$result) {
				$ysfImportError = $helperError;
			} else {
				$count = (int)($result['count'] ?? 0);
				$ysfImportOk = 'YSFHosts.txt imported successfully with ' . $count . ' reflectors.';
				if(isset($result['gatewayReloaded']) && !$result['gatewayReloaded'])
					$ysfImportOk .= ' The list is safe, but the dedicated YSF Gateway could not reload it; check Bridge Diagnostics before connecting.';
			}
		}
	}
} elseif($asrAction === 'queue-rollback') {
	$rollbackId = trim((string) ($_POST['rollbackId'] ?? ''));
	$postedToken = (string) ($_POST['rollbackCsrf'] ?? '');
	$postedConfirmation = (string) ($_POST['rollbackConfirmation'] ?? '');
	if(($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
		$rollbackError = 'Rollback requires a POST request.';
	} elseif(!asrSettingsRollbackPostIsSameOrigin()) {
		$rollbackError = 'Rollback was blocked because the request did not come from this node.';
	} elseif($rollbackCsrfToken === '' || $postedToken === '' || !hash_equals($rollbackCsrfToken, $postedToken)) {
		$rollbackError = 'The rollback confirmation was invalid. Reload this page and try again.';
	} elseif($postedConfirmation !== ASR_ROLLBACK_CONFIRMATION) {
		$rollbackError = 'Rollback was not confirmed.';
	} elseif(!preg_match('/^\d{8}-\d{6}$/D', $rollbackId) || !isset($rollbackCandidateById[$rollbackId])) {
		$rollbackError = 'Select one of the available rollback versions.';
	} else {
		$target = $rollbackCandidateById[$rollbackId];
		$helperError = '';
		$result = asrSettingsRunRollbackHelper('queue', $rollbackId, $helperError);
		if(!$result) {
			$rollbackError = $helperError;
		} else {
			$rollbackQueuedJobId = (string) ($result['jobId'] ?? '');
			$rollbackQueuedVersion = $target['label'];
			if(!preg_match('/^\d{8}-\d{6}-[a-f0-9]{8}$/D', $rollbackQueuedJobId)) {
				$rollbackQueuedJobId = '';
				$rollbackError = 'The rollback service returned an invalid job number.';
			} else {
				$rollbackOk = 'Rollback to ' . $target['label'] . ' has started. Keep this page open without reloading or navigating away. Wait for the Rollback Completed confirmation, then select OK to return to the main dashboard.';
			}
		}
	}
} elseif($settingsSaveRequested) {
	$storedConfig = is_readable(ASR_SETTINGS_FILE) ? json_decode((string)file_get_contents(ASR_SETTINGS_FILE), true) : null;
	$next = is_array($storedConfig) ? $storedConfig : $config;
	$saveError = '';
	$uploadError = '';
	$uploadedLogo = '';
	$postedSaveToken = (string)($_POST['settingsSaveCsrf'] ?? '');
	if(($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST')
		$saveError = 'Saving Settings requires a POST request.';
	elseif(!asrSettingsRollbackPostIsSameOrigin(true))
		$saveError = 'Saving Settings was blocked because the request origin could not be verified.';
	elseif($saveCsrfToken === '' || $postedSaveToken === '' || !hash_equals($saveCsrfToken, $postedSaveToken))
		$saveError = 'The Settings save confirmation was invalid. Reload this page and try again.';
	else
		$uploadedLogo = asrSettingsHandleLogoUpload($uploadError);
	$headerTitle = asrSettingsCleanText($_POST['headerTitle'] ?? '', 100);
	if($headerTitle === '')
		$headerTitle = '{CALLSIGN} | Node {NODE}';
	$logo = $uploadedLogo ? $uploadedLogo : asrSettingsCleanLogo($_POST['headerLogo'] ?? '');
	$requireLogin = !empty($_POST['requireLogin']);
	$requireAllScanLogin = !empty($_POST['requireAllScanLogin']);
	$maintainFriendlyNames = !empty($_POST['maintainFriendlyNames']);
	$announceStartupBridgeSummary = !empty($_POST['announceStartupBridgeSummary']);
	$announceNoConnectedBridges = $announceStartupBridgeSummary && !empty($_POST['announceNoConnectedBridges']);
	// #610: '' leaves rpt.conf as configured; reapply enforces 'off' / 'on'.
	$connectAnnouncements = [
		'main' => asrSettingsConnectAnnouncementChoice($_POST['connectAnnouncementsMain'] ?? '', ''),
		'bridges' => asrSettingsConnectAnnouncementChoice($_POST['connectAnnouncementsBridges'] ?? 'off', 'off'),
	];
	$lowPowerMode = !empty($_POST['lowPowerMode']);
	$filterServiceStations = !empty($_POST['filterServiceStations']);
	$filteredStationsError = '';
	$filteredStations = asrSettingsCleanFilteredStations($_POST['filteredStations'] ?? '', $filteredStationsError);

	if(!empty($saveError)) {
		// Authorization failed before any upload or settings mutation.
	} elseif($uploadError) {
		$saveError = $uploadError;
	} elseif($filteredStationsError !== '') {
		$saveError = $filteredStationsError;
	} elseif($logo === null) {
		$saveError = 'Header logo must be a local ASR path or an http/https URL.';
	} else {
		$bridgeError = '';
		$isBridgeSave = !$modernSettings || $modernSettingsSection === 'bridges';
		if($isBridgeSave) {
			$netCardTypes = ['dmr_net','ysf_net','p25_net','nxdn_net','m17_net'];
			// Only supported bridge cards are editable.
			$existingBridges = array_values(array_filter((array)($config['bridges'] ?? []), static fn($bridge) => asrSettingsIsSupportedBridge($bridge)));
			$bridges = asrSettingsBridgeRowsFromPost(
				$bridgeError,
				$existingBridges,
				$config['node'] ?? ''
			);
		} else {
			$existingBridges = [];
			$bridges = is_array($config['bridges'] ?? null) ? $config['bridges'] : [];
		}
		if($bridgeError) {
			$saveError = $bridgeError;
		} else {
			if($isBridgeSave) asrSettingsValidateCustomYsfCatalog($bridges, $saveError);
			$postedBridgeIds = is_array($_POST['bridgeId'] ?? null) ? $_POST['bridgeId'] : [];
			if($isBridgeSave && $saveError === '') asrSettingsValidateOwnedBridgeMutations(
				$existingBridges, $bridges, $postedBridgeIds,
				$bridgeLifecyclePreviews, $saveError
			);
			$deletionPlan = $isBridgeSave && $saveError === '' ? asrSettingsValidateDeletionPlan(
				$existingBridges, $bridges,
				(string)($_POST['bridgeDeletionConfirmations'] ?? ''),
				$bridgeLifecyclePreviews, $saveError, (string)($config['netBridgeDmrNetwork'] ?? '')
			) : null;
			if($saveError === '' && is_array($deletionPlan)) {
				foreach(asrSettingsOrderDeletionQueue($deletionPlan['queue'], $existingBridges, (string)($config['netBridgeDmrNetwork'] ?? '')) as $request) {
					$queueError = '';
					if(!asrSettingsQueueBridgeDeletion($request, $queueError)) {
						$failedName = '';
						foreach($existingBridges as $existingRow) if(is_array($existingRow) && ($existingRow['id'] ?? '') === ($request['bridgeId'] ?? '')) $failedName = asrSettingsBridgeLabel($existingRow);
						$saveError = ($failedName !== '' ? '“' . $failedName . '”: ' : '') . $queueError;
						break;
					}
				}
			}
			if($isBridgeSave && $saveError === '') {
				$renumberMoves = asrSettingsRenumberMoves($existingBridges, $bridges, $saveError);
				if($saveError === '' && $renumberMoves) asrSettingsApplyRenumber($renumberMoves, $saveError);
			}
			if($saveError !== '') {
				$config = asrSettingsReadConfig();
			} else {
				if(!$modernSettings || $modernSettingsSection === 'appearance') {
					$next['headerTitle'] = $headerTitle;
					$next['headerLogo'] = $logo;
					$next['brandByline'] = 'by KE7WIL';
					$next['footerLogo'] = asrSettingsWebPath('asr-logo-bright-r-tight.png');
					$next['lowPowerMode'] = $lowPowerMode;
					$next['filterServiceStations'] = $filterServiceStations;
					$next['filteredStations'] = $filteredStations;
				}
				if(!$modernSettings || $modernSettingsSection === 'access')
					$next['requireLogin'] = $requireLogin;
				if($isBridgeSave) {
					$next['maintainFriendlyNames'] = $maintainFriendlyNames;
					$next['announceStartupBridgeSummary'] = $announceStartupBridgeSummary;
					$next['announceNoConnectedBridges'] = $announceNoConnectedBridges;
					$next['connectAnnouncements'] = $connectAnnouncements;
					if((int)($config['dmrId'] ?? 0) > 0) $next['dmrId'] = (int)$config['dmrId'];
					$next['bridges'] = $bridges;
					$next['bridgeOrderVersion'] = 2;
				}
				$saveError = '';
				$nextSecrets = $secrets;
				$nextSecrets['bridgeClientPasswords'] = is_array($nextSecrets['bridgeClientPasswords'] ?? null) ? $nextSecrets['bridgeClientPasswords'] : [];
				$postedPasswords = $_POST['bridgeClientPassword'] ?? [];
				$allowedSecretIds = [];
				if($isBridgeSave) {
					foreach($bridges as $bridge) {
						if(($bridge['cardType'] ?? 'standard') === 'standard')
							$allowedSecretIds[$bridge['id']] = true;
					}
					// Unsaved/external rows may intentionally receive a new internal ID.
					// ASR-owned managed rows are locked by the mutation validator above.
					foreach($bridges as $index => $bridge) {
						if(($bridge['cardType'] ?? 'standard') !== 'standard') continue;
						$newSecretId = asrSettingsCleanBridgeId($bridge['id'] ?? '');
						$oldSecretId = asrSettingsCleanBridgeId($postedBridgeIds[$index] ?? '');
						$password = (string) ($postedPasswords[$index] ?? '');
						if($password === '' && $newSecretId !== '' && $oldSecretId !== ''
							&& $newSecretId !== $oldSecretId
							&& isset($nextSecrets['bridgeClientPasswords'][$oldSecretId]))
							$nextSecrets['bridgeClientPasswords'][$newSecretId] = $nextSecrets['bridgeClientPasswords'][$oldSecretId];
					}
					foreach(array_keys($nextSecrets['bridgeClientPasswords']) as $secretId) {
						if(!isset($allowedSecretIds[$secretId]))
							unset($nextSecrets['bridgeClientPasswords'][$secretId]);
					}
					$passwordCount = max(count($postedBridgeIds), count($postedPasswords));
					for($i = 0; $i < $passwordCount; $i++) {
						$secretId = asrSettingsCleanBridgeId($bridges[$i]['id'] ?? ($postedBridgeIds[$i] ?? ''));
						$password = (string) ($postedPasswords[$i] ?? '');
						if($secretId !== '' && isset($allowedSecretIds[$secretId]) && $password !== '')
							$nextSecrets['bridgeClientPasswords'][$secretId] = $password;
					}
				}
				if(!$modernSettings || $modernSettingsSection === 'lookup') {
					$nextSecrets['qrz'] = is_array($nextSecrets['qrz'] ?? null) ? $nextSecrets['qrz'] : [];
					$qrzUsername = asrSettingsCleanText($_POST['qrzUsername'] ?? '', 80);
					$qrzPassword = asrSettingsCleanText($_POST['qrzPassword'] ?? '', 160);
					if($qrzUsername !== '')
						$nextSecrets['qrz']['username'] = $qrzUsername;
					if($qrzPassword !== '')
						$nextSecrets['qrz']['password'] = $qrzPassword;
				}
				if((!$modernSettings || $modernSettingsSection === 'access') && !$cfgModel->setStockRequireLogin($requireAllScanLogin))
					$saveError = 'The AllScan login policy could not be saved.';
				if($saveError === '' && asrSettingsWriteConfig($next, $saveError) && asrSettingsWriteSecrets($nextSecrets, $saveError)) {
					if($saveError === '') {
						if(is_executable('/usr/local/sbin/allscan-reimagined-friendly-names'))
							@shell_exec('sudo -n /usr/local/sbin/allscan-reimagined-friendly-names --once 2>/dev/null || /usr/local/sbin/allscan-reimagined-friendly-names --once 2>/dev/null');
						if(is_executable('/usr/local/sbin/allscan-reimagined-bridge-clients'))
							@shell_exec('sudo -n /usr/local/sbin/allscan-reimagined-bridge-clients --once 2>/dev/null || /usr/local/sbin/allscan-reimagined-bridge-clients --once 2>/dev/null');
						$reapplyOutput = [];
						$reapplyStatus = 1;
						$dockerReapply = '/usr/local/sbin/allscan-reimagined-docker-reapply';
						$dockerReapplyAvailable = is_executable($dockerReapply);
						$reapplyCommand = $dockerReapplyAvailable
							? 'sudo -n ' . escapeshellarg($dockerReapply) . ' 2>&1'
							: 'sudo -n /usr/bin/systemctl restart allscan-reimagined-reapply-delayed.timer 2>&1';
						exec($reapplyCommand, $reapplyOutput, $reapplyStatus);
						$config = $next;
						$secrets = $nextSecrets;
						if(function_exists('asrApplyAccessPolicy'))
							asrApplyAccessPolicy();
						if($reapplyStatus === 0) {
							$saveOk = true;
						} else {
							$reapplyHint = $dockerReapplyAvailable
								? ' Check the AllScan container logs before using bridge controls.'
								: ' Check allscan-reimagined-reapply.service before using bridge controls.';
							$saveError = 'Settings were saved, but ASR could not apply them.' . asrSettingsBridgeLifecycleFailureSummary() . $reapplyHint;
						}
				}
			}
			}
		}
	}
}

// A successful save answers with a redirect back to Settings, so a refresh cannot offer to send the old form again.
// The success message travels in a one-minute cookie that this page reads once and clears.
if(!empty($saveOk) && ($_SERVER['REQUEST_METHOD'] ?? '') === 'POST' && !headers_sent()) {
	$prgTarget = (string)($_SERVER['REQUEST_URI'] ?? '');
	if($prgTarget === '' || $prgTarget[0] !== '/' || strpos($prgTarget, '//') === 0 || preg_match('/[\r\n\\\\]/', $prgTarget))
		$prgTarget = '?section=' . rawurlencode((string)($modernSettingsSection ?? 'bridges'));
	$prgSecure = (!empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off') || (($_SERVER['HTTP_X_FORWARDED_PROTO'] ?? '') === 'https');
	setcookie('asr_settings_saved', '1', ['expires' => time() + 60, 'path' => '/', 'secure' => $prgSecure, 'httponly' => true, 'samesite' => 'Lax']);
	header('Location: ' . $prgTarget, true, 303);
	exit;
}
if(($_SERVER['REQUEST_METHOD'] ?? '') === 'GET' && ($_COOKIE['asr_settings_saved'] ?? '') === '1') {
	$saveOk = true;
	if(!headers_sent()) setcookie('asr_settings_saved', '', ['expires' => time() - 3600, 'path' => '/', 'httponly' => true, 'samesite' => 'Lax']);
}
$modernCanSave = !$modernSettings || in_array($modernSettingsSection, ['appearance', 'bridges', 'lookup', 'access'], true);
$modernSaveLabels = [
	'appearance' => 'Save Appearance Settings',
	'bridges' => 'Save All Bridge Changes',
	'lookup' => 'Save Lookup & Map Settings',
	'access' => 'Save Access Settings',
];
$settingsSaveLabel = $modernSettings ? ($modernSaveLabels[$modernSettingsSection] ?? 'Save Settings') : SAVE_REIMAGINED_SETTINGS;
pageInit();
h1($modernSettings ? 'Settings' : 'Reimagined Settings');
if(!$modernSettings)
	echo '<div class="asr-settings-legacy-banner"><strong>Legacy Settings</strong><span>This compatibility view is retained for recovery only; use redesigned Settings for normal configuration.</span><a href="?view=modern">Return to redesigned Settings</a></div>';

if(!empty($saveOk)) {
	$savedSection = $modernSettings ? $modernSettingsSection : '';
	$saveMessages = [
		'appearance' => 'Appearance settings saved.',
		'bridges' => 'Bridge order and options saved.',
		'lookup' => 'Lookup and map settings saved.',
		'access' => 'Access settings saved.',
	];
	okMsg($saveMessages[$savedSection] ?? 'Settings saved.');
}
if(!empty($saveError))
	errMsg($saveError);
// PHP drops the whole form when a request is over post_max_size; say so instead of reverting silently.
if(($_SERVER['REQUEST_METHOD'] ?? '') === 'POST' && empty($_POST) && (int)($_SERVER['CONTENT_LENGTH'] ?? 0) > 0)
	errMsg('Nothing was saved: the upload was too large for this node. Use a smaller image.');
if(!empty($ysfImportOk))
	okMsg($ysfImportOk);
if(!empty($ysfImportError))
	errMsg($ysfImportError);
if(!empty($rollbackError))
	errMsg($rollbackError);

$requireLogin = !array_key_exists('requireLogin', $config) || !empty($config['requireLogin']);
$requireAllScanLogin = $cfgModel->stockRequireLogin();
$maintainFriendlyNames = !empty($config['maintainFriendlyNames']);
$announceStartupBridgeSummary = !empty($config['announceStartupBridgeSummary']);
$announceNoConnectedBridges = $announceStartupBridgeSummary && !empty($config['announceNoConnectedBridges']);
$connectAnnouncementsMain = asrSettingsConnectAnnouncementChoice($config['connectAnnouncements']['main'] ?? '', '');
$connectAnnouncementsBridges = asrSettingsConnectAnnouncementChoice($config['connectAnnouncements']['bridges'] ?? 'off', 'off');
$lowPowerMode = !empty($config['lowPowerMode']);
$filterServiceStations = !array_key_exists('filterServiceStations', $config) || !empty($config['filterServiceStations']);
$filteredStations = asrSettingsCleanFilteredStations(implode("\n", (array)($config['filteredStations'] ?? [])));
$allBridgeRows = array_values(array_filter(is_array($config['bridges'] ?? null) ? $config['bridges'] : [], static fn($bridge) => asrSettingsIsSupportedBridge($bridge)));
$netCardTypes = ['dmr_net','ysf_net','p25_net','nxdn_net','m17_net'];
$netBridgeRows = array_values(array_filter($allBridgeRows, static fn($bridge) => is_array($bridge) && in_array(($bridge['cardType'] ?? ''), $netCardTypes, true)));
$bridgeRows = array_values(array_filter($allBridgeRows, static fn($bridge) => !is_array($bridge) || !in_array(($bridge['cardType'] ?? ''), $netCardTypes, true)));
$bridgeOrderVersion = (int)($config['bridgeOrderVersion'] ?? 0);
$lastNetBridgeIndex = -1;
foreach($allBridgeRows as $index => $bridge) {
	if(is_array($bridge) && in_array(($bridge['cardType'] ?? ''), $netCardTypes, true)) $lastNetBridgeIndex = $index;
}
$bridgeDisplayRows = [];

if($bridgeOrderVersion < 2) {
	foreach($bridgeRows as $bridge) $bridgeDisplayRows[] = ['bridge' => $bridge];
	if(!empty($netBridgeRows)) $bridgeDisplayRows[] = ['unifiedNetBridge' => true];
} else {
	foreach($allBridgeRows as $index => $bridge) {
		$isNetBridge = is_array($bridge) && in_array(($bridge['cardType'] ?? ''), $netCardTypes, true);
		if($isNetBridge) {
			if($index === $lastNetBridgeIndex) $bridgeDisplayRows[] = ['unifiedNetBridge' => true];
			continue;
		}
		$bridgeDisplayRows[] = ['bridge' => $bridge];
	}
}
$bridgePasswords = is_array($secrets['bridgeClientPasswords'] ?? null) ? $secrets['bridgeClientPasswords'] : [];
$ysfCatalogStatuses = [];
foreach($netBridgeRows as $bridge) {
	if(!is_array($bridge) || ($bridge['cardType'] ?? '') !== 'ysf_net')
		continue;
	$bridgeId = asrSettingsCleanBridgeId($bridge['id'] ?? '');
	if($bridgeId === '')
		continue;
	$statusError = '';
	$status = asrSettingsRunYsfCatalogHelper('status', $bridgeId, '', $statusError);
	$ysfCatalogStatuses[$bridgeId] = $status ?: [
		'ok' => false,
		'state' => 'unavailable',
		'count' => 0,
		'importedAt' => '',
		'error' => $statusError,
	];
}
$qrzSecrets = is_array($secrets['qrz'] ?? null) ? $secrets['qrz'] : [];
?>
<?php if($modernSettings): ?>
<div class="asr-settings-modern-shell" data-settings-category="<?php echo asrSettingsH($modernSettingsSection); ?>">
	<?php asrSettingsModernNav($modernSettingsSection); ?>
	<main class="asr-settings-modern-content">
		<header class="asr-settings-page-intro">
			<p class="asr-settings-eyebrow">Node configuration</p>
			<h2><?php echo asrSettingsH([
				'home'=>'Settings Home', 'appearance'=>'Appearance & Display', 'bridges'=>'Bridges',
				'lookup'=>'Lookup & Map', 'access'=>'Access & Administration',
				'system'=>'System & Recovery', 'scheduling'=>'Scheduling'
			][$modernSettingsSection]); ?><?php if($modernSettingsSection === 'scheduling'): ?><?php endif; ?></h2>
			<p><?php echo asrSettingsH([
				'home'=>'Review node configuration and go directly to the task you need.',
				'appearance'=>'Control how ASR looks and which station activity appears.',
				'bridges'=>'Edit bridge cards and review changes before saving. Guided install, connect, update, and removal actions apply separately after confirmation.',
				'lookup'=>'Manage QRZ lookup and map enrichment.',
				'access'=>'Control dashboard access and open administrator tools.',
				'system'=>'Check versions, update safely, or recover a previous installation.',
				'scheduling'=>'Manage scheduled node connections and inspect systemd timers.'
			][$modernSettingsSection]); ?></p>
		</header>
		<?php if($modernSettingsSection === 'home'): ?>
		<section class="asr-settings-overview" aria-label="Settings overview">
			<a class="asr-settings-overview-card" href="?section=bridges"><span>Digital bridges</span><strong><?php echo count($bridgeRows) + (!empty($netBridgeRows) ? 1 : 0); ?> configured</strong><small>Cards, permissions, clients, and diagnostics</small></a>
			<a class="asr-settings-overview-card" href="?section=access"><span>Dashboard access</span><strong><?php echo $requireLogin ? 'Login required' : 'Public viewing'; ?></strong><small>Review access policy and administrator tools</small></a>
			<a class="asr-settings-overview-card" href="?section=system"><span>Installed version</span><strong><?php echo asrSettingsH($currentAsrVersion); ?></strong><small>Updates, backups, rollback, and recovery</small></a>
			<a class="asr-settings-overview-card" href="?section=scheduling"><span>Scheduling</span><strong>Connections &amp; Timers</strong><small>Review scheduled links and system timers</small></a>
			<a class="asr-settings-overview-card" href="?section=appearance"><span>Node display</span><strong><?php echo $lowPowerMode ? 'Low-power mode' : 'Standard mode'; ?></strong><small>Branding, station filters, and display behavior</small></a>
		</section>
		<section class="asr-settings-common-tasks">
			<h3>Common tasks</h3>
			<div><a href="?section=bridges">Add or edit a bridge</a><a href="?section=appearance">Change the header</a><a href="?section=lookup">Configure QRZ lookup</a><a href="?section=system">Update or roll back ASR</a></div>
		</section>
		<?php endif; ?>
<?php endif; ?>
<?php if($modernSettingsSection === 'scheduling'): ?>
<details open class="asr-schedule-panel" aria-label="Scheduled Connections"><summary>Scheduled Connections</summary>
<p class="asr-schedule-muted">Schedule AllStar connections or disconnections. Times use the node’s system timezone.</p>
<?php
$asrScheduleRows = schedLoad();
$asrScheduleEnabled = schedEnabled();
$asrScheduleHeartbeat = schedRunnerActive();
$asrScheduleHistory = schedHistoryLoad(30);
$asrScheduleFavorites = asrSettingsScheduleFavorites();
?>
<?php if($asrScheduleError): ?><p role="alert"><?php echo asrSettingsH($asrScheduleError); ?></p><?php endif; ?>
<?php if($asrScheduleFeedback): ?><p role="status"><?php echo asrSettingsH($asrScheduleFeedback); ?></p><?php endif; ?>
<?php if($asrScheduleDryRun): ?><pre class="asr-schedule-preview"><?php echo asrSettingsH($asrScheduleDryRun); ?></pre><?php endif; ?>
<div class="asr-schedule-metrics">
<div class="asr-schedule-metric"><small>Scheduled entries</small><strong><?php echo count($asrScheduleRows); ?></strong></div>
<div class="asr-schedule-metric"><small>Scheduler</small><strong><span class="asr-schedule-badge <?php echo $asrScheduleEnabled ? 'is-on' : 'is-off'; ?>"><?php echo $asrScheduleEnabled ? 'Enabled' : 'Disabled'; ?></span></strong></div>
<div class="asr-schedule-metric"><small>Runner heartbeat</small><strong><span class="asr-schedule-badge <?php echo $asrScheduleHeartbeat ? 'is-on' : 'is-off'; ?>"><?php echo $asrScheduleHeartbeat ? 'Healthy' : 'Not reporting'; ?></span></strong></div>
<div class="asr-schedule-metric"><small>System timezone</small><strong><?php echo asrSettingsH(date_default_timezone_get()); ?></strong></div>
</div><p class="asr-schedule-muted">Repeated fall DST minutes run once; skipped spring DST minutes do not run.</p>
<form method="post" action="?section=scheduling"><input type="hidden" name="asrScheduleCsrf" value="<?php echo asrSettingsH($asrScheduleCsrf); ?>"><?php if($asrScheduleEnabled): ?><button name="asrScheduleOperation" value="scheduler-disable" type="submit" onclick="return confirm('Disable the scheduler? Schedules are kept but will not run.')">Disable Scheduler</button><?php else: ?><button name="asrScheduleOperation" value="scheduler-enable" type="submit" onclick="return confirm('Enable the scheduler? Enabled schedules will start running at their set times.')">Enable Scheduler</button><?php endif; ?> <button name="asrScheduleOperation" value="preview" type="submit">Preview next runs (24 hours)</button></form>
<details<?php echo ($_POST['asrScheduleOperation'] ?? '') === 'add' && $asrScheduleError ? ' open' : ''; ?>><summary>Add a scheduled connection</summary><form class="asr-schedule-editor" method="post" action="?section=scheduling">
<input type="hidden" name="asrScheduleCsrf" value="<?php echo asrSettingsH($asrScheduleCsrf); ?>">
<input type="hidden" name="asrScheduleOperation" value="add">
<label>Action <select name="action"><option value="connect">Connect</option><option value="monitor">Monitor</option><option value="localmonitor">Local Monitor</option><option value="disconnect">Disconnect</option></select></label>
<label>Node or favorite <input name="node" list="asrScheduleFavorites" required pattern="[0-9]{1,7}" maxlength="7" placeholder="Node number"></label>
<datalist id="asrScheduleFavorites"><?php foreach($asrScheduleFavorites as $node => $label): ?><option value="<?php echo asrSettingsH($node); ?>"><?php echo asrSettingsH($label); ?></option><?php endforeach; ?></datalist>
<label>Time <input name="time" type="time" required></label>
<fieldset class="asr-schedule-days"><legend>Repeat on (select all for daily)</legend><input type="hidden" name="scheduleDaysPresent" value="1"><div class="asr-schedule-day-options"><?php foreach(['Sun','Mon','Tue','Wed','Thu','Fri','Sat'] as $dayIndex => $dayName): ?><label><input type="checkbox" name="scheduleDays[]" value="<?php echo $dayIndex; ?>" checked><?php echo $dayName; ?></label><?php endforeach; ?></div></fieldset>
<label>Automatic disconnect after minutes <input name="duration" type="number" min="1" max="1440" placeholder="Optional"></label>
<label><input type="checkbox" name="perm" value="true"> Permanent link</label>
<label><input type="checkbox" name="clearblock" value="true"> Disconnect a blocking link first</label>
<button class="asr-primary-action" type="submit">Add Schedule</button>
</form></details>
<p>Disconnect-all and disconnect-first are intentionally unavailable. If schedules for one node collide in the same minute, Disconnect wins; otherwise the lowest stable schedule ID wins and the skipped entry is recorded.</p>
<p>Before a connect runs, ASR checks whether the node is already reachable through another link, which makes AllStar refuse the connection. The history then names the blocking link. With “Disconnect a blocking link first”, ASR disconnects only that link, and only when the AllStarLink stats service identifies it.</p>
<div class="asr-settings-table-scroll asr-settings-table-scroll--rows" role="region" aria-label="Scheduled connections" tabindex="0"><table><thead><tr><th>Action</th><th>Node</th><th>Time</th><th>Days</th><th>Duration</th><th>Enabled</th><th>Manage</th></tr></thead><tbody>
<?php if(!$asrScheduleRows): ?><tr><td colspan="7" class="asr-schedule-empty">No scheduled connections. Use Add a scheduled connection to create one.</td></tr><?php endif; ?>
<?php foreach($asrScheduleRows as $entry): if(!is_array($entry)) continue; ?>
<tr><td data-label="Action"><?php echo asrSettingsH($entry['action'] ?? ''); ?></td><td data-label="Node"><?php echo asrSettingsH($entry['node'] ?? ''); ?></td><td data-label="Time"><?php echo asrSettingsH($entry['time'] ?? ''); ?></td><td data-label="Days"><?php $displayDays = (array)($entry['days'] ?? []); echo !$displayDays || count($displayDays) === 7 ? 'Daily' : asrSettingsH(implode(', ', array_map(static fn($d) => ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'][(int)$d] ?? '?', $displayDays))); ?></td><td data-label="Duration"><?php echo !empty($entry['duration']) ? (int)$entry['duration'] . ' min' : '—'; ?></td><td data-label="Enabled"><span class="asr-schedule-badge <?php echo !empty($entry['enabled']) ? 'is-on' : 'is-off'; ?>"><?php echo !empty($entry['enabled']) ? 'Enabled' : 'Disabled'; ?></span></td><td data-label="Manage">
<form method="post" action="?section=scheduling"><input type="hidden" name="asrScheduleCsrf" value="<?php echo asrSettingsH($asrScheduleCsrf); ?>"><input type="hidden" name="id" value="<?php echo asrSettingsH($entry['id'] ?? ''); ?>"><button name="asrScheduleOperation" value="test-fire" type="submit" onclick="return confirm('Run this schedule once, right now? This sends the real command to the node.')">Test now</button><button name="asrScheduleOperation" value="toggle" type="submit"><?php echo !empty($entry['enabled']) ? 'Disable' : 'Enable'; ?></button><button class="asr-destructive-action" name="asrScheduleOperation" value="delete" type="submit" onclick="return confirm('Delete this schedule?')">Delete</button></form>
</td></tr>
<tr><td colspan="7"><details><summary>Edit this schedule</summary>
<form class="asr-schedule-editor" method="post" action="?section=scheduling"><input type="hidden" name="asrScheduleCsrf" value="<?php echo asrSettingsH($asrScheduleCsrf); ?>"><input type="hidden" name="id" value="<?php echo asrSettingsH($entry['id'] ?? ''); ?>">
<label>Action <select name="action"><?php foreach(['connect','monitor','localmonitor','disconnect'] as $choice): ?><option value="<?php echo $choice; ?>"<?php echo ($entry['action'] ?? '') === $choice ? ' selected' : ''; ?>><?php echo $choice; ?></option><?php endforeach; ?></select></label>
<label>Node <input name="node" list="asrScheduleFavorites" pattern="[0-9]{1,7}" required value="<?php echo asrSettingsH($entry['node'] ?? ''); ?>"></label>
<label>Time <input name="time" type="time" required value="<?php echo asrSettingsH($entry['time'] ?? ''); ?>"></label>
<fieldset class="asr-schedule-days"><legend>Repeat on (select all for daily)</legend><input type="hidden" name="scheduleDaysPresent" value="1"><div class="asr-schedule-day-options"><?php foreach(['Sun','Mon','Tue','Wed','Thu','Fri','Sat'] as $dayIndex => $dayName): ?><label><input type="checkbox" name="scheduleDays[]" value="<?php echo $dayIndex; ?>" <?php echo empty($entry['days']) || in_array($dayIndex, array_map('intval', (array)$entry['days']), true) ? 'checked' : ''; ?>><?php echo $dayName; ?></label><?php endforeach; ?></div></fieldset>
<label>Automatic disconnect after minutes <input name="duration" type="number" min="1" max="1440" value="<?php echo !empty($entry['duration']) ? (int)$entry['duration'] : ''; ?>"></label>
<label><input type="checkbox" name="perm" value="true"<?php echo !empty($entry['perm']) ? ' checked' : ''; ?>> Permanent</label>
<label><input type="checkbox" name="clearblock" value="true"<?php echo !empty($entry['clearblock']) ? ' checked' : ''; ?>> Disconnect a blocking link first</label>
<button class="asr-primary-action" name="asrScheduleOperation" value="edit" type="submit">Save Schedule</button></form>
</details></td></tr>
<?php endforeach; ?>
</tbody></table></div>
<details><summary>Recent scheduler execution history</summary><div class="asr-settings-table-scroll" role="region" aria-label="Scheduler history" tabindex="0"><table><thead><tr><th>Time</th><th>Event</th><th>Action</th><th>Node</th><th>Result</th></tr></thead><tbody><?php foreach($asrScheduleHistory as $row): ?><tr><td><?php echo asrSettingsH($row['timestamp'] ?? ''); ?></td><td><?php echo asrSettingsH($row['event'] ?? ''); ?></td><td><?php echo asrSettingsH($row['action'] ?? ''); ?></td><td><?php echo asrSettingsH($row['node'] ?? ''); ?></td><td><?php echo !empty($row['ok']) ? 'OK' : 'Error'; ?> <?php echo asrSettingsH($row['detail'] ?? ''); ?></td></tr><?php endforeach; ?></tbody></table></div></details>
</details>
<details class="asr-schedule-panel" aria-label="Systemd Timers"<?php echo isset($_GET['timer']) || isset($_POST['asrTimerOperation']) ? ' open' : ''; ?>><summary>System Timers</summary>
<p class="asr-schedule-muted">Advanced maintenance timers. Protected timers cannot be modified. Vendor timer changes use a managed override, not a replacement.</p>
<?php
$asrTimerInventory = asrSettingsRunTimerControl(['list','--scope','all','--actor',asrSettingsCleanText($user->name ?? 'administrator', 80)], $asrTimerListError);
if($asrTimerError === '' && $asrTimerListError !== '') $asrTimerError = $asrTimerListError;
if($asrTimerError === '' && !empty($asrTimerInventory['errors']))
	$asrTimerError = 'Partial timer inventory: ' . implode('; ', array_map('strval', $asrTimerInventory['errors']));
$asrTimerJson = is_array($asrTimerInventory['timers'] ?? null) ? array_slice($asrTimerInventory['timers'], 0, 1000) : [];
$asrTimerSelected = is_string($_GET['timer'] ?? null) ? $_GET['timer'] : '';
if($asrTimerSelected === '' && is_string($_POST['timerUnit'] ?? null)
	&& in_array((string)($_POST['asrTimerOperation'] ?? ''), ['preview','apply','preview-override','override','action','delete','rollback'], true))
	$asrTimerSelected = trim($_POST['timerUnit']);
$asrTimerScope = (($_POST['timerScope'] ?? $_GET['scope'] ?? '') === 'user') ? 'user' : 'system';
$asrTimerDetails = [];
if($asrTimerSelected !== '') {
	$asrTimerDetails = asrSettingsRunTimerControl(['inspect','--scope',$asrTimerScope,'--unit',$asrTimerSelected,'--actor',asrSettingsCleanText($user->name ?? 'administrator', 80)], $asrTimerInspectError);
	if($asrTimerError === '' && $asrTimerInspectError !== '') $asrTimerError = $asrTimerInspectError;
}
$asrTimerForm = ['description'=>'','scheduleType'=>'calendar','schedule'=>'','service'=>'','persistent'=>false];
$asrTimerBackups = [];
$asrTimerIsManaged = (bool)preg_match('/^allscan-reimagined-admin-[A-Za-z0-9_.@:-]{1,200}\.timer$/D', $asrTimerSelected);
if(!empty($asrTimerDetails['managed']) && is_string($asrTimerDetails['definition'] ?? null)) {
	$definition = $asrTimerDetails['definition'];
	foreach(['Description'=>'description','Unit'=>'service'] as $property => $key)
		if(preg_match('/^' . $property . '=(.+)$/m', $definition, $match)) $asrTimerForm[$key] = trim($match[1]);
	foreach(['OnCalendar'=>'calendar','OnBootSec'=>'boot','OnStartupSec'=>'startup','OnActiveSec'=>'active','OnUnitActiveSec'=>'unit-active','OnUnitInactiveSec'=>'unit-inactive'] as $property => $type)
		if(preg_match('/^' . $property . '=(.+)$/m', $definition, $match)) { $asrTimerForm['scheduleType'] = $type; $asrTimerForm['schedule'] = trim($match[1]); }
	$asrTimerForm['persistent'] = (bool)preg_match('/^Persistent=(?:true|yes|1)$/mi', $definition);

}
if($_SERVER['REQUEST_METHOD'] === 'POST' && in_array((string)($_POST['asrTimerOperation'] ?? ''), ['preview','apply'], true)) {
	$asrTimerForm['description'] = trim((string)($_POST['timerDescription'] ?? ''));
	$asrTimerForm['scheduleType'] = trim((string)($_POST['timerScheduleType'] ?? 'calendar'));
	$asrTimerForm['schedule'] = trim((string)($_POST['timerSchedule'] ?? ''));
	$asrTimerForm['service'] = trim((string)($_POST['timerService'] ?? ''));
	$asrTimerForm['persistent'] = !empty($_POST['timerPersistent']);
}
if($asrTimerSelected !== '') {
	$backupResult = asrSettingsRunTimerControl(['backups','--scope',$asrTimerScope,'--unit',$asrTimerSelected,'--actor',asrSettingsCleanText($user->name ?? 'administrator', 80)], $asrTimerBackupError);
	if(is_array($backupResult)) $asrTimerBackups = $backupResult;
	if($asrTimerError === '' && $asrTimerBackupError !== '') $asrTimerError = $asrTimerBackupError;
}
?>
<?php if($asrTimerError): ?><p role="alert"><?php echo asrSettingsH($asrTimerError); ?></p><?php endif; ?>
<?php if($asrTimerFeedback): ?><pre role="status"><?php echo asrSettingsH($asrTimerFeedback); ?></pre><?php endif; ?>
<?php if($asrTimerDetails): ?><details open><summary>Timer details: <?php echo asrSettingsH($asrTimerSelected); ?></summary><dl><?php foreach((array)($asrTimerDetails['properties'] ?? []) as $key => $value): ?><dt><?php echo asrSettingsH($key); ?></dt><dd><?php echo asrSettingsH($value); ?></dd><?php endforeach; ?></dl><?php if(!empty($asrTimerDetails['serviceProperties'])): ?><h4>Associated service status</h4><dl><?php foreach($asrTimerDetails['serviceProperties'] as $key => $value): ?><dt><?php echo asrSettingsH($key); ?></dt><dd><?php echo asrSettingsH($value); ?></dd><?php endforeach; ?></dl><?php endif; ?><h4>Unit definition</h4><pre><?php echo asrSettingsH($asrTimerDetails['definition'] ?? 'Unavailable'); ?></pre><h4>Recent timer and service execution history</h4><pre><?php echo asrSettingsH($asrTimerDetails['history'] ?? 'Unavailable'); ?></pre></details><?php endif; ?>
<details><summary>Create or edit a supported ASR timer</summary><form class="asr-schedule-editor" method="post" action="?section=scheduling">
<input type="hidden" name="asrScheduleCsrf" value="<?php echo asrSettingsH($asrScheduleCsrf); ?>">
<label>Scope <select name="timerScope"><option value="system"<?php echo $asrTimerScope === 'system' ? ' selected' : ''; ?>>System</option><option value="user"<?php echo $asrTimerScope === 'user' ? ' selected' : ''; ?>>Invoking user</option></select></label>
<label>Timer unit <input name="timerUnit" required pattern="allscan-reimagined-admin-[A-Za-z0-9_.@:\-]+\.timer" placeholder="allscan-reimagined-admin-example.timer" value="<?php echo !empty($asrTimerDetails['managed']) ? asrSettingsH($asrTimerSelected) : ''; ?>"></label>
<label>Description <input name="timerDescription" required maxlength="160" placeholder="Run an ASR maintenance task" value="<?php echo asrSettingsH($asrTimerForm['description']); ?>"></label>
<label>Schedule type <select name="timerScheduleType"><?php foreach(['calendar'=>'Calendar','boot'=>'After boot','startup'=>'After user manager starts','active'=>'After timer activation','unit-active'=>'After service activation','unit-inactive'=>'After service becomes inactive'] as $value=>$label): ?><option value="<?php echo $value; ?>"<?php echo $asrTimerForm['scheduleType'] === $value ? ' selected' : ''; ?>><?php echo $label; ?></option><?php endforeach; ?></select></label>
<label>Schedule expression <input name="timerSchedule" required maxlength="160" placeholder="Mon..Fri 08:00 or 15 min" value="<?php echo asrSettingsH($asrTimerForm['schedule']); ?>"></label>
<label>Associated ASR service <input name="timerService" required pattern="allscan-reimagined-[A-Za-z0-9_.@:\-]+\.service" placeholder="allscan-reimagined-example.service" value="<?php echo asrSettingsH($asrTimerForm['service']); ?>"></label>
<label><input type="checkbox" name="timerPersistent" value="1"<?php echo $asrTimerForm['persistent'] ? ' checked' : ''; ?>> Catch up missed calendar runs after downtime</label>
<label>Confirmation for Apply <input name="timerConfirmation" placeholder="APPLY allscan-reimagined-admin-example.timer"></label>
<button name="asrTimerOperation" value="preview" type="submit">Preview &amp; Validate</button><button name="asrTimerOperation" value="apply" type="submit">Apply Confirmed Change</button>
</form></details>
<?php if($asrTimerDetails && !empty($asrTimerDetails['editable']) && empty($asrTimerDetails['managed'])): ?><details><summary>Edit selected timer schedule with a managed override</summary><form class="asr-schedule-editor" method="post" action="?section=scheduling">
<input type="hidden" name="asrScheduleCsrf" value="<?php echo asrSettingsH($asrScheduleCsrf); ?>"><input type="hidden" name="timerScope" value="<?php echo asrSettingsH($asrTimerScope); ?>"><input type="hidden" name="timerUnit" value="<?php echo asrSettingsH($asrTimerSelected); ?>">
<label>Schedule type <select name="timerScheduleType"><?php foreach(['calendar'=>'Calendar','boot'=>'After boot','startup'=>'After user manager starts','active'=>'After timer activation','unit-active'=>'After service activation','unit-inactive'=>'After service becomes inactive'] as $value=>$label): ?><option value="<?php echo $value; ?>"><?php echo $label; ?></option><?php endforeach; ?></select></label>
<label>Schedule expression <input name="timerSchedule" required maxlength="160" placeholder="daily or 15 min"></label><label><input type="checkbox" name="timerPersistent" value="1"> Catch up missed calendar runs</label>
<label>Exact confirmation <input name="timerConfirmation" placeholder="OVERRIDE <?php echo asrSettingsH($asrTimerSelected); ?>"></label><button name="asrTimerOperation" value="preview-override" type="submit">Preview Override</button><button name="asrTimerOperation" value="override" type="submit">Apply Confirmed Override</button>
</form></details><?php endif; ?>
<?php if(($asrTimerDetails && empty($asrTimerDetails['protected'])) || $asrTimerBackups): ?><details><summary>Operate selected timer</summary>
<?php if($asrTimerDetails && empty($asrTimerDetails['protected'])): ?><form method="post" action="?section=scheduling"><input type="hidden" name="asrScheduleCsrf" value="<?php echo asrSettingsH($asrScheduleCsrf); ?>"><input type="hidden" name="timerScope" value="<?php echo asrSettingsH($asrTimerScope); ?>"><input type="hidden" name="timerUnit" value="<?php echo asrSettingsH($asrTimerSelected); ?>"><label>Action <select name="timerAction"><?php foreach(['enable','disable','start','stop','restart','trigger'] as $action): ?><option value="<?php echo $action; ?>"><?php echo $action === 'trigger' ? 'Run associated service now' : ucfirst($action); ?></option><?php endforeach; ?></select></label><label>Exact confirmation <input name="timerConfirmation" required placeholder="RESTART <?php echo asrSettingsH($asrTimerSelected); ?>"></label><button name="asrTimerOperation" value="action" type="submit">Run Confirmed Action</button></form><?php endif; ?>
<?php if($asrTimerIsManaged && !empty($asrTimerDetails['editable'])): ?><form method="post" action="?section=scheduling"><input type="hidden" name="asrScheduleCsrf" value="<?php echo asrSettingsH($asrScheduleCsrf); ?>"><input type="hidden" name="timerScope" value="<?php echo asrSettingsH($asrTimerScope); ?>"><input type="hidden" name="timerUnit" value="<?php echo asrSettingsH($asrTimerSelected); ?>"><label>Delete confirmation <input name="timerConfirmation" required placeholder="DELETE <?php echo asrSettingsH($asrTimerSelected); ?>"></label><button name="asrTimerOperation" value="delete" type="submit">Delete Managed Timer</button></form><?php endif; ?>
<?php if($asrTimerBackups && (!empty($asrTimerDetails['editable']) || ($asrTimerIsManaged && ($asrTimerDetails['properties']['LoadState'] ?? '') === 'not-found'))): ?><form method="post" action="?section=scheduling"><input type="hidden" name="asrScheduleCsrf" value="<?php echo asrSettingsH($asrScheduleCsrf); ?>"><input type="hidden" name="timerScope" value="<?php echo asrSettingsH($asrTimerScope); ?>"><input type="hidden" name="timerUnit" value="<?php echo asrSettingsH($asrTimerSelected); ?>"><label>Backup <select name="timerBackup" required><?php foreach($asrTimerBackups as $backup): ?><option value="<?php echo asrSettingsH($backup['id'] ?? ''); ?>"><?php echo asrSettingsH(($backup['created'] ?? '') . ' — ' . ($backup['mode'] ?? '') . (!empty($backup['existed']) ? ' saved' : ' previously absent')); ?></option><?php endforeach; ?></select></label><label>Rollback confirmation <input name="timerConfirmation" required placeholder="ROLLBACK <?php echo asrSettingsH($asrTimerSelected); ?>"></label><button name="asrTimerOperation" value="rollback" type="submit">Roll Back Timer</button></form><?php endif; ?>
</details><?php endif; ?>
<div class="asr-settings-table-scroll asr-settings-table-scroll--timers" role="region" aria-label="Systemd timer inventory" tabindex="0"><table><thead><tr><th>Scope</th><th>Timer</th><th>Enabled</th><th>Active</th><th>Next</th><th>Previous</th><th>Service</th><th>Result</th></tr></thead><tbody>
<?php foreach($asrTimerJson as $timer): if(!is_array($timer)) continue; ?>
<tr><td><?php echo asrSettingsH($timer['scope'] ?? ''); ?></td><td><a href="?section=scheduling&amp;scope=<?php echo rawurlencode((string)($timer['scope'] ?? 'system')); ?>&amp;timer=<?php echo rawurlencode((string)($timer['name'] ?? '')); ?>"><?php echo asrSettingsH($timer['name'] ?? ''); ?></a><?php echo !empty($timer['protected']) ? ' 🔒' : ''; ?></td><td><span class="asr-schedule-badge <?php echo ($timer['unitFileState'] ?? '') === 'enabled' ? 'is-on' : ''; ?>"><?php echo asrSettingsH($timer['unitFileState'] ?? ''); ?></span></td><td><span class="asr-schedule-badge <?php echo ($timer['activeState'] ?? '') === 'active' ? 'is-on' : ''; ?>"><?php echo asrSettingsH(($timer['activeState'] ?? '') . '/' . ($timer['subState'] ?? '')); ?></span></td><td><?php echo asrSettingsH($timer['next'] ?? ''); ?></td><td><?php echo asrSettingsH($timer['previous'] ?? ''); ?></td><td><?php echo asrSettingsH(($timer['service'] ?? '') . ' ' . ($timer['serviceState'] ?? '')); ?></td><td><?php echo !empty($timer['failure']) ? '⚠ ' : ''; ?><?php echo asrSettingsH(($timer['serviceResult'] ?? $timer['result'] ?? '') . (($timer['serviceExecStatus'] ?? '') !== '' ? ' (exit ' . $timer['serviceExecStatus'] . ')' : '')); ?></td></tr>
<?php endforeach; ?>
</tbody></table></div>
</details>
<?php endif; ?>
<div id="asrRollbackProgress" class="asr-rollback-progress" data-state="queued" role="status" aria-live="polite" aria-atomic="true"<?php echo empty($rollbackQueuedJobId) ? ' hidden' : ''; ?>>
	<strong id="asrRollbackProgressTitle">ROLLBACK IN PROGRESS — DO NOT LEAVE THIS PAGE</strong>
	<span id="asrRollbackProgressMessage">Keep this page open. Do not close it, reload it, use the browser Back button, or navigate elsewhere while the safety backup begins.</span>
</div>
<form id="asrReimaginedSettingsForm" class="asr-reimagined-settings-form" method="post" action="" enctype="multipart/form-data" data-max-bridges="<?php echo ASR_MAX_BRIDGES; ?>"<?php echo $modernSettings && $modernSettingsSection === 'home' ? ' hidden' : ''; ?>>
	<input type="hidden" name="ysfImportCsrf" value="<?php echo asrSettingsH($rollbackCsrfToken); ?>">
	<input type="hidden" name="settingsSaveCsrf" value="<?php echo asrSettingsH($saveCsrfToken); ?>">
	<input type="hidden" name="settingsAction" value="save-settings">
	<input id="asrBridgeDeletionConfirmations" type="hidden" name="bridgeDeletionConfirmations" value="[]" autocomplete="off">
	<p class="asr-reimagined-submit asr-reimagined-submit-top"<?php echo $modernCanSave ? '' : ' hidden'; ?>>
		<input type="submit" name="Submit" value="<?php echo asrSettingsH($settingsSaveLabel); ?>">
		<span>This action saves changes in the current Settings category.</span>
	</p>

	<section class="asr-settings-section" data-settings-section="header"<?php echo asrSettingsModernHidden('appearance', $modernSettingsSection); ?>>
		<div class="asr-settings-section-heading"><button class="asr-settings-section-toggle" type="button" aria-expanded="true">Header <span class="asr-settings-toggle-icon" aria-hidden="true">−</span></button></div>
		<div class="asr-settings-row">
			<label for="headerTitle">Header Title</label>
			<input id="headerTitle" name="headerTitle" type="text" value="<?php echo asrSettingsH($config['headerTitle'] ?? '{CALLSIGN} | Node {NODE}'); ?>">
		</div>
		<div class="asr-settings-row">
			<label for="headerLogo">Header Logo</label>
			<input id="headerLogo" name="headerLogo" type="text" value="<?php echo asrSettingsH($config['headerLogo'] ?? ''); ?>">
		</div>
		<div class="asr-settings-row">
			<label for="headerLogoUpload">Upload Logo</label>
			<input id="headerLogoUpload" name="headerLogoUpload" type="file" accept="image/png,image/jpeg,image/webp">
		</div>
		<p class="asr-settings-inline-note">Header title can use {CALLSIGN} and {NODE}, such as {CALLSIGN} | Node {NODE}.</p>
		<p class="asr-settings-inline-note">Use a local <?php echo asrSettingsH(rtrim($urlbase, '/') . '/...'); ?> path, an http/https URL, or upload a PNG, JPEG, or WebP image under 8 MB. Large images are automatically shrunk so the page loads fast.</p>
		<script>
		// Shrink a large logo in the browser before upload (nodes have no PHP GD and cap uploads at 2 MB).
		(function() {
			var input = document.getElementById('headerLogoUpload');
			if(!input) return;
			input.addEventListener('change', function() {
				var file = input.files && input.files[0];
				input.setCustomValidity('');
				if(!file) return;
				if(file.size > 8 * 1024 * 1024) { input.value = ''; alert('Header logo must be 8 MB or smaller.'); return; }
				if(!window.createImageBitmap || !window.DataTransfer) return;
				var done = function() { input.setCustomValidity(''); };
				var refuse = function(message) { input.value = ''; done(); alert(message); };
				var tooBig = 'This image could not be shrunk. Use an image under 2 MB.';
				input.setCustomValidity('Still shrinking the image. Try again in a moment.');
				createImageBitmap(file).then(function(image) {
					var scale = Math.min(1, 512 / Math.max(image.width, image.height));
					if(scale === 1 && file.size <= 262144) return done();
					var canvas = document.createElement('canvas');
					canvas.width = Math.max(1, Math.round(image.width * scale));
					canvas.height = Math.max(1, Math.round(image.height * scale));
					canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
					canvas.toBlob(function(blob) {
						if(blob && blob.size < file.size && input.files[0] === file) {
							var transfer = new DataTransfer();
							transfer.items.add(new File([blob], 'header-logo.' + blob.type.split('/')[1], {type: blob.type}));
							input.files = transfer.files;
						}
						if(input.files[0] && input.files[0].size > 2 * 1024 * 1024) return refuse(tooBig);
						done();
					}, file.type, 0.85);
				}).catch(function() { refuse('That file could not be read as an image. Use a PNG, JPEG, or WebP.'); });
			});
		})();
		</script>
		<label class="asr-settings-check asr-option-row">
			<input id="asrStickyHeader" type="checkbox" checked disabled>
			<span><strong>Enable Sticky Header</strong><small>Keep the dashboard header visible while scrolling. Saved to your account only.</small><small id="asrStickyHeaderStatus" role="status"></small></span>
		</label>
	</section>

	<section class="asr-settings-section is-collapsed" data-settings-section="bridges"<?php echo asrSettingsModernHidden('bridges', $modernSettingsSection); ?>>
		<div class="asr-settings-section-heading"><button class="asr-settings-section-toggle" type="button" aria-expanded="false">Bridge Cards <span class="asr-settings-toggle-icon" aria-hidden="true">+</span></button></div>
		<div class="asr-settings-section-lead"><div><h3>Configured Bridges</h3><p>Select a bridge row to configure it. Reorder controls affect dashboard order.</p></div><button class="asr-settings-help-button" type="button" data-open-modal="asrBridgeHelpDialog">Bridge Setup Help</button></div>
		<div class="asr-bridge-behavior-options">
		<label class="asr-settings-check asr-option-row">
			<input name="maintainFriendlyNames" type="checkbox" value="1"<?php echo $maintainFriendlyNames ? ' checked' : ''; ?>>
			<span><strong>Maintain bridge names</strong><small>Keep configured bridge-node labels across updates and restarts.</small></span>
		</label>
		<label class="asr-settings-check asr-option-row">
			<input name="announceStartupBridgeSummary" type="checkbox" value="1"<?php echo $announceStartupBridgeSummary ? ' checked' : ''; ?>>
			<span><strong>Announce connected bridges after startup</strong><small>Reports configured Standard bridges that are actually linked.</small></span>
		</label>
		<label class="asr-settings-check asr-option-row">
			<input name="announceNoConnectedBridges" type="checkbox" value="1"<?php echo $announceNoConnectedBridges ? ' checked' : ''; ?>>
			<span><strong>Announce when none are connected</strong><small>Adds a short “No digital bridges connected” message to the startup summary.</small></span>
		</label>
		<label class="asr-settings-check asr-option-row">
			<span><strong>Connect and disconnect announcements on this node</strong><small>The spoken “node connected / disconnected” messages. ASR puts your choice back after updates. Station IDs are not affected.</small></span>
			<select name="connectAnnouncementsMain"><?php foreach(['' => 'Leave as set in rpt.conf', 'off' => 'Off', 'on' => 'On'] as $value => $label): ?><option value="<?php echo $value; ?>"<?php echo $connectAnnouncementsMain === $value ? ' selected' : ''; ?>><?php echo $label; ?></option><?php endforeach; ?></select>
		</label>
		<label class="asr-settings-check asr-option-row">
			<span><strong>Connect and disconnect announcements on bridge nodes</strong><small>Off keeps the messages out of DMR, YSF, P25 and other bridged networks.</small></span>
			<select name="connectAnnouncementsBridges"><?php foreach(['off' => 'Off (recommended)', 'on' => 'On', '' => 'Leave as set in rpt.conf'] as $value => $label): ?><option value="<?php echo $value; ?>"<?php echo $connectAnnouncementsBridges === $value ? ' selected' : ''; ?>><?php echo $label; ?></option><?php endforeach; ?></select>
		</label>

		</div>
		<?php if($bridgeLifecycleError !== ''): ?><p class="asr-settings-inline-note asr-settings-warning"><?php echo asrSettingsH($bridgeLifecycleError); ?></p><?php endif; ?>
		<div class="asr-bridge-settings-table">
			<?php foreach($bridgeDisplayRows as $displayRow): ?>
				<?php if(!empty($displayRow['unifiedNetBridge'])): ?>
					<?php asrSettingsUnifiedNetBridgePanel($netBridgeRows, strtolower((string)($config['netBridgeMode'] ?? '')), $bridgePasswords, $ysfCatalogStatuses, $bridgeLifecyclePreviews, (string)($config['netBridgeDmrNetwork'] ?? '')); ?>
				<?php else: ?>
					<?php asrSettingsBridgePanel($displayRow['bridge'], $bridgePasswords, $ysfCatalogStatuses, $bridgeLifecyclePreviews); ?>
				<?php endif; ?>
			<?php endforeach; ?>
		</div>
		<p class="asr-settings-inline-note">Saving applies every unsaved change on this Bridges page, including bridge settings, dashboard order, startup options, and confirmed removals. TGIF account sessions and YSF reflector-list imports are saved separately by their own buttons.</p>
		<p id="asr-bridge-order-status" class="asr-visually-hidden" aria-live="polite"></p>

		<button class="asr-setup-bridge-button" type="button"<?php echo $bridgeSetupAvailable ? '' : ' hidden'; ?>>+ Add Bridge</button>
		<button class="asr-setup-dmr-net-button" type="button"<?php echo $bridgeSetupAvailable ? '' : ' hidden'; ?>>+ Add Another DMR Network</button>
		<button class="asr-add-bridge-button" type="button">Add Manually Configured Bridge</button>
		<div class="asr-bridge-setup-panel" data-bridge-setup-panel hidden>
			<strong>Bridge Setup Wizard</strong>
			<p class="asr-settings-inline-note">Guided ASL3 provisioning uses Detect → Plan → Validate → Backup → Apply → Verify → Commit. Existing Asterisk configuration is protected and failed changes are rolled back.</p>
			<div class="asr-bridge-fields-grid">
				<label class="asr-setup-field asr-setup-field-short"><span>Bridge</span><select form="asrBridgeSetupControls" data-bridge-setup-mode><option value="net_bridge">Net Bridge</option><option value="m17">M17</option><option value="p25">P25</option><option value="nxdn">NXDN</option><option value="ysf">YSF</option><option value="dmr">DMR</option><option value="dstar">D-Star (USB AMBE stick)</option><option value="zello"<?php echo asrSettingsZelloUnavailable() ? ' disabled' : ''; ?>>Zello<?php echo asrSettingsZelloUnavailable() ? ' (not available on Docker nodes yet)' : ''; ?></option><option value="beacon">Beacon (QSO One)</option></select></label>
				<label class="asr-setup-field asr-setup-field-medium" data-bridge-setup-path-field><span>Bridge Type</span><select form="asrBridgeSetupControls" data-bridge-setup-path><option value="standard">Standard Bridge</option><option value="net">Net Bridge (shared, node 1999)</option></select><small class="asr-field-help" data-bridge-setup-path-note hidden></small></label>				<label class="asr-setup-field asr-setup-field-medium" data-bridge-setup-dmr hidden><span>DMR Network</span><select form="asrBridgeSetupControls" data-bridge-setup-dmr-network><option value="tgif">TGIF</option><option value="systemx">System X (FreeSTAR)</option><option value="amcomm">AmComm</option><option value="vkdmr">VKDMR</option><option value="freedmr">FreeDMR</option><option value="dmrplus">DMR+ / IPSC2</option><option value="custom">Custom DMR Network</option></select></label>
				<label class="asr-setup-field asr-setup-field-wide"><span>Card Title <small>(optional)</small></span><input form="asrBridgeSetupControls" data-bridge-setup-title type="text" maxlength="80" placeholder="Generated automatically"></label>
				<label class="asr-setup-field asr-setup-field-short" data-bridge-setup-node-field hidden><span>Private Bridge Node <small>(advanced override)</small></span><input form="asrBridgeSetupControls" data-bridge-setup-node type="text" inputmode="numeric" pattern="[0-9]+" maxlength="7" placeholder="Automatic"><small>Leave blank and ASR allocates an unused private node automatically.</small></label>
				<input form="asrBridgeSetupControls" data-bridge-setup-id type="hidden" value="m17">
				<?php if($setupCallsignDefault === 'SCRATCH'): ?>
				<label class="asr-setup-field asr-setup-field-medium"><span>Station Callsign</span><input form="asrBridgeSetupControls" data-bridge-setup-callsign type="text" maxlength="10" placeholder="KE7WIL" autocomplete="off"></label>
				<?php else: ?>
				<input form="asrBridgeSetupControls" data-bridge-setup-callsign type="hidden" value="<?php echo asrSettingsH($setupCallsignDefault); ?>">
				<?php endif; ?>
				<label class="asr-setup-field asr-setup-field-medium" data-bridge-setup-reflector-field><span data-bridge-setup-reflector-label>Fixed Reflector</span><input form="asrBridgeSetupControls" data-bridge-setup-reflector type="text" maxlength="9" placeholder="M17-WIL"></label>
				<label class="asr-setup-field asr-setup-field-short" data-bridge-setup-digital hidden><span data-bridge-setup-digital-label>DMR ID</span><input form="asrBridgeSetupControls" data-bridge-setup-digital-id type="number" min="1" max="9999999" placeholder="1234567" value="<?php echo $setupDmrIdDefault > 0 ? (int)$setupDmrIdDefault : ''; ?>"></label>
				<label class="asr-setup-field asr-setup-field-short" data-bridge-setup-digital hidden><span data-bridge-setup-destination-label>Talkgroup</span><input form="asrBridgeSetupControls" data-bridge-setup-destination type="text" inputmode="numeric" pattern="[0-9]+" maxlength="8" placeholder="64189"></label>
				<label class="asr-setup-field asr-setup-field-medium" data-bridge-setup-tgif-auth hidden><span>TGIF DMR Connection</span><select form="asrBridgeSetupControls" data-bridge-setup-tgif-auth-mode><option value="secured">Secured (recommended; hotspot key)</option><option value="legacy">Legacy (limited; shared password)</option></select><small>Use Secured for normal operation, secure-only talkgroups, and TGIF static talkgroups. Sign in at tgif.network, open your callsign menu → User Security, and copy the key for your DMR ID. This is not your TGIF website password or a Static TG API token.</small></label>
				<label class="asr-setup-field asr-setup-field-short" data-bridge-setup-tgif-auth data-bridge-setup-essid-field hidden><span data-bridge-setup-essid-label>TGIF Hotspot ESSID <small>(optional)</small></span><input form="asrBridgeSetupControls" data-bridge-setup-tgif-essid type="number" min="1" max="99" placeholder="Automatic" style="min-width:7.5em"><small data-bridge-setup-essid-help>For seven-digit subscriber IDs only. Six-digit repeater IDs are used unchanged and must not have an ESSID. Each bridge on this node needs its own ESSID; 99 is the common choice for a Standard Bridge.</small></label>
				<label class="asr-setup-field asr-setup-field-short" data-bridge-setup-direct-dmr hidden><span>Timeslot</span><select form="asrBridgeSetupControls" data-bridge-setup-dmr-timeslot><option value="2">TS2</option><option value="1">TS1</option></select></label>
				<label class="asr-setup-field asr-setup-field-short" data-bridge-setup-direct-dmr hidden><span>DMR → ASL Gain (dB)</span><input form="asrBridgeSetupControls" data-bridge-setup-dmr-to-asl-gain type="number" min="-20" max="12" step="0.5" value="0"></label>
				<label class="asr-setup-field asr-setup-field-short" data-bridge-setup-direct-dmr hidden><span>ASL → DMR Gain (dB)</span><input form="asrBridgeSetupControls" data-bridge-setup-asl-to-dmr-gain type="number" min="-20" max="12" step="0.5" value="0"></label>
				<label class="asr-setup-field asr-setup-field-credential" data-bridge-setup-dmr-username-field hidden><span>Network Username / Callsign</span><input form="asrBridgeSetupControls" data-bridge-setup-dmr-username type="text" maxlength="80" autocomplete="username" placeholder="Callsign or network username"></label>
				<label class="asr-setup-field asr-setup-field-credential" data-bridge-setup-tgif-key hidden><span data-bridge-setup-key-label>TGIF Hotspot Security Key <small>(not the website password)</small></span><input form="asrBridgeSetupControls" data-bridge-setup-tgif-password type="password" maxlength="128" autocomplete="new-password"><small data-bridge-setup-key-note>Paste the key copied from TGIF User Security. ASR stores it on the node as a protected credential and does not show it on the dashboard.</small></label>
				<label class="asr-setup-field asr-setup-field-wide" data-bridge-setup-keep-tg-field hidden><span><input form="asrBridgeSetupControls" type="checkbox" data-bridge-setup-keep-tg> Keep my talkgroup connected</span><small data-bridge-setup-keep-tg-help>Stays joined to the talkgroup above even when nobody is talking. This fills Network Options with the talkgroup for you (for example TS2=91;). You can still edit that box.</small></label>
				<label class="asr-setup-field asr-setup-field-wide" data-bridge-setup-dmr-options-field hidden><span>Network Options <small>(Advanced, optional)</small></span><input form="asrBridgeSetupControls" data-bridge-setup-dmr-options type="text" maxlength="300" autocomplete="off" spellcheck="false" placeholder="TS2=91;DIAL=0"><small data-bridge-setup-dmr-options-help>KEY=VALUE pairs separated by semicolons, sent to the master after login (FreeDMR, DMR+ and similar masters). Leave blank if the network does not use options.</small></label>
				<label data-bridge-setup-beacon hidden><span>QSO One Beacon Link Key or Install Command</span><input form="asrBridgeSetupControls" data-bridge-setup-beacon-key type="password" maxlength="512" autocomplete="new-password" autocapitalize="off" spellcheck="false"><small>In QSO One, open your room → Linked systems → AllStar. Copy command #1 (Install the Beacon link program), or copy your authorized link key. Paste it here; ASR masks it, extracts only the key, and clears it when submitted. Leave blank for adoption or resuming activation. Check Setup never sends the key.</small></label>
				<label data-bridge-setup-zello hidden><span>Zello Username</span><input form="asrBridgeSetupControls" data-bridge-setup-zello-username type="text" maxlength="80" autocomplete="off"><small>Use the dedicated Zello bridge account admitted to this channel. Do not use an account active in another Zello client or bridge.</small></label>
				<label data-bridge-setup-zello hidden><span>Zello Password</span><input form="asrBridgeSetupControls" data-bridge-setup-zello-password type="password" maxlength="256" autocomplete="new-password"></label>
				<label data-bridge-setup-zello hidden><span>Zello Channel</span><input form="asrBridgeSetupControls" data-bridge-setup-zello-channel type="text" maxlength="120"></label>
				<label data-bridge-setup-zello hidden><span>Developer Issuer</span><input form="asrBridgeSetupControls" data-bridge-setup-zello-issuer type="text" maxlength="160"></label>
				<label data-bridge-setup-zello hidden><span>WebSocket Endpoint</span><input form="asrBridgeSetupControls" data-bridge-setup-zello-ws-endpoint type="url" maxlength="253" value="wss://zello.io/ws"></label>
				<label data-bridge-setup-zello hidden><span>Developer Private Key (PEM)</span><textarea form="asrBridgeSetupControls" data-bridge-setup-zello-private-key rows="5" maxlength="16384" autocomplete="off"></textarea></label>
				<label class="asr-setup-field asr-setup-field-wide" data-bridge-setup-server-field hidden><span>Server</span><select form="asrBridgeSetupControls" data-bridge-setup-server></select><small>Pick the server closest to you. Its address, port and public password fill in below. Choose Other to type your own. This list is the network's own published list of servers.</small></label>
				<label class="asr-setup-field asr-setup-field-wide" data-bridge-setup-network><span>Server / Host (Advanced)</span><input form="asrBridgeSetupControls" data-bridge-setup-host type="text" maxlength="253" placeholder="127.0.0.1"></label>
				<label class="asr-setup-field asr-setup-field-short" data-bridge-setup-network><span>Port (Advanced)</span><input form="asrBridgeSetupControls" data-bridge-setup-port type="number" min="1" max="65535" value="17000"></label>
				<label class="asr-setup-field asr-setup-field-short" data-bridge-setup-module-field><span data-bridge-setup-module-label>Module</span><input form="asrBridgeSetupControls" data-bridge-setup-module type="text" maxlength="1" value="A"></label>
				<?php $setupAmbeSticks = asrSettingsAmbeSticks(); ?>
				<p class="asr-settings-inline-note asr-setup-field-wide" data-bridge-setup-dstar hidden>D-Star needs a USB AMBE vocoder stick, such as a DVMEGA DVstick-30 or ThumbDV, plugged into this node. Enter the reflector and module to link, for example XLX307 module C, and the reflector's address. ASR links to that reflector only; it does not join ircDDB or APRS.</p>
				<label class="asr-setup-field asr-setup-field-wide" data-bridge-setup-dstar hidden><span>AMBE Stick</span><select form="asrBridgeSetupControls" data-bridge-setup-ambe-device><?php if(!$setupAmbeSticks): ?><option value="">No USB stick found. Plug it in and reload this page.</option><?php endif; ?><?php foreach($setupAmbeSticks as $stick): ?><option value="<?php echo asrSettingsH($stick); ?>"><?php echo asrSettingsH(basename($stick)); ?></option><?php endforeach; ?></select><small>One stick serves one bridge.</small></label>
				<label class="asr-setup-field asr-setup-field-short" data-bridge-setup-dstar hidden><span>Stick Speed</span><select form="asrBridgeSetupControls" data-bridge-setup-ambe-speed><option value="auto">Auto</option><option value="460800">460800 (DVstick-30, ThumbDV)</option><option value="230400">230400 (older sticks)</option></select></label>
				<label class="asr-setup-field asr-setup-field-short" data-bridge-setup-dstar hidden><span>This Bridge's Module</span><input form="asrBridgeSetupControls" data-bridge-setup-dstar-module type="text" maxlength="1" value="B"><small>The module letter others see after your callsign. B is usual.</small></label>
				<input form="asrBridgeSetupControls" data-net-main-node type="hidden" value="<?php echo asrSettingsH($setupMainNodeDefault); ?>">
				<div class="asr-net-bridge-setup-fields" data-net-bridge-setup hidden>
					<p><strong>Unified Net Bridge</strong><br>Select only the modes this bridge will use. ASR reserves shared private transport node 1999, runs one selected mode at a time, and keeps each installed mode’s destination separate.</p>
					<div class="asr-net-mode-choices" data-net-mode-choices>
						<strong>Install modes</strong>
						<?php foreach(['dmr'=>'DMR','ysf'=>'YSF','p25'=>'P25','nxdn'=>'NXDN','m17'=>'M17'] as $mode=>$label): $installed = in_array($mode, $setupExistingNetModes, true); $checked = $installed || !$setupExistingNetModes; ?>
						<label><input form="asrBridgeSetupControls" type="checkbox" value="<?php echo $mode; ?>" data-net-mode-choice="<?php echo $mode; ?>"<?php echo $checked ? ' checked' : ''; ?><?php echo $installed ? ' disabled' : ''; ?>> <span><?php echo $label; ?><?php echo $installed ? ' (installed)' : ''; ?></span></label>
						<?php endforeach; ?>
						<small>Installed modes are preserved and are not reinstalled. To add another mode later, rerun this wizard and select the additional mode.</small>
					</div>
					<label><span>Station callsign</span><input form="asrBridgeSetupControls" type="text" data-net-callsign maxlength="10" value="<?php echo asrSettingsH($setupCallsignDefault === 'SCRATCH' ? '' : $setupCallsignDefault); ?>"></label>
					<label><span>DMR ID <small>(DMR, YSF, P25, or NXDN)</small></span><input form="asrBridgeSetupControls" data-net-digital-id type="number" min="1" max="9999999" value="<?php echo $setupDmrIdDefault > 0 ? (int)$setupDmrIdDefault : ''; ?>"></label>
					<fieldset data-net-mode-fields="dmr"><legend>DMR / TGIF Security</legend><p><small>Choose the outgoing talkgroup on the Net Bridge card after installation. No talkgroup is connected during setup.</small></p><label><span>TGIF hotspot ESSID</span><input form="asrBridgeSetupControls" data-net-tgif-essid type="number" min="1" max="99" required placeholder="98"><small>Use a dedicated 01-99 suffix that is not active on another hotspot or production bridge; 98 is the common choice for the Net Bridge.</small></label><label><span>TGIF connection</span><select form="asrBridgeSetupControls" data-net-tgif-auth-mode><option value="secured">Secured (recommended)</option></select><small>The hotspot key connects the bridge; the separate Static TG token lets ASR change talkgroups.</small></label><label><span>TGIF hotspot key</span><input form="asrBridgeSetupControls" data-net-tgif-password type="password" maxlength="128" autocomplete="new-password"><small>Use the hotspot security key for this DMR ID, not your TGIF website password.</small></label><label><span>TGIF Static TG API token</span><input form="asrBridgeSetupControls" data-net-tgif-static-token type="password" maxlength="4096" autocomplete="new-password"><small>Create a device-scoped token for this bridge's exact DMR ID/ESSID in TGIF Self Care. ASR stores it root-only and never displays it.</small></label></fieldset>
					<fieldset data-net-mode-fields="ysf"><legend>YSF</legend><label><span>Reflector name</span><input form="asrBridgeSetupControls" type="text" data-net-ysf-name maxlength="80" value="<?php echo asrSettingsH($setupNetDefaults['ysf']['ysfReflectorName'] ?? ''); ?>"></label><label><span>Five-digit reflector ID</span><input form="asrBridgeSetupControls" type="text" data-net-ysf-destination inputmode="numeric" maxlength="5" value="<?php echo asrSettingsH($setupNetDefaults['ysf']['fixedDestination'] ?? ''); ?>"></label><label><span>Host</span><input form="asrBridgeSetupControls" type="text" data-net-ysf-host maxlength="253" value="<?php echo asrSettingsH($setupNetDefaults['ysf']['reflectorHost'] ?? ''); ?>"></label><label><span>Port</span><input form="asrBridgeSetupControls" data-net-ysf-port type="number" value="<?php echo asrSettingsH($setupNetDefaults['ysf']['reflectorPort'] ?? '42000'); ?>"></label></fieldset>
					<fieldset data-net-mode-fields="p25"><legend>P25</legend><label><span>Destination</span><input form="asrBridgeSetupControls" type="text" data-net-p25-destination inputmode="numeric" value="<?php echo asrSettingsH($setupNetDefaults['p25']['fixedDestination'] ?? ''); ?>"></label><label><span>Host</span><input form="asrBridgeSetupControls" type="text" data-net-p25-host maxlength="253" value="<?php echo asrSettingsH($setupNetDefaults['p25']['reflectorHost'] ?? ''); ?>"></label><label><span>Port</span><input form="asrBridgeSetupControls" data-net-p25-port type="number" value="<?php echo asrSettingsH($setupNetDefaults['p25']['reflectorPort'] ?? '41000'); ?>"></label></fieldset>
					<fieldset data-net-mode-fields="nxdn"><legend>NXDN</legend><label><span>Destination</span><input form="asrBridgeSetupControls" type="text" data-net-nxdn-destination inputmode="numeric" value="<?php echo asrSettingsH($setupNetDefaults['nxdn']['fixedDestination'] ?? ''); ?>"></label><label><span>Host</span><input form="asrBridgeSetupControls" type="text" data-net-nxdn-host maxlength="253" value="<?php echo asrSettingsH($setupNetDefaults['nxdn']['reflectorHost'] ?? ''); ?>"></label><label><span>Port</span><input form="asrBridgeSetupControls" data-net-nxdn-port type="number" value="<?php echo asrSettingsH($setupNetDefaults['nxdn']['reflectorPort'] ?? '41400'); ?>"></label></fieldset>
					<fieldset data-net-mode-fields="m17"><legend>M17</legend><label><span>Reflector</span><input form="asrBridgeSetupControls" type="text" data-net-m17-reflector maxlength="7" value="<?php echo asrSettingsH($setupNetDefaults['m17']['m17Reflector'] ?? ''); ?>"></label><label><span>Module</span><input form="asrBridgeSetupControls" type="text" data-net-m17-module maxlength="1" value="<?php echo asrSettingsH($setupNetDefaults['m17']['m17Module'] ?? 'A'); ?>"></label><label><span>Host</span><input form="asrBridgeSetupControls" type="text" data-net-m17-host maxlength="253" value="<?php echo asrSettingsH($setupNetDefaults['m17']['m17Host'] ?? ''); ?>"></label><label><span>Port</span><input form="asrBridgeSetupControls" data-net-m17-port type="number" value="<?php echo asrSettingsH($setupNetDefaults['m17']['m17Port'] ?? '17000'); ?>"></label></fieldset>
				</div>
			</div>
			<p class="asr-settings-inline-note" data-bridge-setup-note>Net Bridge provisions only the modes you select as one operator-selectable bridge. Standard bridges remain available for fixed destinations.</p>			<p class="asr-settings-inline-note" data-bridge-restart-note>Installing a new bridge briefly interrupts active AllStar connections while the node is registered.</p>
			<div class="asr-settings-actions"><button form="asrBridgeSetupControls" type="button" data-bridge-setup-preview>Check Setup</button><button form="asrBridgeSetupControls" type="button" data-bridge-setup-install disabled hidden>Install Bridge</button><button form="asrBridgeSetupControls" type="button" data-bridge-setup-cancel>Cancel</button></div>
			<div class="asr-bridge-setup-status" data-bridge-setup-output aria-live="polite" hidden></div>
		</div>
		<p class="asr-settings-inline-note">After saving bridge changes, refresh the main ASR page. If an old name remains, perform a hard refresh: Ctrl+Shift+R on Windows/Linux or Command+Shift+R on Mac. On a phone, close the ASR tab and reopen it.</p>
		<p class="asr-settings-help-action"><a class="asr-settings-help-button" href="<?php echo asrSettingsH(asrSettingsWebPath('asr-instructions/#bridge-cards')); ?>">Open Full Reimagined Help</a></p>

	</section>

	<section class="asr-settings-section is-collapsed" data-settings-section="station-filters"<?php echo asrSettingsModernHidden('appearance', $modernSettingsSection); ?>>
		<div class="asr-settings-section-heading"><button class="asr-settings-section-toggle" type="button" aria-expanded="false">Station Display Filters <span class="asr-settings-toggle-icon" aria-hidden="true">+</span></button></div>
		<label class="asr-settings-check asr-option-row">
			<input name="filterServiceStations" type="checkbox" value="1"<?php echo $filterServiceStations ? ' checked' : ''; ?>>
			<span>Hide service, probe, and filtered stations from bridge client and activity lists</span>
		</label>
		<p class="asr-settings-inline-note">ASR’s built-in list currently includes RFCKRD0, YSF-LIVE, KF0WSS, SRVPROB (and names that start with it, such as SRVPROBA), and M7TEST. This changes display only; it does not kick or ban stations.</p>
		<div class="asr-settings-row">
			<label for="filteredStations">Custom Filtered Stations</label>
			<textarea id="filteredStations" name="filteredStations" rows="5" maxlength="1024" placeholder="One station per line"><?php echo asrSettingsH(implode("\n", $filteredStations)); ?></textarea>
		</div>
		<p class="asr-settings-inline-note">Add one exact station identity per line. Remove a station by deleting its line, then save Appearance Settings. Up to 64 custom entries are supported.</p>
	</section>

	<?php if($modernSettings): ?>
	<section class="asr-settings-section is-collapsed" data-settings-section="display-performance"<?php echo asrSettingsModernHidden('appearance', $modernSettingsSection); ?>>
		<div class="asr-settings-section-heading"><button class="asr-settings-section-toggle" type="button" aria-expanded="false">Display Performance <span class="asr-settings-toggle-icon" aria-hidden="true">+</span></button></div>
		<label class="asr-settings-check asr-option-row">
			<input name="lowPowerMode" type="checkbox" value="1"<?php echo $lowPowerMode ? ' checked' : ''; ?>>
			<span>Low-Power Node Mode</span>
		</label>
		<p class="asr-settings-inline-note">Reduces node-side polling on resource-constrained hosts. Viewer performance is controlled per browser under Menu → Theme.</p>
	</section>
	<?php endif; ?>

	<section class="asr-settings-section is-collapsed" data-settings-section="bridge-help"<?php echo $modernSettings ? ' hidden' : ''; ?>>
		<div class="asr-settings-section-heading"><button class="asr-settings-section-toggle" type="button" aria-expanded="false">Bridge Setup Help <span class="asr-settings-toggle-icon" aria-hidden="true">+</span></button></div>
		<div class="asr-setup-help-grid">
			<section>
				<h2>Before Adding a Card</h2>
				<p>Use Add Bridge for guided installation of M17, P25, NXDN, YSF, DMR (TGIF and other networks), D-Star (with a USB AMBE stick), Zello, or QSO One Beacon on a supported ASL3 host. The wizard detects the host, allocates a private bridge node and ports, previews the exact changes, installs the required runtime, verifies startup, and rolls back a failed apply. Add Existing Bridge Card is only for a bridge that is already installed and working.</p>
			</section>
			<section>
				<h2>Card Basics</h2>
				<p>Choose the card type, enter the bridge ID and node, then set the card and Connection Status names. Leave Connected Client Source disabled unless the bridge provides a real JSON file or API.</p>
			</section>
			<section>
				<h2>Unified Net Bridge</h2>
				<p>Use the unified Net Bridge wizard to install the desired modes on a supported native host. It reserves private node 1999; only the selected mode runs. For DMR, use the correct TGIF identity and authorized credentials.</p>
			</section>
		</div>
		<p class="asr-settings-help-action"><a class="asr-settings-help-button" href="<?php echo asrSettingsH(asrSettingsWebPath('asr-instructions/#bridge-setup')); ?>">Read Detailed Bridge Setup Help</a></p>
	</section>

	<section class="asr-settings-section is-collapsed" data-settings-section="bridge-diagnostics"<?php echo asrSettingsModernHidden('bridges', $modernSettingsSection); ?>>
		<div class="asr-settings-section-heading"><button class="asr-settings-section-toggle" type="button" aria-expanded="false">Bridge Diagnostics <span class="asr-settings-toggle-icon" aria-hidden="true">+</span></button></div>
		<p class="asr-settings-help">Read-only checks for bridge display, client collection, and common bridge service hints. The optional feed is an additional per-bridge JSON or API input; automatic bridge tracking can work without one.</p>
		<div id="asr-bridge-diagnostics" class="asr-bridge-diagnostics" data-loading="Loading bridge diagnostics...">Loading bridge diagnostics...</div>
	</section>

	<section class="asr-settings-section is-collapsed" data-settings-section="lookup-map"<?php echo asrSettingsModernHidden('lookup', $modernSettingsSection); ?>>
		<div class="asr-settings-section-heading"><button class="asr-settings-section-toggle" type="button" aria-expanded="false">Lookup / Map <span class="asr-settings-toggle-icon" aria-hidden="true">+</span></button></div>
		<p class="asr-settings-help">Optional QRZ credentials for lookup and map enrichment. These are stored only on the node and are not sent to the browser bundle.</p>
		<div class="asr-settings-secret-grid">
			<label><span>QRZ Username</span><input name="qrzUsername" type="text" value="<?php echo asrSettingsH($qrzSecrets['username'] ?? ''); ?>"></label>
			<label><span>QRZ Password</span><input name="qrzPassword" type="password" placeholder="<?php echo !empty($qrzSecrets['password']) ? 'Saved - leave blank to keep existing' : ''; ?>"></label>
		</div>
		<p class="asr-settings-inline-note">The password field stays blank after saving. Enter a new value only when changing it.</p>
	</section>

	<section class="asr-settings-section is-collapsed" data-settings-section="access"<?php echo asrSettingsModernHidden('access', $modernSettingsSection); ?>>
		<div class="asr-settings-section-heading"><button class="asr-settings-section-toggle" type="button" aria-expanded="false">Access <span class="asr-settings-toggle-icon" aria-hidden="true">+</span></button></div>
		<label class="asr-settings-check">
			<input name="requireLogin" type="checkbox" value="1"<?php echo $requireLogin ? ' checked' : ''; ?>>
			<span><strong>Require login to view ASR</strong><small>Protects the redesigned dashboard and ASR API.</small></span>
		</label>
		<label class="asr-settings-check">
			<input name="requireAllScanLogin" type="checkbox" value="1"<?php echo $requireAllScanLogin ? ' checked' : ''; ?>>
			<span><strong>Require login to view AllScan</strong><small>Controls the stock AllScan public-access permission.</small></span>
		</label>
		<?php if(!$modernSettings): ?>
		<label class="asr-settings-check">
			<input name="lowPowerMode" type="checkbox" value="1"<?php echo $lowPowerMode ? ' checked' : ''; ?>>
			<span>Low-Power Node Mode</span>
		</label>
		<p class="asr-settings-inline-note">Reduces node-side polling on resource-constrained hosts. Viewer performance is controlled per browser under Menu → Theme.</p>
		<?php endif; ?>
	</section>

	<?php if($modernSettings): ?>
	<section class="asr-settings-section is-collapsed" data-settings-section="administrator-tools"<?php echo asrSettingsModernHidden('access', $modernSettingsSection); ?>>
		<div class="asr-settings-section-heading"><button class="asr-settings-section-toggle" type="button" aria-expanded="false">Administrator Tools <span class="asr-settings-toggle-icon" aria-hidden="true">+</span></button></div>
		<p class="asr-settings-help">User accounts and original AllScan configuration remain permission-controlled administrator tools.</p>
		<div class="asr-settings-link-grid">
			<button type="button" data-open-admin-modal="users"><strong>Users</strong><span>Add or edit permitted user accounts</span></button>
			<button type="button" data-open-admin-modal="config"><strong>Advanced Configuration</strong><span>Node identity, connection, and expert AllScan values</span></button>
			<button type="button" data-open-admin-modal="performance"><strong>Performance Stats</strong><span>Live, read-only node performance</span></button>
		</div>
	</section>

	<section class="asr-settings-section" data-settings-section="software-update"<?php echo asrSettingsModernHidden('system', $modernSettingsSection); ?>>
		<div class="asr-settings-section-heading"><button class="asr-settings-section-toggle" type="button" aria-expanded="true">Software Update <span class="asr-settings-toggle-icon" aria-hidden="true">−</span></button></div>
		<div class="asr-system-version-card"><span>Currently installed</span><strong><?php echo asrSettingsH($currentAsrVersion); ?></strong><small data-release-status>Checking update status…</small></div>
		<p class="asr-settings-help">Check for a verified ASR release and create a rollback backup automatically before installation.</p>
		<p class="asr-settings-help-action"><a class="asr-settings-help-button" href="<?php echo asrSettingsH(asrSettingsWebPath('?updateAsr=1')); ?>">Check for ASR Updates</a></p>
	</section>
	<?php endif; ?>


    <section class="asr-settings-section" data-settings-section="configuration-backup"<?php echo asrSettingsModernHidden('system', $modernSettingsSection); ?>>
        <div class="asr-settings-section-heading"><button class="asr-settings-section-toggle" type="button" aria-expanded="true">Configuration Backup &amp; Recovery <span class="asr-settings-toggle-icon" aria-hidden="true">−</span></button></div>
        <p class="asr-settings-help">Encrypted ASR configuration backups are separate from software rollback and full-system backups. Download an encrypted backup or validate an existing archive. Use the local utility for offline recovery. Full live restoration and migration are not yet supported.</p>
        <?php if($backupInspectionAvailable): ?>
        <h3>Create encrypted backup</h3>
        <p class="asr-settings-inline-note">Choose a strong unique passphrase and keep it separately. Backups may contain credentials. There is no passphrase recovery. On HTTP, ASR encrypts passphrases in the browser before submission; use HTTPS on networks where an active attacker could replace this page.</p>
        <label><span>New backup passphrase</span><input form="asrBackupCreateForm" data-backup-secret="backupCreatePassphrase" type="password" autocomplete="new-password" minlength="16" maxlength="1024" required></label>
        <label><span>Repeat passphrase</span><input form="asrBackupCreateForm" data-backup-secret="backupCreateRepeat" type="password" autocomplete="new-password" minlength="16" maxlength="1024" required></label>
        <?php if(!$backupRequestIsHttps): ?><label><span>Administrator account password</span><input form="asrBackupCreateForm" data-backup-secret="adminPassword" type="password" autocomplete="current-password" minlength="6" maxlength="16" required><small>Required over HTTP because the login cookie alone is not transport-protected.</small></label><?php endif; ?>
        <?php foreach(asrSettingsBackupFavoriteNames() as $name): ?>
        <label class="asr-settings-check"><input form="asrBackupCreateForm" type="checkbox" name="backupFavorites[]" value="<?php echo asrSettingsH($name); ?>" checked><span><?php echo asrSettingsH($name); ?></span></label>
        <?php endforeach; ?>
        <p><button form="asrBackupCreateForm" type="submit">Download Encrypted Backup</button></p>
        <h3>Validate existing backup</h3>

        <label><span>Encrypted backup (.asrb)</span><input form="asrBackupInspectForm" name="backupInspectArchive" type="file" accept=".asrb" required></label>
        <label><span>Backup passphrase</span><input form="asrBackupInspectForm" data-backup-secret="backupInspectPassphrase" type="password" autocomplete="off" maxlength="1024" required></label>
        <?php if(!$backupRequestIsHttps): ?><label><span>Administrator account password</span><input form="asrBackupInspectForm" data-backup-secret="adminPassword" type="password" autocomplete="current-password" minlength="6" maxlength="16" required></label><?php endif; ?>
        <p data-backup-transport-status role="status" class="asr-settings-inline-note"></p>
        <p class="asr-settings-inline-note">Maximum archive size: 8 MB, subject to server limits. Inspection verifies the archive without restoring settings or displaying credentials.</p>
        <p><button form="asrBackupInspectForm" type="submit" name="asrAction" value="inspect-encrypted-backup">Validate Encrypted Backup</button>
        <button form="asrBackupInspectForm" type="submit" name="asrAction" value="preview-display-backup">Preview Display Restore</button></p>
        <?php if(is_array($backupDisplayPlan) && !empty($backupDisplayPlan['changedFields'])): ?>
        <p class="asr-settings-inline-note">The preview is limited to the header title, friendly-name preference and low-power mode. Select the same archive and enter its passphrase again to confirm.</p>
        <ul><?php foreach($backupDisplayPlan['changedFields'] as $field): ?><li><?php echo asrSettingsH($field); ?></li><?php endforeach; ?></ul>
        <label class="asr-settings-check"><input form="asrBackupInspectForm" type="checkbox" name="backupDisplayConfirmed" value="1"><span>Replace the displayed preferences only. Keep all bridge and access settings.</span></label>
        <p><button form="asrBackupInspectForm" type="submit" name="asrAction" value="restore-display-backup">Restore Display Preferences</button></p>
        <?php elseif(is_array($backupDisplayPlan)): ?>
        <p role="status" class="asr-backup-feedback asr-backup-feedback--success">The supported display preferences already match.</p>
        <?php endif; ?>
        <?php else: ?>
        <p class="asr-settings-inline-note">Browser backup operations require the installed backup utility and, over HTTP, its local passphrase-protection key. Use HTTPS or the local utility if unavailable.</p>
        <?php endif; ?>
        <?php if($backupInspectionError !== ''): ?>
        <p role="alert" class="asr-backup-feedback asr-backup-feedback--error"><?php echo asrSettingsH($backupInspectionError); ?></p>
        <?php elseif($backupRestoreSuccess !== ''): ?>
        <p role="status" class="asr-backup-feedback asr-backup-feedback--success"><?php echo asrSettingsH($backupRestoreSuccess); ?></p>
        <?php elseif(is_array($backupInspection)): ?>
        <div role="status" class="asr-system-version-card asr-backup-feedback asr-backup-feedback--success">
            <strong>Encrypted backup validated</strong>
            <span>ASR version: <?php echo asrSettingsH($backupInspection['asrVersion'] ?? ''); ?></span>
            <span>Created: <?php echo asrSettingsH($backupInspection['createdUtc'] ?? ''); ?></span>
            <span>Bridge definitions: <?php echo (int)($backupInspection['bridgeCount'] ?? 0); ?></span>
            <span>Platform: <?php echo asrSettingsH($backupInspection['system'] ?? ''); ?> / <?php echo asrSettingsH($backupInspection['architecture'] ?? ''); ?></span>
            <small>Validation only. No settings changed.</small>
        </div>
        <?php endif; ?>
    </section>

	<section class="asr-settings-section asr-rollback-section is-collapsed" data-settings-section="rollback"<?php echo asrSettingsModernHidden('system', $modernSettingsSection); ?>>
		<div class="asr-settings-section-heading"><button class="asr-settings-section-toggle" type="button" aria-expanded="false">Roll Back ASR Version <span class="asr-settings-toggle-icon" aria-hidden="true">+</span></button></div>
		<p class="asr-settings-help">Restore one of the five newest valid rollback targets, including a different AllScan backend within the same ASR version. Users, Favorites, the database, Settings, bridge configuration, map cache, and protected secrets are preserved.</p>
		<div class="asr-rollback-current">
			<span>Currently installed</span>
			<strong><?php echo asrSettingsH($currentAsrVersion); ?></strong>
		</div>
		<div class="asr-rollback-controls">
			<label for="asrRollbackSelect">
				<span>Previous Version</span>
				<select id="asrRollbackSelect"<?php echo (empty($rollbackCandidates) && !$rollbackContainerOffer) ? ' disabled' : ''; ?>>
					<option value="">Select a previous version</option>
					<?php if($rollbackContainerOffer): ?>
						<option value="container" data-version="<?php echo asrSettingsH($rollbackContainerOffer['label']); ?>"><?php echo asrSettingsH($rollbackContainerOffer['label']); ?></option>
					<?php endif; ?>
					<?php foreach($rollbackCandidates as $candidate): ?>
						<option value="<?php echo asrSettingsH($candidate['id']); ?>" data-version="<?php echo asrSettingsH($candidate['label']); ?>"><?php echo asrSettingsH($candidate['label']); ?></option>
					<?php endforeach; ?>
				</select>
			</label>
			<button id="asrRollbackReview" class="asr-rollback-button" type="button" disabled>Roll Back to Selected Version</button>
		</div>
		<?php if($rollbackListError): ?>
			<p class="asr-rollback-status"><?php echo asrSettingsH($rollbackListError); ?></p>
		<?php elseif(empty($rollbackCandidates) && !$rollbackContainerOffer): ?>
			<p class="asr-rollback-status">No valid previous ASR versions are currently available.</p>
		<?php endif; ?>

		<div class="asr-update-recovery-tools">
			<div><strong>Recovery Tools</strong><p>Use this only after a reboot, power loss, or crash interrupts an update.</p></div>
			<button id="asrUpdateRecoveryCheck" class="asr-update-recovery-button" type="button">Check for Interrupted Update</button>
			<span id="asrUpdateRecoveryStatus" class="asr-rollback-status" role="status" aria-live="polite"></span>
		</div>
		<p class="asr-settings-inline-note">Normal update failures are handled automatically. Detailed recovery instructions appear only when needed.</p>
		<p class="asr-rollback-warning"><strong>Important:</strong> After confirming a rollback, keep this page open. Do not reload it, close it, use the browser Back button, or navigate elsewhere. Wait for the <strong>Rollback Completed</strong> confirmation, then select <strong>OK</strong> to return to the main dashboard. Rollback has its own action, and unsaved Settings changes will not be saved.</p>
	</section>

	<p class="asr-reimagined-submit"<?php echo $modernCanSave ? '' : ' hidden'; ?>>
		<input type="submit" name="Submit" value="<?php echo asrSettingsH($settingsSaveLabel); ?>">
		<span>This action saves changes in the current Settings category.</span>
	</p>
</form>
<!-- Guided setup uses its own fetch requests, never the Settings save. -->
<form id="asrBridgeSetupControls" hidden></form>
<?php if($modernSettings): ?>
<div id="asrBridgeEditorDialog" class="asr-settings-modal" role="dialog" aria-modal="true" aria-labelledby="asrBridgeEditorTitle" hidden>
	<div class="asr-settings-modal-card asr-bridge-editor-modal-card"><header><div><span class="asr-settings-eyebrow">Bridge configuration</span><h2 id="asrBridgeEditorTitle">Configure Bridge</h2></div><button type="button" class="asr-modal-close" aria-label="Close bridge editor">×</button></header><div class="asr-settings-modal-body" data-bridge-editor-host></div><footer><span class="asr-modal-save-scope">Saves every unsaved change on the Bridges page.</span><button type="button" data-bridge-cancel>Cancel</button><button type="submit" form="asrReimaginedSettingsForm" name="Submit" value="<?php echo SAVE_REIMAGINED_SETTINGS; ?>" class="asr-primary-action">Save All Bridge Changes</button></footer></div>
</div>
<div id="asrBridgeHelpDialog" class="asr-settings-modal" role="dialog" aria-modal="true" aria-labelledby="asrBridgeHelpTitle" hidden>
	<div class="asr-settings-modal-card"><header><h2 id="asrBridgeHelpTitle">Bridge Setup Help</h2><button type="button" class="asr-modal-close" aria-label="Close bridge setup help">×</button></header><div class="asr-settings-modal-body asr-help-modal-content"><section><h3>Before adding a bridge</h3><p>Use Add Bridge for a guided managed installation; ASR allocates the private node and ports, previews the changes, installs the runtime, verifies it, and rolls back a failed apply. Add Existing Bridge Card is only for software that is already installed and working.</p></section><div class="asr-mode-help-grid"><section><h3>DMR</h3><p>Pick the DMR network in the guided setup (TGIF, System X, AmComm, VKDMR, FreeDMR, DMR+ or custom). Each DMR bridge keeps its own network, server and password. Enter the actual audio talkgroup in the guided DMR setup. Rerun Standard DMR/TGIF setup to change it; Session Talkgroup changes only the displayed TGIF roster.</p></section><section><h3>YSF</h3><p>You need the exact published reflector name, five-digit ID, host, and port, such as US-KE7WIL-YSF. Import a host list only for a tunable YSF Net Bridge.</p></section><section><h3>P25 and NXDN</h3><p>You need the numeric destination or talkgroup assigned by that network. ASR manages controls only when the gateway backend is installed and verified.</p></section><section><h3>M17</h3><p>You need a reflector such as M17-WIL and its one-letter module. Host and port normally come from the reflector operator or installer.</p></section><section><h3>D-Star</h3><p>You need a USB AMBE stick (for example a DVMEGA DVstick-30 or ThumbDV) plugged into this node, a reflector such as XLX307, XRF757, DCS006 or REF030, its module letter and its address. REF reflectors also need a callsign registered for D-Star. If the stick is unplugged, the bridge card says so and audio resumes when it is plugged back in.</p></section><section><h3>QSO One Beacon</h3><p>Use an authorized QSO One link key or official installer command. ASR runs the official installer, never retains the key, and asks separately before activation or an Asterisk restart.</p></section><section><h3>Zello</h3><p>ASR can manage an authorized external Zello runtime using a dedicated account and developer credentials. The runtime is not bundled. Never use the same account in two active clients. The Developer Issuer and Developer Private Key come from your developer account on Zello's developer site (developers.zello.com): create or open your developer credentials there, copy the issuer value, and paste the private key (the PEM text that starts with BEGIN PRIVATE KEY). The username, password and channel are the dedicated Zello bridge account's own. On a Docker node the Zello choice stays greyed out until the host has been updated once by an administrator; after that it works like any other node.</p></section></div><section><h3>Standard, Net, and display-only</h3><p>A Standard bridge stays on one destination. A Net Bridge lets you select only the modes you need and switch among those installed modes; only one runs at a time. Display-only means ASR monitors an externally installed service but does not operate it.</p></section><p><a href="<?php echo asrSettingsH(asrSettingsWebPath('asr-instructions/#bridge-setup')); ?>" target="_blank" rel="noopener noreferrer">Open detailed setup reference in a new tab</a></p></div></div>
</div>
<div id="asrAdminDialog" class="asr-settings-modal" role="dialog" aria-modal="true" aria-labelledby="asrAdminDialogTitle" hidden>
	<div class="asr-settings-modal-card asr-admin-modal-card"><header><h2 id="asrAdminDialogTitle">Administrator Tool</h2><button type="button" class="asr-modal-close" aria-label="Close administrator tool">×</button></header><div class="asr-settings-modal-body" data-admin-modal-body></div></div>
</div>
<?php endif; ?>


<form id="asrBackupCreateForm" method="post" action=""<?php if(is_array($backupTransportPublicKey)): ?> data-backup-transport-modulus="<?php echo asrSettingsH($backupTransportPublicKey['modulus']); ?>" data-backup-transport-exponent="<?php echo asrSettingsH($backupTransportPublicKey['exponent']); ?>"<?php endif; ?>>
    <input type="hidden" name="asrAction" value="create-encrypted-backup">
    <input type="hidden" name="backupCreateCsrf" value="<?php echo asrSettingsH($saveCsrfToken); ?>">
</form>
<form id="asrBackupInspectForm" method="post" action="" enctype="multipart/form-data"<?php if(is_array($backupTransportPublicKey)): ?> data-backup-transport-modulus="<?php echo asrSettingsH($backupTransportPublicKey['modulus']); ?>" data-backup-transport-exponent="<?php echo asrSettingsH($backupTransportPublicKey['exponent']); ?>"<?php endif; ?>>
    <?php if(is_array($backupDisplayPlan)): ?><input type="hidden" name="backupDisplayDigest" value="<?php echo asrSettingsH($backupDisplayPlan['confirmation'] ?? ''); ?>"><?php endif; ?>
    <input type="hidden" name="backupInspectCsrf" value="<?php echo asrSettingsH($saveCsrfToken); ?>">
</form>
<form id="asrRollbackForm" class="asr-rollback-hidden-form" method="post" action="">
	<input type="hidden" name="asrAction" value="queue-rollback">
	<input id="asrRollbackId" type="hidden" name="rollbackId" value="">
	<input type="hidden" name="rollbackCsrf" value="<?php echo asrSettingsH($rollbackCsrfToken); ?>">
	<input id="asrRollbackConfirmation" type="hidden" name="rollbackConfirmation" value="">
</form>
<div id="asrRollbackDialog" class="asr-rollback-dialog" role="dialog" aria-modal="true" aria-labelledby="asrRollbackDialogTitle" hidden>
	<div class="asr-rollback-dialog-card">
		<h2 id="asrRollbackDialogTitle">Confirm ASR Rollback</h2>
		<div class="asr-rollback-version-change" aria-label="Rollback version change">
			<div><span>Current version</span><strong><?php echo asrSettingsH($currentAsrVersion); ?></strong></div>
			<span class="asr-rollback-arrow" aria-hidden="true">→</span>
			<div><span>Restore version</span><strong id="asrRollbackTargetVersion"></strong></div>
		</div>
		<p>ASR will create a fresh safety backup and then restore the selected version. Asterisk and bridge services should not be restarted.</p>
		<p class="asr-rollback-dialog-warning"><strong>Keep this page open after starting the rollback.</strong> Do not reload it, close it, use the browser Back button, or navigate elsewhere. Wait for the <strong>Rollback Completed</strong> confirmation, then select <strong>OK</strong> to return to the main dashboard. Unsaved settings edits on this page will not be saved.</p>
		<div class="asr-rollback-dialog-actions">
			<button id="asrRollbackCancel" type="button">Cancel</button>
			<button id="asrRollbackConfirm" class="asr-rollback-button" type="button">Confirm Rollback</button>
		</div>
	</div>
</div>
<div id="asrRollbackCompleteDialog" class="asr-rollback-dialog" role="alertdialog" aria-modal="true" aria-labelledby="asrRollbackCompleteTitle" aria-describedby="asrRollbackCompleteMessage" hidden>
	<div class="asr-rollback-dialog-card asr-rollback-complete-card">
		<h2 id="asrRollbackCompleteTitle">Rollback Completed</h2>
		<p id="asrRollbackCompleteMessage"><strong id="asrRollbackCompletedVersion">The selected ASR version</strong> was restored successfully.</p>
		<p>The rollback is finished. Select OK to return to the main ASR dashboard.</p>
		<div class="asr-rollback-dialog-actions">
			<button id="asrRollbackCompleteOk" class="asr-rollback-complete-button" type="button">OK</button>
		</div>
	</div>
</div>
<?php if($modernSettings): ?>
	</main>
</div>
<?php endif; ?>
<template id="asr-bridge-row-template-progressive"><?php asrSettingsBridgePanel([], [], [], []); ?></template>
<script>
(function () {
	var asrBase = <?php echo json_encode(rtrim($urlbase, '/'), JSON_UNESCAPED_SLASHES); ?>;
	var form = document.querySelector('.asr-reimagined-settings-form');
	var table = document.querySelector('.asr-bridge-settings-table');
	var template = document.getElementById('asr-bridge-row-template-progressive');
	var addButton = document.querySelector('.asr-add-bridge-button');
	var setupButton = document.querySelector('.asr-setup-bridge-button');
	var setupPanel = document.querySelector('[data-bridge-setup-panel]');
	var setupControls = document.getElementById('asrBridgeSetupControls');
	if(setupControls) setupControls.addEventListener('submit', function(event) { event.preventDefault(); });
	var setupCancel = document.querySelector('[data-bridge-setup-cancel]');
	var setupPreview = document.querySelector('[data-bridge-setup-preview]');
	var setupInstall = document.querySelector('[data-bridge-setup-install]');
	var setupOutput = document.querySelector('[data-bridge-setup-output]');
	var setupMode = document.querySelector('[data-bridge-setup-mode]');
	var setupPath = document.querySelector('[data-bridge-setup-path]');
	var setupFields = {
		setupBridgeId: document.querySelector('[data-bridge-setup-id]'),
		setupTitle: document.querySelector('[data-bridge-setup-title]'),
		setupBridgeNode: document.querySelector('[data-bridge-setup-node]'),
		setupCallsign: document.querySelector('[data-bridge-setup-callsign]'),
		setupReflector: document.querySelector('[data-bridge-setup-reflector]'),
		setupDigitalId: document.querySelector('[data-bridge-setup-digital-id]'),
		setupDestination: document.querySelector('[data-bridge-setup-destination]'),
		setupTgifAuthMode: document.querySelector('[data-bridge-setup-tgif-auth-mode]'),
		setupTgifEssid: document.querySelector('[data-bridge-setup-tgif-essid]'),
		setupDmrTimeslot: document.querySelector('[data-bridge-setup-dmr-timeslot]'),
		setupDmrToAslGainDb: document.querySelector('[data-bridge-setup-dmr-to-asl-gain]'),
		setupAslToDmrGainDb: document.querySelector('[data-bridge-setup-asl-to-dmr-gain]'),
		setupDmrUsername: document.querySelector('[data-bridge-setup-dmr-username]'),
		setupDmrNetwork: document.querySelector('[data-bridge-setup-dmr-network]'),
		setupDmrOptions: document.querySelector('[data-bridge-setup-dmr-options]'),
		setupTgifPassword: document.querySelector('[data-bridge-setup-tgif-password]'),
		setupBeaconLinkKey: document.querySelector('[data-bridge-setup-beacon-key]'),
		setupZelloUsername: document.querySelector('[data-bridge-setup-zello-username]'),
		setupZelloPassword: document.querySelector('[data-bridge-setup-zello-password]'),
		setupZelloChannel: document.querySelector('[data-bridge-setup-zello-channel]'),
		setupZelloIssuer: document.querySelector('[data-bridge-setup-zello-issuer]'),
		setupZelloWsEndpoint: document.querySelector('[data-bridge-setup-zello-ws-endpoint]'),
		setupZelloPrivateKey: document.querySelector('[data-bridge-setup-zello-private-key]'),
		setupHost: document.querySelector('[data-bridge-setup-host]'),
		setupPort: document.querySelector('[data-bridge-setup-port]'),
		setupModule: document.querySelector('[data-bridge-setup-module]'),
		setupDstarModule: document.querySelector('[data-bridge-setup-dstar-module]'),
		setupAmbeDevice: document.querySelector('[data-bridge-setup-ambe-device]'),
		setupAmbeSpeed: document.querySelector('[data-bridge-setup-ambe-speed]'),
		setupMainNode: document.querySelector('[data-net-main-node]'),
		setupNetCallsign: document.querySelector('[data-net-callsign]'),
		setupNetDigitalId: document.querySelector('[data-net-digital-id]'),
		setupNetTgifEssid: document.querySelector('[data-net-tgif-essid]'),
		setupNetTgifAuthMode: document.querySelector('[data-net-tgif-auth-mode]'),
		setupNetTgifPassword: document.querySelector('[data-net-tgif-password]'),
		setupNetTgifStaticToken: document.querySelector('[data-net-tgif-static-token]'),
		setupNetYsfName: document.querySelector('[data-net-ysf-name]'),
		setupNetYsfDestination: document.querySelector('[data-net-ysf-destination]'),
		setupNetYsfHost: document.querySelector('[data-net-ysf-host]'), setupNetYsfPort: document.querySelector('[data-net-ysf-port]'),
		setupNetP25Destination: document.querySelector('[data-net-p25-destination]'), setupNetP25Host: document.querySelector('[data-net-p25-host]'), setupNetP25Port: document.querySelector('[data-net-p25-port]'),
		setupNetNxdnDestination: document.querySelector('[data-net-nxdn-destination]'), setupNetNxdnHost: document.querySelector('[data-net-nxdn-host]'), setupNetNxdnPort: document.querySelector('[data-net-nxdn-port]'),
		setupNetM17Reflector: document.querySelector('[data-net-m17-reflector]'), setupNetM17Host: document.querySelector('[data-net-m17-host]'), setupNetM17Port: document.querySelector('[data-net-m17-port]'), setupNetM17Module: document.querySelector('[data-net-m17-module]')	};
	var setupCallsign = setupFields.setupCallsign;
	var setupId = setupFields.setupBridgeId;
	var setupTitle = setupFields.setupTitle;
	var setupDmrNetwork = document.querySelector('[data-bridge-setup-dmr-network]');
	var dmrServerCatalog = <?php echo json_encode(asrSettingsDmrServerCatalog(), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE); ?>;
	var dmrOptionDefaults = {dmrplus: 'StartRef=4000;RelinkTime=15;UserLink=1;', vkdmr: 'StartRef=4000;RelinkTime=15;UserLink=1;'};
	// A value ASR filled in is replaced when the network or server changes; a value the user typed never is.
	function dmrServerKey(network) { return network === 'custom' ? 'adn' : network; } // Custom DMR Network offers the ADN servers (and Other)
	function dmrServersFor(network, isDmr, path) { return isDmr ? (dmrServerCatalog[dmrServerKey(network)] || []) : []; }
	function refreshKeepTg() {
		var box = document.querySelector('[data-bridge-setup-keep-tg]');
		var help = document.querySelector('[data-bridge-setup-keep-tg-help]');
		var options = setupFields.setupDmrOptions;
		if(!box || !options) return;
		if(!help.dataset.plain) help.dataset.plain = help.textContent;
		help.textContent = help.dataset.plain;
		var auto = options.dataset.keepAuto || '';
		if(!box.checked) { if(auto !== '' && options.value === auto) { options.value = ''; options.dataset.auto = ''; } options.dataset.keepAuto = ''; return; }
		var tg = parseInt(setupFields.setupDestination ? setupFields.setupDestination.value : '', 10);
		var slot = parseInt(setupFields.setupDmrTimeslot ? setupFields.setupDmrTimeslot.value : '', 10) === 1 ? 1 : 2;
		var wanted = tg > 0 ? 'TS' + slot + '=' + tg + ';' : '';
		if(options.value === '' || options.value === auto) { options.value = wanted; options.dataset.auto = wanted; options.dataset.keepAuto = wanted; }
		else help.textContent = 'Network Options already has your own text, so it was left alone. Add ' + (wanted || 'TS2=<talkgroup>;') + ' there yourself if you want it.';
	}
	function autoSet(input, value) {
		if(!input) return;
		if(input.value === '' || input.value === (input.dataset.auto || '')) { input.value = value; input.dataset.auto = value; }
	}
	var setupTgifAuthMode = setupFields.setupTgifAuthMode;
	var setupPlanDigest = '';
	var beaconPreview = null;
	var bridgeSettingsReloadRequired = false;
	var bridgeInstallInProgress = false;
	var initialSettingsSnapshot = '';
	function settingsSnapshot() {
		return form ? JSON.stringify(Array.from(new FormData(form).entries())) : '';
	}
	function refreshProvisionedSettings() {
		if(settingsSnapshot() !== initialSettingsSnapshot &&
			!window.confirm('Bridge installation is saved. Reload Settings and discard unrelated unsaved Settings changes?')) return;
		if(form) form.dispatchEvent(new Event('asr:settings-discard-confirmed'));
		var refreshUrl = new URL(window.location.href);
		refreshUrl.searchParams.set('asrSetupRefresh', String(Date.now()));
		window.location.replace(refreshUrl.href); // bridge setup refresh (GET, never replay a previous POST)
	}
	if(form) form.addEventListener('submit', function(event) {
		if(!bridgeSettingsReloadRequired && !bridgeInstallInProgress) return;
		event.preventDefault();
		if(bridgeInstallInProgress) {
			window.alert('Bridge installation is in progress. Wait for it to finish before saving.');
			return;
		}
		refreshProvisionedSettings();
	});

	var beaconRestartApproved = false;
	var beaconDownloadApproved = false;
	var setupLastRequestId = '';
	var deletionConfirmations = document.getElementById('asrBridgeDeletionConfirmations');
	if(deletionConfirmations) {
		// A browser may bring back an earlier page's hidden value; confirmations only ever come from this page.
		deletionConfirmations.value = '[]';
		if(form) form.addEventListener('submit', function() {
			var kept = [];
			try { kept = JSON.parse(deletionConfirmations.value || '[]'); } catch(error) { kept = []; }
			var present = {};
			Array.prototype.forEach.call(document.querySelectorAll('[data-saved-bridge-id]'), function(row) {
				present[(row.getAttribute('data-saved-bridge-id') || '').trim()] = true;
			});
			deletionConfirmations.value = JSON.stringify(kept.filter(function(item) { return item && !present[item.bridgeId]; }));
		}, true);
	}
	// Send the bridge rows as one JSON field. A long list has more fields than
	// the server will take (1000), and anything past that is silently dropped.
	var bridgeRowsSubmitting = false;
	if(form) {
		form.addEventListener('submit', function() {
			bridgeRowsSubmitting = true;
			setTimeout(function() { bridgeRowsSubmitting = false; }, 0);
		}, true);
		form.addEventListener('formdata', function(event) {
			if(!bridgeRowsSubmitting || !event.formData) return;
			var data = event.formData, entries = [], fields = {};
			data.forEach(function(value, key) { entries.push([key, value]); });
			entries.forEach(function(entry) {
				if(!/^bridge[A-Za-z0-9]+\[\]$/.test(entry[0]) || typeof entry[1] !== 'string') return;
				var name = entry[0].slice(0, -2);
				(fields[name] = fields[name] || []).push(entry[1]);
			});
			Object.keys(fields).forEach(function(name) { data.delete(name + '[]'); });
			data.set('bridgeRowsJson', JSON.stringify({rows: (fields.bridgeId || []).length, fields: fields}));
		});
	}
	var orderStatus = document.getElementById('asr-bridge-order-status');
	var draggedBridgeRow = null;
	var max = form ? parseInt(form.getAttribute('data-max-bridges') || '100', 10) : 100;
	var diagnosticsLoaded = false;
	var rollbackSelect = document.getElementById('asrRollbackSelect');
	var rollbackContainerMode = <?php echo $rollbackContainerMode ? 'true' : 'false'; ?>;
	var rollbackReview = document.getElementById('asrRollbackReview');
	var rollbackForm = document.getElementById('asrRollbackForm');
	var rollbackId = document.getElementById('asrRollbackId');
	var rollbackConfirmation = document.getElementById('asrRollbackConfirmation');
	var rollbackDialog = document.getElementById('asrRollbackDialog');
	var rollbackTargetVersion = document.getElementById('asrRollbackTargetVersion');
	var rollbackCancel = document.getElementById('asrRollbackCancel');
	var rollbackConfirm = document.getElementById('asrRollbackConfirm');
	var rollbackProgress = document.getElementById('asrRollbackProgress');
	var rollbackProgressTitle = document.getElementById('asrRollbackProgressTitle');
	var rollbackProgressMessage = document.getElementById('asrRollbackProgressMessage');
	var rollbackCompleteDialog = document.getElementById('asrRollbackCompleteDialog');
	var rollbackCompleteOk = document.getElementById('asrRollbackCompleteOk');
	var rollbackCompletedVersion = document.getElementById('asrRollbackCompletedVersion');
	var updateRecoveryCheck = document.getElementById('asrUpdateRecoveryCheck');
	var updateRecoveryStatus = document.getElementById('asrUpdateRecoveryStatus');
	var rollbackFocusReturn = null;
	var pendingRollbackId = '';
	var rollbackJobId = <?php echo json_encode((string) ($rollbackQueuedJobId ?? ''), JSON_UNESCAPED_SLASHES); ?>;
	var rollbackQueuedVersion = <?php echo json_encode((string) ($rollbackQueuedVersion ?? ''), JSON_UNESCAPED_SLASHES); ?>;
	var rollbackInProgress = !!rollbackJobId && /^\d{8}-\d{6}-[a-f0-9]{8}$/.test(rollbackJobId);
	var tgifState = null;

	if(updateRecoveryCheck) updateRecoveryCheck.addEventListener('click', function() {
		updateRecoveryCheck.disabled = true;
		if(updateRecoveryStatus) updateRecoveryStatus.textContent = 'Checking for an interrupted update…';
		fetch(asrBase + '/asr-api.php?action=update-recover', {method:'POST', credentials:'same-origin', cache:'no-store', headers:{'X-ASR-Requested-With':'asr-update-control'}})
			.then(function(response) { return response.json().then(function(data) { if(!response.ok || data.ok === false) throw new Error(data.error || 'Recovery check failed.'); return data; }); })
			.then(function(data) { if(updateRecoveryStatus) updateRecoveryStatus.textContent = data.status === 'nothing_to_recover' ? 'No interrupted update needs recovery.' : 'Interrupted update recovery check finished.'; })
			.catch(function(error) { if(updateRecoveryStatus) updateRecoveryStatus.textContent = error && error.message ? error.message : 'Recovery check failed.'; })
			.finally(function() { updateRecoveryCheck.disabled = false; });
	});
	function tgifRequest(action, options) {
		return fetch(asrBase + '/asr-api.php?action=' + encodeURIComponent(action), options || {credentials:'same-origin', cache:'no-store'})
			.then(function(response) { return response.json().then(function(data) {
				if(!response.ok || data.ok === false) throw new Error(data.error || 'TGIF request failed.');
				return data;
			}); });
	}
	function renderTgifState(data) {
		tgifState = data || {};
		var configured = !!tgifState.configured;
		var count = Array.isArray(tgifState.clients) ? tgifState.clients.length : 0;
		var sessionState = configured ? (tgifState.stale ? 'Session status: Unable to verify' : 'Session: Current') : '';
		var label = configured ? ('TGIF Account: Configured · ' + (tgifState.callsign || 'TGIF user') + ' · ' + sessionState + ' · ' + count + ' connected session' + (count === 1 ? '' : 's')) : 'TGIF Account: Not configured';
		if(tgifState.error) label += ' · ' + tgifState.error;
		document.querySelectorAll('.asr-dmr-tgif-settings').forEach(function(section) {
			var status = section.querySelector('[data-tgif-status]');
			var callsign = section.querySelector('[data-tgif-callsign]');
			var talkgroup = section.querySelector('[data-tgif-talkgroup]');
			var logout = section.querySelector('[data-tgif-logout]');
			var captchaWrap = section.querySelector('[data-tgif-captcha-wrap]');
			var captchaImage = section.querySelector('[data-tgif-captcha-image]');
			if(status) { status.textContent = label; status.classList.toggle('is-error', !!tgifState.error); }
			if(captchaWrap) captchaWrap.hidden = !tgifState.captchaRequired;
			if(captchaImage && tgifState.captchaRequired && tgifState.captchaUrl) captchaImage.src = tgifState.captchaUrl;
			if(callsign && !callsign.value && tgifState.callsign) callsign.value = tgifState.callsign;
			if(talkgroup && !talkgroup.value && tgifState.talkgroup) talkgroup.value = tgifState.talkgroup;
			if(logout) logout.disabled = !configured;
		});
	}
	function refreshTgifState() {
		if(!document.querySelector('.asr-dmr-tgif-settings')) return;
		tgifRequest('tgif-user-status').then(renderTgifState).catch(function(error) {
			renderTgifState({configured:false, error:error.message || 'TGIF status unavailable.'});
		});
	}

	function setSectionExpanded(section, expanded) {
		if(!section) return;
		var button = section.querySelector('.asr-settings-section-toggle');
		var icon = button ? button.querySelector('.asr-settings-toggle-icon') : null;
		section.classList.toggle('is-collapsed', !expanded);
		if(button) button.setAttribute('aria-expanded', expanded ? 'true' : 'false');
		if(icon) icon.hidden = true;
		if(expanded && section.getAttribute('data-settings-section') === 'bridge-diagnostics') loadBridgeDiagnostics();
	}
	function setBridgeExpanded(row, expanded) {
		if(!row) return;
		var button = row.querySelector('.asr-bridge-toggle');
		var icon = button ? button.querySelector('.asr-settings-toggle-icon') : null;
		row.classList.toggle('is-collapsed', !expanded);
		if(button) button.setAttribute('aria-expanded', expanded ? 'true' : 'false');
		if(icon) icon.textContent = expanded ? 'v' : '>';
	}
	function rows() {
		return Array.prototype.slice.call(document.querySelectorAll('.asr-bridge-settings-row'));
	}
	function orderRows() {
		return Array.prototype.slice.call(document.querySelectorAll('.asr-bridge-order-item'));
	}
	function bridgeRowName(row) {
		var name = row ? row.querySelector('.asr-bridge-panel-name') : null;
		return name && name.textContent.trim() ? name.textContent.trim() : 'Bridge';
	}
	window.asrPendingRemovalNames = window.asrPendingRemovalNames || [];
	function confirmBridgeDeletion(row, silent) {
		var savedId = row ? (row.getAttribute('data-saved-bridge-id') || '').trim() : '';
		if(!savedId) return true;
		var ownershipState = (row.getAttribute('data-ownership-state') || 'unknown').trim();
		if(ownershipState === 'unknown') {
			window.alert('ASR cannot verify who manages this bridge. Reload Settings after the lifecycle service is available; removal remains disabled.');
			return false;
		}
		var preview = {};
		try { preview = JSON.parse(row.getAttribute('data-delete-preview') || '{}'); } catch(error) { return false; }
		var message = 'Remove “' + bridgeRowName(row) + '” from ASR?\n\n';
		if(ownershipState === 'owned' && preview.owned) {
			message += 'ASR WILL REMOVE after Save:\n';
			(preview.resources || []).forEach(function(resource) { message += '• ' + resource + '\n'; });
			message += '\nASR WILL NOT TOUCH:\n';
			(preview.willNotTouch || []).forEach(function(item) { message += '• ' + item + '\n'; });
			message += '\nIf any cleanup step fails, ASR will preserve the ownership record, report what remains, and retry on the next reapply.';
		} else {
			message += 'ASR WILL REMOVE:\n• This ASR card and ASR-generated card status/cache data\n\nASR WILL NOT TOUCH:\n• External/manual bridge services\n• Asterisk configuration\n• Files and directories\n• Firewall rules and ports\n• Shared software and system packages\n\nASR has no ownership manifest, so it will not assume ownership of any matching resource.';
		}
		if(!silent && !window.confirm(message)) return false;
		if(deletionConfirmations) {
			var values = [];
			try { values = JSON.parse(deletionConfirmations.value || '[]'); } catch(error) { values = []; }
			values = values.filter(function(item) { return item && item.bridgeId !== savedId; });
			if(ownershipState === 'owned') {
				values.push({
					bridgeId: savedId,
					creationId: preview.creationId,
					manifestDigest: preview.manifestDigest,
					deletionToken: preview.deletionToken,
					owned: true
				});
			} else {
				values.push({bridgeId: savedId, owned: false});
			}
			deletionConfirmations.value = JSON.stringify(values);
		}
		return true;
	}
	function updateBridgeOrderControls() {
		var bridgeRows = orderRows();
		bridgeRows.forEach(function (row, index) {
			var up = row.querySelector('.asr-bridge-move-up');
			var down = row.querySelector('.asr-bridge-move-down');
			if(up) up.disabled = index === 0;
			if(down) down.disabled = index === bridgeRows.length - 1;
			row.setAttribute('data-bridge-position', String(index + 1));
		});
	}
	function announceBridgeOrder(row) {
		if(!orderStatus || !row) return;
		var bridgeRows = orderRows();
		var position = bridgeRows.indexOf(row) + 1;
		orderStatus.textContent = bridgeRowName(row) + ' moved to position ' + position + ' of ' + bridgeRows.length + '. Use Save All Bridge Changes to keep this order.';
	}
	function moveBridgeRow(row, direction) {
		if(!table || !row) return;
		var sibling = direction < 0 ? row.previousElementSibling : row.nextElementSibling;
		if(!sibling || !sibling.classList.contains('asr-bridge-order-item')) return;
		if(direction < 0) table.insertBefore(row, sibling);
		else table.insertBefore(sibling, row);
		updateBridgeOrderControls();
		announceBridgeOrder(row);
		var focusTarget = row.querySelector(direction < 0 ? '.asr-bridge-move-up' : '.asr-bridge-move-down');
		if(focusTarget) focusTarget.focus();
	}
	function refreshBridgeTitle(row) {
		var title = row.querySelector('input[name="bridgeTitle[]"]');
		var id = row.querySelector('input[name="bridgeId[]"]');
		var mode = row.querySelector('select[name="bridgeMode[]"]');
		var node = row.querySelector('input[name="bridgeNode[]"]');
		var cardType = row.querySelector('select[name="bridgeCardType[]"]');
		var name = row.querySelector('.asr-bridge-panel-name');
		var summary = row.querySelector('.asr-bridge-panel-summary');
		if(!name) return;
		var text = title && title.value.trim() ? title.value.trim() : '';
		var isUnsaved = !id || !id.value.trim();
		var modeLabel = mode && mode.value === 'zello'
			? 'Zello'
			: (mode ? mode.value.toUpperCase() : '');
		if(!text && !isUnsaved && modeLabel) text = modeLabel + (cardType && cardType.value === 'net' ? ' Net Bridge' : ' Bridge');
		name.textContent = text || 'New Digital Bridge';
		if(summary) summary.textContent = 'Node ' + (node && node.value.trim() ? node.value.trim() : 'not set') + ' · Bridge card, Connection Status name, and optional connected-client source.';
	}
		function refreshBridgeTitles() {
			rows().forEach(refreshBridgeTitle);
		}
		function refreshBridgeType(row) {
			var select = row.querySelector('select[name="bridgeCardType[]"]');
			var mode = row.querySelector('select[name="bridgeMode[]"]');
			var backend = row.querySelector('select[name="bridgeBackendMode[]"]');
			var standardSettings = row.querySelector('.asr-standard-bridge-settings');
			var tgifSettings = row.querySelector('.asr-standard-dmr-tgif');
			var dmrEditSettings = row.querySelector('.asr-standard-dmr-edit');
			var backendChoice = row.querySelector('.asr-backend-choice-section');
			var destinationSettings = row.querySelector('.asr-destination-permission-section');
			var dmrSettings = row.querySelector('.asr-dmr-net-settings');
			var ysfSettings = row.querySelector('.asr-ysf-net-settings');
			var nextDigitalSettings = row.querySelector('.asr-next-digital-settings');
			var clientSettings = row.querySelector('.asr-connected-client-settings');
			var fixedRecovery = row.querySelector('[data-fixed-recovery-checkbox]');
			var fixedRecoveryValue = row.querySelector('input[name="bridgeFixedRecovery[]"]');
			var netOption = select ? select.querySelector('option[value="net"]') : null;
			var standardOnlyMode = !!mode && ['zello','beacon'].indexOf(mode.value) !== -1;
			if(netOption) netOption.disabled = standardOnlyMode;
			if(standardOnlyMode && select && select.value !== 'standard') {
				select.value = 'standard';
				select.setAttribute('aria-description', 'This mode is Standard-only; Net Bridge is unavailable.');
			}
			var isStandard = !select || select.value === 'standard';
			var currentMode = mode ? mode.value : 'dmr';
			var isNextDigitalMode = currentMode === 'p25' || currentMode === 'nxdn' || currentMode === 'm17';
			var isManaged = !backend || backend.value === 'managed' || !isStandard;
			if(standardSettings) standardSettings.hidden = !isStandard;
			if(tgifSettings) tgifSettings.hidden = !isStandard || currentMode !== 'dmr' || (tgifSettings.getAttribute('data-dmr-network') || 'tgif') !== 'tgif';
			if(dmrEditSettings) dmrEditSettings.hidden = !isStandard || currentMode !== 'dmr';
			if(backendChoice) backendChoice.hidden = !isStandard || !isNextDigitalMode;
			if(destinationSettings) destinationSettings.hidden = !(!isStandard || (isNextDigitalMode && isManaged));
			if(!isStandard || currentMode === 'beacon') {
				if(fixedRecovery) fixedRecovery.checked = false;
				if(fixedRecoveryValue) fixedRecoveryValue.value = '0';
			}
			if(dmrSettings) dmrSettings.hidden = isStandard || currentMode !== 'dmr';
			if(ysfSettings) ysfSettings.hidden = isStandard || currentMode !== 'ysf';
			if(nextDigitalSettings) nextDigitalSettings.hidden = !isNextDigitalMode || !isManaged;
			if(clientSettings) clientSettings.dataset.bridgeTabLabel = currentMode === 'zello' ? 'Recent Talkers' : 'Client Data';
			row.querySelectorAll('.asr-digital-instance-field').forEach(function(field) {
				field.hidden = !isNextDigitalMode || currentMode === 'm17';
			});
			row.querySelectorAll('.asr-m17-field').forEach(function(field) {
				field.hidden = currentMode !== 'm17' || (field.classList.contains('asr-digital-fixed-field') && !isStandard);
			});
			row.querySelectorAll('.asr-digital-fixed-field:not(.asr-m17-field)').forEach(function(field) {
				field.hidden = !isNextDigitalMode || currentMode === 'm17' || !isStandard;
			});
			row.querySelectorAll('.asr-nxdn-emulator-field').forEach(function(field) {
				field.hidden = currentMode !== 'nxdn';
			});
			row.querySelectorAll('.asr-approved-destinations-field').forEach(function(field) {
				field.hidden = isStandard || currentMode === 'dmr' || currentMode === 'ysf';
			});
			row.querySelectorAll('.asr-ysf-allow-tune-field').forEach(function(field) {
				field.hidden = isStandard || currentMode !== 'ysf';
			});
			row.querySelectorAll('.asr-detail-title-field').forEach(function(field) {
				field.hidden = !isStandard;
			});
			if(clientSettings) clientSettings.hidden = !isStandard || currentMode === 'dmr';
			refreshClientSource(row);
			refreshBridgeTitle(row);
		}
		function refreshClientSource(row) {
			var source = row.querySelector('select[name="bridgeClientSource[]"]');
			var custom = source && (source.value === 'local_json' || source.value === 'http_api');
			row.querySelectorAll('.asr-custom-client-source-field').forEach(function(field) {
				field.hidden = !custom;
			});
			row.querySelectorAll('.asr-http-client-source-field').forEach(function(field) {
				field.hidden = !source || source.value !== 'http_api';
			});
		}
		function refreshBridgeTypes() {
			rows().concat(Array.prototype.slice.call(document.querySelectorAll('.asr-net-mode-settings-row')))
				.forEach(refreshBridgeType);
		}
	function updateAddButton() {
		if(addButton) addButton.disabled = rows().length >= max;
	}
	function finishBridgeDrag() {
		if(draggedBridgeRow) {
			draggedBridgeRow.classList.remove('is-dragging');
			announceBridgeOrder(draggedBridgeRow);
		}
		draggedBridgeRow = null;
		if(table) table.classList.remove('is-reordering');
		updateBridgeOrderControls();
	}
	if(table) {
		table.addEventListener('dragstart', function (event) {
			var handle = event.target && event.target.closest ? event.target.closest('.asr-bridge-drag-handle') : null;
			if(!handle) return;
			draggedBridgeRow = handle.closest('.asr-bridge-order-item');
			if(!draggedBridgeRow) return;
			draggedBridgeRow.classList.add('is-dragging');
			table.classList.add('is-reordering');
			if(event.dataTransfer) {
				event.dataTransfer.effectAllowed = 'move';
				event.dataTransfer.setData('text/plain', bridgeRowName(draggedBridgeRow));
			}
		});
		table.addEventListener('dragover', function (event) {
			if(!draggedBridgeRow) return;
			// Accept the drop everywhere over the list (gaps and the dragged card itself) so it never snaps back.
			event.preventDefault();
			if(event.dataTransfer) event.dataTransfer.dropEffect = 'move';
			// Scroll the page while dragging near its top or bottom edge.
			if(event.clientY < 80) window.scrollBy(0, -Math.ceil((80 - event.clientY) / 4) - 4);
			else if(event.clientY > window.innerHeight - 80) window.scrollBy(0, Math.ceil((event.clientY - (window.innerHeight - 80)) / 4) + 4);
			var target = event.target && event.target.closest ? event.target.closest('.asr-bridge-order-item') : null;
			if(!target || target === draggedBridgeRow || target.parentNode !== table) return;
			var bounds = target.getBoundingClientRect();
			var mid = bounds.top + bounds.height / 2;
			// Move only once the pointer passes the middle of the card it is moving past: stable for cards of different heights.
			var targetIsAbove = !!(target.compareDocumentPosition(draggedBridgeRow) & Node.DOCUMENT_POSITION_FOLLOWING);
			if(targetIsAbove ? event.clientY >= mid : event.clientY <= mid) return;
			table.insertBefore(draggedBridgeRow, targetIsAbove ? target : target.nextElementSibling);
			updateBridgeOrderControls();
		});
		table.addEventListener('drop', function (event) {
			if(!draggedBridgeRow) return;
			event.preventDefault();
			finishBridgeDrag();
		});
		table.addEventListener('dragend', finishBridgeDrag);
	}
	function escapeHtml(value) {
		return String(value == null ? '' : value).replace(/[&<>"']/g, function (char) {
			return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[char];
		});
	}
	function renderBridgeDiagnostics(payload) {
		var target = document.getElementById('asr-bridge-diagnostics');
		if(!target) return;
		if(!payload || payload.ok === false) {
			target.innerHTML = '<p class="asr-bridge-diagnostics-error">' + escapeHtml(payload && payload.error ? payload.error : 'Bridge diagnostics could not be loaded.') + '</p>';
			return;
		}
		var collectorRequired = payload.collectorRequired !== false;
		var serviceState = (payload.collectorService || {}).state || 'unknown';
		var serviceLabel = serviceState === 'inactive' ? 'last run complete' : serviceState;
		var html = '<div class="asr-diagnostics-summary">'
			+ '<span>Collector timer: <strong>' + escapeHtml(collectorRequired ? ((payload.collectorTimer || {}).state || 'unknown') : 'not needed') + '</strong></span>'
			+ '<span>Collector service: <strong>' + escapeHtml(collectorRequired ? serviceLabel : 'not needed') + '</strong></span>'
			+ '<span>External client file: <strong>' + escapeHtml(payload.connectedClientsFile || 'unknown') + '</strong></span>'
			+ '<span>ASR client file: <strong>' + escapeHtml(payload.asrConnectedClientsFile || 'unknown') + '</strong></span>'
			+ '</div>';
		var bridges = Array.isArray(payload.bridges) ? payload.bridges : [];
		if(!bridges.length) {
			target.innerHTML = html + '<p class="asr-settings-help">No bridge cards are configured.</p>';
			return;
		}
		html += '<div class="asr-diagnostics-bridge-list">';
		bridges.forEach(function (bridge) {
			var readinessTarget = document.querySelector('[data-bridge-readiness-id="' + String(bridge.id || '').replace(/[^a-z0-9_-]/g, '') + '"]');
			if(readinessTarget && bridge.readiness) {
				readinessTarget.setAttribute('data-readiness-state', String(bridge.readiness.state || 'unknown'));
				var readinessTitle = readinessTarget.querySelector('strong');
				var readinessCopy = readinessTarget.querySelector('span');
				if(readinessTitle) readinessTitle.textContent = bridge.readiness.ready ? 'Working' : (bridge.readiness.state === 'display_only' ? 'Monitoring only' : (bridge.readiness.state === 'inactive_mode' ? 'Installed, inactive' : 'Needs attention'));
				if(readinessCopy) readinessCopy.textContent = String(bridge.readiness.summary || 'Readiness unavailable.');
			}
			var serviceList = Array.isArray(bridge.services) ? bridge.services : [];
			var activeServices = serviceList.filter(function (service) {
				return String(service.state || '') === 'active' || String(service.state || '').indexOf('active running') !== -1;
			});
			var inactiveServices = serviceList.filter(function (service) {
				return String(service.state || '').indexOf('active running') === -1;
			});
			var intentionallyInactive = bridge.readiness && bridge.readiness.state === 'inactive_mode';
			var services = intentionallyInactive && serviceList.length
				? serviceList.map(function (service) {
					return '<li>' + escapeHtml(service.unit || '') + ' <span>' + escapeHtml(service.state || '') + '</span></li>';
				}).join('')
				: activeServices.length
				? activeServices.map(function (service) {
					return '<li>' + escapeHtml(service.unit || '') + ' <span>' + escapeHtml(service.state || '') + '</span></li>';
				}).join('')
				: '<li>No matching service hints found.</li>';
			var inactive = !intentionallyInactive && inactiveServices.length
				? '<details class="asr-diagnostics-muted"><summary>Other matching service hints</summary><ul>' + inactiveServices.map(function (service) {
					return '<li>' + escapeHtml(service.unit || '') + ' <span>' + escapeHtml(service.state || '') + '</span></li>';
				}).join('') + '</ul></details>'
				: '';
			var source = bridge.sourceStatus || {};
			var configuredSource = String(bridge.clientSource || 'disabled');
			var sourceLabel = configuredSource === 'local_json'
				? 'Local JSON / file'
				: configuredSource === 'http_api'
					? 'HTTP API'
					: 'Automatic detection';
			var sourceStatusLabel = configuredSource === 'disabled'
				? 'Automatic detection'
				: String(source.status || 'unknown');
			var warnings = Array.isArray(bridge.warnings) && bridge.warnings.length
				? '<div class="asr-diagnostics-warning">' + bridge.warnings.map(escapeHtml).join('<br>') + '</div>'
				: '';
			var dmr = bridge.dmrUdp ? '<div class="asr-diagnostics-block"><h3>DMR Network</h3><div class="asr-diagnostics-mini"><span>Local UDP: <strong>' + escapeHtml(bridge.dmrUdp.localPort || 'unknown') + '</strong></span><span>Master: <strong>' + escapeHtml((bridge.dmrUdp.master || 'unknown') + (bridge.dmrUdp.masterPort ? ':' + bridge.dmrUdp.masterPort : '')) + '</strong></span><span>Listener: <strong>' + escapeHtml(bridge.dmrUdp.listener || 'unknown') + '</strong></span></div></div>' : '';
			var tgif = bridge.tgif ? '<div class="asr-diagnostics-block"><h3>TGIF Client Tracking</h3><div class="asr-diagnostics-mini">'
				+ '<span>Mode: <strong>Node-wide authentication</strong></span>'
				+ '<span>Refresh timer: <strong>' + escapeHtml((bridge.tgif.refreshTimer || {}).state || 'unknown') + '</strong></span>'
				+ '<span>Node session: <strong>' + escapeHtml(bridge.tgif.nodeSessionConfigured ? ('signed in' + (bridge.tgif.nodeSessionCallsign ? ' as ' + bridge.tgif.nodeSessionCallsign : '')) : 'not signed in') + '</strong></span>'
				+ '<span>Node-wide clients: <strong>' + escapeHtml(bridge.tgif.nodeSessionClientCount || 0) + '</strong></span>'
				+ '</div></div>' : '';
			var readiness = bridge.readiness || {};
			var missing = Array.isArray(readiness.missing) && readiness.missing.length
				? '<ul>' + readiness.missing.map(function(item) { return '<li>' + escapeHtml(item) + '</li>'; }).join('') + '</ul>'
				: '';
			html += '<section class="asr-diagnostics-bridge">'
				+ '<h2>' + escapeHtml(bridge.title || bridge.id || 'Bridge') + '</h2>'
				+ '<div class="asr-diagnostics-block"><h3>Can ASR operate this bridge?</h3><strong>' + escapeHtml(readiness.summary || 'ASR could not determine the bridge state. Check the service and AllStar link.') + '</strong>' + missing + '</div>'
				+ '<div class="asr-diagnostics-block"><h3>Bridge Link</h3>'
				+ '<div class="asr-diagnostics-mini">'
				+ '<span>ID: <strong>' + escapeHtml(bridge.id || '') + '</strong></span>'
				+ '<span>Node: <strong>' + escapeHtml(bridge.node || '') + '</strong></span>'
				+ '<span>AllStar link: <strong>' + escapeHtml(bridge.linked || 'unknown') + '</strong></span>'
				+ '</div></div>'
				+ '<div class="asr-diagnostics-block"><h3>Client or talker data</h3>'
				+ '<div class="asr-diagnostics-mini">'
				+ '<span>Optional feed: <strong>' + escapeHtml(sourceLabel) + '</strong></span>'
				+ '<span>Feed status: <strong>' + escapeHtml(sourceStatusLabel) + '</strong></span>'
				+ '<span>Current records: <strong>' + escapeHtml(bridge.clientCount || 0) + '</strong></span>'
				+ '</div></div>'
				+ warnings
				+ dmr
				+ tgif
				+ '<div class="asr-diagnostics-block"><h3>' + (intentionallyInactive ? 'Installed services (inactive while another Net Bridge mode is selected)' : 'Bridge Software') + '</h3><ul>' + services + '</ul>' + inactive + '</div>'
				+ '</section>';
		});
		html += '</div>';
		target.innerHTML = html;
	}
	function loadBridgeDiagnostics() {
		var target = document.getElementById('asr-bridge-diagnostics');
		if(diagnosticsLoaded || !target || !window.fetch) return;
		diagnosticsLoaded = true;
		fetch(asrBase + '/asr-api.php?action=bridge-diagnostics', { credentials: 'same-origin', cache: 'no-store' })
			.then(function (response) { return response.json(); })
			.then(renderBridgeDiagnostics)
			.catch(function (error) {
				renderBridgeDiagnostics({ ok:false, error:error && error.message ? error.message : 'Bridge diagnostics could not be loaded.' });
			});
	}
	function selectedRollbackOption() {
		if(!rollbackSelect || rollbackSelect.selectedIndex < 1) return null;
		var option = rollbackSelect.options[rollbackSelect.selectedIndex];
		if(!option || !(/^\d{8}-\d{6}$/.test(option.value) || (rollbackContainerMode && option.value === 'container'))) return null;
		return option;
	}
	function updateRollbackButton() {
		if(rollbackReview) rollbackReview.disabled = !selectedRollbackOption();
	}
	function closeRollbackDialog() {
		if(!rollbackDialog) return;
		rollbackDialog.hidden = true;
		document.body.classList.remove('asr-rollback-dialog-open');
		pendingRollbackId = '';
		if(rollbackFocusReturn && typeof rollbackFocusReturn.focus === 'function')
			rollbackFocusReturn.focus();
		rollbackFocusReturn = null;
	}
	function openRollbackDialog() {
		var option = selectedRollbackOption();
		if(!option || !rollbackDialog || !rollbackTargetVersion) return;
		pendingRollbackId = option.value;
		rollbackTargetVersion.textContent = option.getAttribute('data-version') || option.textContent || 'Selected version';
		rollbackFocusReturn = document.activeElement;
		rollbackDialog.hidden = false;
		document.body.classList.add('asr-rollback-dialog-open');
		if(rollbackCancel) rollbackCancel.focus();
	}
	function setRollbackProgress(state, title, message) {
		if(!rollbackProgress) return;
		rollbackProgress.hidden = false;
		rollbackProgress.setAttribute('data-state', state);
		if(rollbackProgressTitle) rollbackProgressTitle.textContent = title;
		if(rollbackProgressMessage) rollbackProgressMessage.textContent = message;
	}
	function showRollbackCompleteDialog() {
		rollbackInProgress = false;
		setRollbackProgress(
			'succeeded',
			'ROLLBACK COMPLETED',
			'The selected ASR version was restored. Select OK in the confirmation box to return to the main dashboard.'
		);
		if(rollbackCompletedVersion)
			rollbackCompletedVersion.textContent = rollbackQueuedVersion || 'The selected ASR version';
		if(!rollbackCompleteDialog) {
			window.location.assign(asrBase + '/');
			return;
		}
		rollbackCompleteDialog.hidden = false;
		document.body.classList.add('asr-rollback-dialog-open');
		if(rollbackCompleteOk) rollbackCompleteOk.focus();
	}
	function pollRollbackStatus() {
		if(!rollbackJobId || !/^\d{8}-\d{6}-[a-f0-9]{8}$/.test(rollbackJobId) || !window.fetch)
			return;
		var attempts = 0;
		var poll = function () {
			attempts++;
			fetch(asrBase + '/asr-settings/rollback-status.php?job=' + encodeURIComponent(rollbackJobId), {
				credentials: 'same-origin',
				cache: 'no-store'
			})
				.then(function (response) {
					if(!response.ok) throw new Error('status unavailable');
					return response.json();
				})
				.then(function (payload) {
					var state = payload && payload.state ? String(payload.state) : '';
					if(state === 'queued')
						setRollbackProgress('queued', 'ROLLBACK IN PROGRESS — DO NOT LEAVE THIS PAGE', 'Keep this page open. Do not close it, reload it, use the browser Back button, or navigate elsewhere while the safety backup begins.');
					else if(state === 'running')
						setRollbackProgress('running', 'ROLLBACK IN PROGRESS — DO NOT LEAVE THIS PAGE', 'Keep this page open while ASR restores ' + (rollbackQueuedVersion || 'the selected version') + '. Do not close, reload, go back, or navigate away.');
					else if(state === 'succeeded')
						setRollbackProgress('succeeded', 'ROLLBACK COMPLETED', 'The selected ASR version was restored. Preparing the completion confirmation…');
					else if(state === 'failed')
						setRollbackProgress('failed', 'ROLLBACK FAILED', 'The previous installation was restored. Reopen ASR and verify the installed version before trying again.');
					else
						setRollbackProgress('running', 'ROLLBACK IN PROGRESS — DO NOT LEAVE THIS PAGE', 'Checking rollback status. Keep this page open and do not reload or navigate away.');
					if(state === 'succeeded') {
						showRollbackCompleteDialog();
						return;
					}
					if(state === 'failed') {
						rollbackInProgress = false;
						return;
					}
					window.setTimeout(poll, 2000);
				})
				.catch(function () {
					if(attempts < 450)
						window.setTimeout(poll, 2000);
					else
						setRollbackProgress('failed', 'ROLLBACK STATUS COULD NOT BE CONFIRMED', 'Reopen ASR and verify the installed version before trying another rollback.');
				});
		};
		poll();
	}
	function containerRollbackFailed(message) {
		rollbackInProgress = false;
		closeRollbackDialog();
		if(rollbackConfirm) { rollbackConfirm.disabled = false; rollbackConfirm.textContent = 'Confirm Rollback'; }
		updateRollbackButton();
		setRollbackProgress('failed', 'ROLLBACK COULD NOT START', message);
	}
	function pollContainerRollback(jobId) {
		var attempts = 0;
		var poll = function () {
			attempts++;
			fetch(asrBase + '/asr-api.php?action=update-job-status&jobId=' + encodeURIComponent(jobId), { credentials: 'same-origin', cache: 'no-store' })
				.then(function (response) { return response.json().then(function (payload) { return { ok: response.ok, payload: payload || {} }; }); })
				.then(function (result) {
					var payload = result.payload;
					var state = payload.state ? String(payload.state) : '';
					// An error answer (login expired, busy, updater down) is a failed check, not progress.
					if(state !== 'failed' && (!result.ok || payload.ok === false || !state)) throw new Error('status unavailable');
					if(state === 'complete') { showRollbackCompleteDialog(); return; }
					if(state === 'failed') {
						rollbackInProgress = false;
						setRollbackProgress('failed', 'ROLLBACK FAILED', 'The rollback did not finish. Reopen ASR and check the installed version before trying again.');
						return;
					}
					setRollbackProgress('running', 'ROLLBACK IN PROGRESS — DO NOT LEAVE THIS PAGE', 'Keep this page open while ASR goes back to ' + (rollbackQueuedVersion || 'the previous version') + '. ASR will be briefly unavailable.');
					window.setTimeout(poll, 2000);
				})
				.catch(function () {
					// The container restarts during a rollback, so a few failed checks are expected.
					if(attempts < 450) window.setTimeout(poll, 2000);
					else setRollbackProgress('failed', 'ROLLBACK STATUS COULD NOT BE CONFIRMED', 'Reopen ASR and verify the installed version before trying another rollback.');
				});
		};
		poll();
	}
	function startContainerRollback() {
		var option = selectedRollbackOption();
		rollbackQueuedVersion = option ? (option.getAttribute('data-version') || option.textContent || '') : '';
		rollbackConfirm.disabled = true;
		rollbackConfirm.textContent = 'Starting Rollback…';
		if(rollbackReview) rollbackReview.disabled = true;
		fetch(asrBase + '/asr-api.php?action=update-rollback', { method: 'POST', credentials: 'same-origin', cache: 'no-store', headers: { 'X-ASR-Requested-With': 'asr-update-control' } })
			.then(function (response) { return response.json().then(function (payload) { return { ok: response.ok, payload: payload || {} }; }); })
			.then(function (result) {
				var jobId = String(result.payload.jobId || '');
				if(!result.ok || result.payload.ok === false || !/^\d{8}-\d{6}-[a-f0-9]{8}$/.test(jobId))
					throw new Error(result.payload.error || 'The rollback could not be started.');
				rollbackInProgress = true;
				closeRollbackDialog();
				setRollbackProgress('queued', 'ROLLBACK IN PROGRESS — DO NOT LEAVE THIS PAGE', 'Keep this page open. Do not close it, reload it, use the browser Back button, or navigate elsewhere while the safety backup begins.');
				pollContainerRollback(jobId);
			})
			.catch(function (error) {
				containerRollbackFailed(error && error.message ? error.message : 'The rollback could not be started.');
			});
	}
	if(rollbackSelect)
		rollbackSelect.addEventListener('change', updateRollbackButton);
	if(rollbackReview)
		rollbackReview.addEventListener('click', openRollbackDialog);
	if(rollbackCancel)
		rollbackCancel.addEventListener('click', closeRollbackDialog);
	if(rollbackDialog) {
		rollbackDialog.addEventListener('click', function (event) {
			if(event.target === rollbackDialog) closeRollbackDialog();
		});
	}
	document.addEventListener('keydown', function (event) {
		if(event.key === 'Escape' && rollbackDialog && !rollbackDialog.hidden) {
			event.preventDefault();
			closeRollbackDialog();
		}
	});
	if(rollbackConfirm) {
		rollbackConfirm.addEventListener('click', function () {
			if(rollbackContainerMode && pendingRollbackId === 'container') {
				startContainerRollback();
				return;
			}
			if(!rollbackForm || !rollbackId || !rollbackConfirmation || !/^\d{8}-\d{6}$/.test(pendingRollbackId))
				return;
			rollbackId.value = pendingRollbackId;
			rollbackConfirmation.value = '<?php echo ASR_ROLLBACK_CONFIRMATION; ?>';
			rollbackConfirm.disabled = true;
			rollbackConfirm.textContent = 'Starting Rollback…';
			if(rollbackReview) rollbackReview.disabled = true;
			window.removeEventListener('beforeunload', protectRollbackNavigation);
			HTMLFormElement.prototype.submit.call(rollbackForm);
		});
	}
	if(rollbackCompleteOk) {
		rollbackCompleteOk.addEventListener('click', function () {
			rollbackCompleteOk.disabled = true;
			rollbackCompleteOk.textContent = 'Returning to Dashboard…';
			document.body.classList.remove('asr-rollback-dialog-open');
			window.location.assign(asrBase + '/');
		});
	}
	function protectRollbackNavigation(event) {
		if(!rollbackInProgress) return;
		event.preventDefault();
		event.returnValue = '';
	}
	window.addEventListener('beforeunload', protectRollbackNavigation);
	document.addEventListener('input', function (event) {
		if(event.target && (event.target.name === 'bridgeTitle[]' || event.target.name === 'bridgeNode[]')) {
			var row = event.target.closest('.asr-bridge-settings-row');
			if(row) refreshBridgeTitle(row);
		}
	});
	document.addEventListener('change', function (event) {
		if(event.target && event.target.hasAttribute('data-fixed-recovery-checkbox')) {
			var recoveryRow = event.target.closest('.asr-bridge-settings-row');
			var recoveryValue = recoveryRow ? recoveryRow.querySelector('input[name="bridgeFixedRecovery[]"]') : null;
			if(recoveryValue) recoveryValue.value = event.target.checked ? '1' : '0';
		}
		if(event.target && (event.target.name === 'bridgeCardType[]' || event.target.name === 'bridgeMode[]' || event.target.name === 'bridgeBackendMode[]')) {
			var row = event.target.closest('.asr-bridge-settings-row');
			if(row) refreshBridgeType(row);
		}
		if(event.target && event.target.name === 'bridgeClientSource[]') {
			var sourceRow = event.target.closest('.asr-bridge-settings-row');
			if(sourceRow) refreshClientSource(sourceRow);
		}
	});

	document.addEventListener('input', function(event) {
		if(event.target.matches('[data-tgif-callsign]')) event.target.value = event.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 10);
		if(event.target.matches('[data-tgif-talkgroup]')) event.target.value = event.target.value.replace(/\D/g, '').slice(0, 8);
	});
	document.addEventListener('click', function(event) {
		var login = event.target.closest('[data-tgif-login]');
		if(login) {
			event.preventDefault();
			var section = login.closest('.asr-dmr-tgif-settings');
			var callsign = section.querySelector('[data-tgif-callsign]');
			var password = section.querySelector('[data-tgif-password]');
			var talkgroup = section.querySelector('[data-tgif-talkgroup]');
			var captcha = section.querySelector('[data-tgif-captcha]');
			var status = section.querySelector('[data-tgif-status]');
			if(status) status.textContent = 'Signing in to TGIF...';
			var body = new URLSearchParams({callsign:callsign.value.trim().toUpperCase(), password:password.value, talkgroup:talkgroup.value.trim(), captcha:captcha ? captcha.value.trim().toLowerCase() : ''});
			var keepPasswordForCaptcha = false;
			tgifRequest('tgif-user-login', {method:'POST', credentials:'same-origin', cache:'no-store', headers:{'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8','X-ASR-Requested-With':'tgif-user-session'}, body:body.toString()})
				.then(function(data) { keepPasswordForCaptcha = !!data.captchaRequired; renderTgifState(data); })
				.catch(function(error) { renderTgifState({configured:false, error:error.message || 'TGIF sign-in failed.'}); })
				.finally(function() { if(!keepPasswordForCaptcha) password.value = ''; });
			return;
		}
		var logout = event.target.closest('[data-tgif-logout]');
		if(logout) {
			event.preventDefault();
			var status = logout.closest('.asr-dmr-tgif-settings').querySelector('[data-tgif-status]');
			if(status) status.textContent = 'Signing out of TGIF...';
			tgifRequest('tgif-user-logout', {method:'POST', credentials:'same-origin', cache:'no-store', headers:{'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8','X-ASR-Requested-With':'tgif-user-session'}, body:''})
				.then(renderTgifState).catch(function(error) { renderTgifState({configured:false, error:error.message || 'TGIF sign-out failed.'}); });
		}
	});
	document.addEventListener('click', function (event) {
		if(event.target) {
			var sectionButton = event.target.closest('.asr-settings-section-toggle');
			if(sectionButton) {
				var section = sectionButton.closest('.asr-settings-section');
				setSectionExpanded(section, section.classList.contains('is-collapsed'));
				return;
			}
			var bridgeButton = event.target.closest('.asr-bridge-toggle');
			if(bridgeButton) {
				var bridgeRow = bridgeButton.closest('.asr-bridge-settings-row');
				setBridgeExpanded(bridgeRow, bridgeRow.classList.contains('is-collapsed'));
				return;
			}
		}
		if(event.target && event.target.closest) {
			var expertButton = event.target.closest('.asr-expert-edit-button');
			if(expertButton) {
				var advanced = expertButton.closest('.asr-advanced-details');
				var enabled = expertButton.getAttribute('aria-pressed') !== 'true';
				if(advanced) advanced.querySelectorAll('[data-expert-field]').forEach(function(field) { field.readOnly = !enabled; });
				expertButton.setAttribute('aria-pressed', enabled ? 'true' : 'false');
				expertButton.textContent = enabled ? 'Stop Expert Edit' : 'Expert Edit';
				return;
			}
			var moveUp = event.target.closest('.asr-bridge-move-up');
			if(moveUp) {
				moveBridgeRow(moveUp.closest('.asr-bridge-order-item'), -1);
				return;
			}
			var moveDown = event.target.closest('.asr-bridge-move-down');
			if(moveDown) {
				moveBridgeRow(moveDown.closest('.asr-bridge-order-item'), 1);
				return;
			}
		}
		if(event.target && event.target.classList.contains('asr-bridge-open-removal')) {
			var zrow = event.target.closest('.asr-bridge-settings-row');
			var ztoggle = zrow ? zrow.querySelector('.asr-bridge-toggle') : null;
			if(ztoggle && ztoggle.getAttribute('aria-expanded') !== 'true') ztoggle.click();
			var zbody = zrow && (zrow._asrEditorBody || zrow.querySelector('.asr-bridge-panel-body'));
			var zcheck = zbody ? zbody.querySelector('[data-zello-retire-preview]') : null;
			if(zcheck) { zcheck.scrollIntoView({block: 'center'}); zcheck.focus(); }
			return;
		}
		if(event.target && event.target.classList.contains('asr-net-row-remove')) {
			event.preventDefault();
			var rowDetails = event.target.closest('.asr-net-mode-settings');
			var innerRemove = rowDetails ? rowDetails.querySelector('.asr-net-mode-settings-row .asr-bridge-delete') : null;
			if(innerRemove && !event.target.disabled) innerRemove.click();
			return;
		}
		if(event.target && event.target.classList.contains('asr-net-remove-all')) {
			event.preventDefault();
			var netGroup = event.target.closest('.asr-unified-net-bridge-settings');
			var netRows = netGroup ? Array.prototype.slice.call(netGroup.querySelectorAll('.asr-net-mode-settings-row')) : [];
			if(event.target.disabled || !netRows.length) return;
			var listed = netRows.map(function(netRow) { return '• ' + bridgeRowName(netRow); }).join('\n');
			var everything = 'Remove the whole Net Bridge?\n\nASR WILL REMOVE after Save:\n' + listed +
				'\n• Net Bridge node 1999 and its AllStar settings\n• The DMR services, files and saved logins ASR created for these networks\n\nASR WILL NOT TOUCH:\n• Other bridges (Zello, Beacon and the rest)\n• Your main AllStar node\n\nNothing is removed until you press Save All Bridge Changes.';
			if(!window.confirm(everything)) return;
			var allOk = netRows.every(function(netRow) { return confirmBridgeDeletion(netRow, true); });
			if(!allOk) return;
			netRows.forEach(function(netRow) {
				if(window.asrPendingRemovalNames) window.asrPendingRemovalNames.push(bridgeRowName(netRow));
				var panel = netRow.closest('.asr-net-mode-settings');
				if(panel) panel.remove(); else netRow.remove();
			});
			if(netGroup && !netGroup.querySelector('.asr-net-mode-settings-row')) netGroup.remove();
			updateAddButton();
			updateBridgeOrderControls();
			return;
		}
		if(event.target && event.target.classList.contains('asr-bridge-delete')) {
			var row = event.target.closest('.asr-bridge-settings-row, .asr-net-mode-settings-row');
			var beaconBody = row && (row._asrEditorBody || row.querySelector('.asr-bridge-panel-body'));
			var beaconRemove = beaconBody && beaconBody.querySelector('[data-beacon-lifecycle="remove"]');
			if(beaconRemove) { beaconRemove.click(); return; }
            if(row && !event.target.disabled && confirmBridgeDeletion(row)) {
                if(row.getAttribute('data-saved-bridge-id')) window.asrPendingRemovalNames.push(bridgeRowName(row));
                var group = row.closest('.asr-unified-net-bridge-settings');
                var modePanel = row.closest('.asr-net-mode-settings');
                if(modePanel) modePanel.remove(); else row.remove();
                if(group && !group.querySelector('.asr-net-mode-settings-row')) group.remove();
            }
			updateAddButton();
			updateBridgeOrderControls();
		}
	});
	function currentSetupMode() {
		return setupMode ? setupMode.value : 'm17';
	}
	function currentSetupPath() {
		return setupPath ? setupPath.value : 'standard';
	}
	function selectedNetModes(includeInstalled) {
		return Array.prototype.slice.call(document.querySelectorAll('[data-net-mode-choice]:checked')).filter(function(input) { return includeInstalled || !input.disabled; }).map(function(input) { return input.value; });
	}
	function updateNetModeSelection() {
		var selected = selectedNetModes(true);
		document.querySelectorAll('[data-net-mode-fields]').forEach(function(fields) {
			fields.hidden = selected.indexOf(fields.getAttribute('data-net-mode-fields')) === -1;
		});
	}
	function updateSetupMode() {
		var mode = currentSetupMode();
		var path = currentSetupPath();
		var isUnifiedNet = mode === 'net_bridge';
		if(!isUnifiedNet) document.querySelectorAll('.asr-bridge-fields-grid > label').forEach(function(field) { field.hidden = false; });
		var dmrNetwork = setupDmrNetwork ? setupDmrNetwork.value : '';
		// Net Bridge is not offered for TGIF or non-DMR; settle the Bridge Type first so the ID and default title follow it.
		if(setupPath && path === 'net' && (mode !== 'dmr' || dmrNetwork === 'tgif')) { setupPath.value = 'standard'; path = 'standard'; }
		if(setupId) setupId.value = isUnifiedNet ? 'net_bridge' : (mode + (mode === 'dmr' && dmrNetwork ? '_' + dmrNetwork + (path === 'net' ? '_net' : '') : '')).toLowerCase();
		if(setupTitle && !setupTitle.dataset.userEdited) setupTitle.value = isUnifiedNet ? 'Net Bridge' : (mode === 'dmr' && setupDmrNetwork ? (function(t) { return path === 'net' ? t + ' Net Bridge' : (/dmr/i.test(t) ? t + ' Bridge' : t + ' DMR Bridge'); })(setupDmrNetwork.options[setupDmrNetwork.selectedIndex].text) : (mode === 'beacon' ? <?php echo json_encode(asrSettingsBeaconDefaultTitle($config), JSON_HEX_TAG | JSON_HEX_AMP | JSON_HEX_APOS | JSON_HEX_QUOT); ?> : (mode === 'dstar' ? 'D-Star Bridge' : mode.toUpperCase() + ' Bridge')));		if(setupPath) {
			var netOption = setupPath.querySelector('option[value="net"]');
			if(netOption) netOption.disabled = mode !== 'dmr' || dmrNetwork === 'tgif';
			var pathNote = document.querySelector('[data-bridge-setup-path-note]');
			if(pathNote) {
				pathNote.textContent = netOption && netOption.disabled ? (mode === 'dmr' ? 'Net Bridge is greyed out because TGIF already has its Net Bridge. Pick another DMR network to add a Net Bridge for it.' : 'Net Bridge is only offered here for DMR networks other than TGIF.') : '';
				pathNote.hidden = pathNote.textContent === '';
			}
			if(netOption && netOption.disabled && path === 'net') { setupPath.value = 'standard'; path = 'standard'; }
		}
		var isM17 = mode === 'm17';
		var isDmr = mode === 'dmr';
		var isZello = mode === 'zello';
		var isBeacon = mode === 'beacon';
		var isDStar = mode === 'dstar';
		var isDigital = ['p25','nxdn','ysf','dmr'].indexOf(mode) !== -1;
		var defaults = {
			m17: {port: '17000', destination: '', host: ''},
			p25: {port: '41000', destination: '64189', host: 'p25-reflector.example.net'},
			nxdn: {port: '41400', destination: '64189', host: 'nxdn-reflector.example.net'},
			ysf: {port: '42000', destination: '64189', host: 'ysf-reflector.example.net'},
			dstar: {port: '', destination: '', host: 'xlx307.example.net'},			dmr: {port: '62031', destination: '', host: 'tgif.network'},
			zello: {port: '', destination: '', host: ''}
		};
		var selected = defaults[mode] || defaults.m17;
		document.querySelectorAll('[data-bridge-setup-reflector-field]').forEach(function(field) { field.hidden = !(isM17 || isDStar); });
		document.querySelectorAll('[data-bridge-setup-module-field]').forEach(function(field) { field.hidden = !(isM17 || isDStar); });
		document.querySelectorAll('[data-bridge-setup-dstar]').forEach(function(field) { field.hidden = !isDStar; });
		var moduleLabel = document.querySelector('[data-bridge-setup-module-label]');
		if(moduleLabel) moduleLabel.textContent = isDStar ? 'Reflector Module' : 'Module';
		if(setupFields.setupModule) setupFields.setupModule.value = isDStar ? 'C' : 'A';
		var setupNodeField = setupFields.setupBridgeNode ? setupFields.setupBridgeNode.closest('label') : null;
		if(setupNodeField) setupNodeField.hidden = isUnifiedNet;
		if(setupFields.setupBridgeNode) {
			setupFields.setupBridgeNode.placeholder = isBeacon ? '1977' : 'Automatic';
			var note = setupNodeField ? setupNodeField.querySelector(':scope > small') : null;
			if(note) note.textContent = isBeacon ? 'Leave blank for the vendor default Beacon node 1977. For existing installations enter the current private node.' : 'Leave blank and ASR allocates an unused private node automatically.';
		}
		document.querySelectorAll('[data-bridge-setup-digital]').forEach(function(field) { field.hidden = !isDigital; });
		if(setupFields.setupDestination && setupFields.setupDestination.closest('label')) setupFields.setupDestination.closest('label').hidden = !isDigital || (mode === 'dmr' && path === 'net');
		document.querySelectorAll('[data-bridge-setup-dmr]').forEach(function(field) { field.hidden = !isDmr; });
		document.querySelectorAll('[data-bridge-setup-tgif-auth]').forEach(function(field) { field.hidden = !(isDmr && dmrNetwork === 'tgif'); });
		document.querySelectorAll('[data-bridge-setup-tgif-key]').forEach(function(field) { field.hidden = !(isDmr && (dmrNetwork !== 'tgif' || (setupTgifAuthMode && setupTgifAuthMode.value === 'secured'))); });
		// #123: every DMR network has its own master credential and options.
		var dmrNetworkName = setupDmrNetwork && setupDmrNetwork.selectedIndex >= 0 ? setupDmrNetwork.options[setupDmrNetwork.selectedIndex].text : 'DMR';
		var keyLabel = document.querySelector('[data-bridge-setup-key-label]');
		document.querySelectorAll('[data-bridge-restart-note]').forEach(function(note) {
			// Adding another network to a Net Bridge that already exists does not restart AllStar.
			var netOnNet = path === 'net' && isDmr && Array.prototype.some.call(document.querySelectorAll('input[name="bridgeId[]"]'), function(input) { return /^dmr_[a-z0-9_-]+_net$/.test(input.value); });
			note.hidden = netOnNet;
		});
		var keyNote = document.querySelector('[data-bridge-setup-key-note]');
		if(keyLabel) keyLabel.innerHTML = dmrNetwork === 'tgif' ? 'TGIF Hotspot Security Key <small>(not the website password)</small>' : (dmrNetwork === 'custom' ? 'Network Password <small>(from the network\'s admin; fills in for a listed server)</small>' : dmrServersFor(dmrNetwork, isDmr, path).length ? 'Network Password <small>(the network\'s public password; fills in when you pick a server)</small>' : 'Hotspot / Master Password <small>(required)</small>');
		if(keyNote) keyNote.textContent = dmrNetwork === 'tgif' ? 'Paste the key copied from TGIF User Security. ASR stores it on the node as a protected credential and does not show it on the dashboard.' : (dmrNetwork === 'custom' ? 'Use the password the network\'s admin gave you. It fills in only when you pick a listed server that has its own published password. ASR stores it on the node as a protected credential and does not show it on the dashboard.' : dmrServersFor(dmrNetwork, isDmr, path).length ? 'This is ' + dmrNetworkName + '\'s own published password for hotspots, not a personal one. It fills in when you pick a server. Change it only if the network\'s admin gave you a different one. ASR stores it on the node as a protected credential and does not show it on the dashboard.' : 'The password ' + dmrNetworkName + ' gave you for a hotspot with this DMR ID. ASR stores it on the node as a protected credential and does not show it on the dashboard.');
		document.querySelectorAll('[data-bridge-setup-dmr-options-field]').forEach(function(field) { field.hidden = !(isDmr && path === 'standard' && dmrNetwork !== 'tgif'); });
		document.querySelectorAll('[data-bridge-setup-direct-dmr]').forEach(function(field) { field.hidden = !(isDmr && path === 'standard'); });
		document.querySelectorAll('[data-bridge-setup-dmr-username-field]').forEach(function(field) { field.hidden = !isDmr || dmrNetwork === 'tgif'; });
		document.querySelectorAll('[data-bridge-setup-zello]').forEach(function(field) { field.hidden = !isZello; });
		document.querySelectorAll('[data-bridge-setup-beacon]').forEach(function(field) { field.hidden = !isBeacon; });
		if(!isBeacon && setupFields.setupBeaconLinkKey) setupFields.setupBeaconLinkKey.value = '';
		document.querySelectorAll('[data-bridge-setup-network]').forEach(function(field) { field.hidden = isZello || isBeacon; });
		// D-Star reflector ports are fixed by protocol; only the address is asked.
		if(setupFields.setupPort && setupFields.setupPort.closest('label')) setupFields.setupPort.closest('label').hidden = isZello || isBeacon || isDStar;
		var hostLabel = setupFields.setupHost && setupFields.setupHost.closest('label') ? setupFields.setupHost.closest('label').querySelector('span') : null;
		if(hostLabel) hostLabel.textContent = isDStar ? 'Reflector Address' : 'Server / Host (Advanced)';
		var label = document.querySelector('[data-bridge-setup-callsign-label]');
		var digitalLabel = document.querySelector('[data-bridge-setup-digital-label]');
		var destinationLabel = document.querySelector('[data-bridge-setup-destination-label]');
		if(label) label.textContent = isM17 ? 'M17 Callsign' : 'Station Callsign';
		if(setupFields.setupCallsign && setupFields.setupCallsign.closest('label')) setupFields.setupCallsign.closest('label').hidden = isZello || isBeacon;
		if(digitalLabel) digitalLabel.textContent = isDmr ? 'DMR ID' : 'Digital ID';
		var reflectorLabel = document.querySelector('[data-bridge-setup-reflector-label]');
		if(reflectorLabel) reflectorLabel.textContent = isDStar ? 'D-Star Reflector' : mode.toUpperCase() + ' Reflector Name';
		if(setupFields.setupReflector) setupFields.setupReflector.placeholder = isDStar ? 'XLX307' : 'M17-WIL';
		if(destinationLabel) destinationLabel.textContent = isDmr ? (dmrNetwork === 'tgif' ? 'TGIF Talkgroup' : 'Talkgroup') : 'Destination / Reflector';
		if(setupPreview) setupPreview.textContent = 'Check Setup'; if(setupInstall) { setupInstall.textContent = 'Install Bridge'; setupInstall.hidden = true; }
		if(setupFields.setupHost) setupFields.setupHost.placeholder = isDmr && dmrNetwork !== 'tgif' ? 'Required: network master hostname' : selected.host;
		if(setupFields.setupPort) setupFields.setupPort.value = isDmr && (dmrNetwork === 'dmrplus' || dmrNetwork === 'vkdmr') ? '55555' : selected.port;
		if(setupFields.setupDestination) setupFields.setupDestination.value = selected.destination;
		// ESSID box for every DMR network: blank uses ASR's number for the network; a Net Bridge starts 20 higher so it never matches a Standard bridge of the same network.
		var essidDefaults = {freedmr: 11, dmrplus: 12, systemx: 13, amcomm: 14, vkdmr: 15, custom: 16};
		var essidField = document.querySelector('[data-bridge-setup-essid-field]');
		if(essidField && setupFields.setupTgifEssid) {
			var essidNetwork = isDmr && dmrNetwork !== 'tgif';
			essidField.hidden = !isDmr;
			var essidLabel = document.querySelector('[data-bridge-setup-essid-label]');
			var essidHelp = document.querySelector('[data-bridge-setup-essid-help]');
			if(essidHelp && !essidHelp.dataset.plain) essidHelp.dataset.plain = essidHelp.textContent;
			if(essidLabel) essidLabel.innerHTML = essidNetwork ? 'Hotspot ESSID <small>(optional)</small>' : 'TGIF Hotspot ESSID <small>(optional)</small>';
			if(essidHelp) essidHelp.textContent = essidNetwork ? 'For seven-digit DMR IDs only. Leave it as it is unless you know you need a different one. Each login to a network needs its own number: ASR uses 11 to 16 for Standard bridges, and a Net Bridge starts 20 higher (31 to 36).' : essidHelp.dataset.plain;
			var essidDefault = essidNetwork && essidDefaults[dmrNetwork] && String(setupFields.setupDigitalId ? setupFields.setupDigitalId.value : '').replace(/\D/g, '').length === 7 && path === 'net' ? String(essidDefaults[dmrNetwork] + 20) : '';
			autoSet(setupFields.setupTgifEssid, essidDefault);
		}
		// #877: server list, public password and option defaults for the chosen DMR network.
		var serverField = document.querySelector('[data-bridge-setup-server-field]');
		var serverSelect = document.querySelector('[data-bridge-setup-server]');
		var serverList = dmrServersFor(dmrNetwork, isDmr, path);
		if(serverField && serverSelect) {
			serverField.hidden = serverList.length === 0;
			var listKey = serverList.length ? dmrNetwork : '';
			if(serverSelect.dataset.network !== listKey) {
				serverSelect.dataset.network = listKey;
				serverSelect.innerHTML = '';
				if(serverList.length) {
					var choices = [['', 'Choose a server…']].concat(serverList.map(function(entry, index) { return [String(index), entry.label + ' — ' + entry.host]; })).concat([['other', 'Other / enter my own']]);
					choices.forEach(function(choice) { var option = document.createElement('option'); option.value = choice[0]; option.textContent = choice[1]; serverSelect.appendChild(option); });
				}
				autoSet(setupFields.setupHost, '');
				autoSet(setupFields.setupTgifPassword, '');
				// A network with only one server (VKDMR) picks it for you so address, port and password fill in at once.
				if(serverList.length === 1) { serverSelect.value = '0'; serverSelect.dispatchEvent(new Event('change')); }
			}
		}
		var optionsDefault = isDmr ? (dmrOptionDefaults[dmrNetwork] || '') : '';
		autoSet(setupFields.setupDmrOptions, optionsDefault);
		var keepField = document.querySelector('[data-bridge-setup-keep-tg-field]');
		var keepBox = document.querySelector('[data-bridge-setup-keep-tg]');
		if(keepField && keepBox) {
			keepField.hidden = !(isDmr && path === 'standard' && ['freedmr', 'systemx'].indexOf(dmrNetwork) !== -1);
			if(keepBox.dataset.network !== dmrNetwork || keepField.hidden) { keepBox.dataset.network = dmrNetwork; keepBox.checked = false; }
			refreshKeepTg();
		}
		var optionsHelp = document.querySelector('[data-bridge-setup-dmr-options-help]');
		if(optionsHelp) {
			if(!optionsHelp.dataset.plain) optionsHelp.dataset.plain = optionsHelp.textContent;
			optionsHelp.textContent = optionsDefault ? 'Filled in for you. These settings tell the network to drop your link to a talkgroup after 15 minutes of silence and to go back to the default (4000 means unlinked). Leave them as they are unless your network\'s admin told you otherwise. Switching the network and back puts them back.' : optionsHelp.dataset.plain;
		}
		if(isDmr && setupFields.setupDmrUsername && !setupFields.setupDmrUsername.value) setupFields.setupDmrUsername.value = <?php echo json_encode($setupCallsignDefault, JSON_UNESCAPED_SLASHES); ?>;
		if(!isDmr && setupFields.setupTgifPassword) setupFields.setupTgifPassword.value = '';
		if(!isZello) { if(setupFields.setupZelloPassword) setupFields.setupZelloPassword.value=''; if(setupFields.setupZelloPrivateKey) setupFields.setupZelloPrivateKey.value=''; }
		setupPlanDigest = '';
		if(setupInstall) setupInstall.disabled = true;
		if(setupOutput) setupOutput.textContent = '';
		setBridgeSetupState('');
		var unifiedFields = document.querySelector('[data-net-bridge-setup]');
		if(unifiedFields) unifiedFields.hidden = !isUnifiedNet;
		if(isUnifiedNet) updateNetModeSelection();
		var pathField = document.querySelector('[data-bridge-setup-path-field]');
		if(pathField) pathField.hidden = isUnifiedNet;
		if(isUnifiedNet) document.querySelectorAll('.asr-bridge-fields-grid > label').forEach(function(field) {
			if(!field.querySelector('[data-bridge-setup-mode]')) field.hidden = true;
		});	}
	if(setupPanel) setupPanel.addEventListener('input', function(event) {
		if(event.target === setupTitle) setupTitle.dataset.userEdited = '1';
		if(event.target && event.target.matches('[data-bridge-setup-tgif-password], [data-net-tgif-password], [data-net-tgif-static-token], [data-bridge-setup-zello-password], [data-bridge-setup-zello-private-key], [data-bridge-setup-beacon-key]')) return;
		setupPlanDigest = '';
		if(setupPreview) setupPreview.hidden = false;
		if(setupInstall) { setupInstall.hidden = true; setupInstall.disabled = true; }
	});
	document.querySelectorAll('[data-net-mode-choice]').forEach(function(input) { input.addEventListener('change', updateNetModeSelection); });
	var setupServer = document.querySelector('[data-bridge-setup-server]');
	var keepTgBox = document.querySelector('[data-bridge-setup-keep-tg]');
	if(keepTgBox) keepTgBox.addEventListener('change', refreshKeepTg);
	[setupFields.setupDestination, setupFields.setupDmrTimeslot].forEach(function(input) { if(input) input.addEventListener('input', refreshKeepTg); });
	if(setupServer) setupServer.addEventListener('change', function(){
		var list = dmrServerCatalog[dmrServerKey(setupServer.dataset.network)] || [];
		var entry = setupServer.value === '' || setupServer.value === 'other' ? null : list[parseInt(setupServer.value, 10)];
		autoSet(setupFields.setupHost, entry ? entry.host : '');
		if(entry && setupFields.setupPort) setupFields.setupPort.value = String(entry.port);
		autoSet(setupFields.setupTgifPassword, entry && entry.password ? entry.password : '');
	});
	if(setupDmrNetwork) setupDmrNetwork.addEventListener('change', function(){ if(setupTitle) delete setupTitle.dataset.userEdited; updateSetupMode(); });
	if(setupTgifAuthMode) setupTgifAuthMode.addEventListener('change', function(){ if(setupFields.setupTgifPassword) setupFields.setupTgifPassword.value = ''; updateSetupMode(); });
	if(setupMode) setupMode.addEventListener('change', function(){ if(setupTitle) delete setupTitle.dataset.userEdited; updateSetupMode(); });
	if(setupPath) setupPath.addEventListener('change', updateSetupMode);
	if(setupButton && setupPanel) {
		setupButton.addEventListener('click', function () {
			delete setupPanel.dataset.editingManagedDmr;
			updateSetupMode();
			setupPanel.hidden = false;
			if(setupMode) setupMode.focus();
		});
	}
	document.querySelectorAll('[data-edit-direct-dmr]').forEach(function(button) {
		button.addEventListener('click', function() {
			if(!setupPanel || !setupMode || !setupPath) return;
			var values;
			try { values = JSON.parse(button.getAttribute('data-edit-direct-dmr') || '{}'); }
			catch(_error) { return; }
			setupMode.value = 'dmr'; setupPath.value = 'standard';
			if(setupDmrNetwork) setupDmrNetwork.value = values.network || 'tgif';
			if(setupTgifAuthMode) setupTgifAuthMode.value = 'secured';
			if(setupTitle) delete setupTitle.dataset.userEdited;
			updateSetupMode();
			var editable = {
				setupBridgeId:'bridgeId', setupTitle:'title', setupBridgeNode:'bridgeNode',
				setupCallsign:'callsign', setupDigitalId:'digitalId', setupDestination:'destination',
				setupHost:'host', setupPort:'port', setupTgifEssid:'essid',
				setupDmrTimeslot:'timeslot', 
				setupDmrToAslGainDb:'dmrToAslGainDb', setupAslToDmrGainDb:'aslToDmrGainDb',
				setupDmrOptions:'options'
			};
			Object.keys(editable).forEach(function(key) {
				if(setupFields[key] && values[editable[key]] !== undefined) setupFields[key].value = values[editable[key]];
			});
			if(setupFields.setupTgifPassword) setupFields.setupTgifPassword.value = '';
			if(setupTitle) setupTitle.dataset.userEdited = '1';
			setupPanel.dataset.editingManagedDmr = '1';
			setupPanel.hidden = false;
			if(setupPreview) setupPreview.textContent = 'Check Changes';
			setupPanel.scrollIntoView({behavior:'smooth', block:'start'});
			if(setupPreview) setupPreview.focus();
		});
	});
	// Dashboard Net Bridge Mode box: "?dmrSetup=<network>" opens DMR setup with that network preselected.
	(function() {
		var wanted = (new URLSearchParams(window.location.search).get('dmrSetup') || '').toLowerCase();
		if(!wanted || !setupButton || !setupPanel || !setupMode || !setupPath || !setupDmrNetwork) return;
		var known = Array.prototype.some.call(setupDmrNetwork.options, function(option) { return option.value === wanted; });
		if(!known) return;
		delete setupPanel.dataset.editingManagedDmr;
		setupMode.value = 'dmr'; setupDmrNetwork.value = wanted;
		// Prefer the Net Bridge path (one DMR Net Bridge per network) when it is available.
		var netOption = setupPath.querySelector('option[value="net"]');
		setupPath.value = netOption && !netOption.disabled ? 'net' : 'standard';
		if(setupTitle) delete setupTitle.dataset.userEdited;
		updateSetupMode();
		setupPanel.hidden = false;
		setupPanel.scrollIntoView({block:'start'});
	})();
	// "Add Another DMR Network": opens the setup form on DMR + Net Bridge with the first network that has no Net Bridge yet.
	(function() {
		var button = document.querySelector('.asr-setup-dmr-net-button');
		if(!button || !setupPanel || !setupMode || !setupPath || !setupDmrNetwork) return;
		var allOnNetNote = document.createElement('small');
		allOnNetNote.className = 'asr-field-help asr-add-net-note'; allOnNetNote.hidden = true;
		allOnNetNote.textContent = 'All DMR networks are already on your Net Bridge.';
		var manualButton = button.parentNode.querySelector('.asr-add-bridge-button');
		button.parentNode.insertBefore(allOnNetNote, manualButton ? manualButton.nextSibling : button.nextSibling);
		function netToAdd() {
			var installed = Array.prototype.map.call(document.querySelectorAll('input[name="bridgeId[]"]'), function(input) { return input.value; });
			var pick = null;
			Array.prototype.forEach.call(setupDmrNetwork.options, function(option) {
				if(!pick && option.value !== 'tgif' && installed.indexOf('dmr_' + option.value + '_net') === -1) pick = option.value;
			});
			return pick;
		}
		function refreshAddNet() { var left = !!netToAdd(); button.disabled = !left; allOnNetNote.hidden = left; }
		refreshAddNet();
		// Removing a Net network on this page frees it up to be added again before saving.
		document.addEventListener('click', function() { setTimeout(refreshAddNet, 50); });
		button.addEventListener('click', function() {
			var installed = Array.prototype.map.call(document.querySelectorAll('input[name="bridgeId[]"]'), function(input) { return input.value; });
			var pick = netToAdd();
			if(!pick) return;
			delete setupPanel.dataset.editingManagedDmr;
			setupMode.value = 'dmr'; setupDmrNetwork.value = pick;
			setupPath.value = 'net';
			if(setupTitle) delete setupTitle.dataset.userEdited;
			updateSetupMode();
			setupPanel.hidden = false;
			setupPanel.scrollIntoView({block:'start'});
		});
	})();
	if(setupCancel && setupPanel) setupCancel.addEventListener('click', function () { if(bridgeInstallInProgress) return; setupPanel.hidden = true; if(setupFields.setupBeaconLinkKey) setupFields.setupBeaconLinkKey.value = ''; });
	document.querySelectorAll('[data-dmr-security-maintenance]').forEach(function(panel) {
		var button = panel.querySelector('[data-dmr-security-update]');
		var password = panel.querySelector('[data-dmr-hotspot-key]');
		var input = panel.querySelector('[data-dmr-static-token]');
		var status = panel.querySelector('[data-dmr-security-status]');
		if(!button || !input || !status) return;
		button.addEventListener('click', function() {
			var csrf = form ? form.querySelector('input[name="settingsSaveCsrf"]') : null;
			var values = new URLSearchParams();
			values.set('asrAction', 'dmr-security-update');
			values.set('settingsSaveCsrf', csrf ? csrf.value : '');
			values.set('bridgeId', panel.getAttribute('data-bridge-id') || '');
			values.set('tgifPassword', password ? password.value : '');
			values.set('tgifStaticToken', input.value);
			button.disabled = true;
			status.textContent = 'Saving and verifying DMR security…';
			fetch(window.location.href.split('#')[0], {method:'POST', credentials:'same-origin', cache:'no-store', headers:{'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8'}, body:values.toString()})
				.then(function(response) { return response.json().catch(function() { throw new Error('TGIF token update returned an invalid response.'); }).then(function(data) { if(!response.ok || !data.ok) throw new Error(data.error || 'TGIF token update failed.'); return data.result; }); })
				.then(function(result) { if(password) password.value = ''; input.value = ''; status.textContent = 'Saved for DMR ID/ESSID ' + (result.dmrNetworkId || 'configured on this bridge') + '. Test a talkgroup from the main dashboard.'; })
				.catch(function(error) { status.textContent = error instanceof Error ? error.message : 'TGIF token update failed.'; })
				.finally(function() { button.disabled = false; });
		});
	});
	document.querySelectorAll('[data-net-bridge-reset]').forEach(function(panel) {
		var button = panel.querySelector('[data-net-bridge-reset-button]');
		var status = panel.querySelector('[data-net-bridge-reset-status]');
		if(!button || !status) return;
		button.addEventListener('click', function() {
			if(!window.confirm('Reset the Net Bridge runtime now? The current digital session will disconnect briefly. Other bridges and saved settings will not be changed.')) return;
			var csrf = form ? form.querySelector('input[name="settingsSaveCsrf"]') : null;
			var values = new URLSearchParams();
			values.set('asrAction', 'net-bridge-reset');
			values.set('settingsSaveCsrf', csrf ? csrf.value : '');
			values.set('confirmation', 'RESET NET BRIDGE');
			button.disabled = true;
			status.textContent = 'Resetting the Net Bridge runtime and restoring node 1999…';
			fetch(window.location.href.split('#')[0], {method:'POST', credentials:'same-origin', cache:'no-store', headers:{'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8'}, body:values.toString()})
				.then(function(response) { return response.json().catch(function() { throw new Error('Net Bridge reset returned an invalid response.'); }).then(function(data) { if(!response.ok || !data.ok) throw new Error(data.error || 'Net Bridge reset failed.'); return data.result; }); })
				.then(function(result) { status.textContent = 'Reset complete. ' + String(result.mode || 'Selected').toUpperCase() + ' is active and node 1999 is restored.'; })
				.catch(function(error) { status.textContent = error instanceof Error ? error.message : 'Net Bridge reset failed.'; })
				.finally(function() { button.disabled = false; });
		});
	});
	// Status colors and the spinner come from data-state (#880); the text always says it too.
	function setBridgeSetupState(state) {
		if(!setupOutput) return;
		if(state) setupOutput.setAttribute('data-state', state); else setupOutput.removeAttribute('data-state');
	}
	// A finished install reloads Settings, so keep its result for the next page.
	var bridgeInstallResultKey = 'asrBridgeInstallResult';
	function saveBridgeInstallResult(label, node) {
		try { window.sessionStorage.setItem(bridgeInstallResultKey, JSON.stringify({label:String(label), node:String(node), at:Date.now()})); } catch(error) {}
	}
	function showSavedBridgeInstallResult() {
		var saved = null;
		try { saved = JSON.parse(window.sessionStorage.getItem(bridgeInstallResultKey) || 'null'); window.sessionStorage.removeItem(bridgeInstallResultKey); } catch(error) { return; }
		if(!saved || !/[?&]asrSetupRefresh=/.test(window.location.search) || Date.now() - saved.at > 120000) return;
		var input = Array.prototype.filter.call(document.querySelectorAll('input[name="bridgeNode[]"]'), function(field) { return field.value === saved.node; })[0];
		var card = input ? input.closest('.asr-bridge-settings-row, .asr-unified-net-bridge-settings') : null;
		var target = card || document.querySelector('.asr-bridge-settings-table');
		if(!target) return;
		var section = target.closest('.asr-settings-section');
		if(section && section.classList.contains('is-collapsed')) setSectionExpanded(section, true);
		var banner = document.createElement('div');
		banner.className = 'asr-bridge-setup-status';
		banner.setAttribute('data-state', 'success');
		banner.setAttribute('data-bridge-install-result', '');
		banner.setAttribute('role', 'status');
		banner.textContent = saved.label + ' bridge installed on node ' + saved.node + '.';
		target.parentNode.insertBefore(banner, card || target);
		banner.scrollIntoView({block:'center'});
	}
	if(document.readyState === 'complete') showSavedBridgeInstallResult();
	else window.addEventListener('load', showSavedBridgeInstallResult);
	function renderBridgeSetupError(error, fallback) {
		if(!setupOutput) return;
		setupOutput.hidden = false;
		setupOutput.setAttribute('role', 'alert');
		var diagnostic = error && error.diagnostic ? error.diagnostic : {};
		var stage = diagnostic.stage ? ' [' + diagnostic.stage + (diagnostic.requestId ? ' · ' + diagnostic.requestId : '') + ']' : '';
		var runtime = error && error.runtimeDiagnostic && error.runtimeDiagnostic.classification
			? '\nRuntime diagnosis: ' + error.runtimeDiagnostic.classification.replace(/_/g, ' ') : '';
		setupOutput.textContent = 'Installation failed' + stage + ':\n' + (error && error.message ? error.message : fallback) + runtime;
		setBridgeSetupState('failed');
		if(setupOutput.scrollIntoView) setupOutput.scrollIntoView({block:'nearest'});
		if(setupInstall) {
			setupInstall.hidden = false;
			setupInstall.disabled = !/^[a-f0-9]{64}$/.test(setupPlanDigest);
		}
	}
	function bridgeSetupRequestId() {
		if(window.crypto && typeof window.crypto.randomUUID === 'function') return window.crypto.randomUUID();
		return 'asr-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 12);
	}
	function collectDmrInstallDiagnostics(requestId) {
		var values = new URLSearchParams();
		var token = form ? form.querySelector('input[name="settingsSaveCsrf"]') : null;
		values.set('asrAction', 'dmr-diagnose');
		values.set('settingsSaveCsrf', token ? token.value : '');
		values.set('setupRequestId', requestId || bridgeSetupRequestId());
		values.set('setupBridgeId', setupFields.setupBridgeId ? setupFields.setupBridgeId.value.trim() : '');
		return fetch(window.location.href.split('#')[0], {method:'POST', credentials:'same-origin', cache:'no-store', headers:{'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8'}, body:values.toString()})
			.then(function(response) { return response.json().then(function(data) { return data && data.ok ? data.result : null; }); })
			.catch(function() { return null; });
	}
	// Dedicated immediate operation, separate from unsaved Settings changes.
    document.querySelectorAll('[data-zello-retire-preview]').forEach(function(previewButton) {
        var row = previewButton.closest('.asr-bridge-panel-body');
        var applyButton = row.querySelector('[data-zello-retire-apply]');
        var output = row.querySelector('[data-zello-retire-output]');
        var digest = '';
        function request(action) {
            var body = new URLSearchParams();
            body.set('asrAction', action);
            body.set('setupRequestId', bridgeSetupRequestId());
            var token = form ? form.querySelector('input[name="settingsSaveCsrf"]') : null;
            body.set('settingsSaveCsrf', token ? token.value : '');
            if(action === 'zello-retire') {
                body.set('setupPlanDigest', digest);
                body.set('confirmation', 'REMOVE ZELLO');
            }
            previewButton.disabled = applyButton.disabled = true;
            output.hidden = false;
            output.textContent = action === 'zello-retire' ? 'Removing Zello. Do not close this page…' : 'Checking exact Zello ownership…';
            return fetch(window.location.href.split('#')[0], {
                method:'POST', credentials:'same-origin', cache:'no-store',
                headers:{'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8'},body:body.toString()
            }).then(function(response) {
                return response.json().then(function(data) {
                    if(!response.ok || !data.ok) throw new Error(data.error || 'Zello removal failed.');
                    return data.result;
                });
            });
        }
        function failed(error) {
            digest = '';
            applyButton.hidden = true;
            applyButton.disabled = true;
            previewButton.disabled = false;
            output.textContent = error.message || 'Zello removal status unavailable. Reload and check ownership before retrying.';
        }
        previewButton.addEventListener('click',function() {
            digest = '';
            applyButton.hidden = true;
            request('zello-retire-plan').then(function(result) {
                if(!result || result.bridgeId !== 'zello' || !/^[a-f0-9]{64}$/.test(result.digest)) throw new Error('Invalid Zello removal preview.');
                digest = result.digest;
                output.textContent = 'Remove Zello bridge node ' + result.bridgeNode +
                    '\nStops the service, removes its card, dedicated files and firewall fence, and restarts Asterisk.' +
                    '\nPreserves other bridges, local images and shared policy. Other connections may briefly disconnect.' +
                    '\nNo changes have been applied. Unsaved Settings changes will not be saved.';
                previewButton.disabled = false;
                applyButton.hidden = false;
                applyButton.disabled = false;
            }).catch(failed);
        });
        applyButton.addEventListener('click',function() {
            if(!digest || !window.confirm('Remove the Zello bridge now? This restarts Asterisk and discards unsaved Settings changes on reload.')) return;
            request('zello-retire').then(function(result) {
                if(!result || result.retired !== true) throw new Error('Zello removal was not verified.');
                digest = '';
                output.textContent = 'Zello removed successfully. Reloading Settings…';
                // The operator already confirmed discarding unsaved settings.
                // Clear only the ordinary dirty-form warning after verified removal.
                if(form) form.dispatchEvent(new Event('asr:settings-discard-confirmed'));
                window.location.reload();
            }).catch(failed);
        });
    });
	document.querySelectorAll('[data-beacon-lifecycle]').forEach(function(button) {
		button.addEventListener('click', async function() {
			var panel = button.closest('.asr-bridge-panel-body');
			var output = panel.querySelector('[data-beacon-lifecycle-result]');
			var buttons = Array.from(panel.querySelectorAll('[data-beacon-lifecycle]'));
			var editor = panel.closest('#asrBridgeEditorDialog');
			var footerRemove = editor && editor.querySelector('[data-modal-delete]');
			if(footerRemove) buttons.push(footerRemove);
			buttons.forEach(function(b) { b.disabled = true; });
			async function call(operation, extra) {
				var values = new URLSearchParams(Object.assign({asrAction:'beacon-lifecycle', beaconOperation:operation, settingsSaveCsrf:form.querySelector('input[name="settingsSaveCsrf"]').value}, extra || {}));
				var response = await fetch(window.location.href.split('#')[0], {method:'POST', credentials:'same-origin', cache:'no-store', headers:{'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8'}, body:values.toString()});
				var data = await response.json();
				if(!response.ok || !data.ok) throw new Error(data.error || 'Beacon lifecycle failed.');
				return data.result;
			}
			try {
				output.textContent = 'Checking Beacon ownership…';
				var plan = await call('preview');
                if(button.dataset.beaconLifecycle === 'check') {
                    var readiness = plan.runtimeReadiness || {};
                    output.textContent = 'Beacon version: ' + (readiness.version || 'Unavailable') +
                        '\nMinimum required: 1.1.8 (' + (readiness.versionSupported ? 'met' : 'not verified') + ')' +
                        '\nConnection: ' + (readiness.connected ? 'Connected' : 'Not verified') +
                        '\nASR panel attribution: ' + (readiness.panelAsr ? 'Confirmed' : 'Not confirmed') +
                        '\nCredential file protection: ' + (readiness.configPrivate ? 'Private' : 'Not verified') +
                        '\nOwnership: ' + (plan.runtimeOwned ? 'ASR-installed' : 'Adopted external runtime') +
                        (plan.recoveryReviewRequired ? '\nRecovery review required; do not retry.' : '\nUpdate: ' + (plan.updateAvailable ? 'Available' : 'Unavailable') + '\nUninstall: ' + (plan.uninstallAvailable ? 'Available' : 'Unavailable'));
                    return;
                }
                if(plan.recoveryReviewRequired || (button.dataset.beaconLifecycle === 'update' ? !plan.updateAvailable : (plan.runtimeOwned && !plan.uninstallAvailable))) {
                    throw new Error('Beacon runtime changes are unavailable on this host or require recovery review. Check Beacon Status and resolve any pending recovery before retrying.');
                }
				var op = button.dataset.beaconLifecycle === 'update' ? 'update' : (plan.runtimeOwned ? 'uninstall' : 'detach');
				if(op === 'update' && !plan.updateAvailable) throw new Error('Update this externally installed runtime using its vendor installer.');
				var keyField = panel.querySelector('[data-beacon-update-key]');
				if(op === 'update' && (!keyField || !keyField.value.trim())) { if(keyField) keyField.focus(); throw new Error('Enter your authorized Beacon key or official install command before updating.'); }
				var message = op === 'update' ? 'Update Beacon using the official QSO One installer? Keep Beacon connected and idle, disconnect all other AllStar and bridge links, and leave the local Beacon private-node link connected. Beacon may briefly disconnect.' : op === 'uninstall' ? 'Remove the ASR-installed Beacon runtime? Disconnect other AllStar and bridge links, leave the local Beacon private-node link connected, and ensure Beacon is idle. The room may be intentionally disconnected. Asterisk may restart. You need an authorized key to reinstall.' : 'Remove only the ASR card? The external Beacon runtime and Asterisk transport will remain active.';
				if(!window.confirm(message)) { output.textContent = 'Cancelled.'; return; }
				var fields = {setupPlanDigest:plan.digest, setupBeaconRestartApproved:op === 'uninstall' ? '1':'0', setupBeaconDownloadApproved:op === 'update' ? '1':'0'};
				if(op === 'update') { fields.setupBeaconLinkKey = keyField.value; keyField.value = ''; }
				var result = await call(op, fields);
				output.textContent = result.message || 'Beacon lifecycle completed.';
				if(op !== 'update') window.location.reload();
			} catch(error) { output.textContent = error.message || 'Beacon lifecycle failed.'; }
			finally { buttons.forEach(function(b) { b.disabled = false; }); }
		});
	});
	function bridgeSetupRequest(action) {
		var requestDispatched = false;
		var values = new URLSearchParams();
		values.set('asrAction', action);
		setupLastRequestId = bridgeSetupRequestId();
		values.set('setupRequestId', setupLastRequestId);
		var token = form ? form.querySelector('input[name="settingsSaveCsrf"]') : null;
		values.set('settingsSaveCsrf', token ? token.value : '');
		values.set('setupBridgeRole', currentSetupPath() === 'net' ? 'net' : 'standard');
		values.set('setupBridgePath', 'standard'); // Net or Standard is carried by setupBridgeRole
		values.set('setupManagedEdit', setupPanel && setupPanel.dataset.editingManagedDmr === '1' ? '1' : '0');
		// Callsign belongs to the node, not the bridge form. Always send the server-derived node callsign.
		if(setupCallsign && <?php echo $setupCallsignDefault === 'SCRATCH' ? 'false' : 'true'; ?>) setupCallsign.value = <?php echo json_encode($setupCallsignDefault, JSON_UNESCAPED_SLASHES); ?>;
		Object.keys(setupFields).forEach(function(key) {
			if(key === 'setupBeaconLinkKey' && action !== 'beacon-install') return;
			if(['setupTgifPassword','setupNetTgifPassword','setupNetTgifStaticToken','setupZelloPassword','setupZelloPrivateKey'].indexOf(key) !== -1 && !action.endsWith('-install')) return;
			var rawValue = setupFields[key] ? setupFields[key].value : '';
			values.set(key, ['setupZelloPassword','setupZelloPrivateKey'].indexOf(key) !== -1 ? rawValue : rawValue.trim());
		});
		if(action === 'beacon-install') {
			if(beaconPreview && beaconPreview.vendorActivationPending) values.delete('setupBeaconLinkKey');
			values.set('setupBeaconRestartApproved', beaconRestartApproved ? '1' : '0');
			values.set('setupBeaconDownloadApproved', beaconDownloadApproved ? '1' : '0');
			if(setupFields.setupBeaconLinkKey) setupFields.setupBeaconLinkKey.value = '';
		}
		if(currentSetupMode() === 'net_bridge') {
			selectedNetModes(false).forEach(function(mode) { values.append('setupNetModes[]', mode); });
			values.set('setupCallsign', setupFields.setupNetCallsign ? setupFields.setupNetCallsign.value.trim() : '');
			values.set('setupDigitalId', setupFields.setupNetDigitalId ? setupFields.setupNetDigitalId.value.trim() : '');
			values.set('setupTgifAuthMode', setupFields.setupNetTgifAuthMode ? setupFields.setupNetTgifAuthMode.value : 'legacy');
			if(action.endsWith('-install')) values.set('setupTgifPassword', setupFields.setupNetTgifPassword ? setupFields.setupNetTgifPassword.value : '');
			if(action.endsWith('-install')) values.set('setupTgifStaticToken', setupFields.setupNetTgifStaticToken ? setupFields.setupNetTgifStaticToken.value : '');
		}		if(action.endsWith('-install')) values.set('setupPlanDigest', setupPlanDigest);
		setupPreview.disabled = true;
		if(setupInstall) setupInstall.disabled = true;
		if(setupOutput) setupOutput.hidden = false;
		var modeLabel = currentSetupMode() === 'dstar' ? 'D-Star' : currentSetupMode().toUpperCase();
		setupOutput.removeAttribute('role');
		setBridgeSetupState('running');
		if(action.endsWith('-plan')) setupOutput.textContent = 'Detecting this ASL3 system and validating the ' + modeLabel + ' installation plan…'; else if(action === 'beacon-install') setupOutput.textContent = beaconPreview && beaconPreview.vendorActivationPending ? 'Activating Beacon and verifying AllStar transport…' : 'Downloading and installing the authorized Beacon runtime…'; else setupOutput.textContent = 'Installing the ' + modeLabel + ' bridge. This may compile pinned software; DO NOT CLOSE THIS PAGE…';
		requestDispatched = true;
		return fetch(window.location.href.split('#')[0], {
			method: 'POST', credentials: 'same-origin', cache: 'no-store',
			headers: {'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8'},
			body: values.toString()
		}).then(function(response) {
			return response.json().catch(function() { var invalidResponse = new Error('Bridge setup returned an invalid response.'); invalidResponse.diagnostic = {requestId:setupLastRequestId, stage:'api_invalid_response'}; throw invalidResponse; })
				.then(function(data) {
					if(!response.ok || !data.ok) { var requestError = new Error(data.error || 'Bridge setup failed.'); requestError.diagnostic = data.diagnostic || {requestId:setupLastRequestId, stage:'api_rejection'}; throw requestError; }
					return data.result;
				});
		}).catch(function(error) {
			if(!error.diagnostic) error.diagnostic = {requestId:setupLastRequestId, stage:requestDispatched ? 'api_response_unavailable' : 'installation_request_not_submitted'};
			throw error;
		}).finally(function() { setupPreview.disabled = bridgeSettingsReloadRequired || bridgeInstallInProgress; });
	}
	function renderBridgeSetupPlan(result) {
		if(setupOutput) setupOutput.hidden = false;
		setBridgeSetupState('');
		var mode = currentSetupMode();
		var label = mode.toUpperCase();
		var ports = result.ports || {};
		setupPlanDigest = typeof result.digest === 'string' ? result.digest : '';
		var details;
		if(mode === 'net_bridge') {
			var plannedModes = Array.isArray(result.modes) ? result.modes.map(function(item) { return String(item).toUpperCase(); }) : [];
			details = 'Modes in this plan: ' + plannedModes.join(', ') + '\nOnly one installed mode runtime will be active at a time.';
		} else if(mode === 'm17') {			var changed = Array.isArray(result.changed) && result.changed.length ? result.changed.join('\n  ') : 'None (installation is already current)';
			details = 'M17 UDP port: ' + ports.m17 + '\n' +
				'USRP receive/transmit: ' + ports.usrpRx + ' / ' + ports.usrpTx + '\n' +
				'Files to change:\n  ' + changed;
		} else if(mode === 'beacon') {
			beaconPreview = result;
			details = (result.runtimePresent ? 'Existing vendor runtime detected' : 'Vendor runtime download required') +
				'\nUSRP receive/transmit: ' + ports.usrp_rx + ' / ' + ports.usrp_tx +
				'\nLocal IAX port: ' + result.iaxPort +
				'\nAsterisk restart: ' + (result.asteriskRestartRequired ? 'Required — interrupts connections' : 'Not required');
			if(result.vendorStageOnly) details = 'Install Beacon from the official source, then validate the vendor transport automatically. Asterisk restart approval will be requested before activation.';
			if(result.vendorActivationPending) details = 'Beacon runtime installed. Leave the command/key field blank; Install Bridge activates the local transport and adds the ASR card after you approve the Asterisk restart.';
			if(result.vendorStageBlocked) details += '\nFresh vendor installation is not yet qualified on this node.';
		} else if(mode === 'zello') {
			var runtime = result.runtime || {};
			details = (runtime.contract === 'external-isolated-v1'
				? 'Locally supplied isolated Zello images: validated manifest\n'
				: 'External Zello runtime: validated manifest and Docker/Compose\n') +
				'Source: ' + (runtime.source || 'unavailable') + ' · Version: ' + (runtime.version || 'unavailable') + '\n' +
				'Path: ' + (runtime.path || 'unavailable') + '\n' +
				(Array.isArray(runtime.dependencies) ? 'Prerequisites: ' + runtime.dependencies.join(', ') + '\n' : '') +
				'USRP receive/transmit: ' + ports.usrp_rx + ' / ' + ports.usrp_tx;
		} else if(mode === 'dmr') {
			details = 'Managed direct DVSwitch/TGIF runtime: yes\n' +
				'TGIF hotspot/network ID: ' + (result.dmrNetworkId || 'automatic') + '\n' +
				'USRP receive/transmit: ' + ports.usrp_rx + ' / ' + ports.usrp_tx + '\n' +
				'MMDVM local / vocoder: ' + ports.mmdvm_local + ' / ' + ports.emulator;
		} else {
			var services = Array.isArray(result.services) ? result.services.join('\n  ') : '';
			details = 'USRP receive/transmit: ' + ports.usrp_rx + ' / ' + ports.usrp_tx + '\n' +
				'Gateway network port: ' + ports.network + '\n' +
				'Software vocoder port: ' + ports.emulator + '\n' +
				'Managed services:\n  ' + services;
		}
		setupOutput.textContent = 'Validated ' + label + ' installation plan\n' +
			'Bridge node: ' + result.bridgeNode + '\n' + details +
			'\n\nNo changes have been applied. Live audio qualification remains a separate status.';
		if(result.activationBlocked === true) {
			setupPlanDigest = '';
			setupOutput.textContent += '\n\nIsolated runtime activation is not yet qualified. Installation is disabled.';
		}
		if(setupInstall) { setupInstall.hidden = false; setupInstall.disabled = !/^[a-f0-9]{64}$/.test(setupPlanDigest); }
	}
	if(setupPreview && setupOutput) setupPreview.addEventListener('click', function () {
		if(bridgeSettingsReloadRequired || bridgeInstallInProgress) return;
		var mode = currentSetupMode();
		if(mode === 'zello') setupPlanDigest = '';
		var action = mode === 'net_bridge' ? 'net-bridge-plan' : mode + '-plan';
		Promise.resolve().then(function() { return bridgeSetupRequest(action); }).then(renderBridgeSetupPlan)
			.catch(function(error) { renderBridgeSetupError(error, mode.toUpperCase() + ' plan failed.'); });
	});
	if(setupInstall && setupOutput) setupInstall.addEventListener('click', function () {
		if(bridgeSettingsReloadRequired || bridgeInstallInProgress) return;
		if(settingsSnapshot() !== initialSettingsSnapshot) {
			var pendingNames = window.asrPendingRemovalNames || [];
			window.alert(pendingNames.length
				? 'Finish the pending change first. Waiting to be removed: ' + pendingNames.map(function(n) { return '“' + n + '”'; }).join(', ') + '.\n\nPress Save All Bridge Changes to remove it, then add the new bridge.'
				: 'Finish the pending change first. Some Settings on this page were changed but not saved.\n\nPress Save All Bridge Changes (or reload Settings to discard), then add the new bridge.');
			return;
		}
		var mode = currentSetupMode();
		var label = mode.toUpperCase();
		if(mode === 'dmr' && (!setupDmrNetwork || setupDmrNetwork.value === 'tgif') && setupTgifAuthMode && setupTgifAuthMode.value === 'secured') {
			var hotspotKey = setupFields.setupTgifPassword ? setupFields.setupTgifPassword.value : '';
			var keepingManagedKey = currentSetupPath() === 'standard' && setupPanel && setupPanel.dataset.editingManagedDmr === '1' && !hotspotKey;
			if(!keepingManagedKey && (!hotspotKey || hotspotKey.length > 128 || /[\x00-\x1F\x7F]/.test(hotspotKey))) {
				renderBridgeSetupError(new Error('Enter the TGIF hotspot security key before installing. Check Setup does not send or validate this secret.'), label + ' installation cannot start.');
				if(setupFields.setupTgifPassword) setupFields.setupTgifPassword.focus();
				return;
			}
		}
		if(mode === 'beacon') {
			beaconRestartApproved = false;
			beaconDownloadApproved = false;
			if(!beaconPreview || beaconPreview.digest !== setupPlanDigest) return;
			if(beaconPreview.vendorStageBlocked) { renderBridgeSetupError(new Error('Fresh Beacon installation is not yet qualified on this node.'), 'Beacon setup blocked.'); return; }
			if(!beaconPreview.runtimePresent) {
				if(!setupFields.setupBeaconLinkKey || !setupFields.setupBeaconLinkKey.value.trim()) {
					renderBridgeSetupError(new Error('Paste your authorized QSO One key or command #1 before installing.'), 'Beacon setup cannot start.');
					return;
				}
				beaconDownloadApproved = window.confirm('Download the external Beacon runtime from QSO One? Proceed only if authorized to install it.');
				if(!beaconDownloadApproved) return;
			}
			if(beaconPreview.vendorActivationPending && setupFields.setupBeaconLinkKey) setupFields.setupBeaconLinkKey.value = '';
			if(beaconPreview.asteriskRestartRequired) {
				beaconRestartApproved = window.confirm('Restart Asterisk now? This temporarily disconnects existing AllStar links and bridges.');
				if(!beaconRestartApproved) return;
			}
		}
		var identity = mode === 'zello' && setupFields.setupZelloUsername ? ' as Zello account "' + setupFields.setupZelloUsername.value.trim() + '"' : '';
		if(!window.confirm('Install this ' + label + ' bridge' + identity + ' using the validated plan?')) return;
		var action = mode === 'net_bridge' ? 'net-bridge-install' : mode + '-install';
		var startingBeaconNode = mode === 'beacon' ? setupFields.setupBridgeNode.value : '';
		var startingBeaconTitle = mode === 'beacon' ? setupFields.setupTitle.value : '';
		var startingBeaconPlan = mode === 'beacon' ? beaconPreview : null;
		bridgeInstallInProgress = true;
		Promise.resolve().then(function() { return bridgeSetupRequest(action); }).then(async function(result) {
            if(mode === 'beacon' && result.vendorStageOnly === true) {
                setupPlanDigest = '';
                setupOutput.textContent = 'Official Beacon runtime installed. Checking the local transport before activation…';
                setBridgeSetupState('running');
                function sameBeaconSetup() {
                    return currentSetupMode() === 'beacon' && currentSetupPath() === 'standard' &&
                        setupFields.setupBridgeNode.value === startingBeaconNode &&
                        setupFields.setupTitle.value === startingBeaconTitle &&
                        setupPanel && !setupPanel.hidden;
                }
                if(!sameBeaconSetup()) throw new Error('Beacon runtime installed. Reopen Beacon setup and check the transport to continue.');
                var activationPlan = await bridgeSetupRequest('beacon-plan');
                if(!sameBeaconSetup() || !activationPlan.vendorActivationPending ||
                    String(activationPlan.bridgeNode) !== String(startingBeaconPlan.bridgeNode) ||
                    !activationPlan.asteriskRestartRequired || !/^[a-f0-9]{64}$/.test(activationPlan.digest || '')) {
                    throw new Error('Beacon runtime installed. Local transport needs review before activation.');
                }
                renderBridgeSetupPlan(activationPlan);
                if(setupPreview) setupPreview.disabled = true;
                if(setupInstall) setupInstall.disabled = true;
                if(setupFields.setupBeaconLinkKey) setupFields.setupBeaconLinkKey.value = '';
                beaconDownloadApproved = false;
                beaconRestartApproved = window.confirm('Beacon runtime installed. Restart Asterisk to activate its validated AllStar transport? This temporarily disconnects existing links and bridges.');
                if(!beaconRestartApproved) {
                    bridgeInstallInProgress = false;
                    setupOutput.textContent = 'Beacon runtime installed; activation deferred. Click Install Bridge when ready to restart Asterisk.';
                    setBridgeSetupState('');
                    if(setupPreview) setupPreview.disabled = false;
                    if(setupInstall) setupInstall.disabled = false;
                    return null;
                }
                if(!sameBeaconSetup()) throw new Error('Beacon setup changed; check setup again before activation.');
                return bridgeSetupRequest('beacon-install');
            }
            return result;
        }).then(function(result) {
			bridgeInstallInProgress = false;
            if(result === null) return;
            if(mode === 'beacon' && result.vendorStageOnly === true) throw new Error('Unexpected Beacon stage response; review setup before retrying.');
			var qualification = mode === 'beacon' ? 'Beacon installation saved; verify the room connection and two-way audio on the dashboard.' : 'Provisioning and managed-service startup passed. Live RF/audio qualification is still pending.';
			setupOutput.textContent = label + ' bridge installation committed successfully.\nBridge node: ' + result.bridgeNode +
				'\n\n' + qualification + ' The bridge is already saved: you do not need to press Save All Bridge Changes. Reload Settings to view the new bridge card.';
			if(mode === 'dmr' && setupFields.setupTgifPassword) setupFields.setupTgifPassword.value = '';
			if(mode === 'net_bridge') { if(setupFields.setupNetTgifPassword) setupFields.setupNetTgifPassword.value = ''; if(setupFields.setupNetTgifStaticToken) setupFields.setupNetTgifStaticToken.value = ''; }
			if(mode === 'beacon' && setupFields.setupBeaconLinkKey) setupFields.setupBeaconLinkKey.value = '';
			if(mode === 'zello') { if(setupFields.setupZelloPassword) setupFields.setupZelloPassword.value=''; if(setupFields.setupZelloPrivateKey) setupFields.setupZelloPrivateKey.value=''; }
			setBridgeSetupState('success');
			saveBridgeInstallResult(label, result.bridgeNode);
			setupPlanDigest = '';
			bridgeSettingsReloadRequired = true;
			if(setupInstall) setupInstall.disabled = true;
			if(setupPreview) setupPreview.disabled = true;
			var reload = document.createElement('button');
			reload.type = 'button';
			reload.dataset.bridgeReloadSettings = '1';
			reload.textContent = 'Reload Settings';
			reload.addEventListener('click', refreshProvisionedSettings);
			setupOutput.appendChild(document.createElement('br'));
			setupOutput.appendChild(reload);
			refreshProvisionedSettings();
		}).catch(function(error) {
			bridgeInstallInProgress = false;
            if(setupPreview) setupPreview.disabled = false;
			if(mode !== 'dmr') { renderBridgeSetupError(error, mode === 'beacon' ? 'Beacon setup did not complete. Review the message. If the runtime was installed, use Check Setup with the key field blank to resume activation; if recovery review is required, contact your node administrator before retrying.' : label + ' installation failed and was rolled back.'); return; }
			collectDmrInstallDiagnostics(setupLastRequestId).then(function(runtimeDiagnostic) {
				error.runtimeDiagnostic = runtimeDiagnostic;
				renderBridgeSetupError(error, label + ' installation failed and was rolled back.');
			});
		});
	});
	Object.keys(setupFields).forEach(function(key) {
		if(setupFields[key]) setupFields[key].addEventListener('input', function() {
			if(['setupTgifPassword','setupNetTgifPassword','setupNetTgifStaticToken','setupZelloPassword','setupZelloPrivateKey','setupBeaconLinkKey'].indexOf(key) !== -1) return;
			setupPlanDigest = '';
			if(setupInstall) setupInstall.disabled = true;
		});
	});
	if(addButton && table && template) {
		addButton.addEventListener('click', function () {
			if(rows().length >= max) return;
				var fragment = template.content.cloneNode(true);
				table.appendChild(fragment);
				refreshBridgeTitles();
				refreshBridgeTypes();
				updateAddButton();
				updateBridgeOrderControls();
			var addedRows = rows();
			if(addedRows.length) setBridgeExpanded(addedRows[addedRows.length - 1], true);
		});
	}
	Array.prototype.slice.call(document.querySelectorAll('.asr-settings-section')).forEach(function (section) {
		setSectionExpanded(section, !section.classList.contains('is-collapsed'));
	});
	rows().forEach(function (row) {
		setBridgeExpanded(row, !row.classList.contains('is-collapsed'));
	});
		refreshBridgeTitles();
	refreshTgifState();
	refreshBridgeTypes();
	updateAddButton();
	updateBridgeOrderControls();
	updateRollbackButton();
	loadBridgeDiagnostics();
	pollRollbackStatus();
	initialSettingsSnapshot = settingsSnapshot();
})();
</script>
<?php if($modernSettings): ?>
<script src="<?php echo asrSettingsH(asrSettingsWebPath('js/asr-settings-modern.js') . '?v=' . rawurlencode(ASR_REIMAGINED_VERSION_LABEL) . '-account-pref'); ?>"></script>
<script src="<?php echo asrSettingsH(asrSettingsWebPath('js/asr-backup-transport.js') . '?v=' . rawurlencode(ASR_REIMAGINED_VERSION_LABEL) . '-http-passphrase'); ?>"></script>
<?php endif; ?>
<?php
asExit();
