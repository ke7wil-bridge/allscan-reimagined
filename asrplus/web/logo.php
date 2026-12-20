<?php
declare(strict_types=1);
// The network's own logo, set on the Logo & name page (which shows it even
// while it is off). Only for visitors who may use ASRPlus. The file is a PNG
// the asrplus-branding helper wrote itself (re-encoded, no metadata).
require __DIR__ . '/asrplus-common.php';

header('X-Content-Type-Options: nosniff');
header('X-Robots-Tag: noindex, nofollow');
header("Content-Security-Policy: default-src 'none'; sandbox");
$brand = asrplus_branding_settings();
$path = ASRPLUS_BRANDING_DIR . '/logo.png';
if ($brand === null || $brand['logo'] === null || !is_readable($path) || filesize($path) > 4 * 1024 * 1024) {
    header('Cache-Control: no-store');
    http_response_code(404);
    exit;
}
$data = (string) file_get_contents($path);
if (!hash_equals($brand['logo']['sha256'], hash('sha256', $data))) {
    header('Cache-Control: no-store');
    http_response_code(404);
    exit;
}
header('Content-Type: image/png');
// The address carries the logo's hash, so a new logo is a new address.
header('Cache-Control: private, max-age=31536000, immutable');
header('Content-Length: ' . strlen($data));
echo $data;
