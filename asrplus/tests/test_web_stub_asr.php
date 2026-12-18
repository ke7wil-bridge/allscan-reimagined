<?php
// Offline stand-in for ASR's include/common.php, used only by the ASRPlus web
// tests. The signed-in user comes from the stub_user cookie:
// admin, modify, readonly, or none.
define('PERMISSION_NONE', 0);
define('PERMISSION_READ_ONLY', 2);
define('PERMISSION_READ_MODIFY', 4);
define('PERMISSION_FULL', 6);
define('PERMISSION_ADMIN', 10);
function asInit(&$msg) {}
function dbInit() { return new stdClass(); }
function checkTables($db, &$msg) {}
function validDbID($id) { return is_numeric($id) && (int) $id > 0; }
class CfgModel { function __construct($db) {} }
class UserModel {
    function __construct($db) {}
    function validate() {
        $levels = ['admin' => PERMISSION_ADMIN, 'modify' => PERMISSION_READ_MODIFY, 'readonly' => PERMISSION_READ_ONLY];
        $role = (string) ($_COOKIE['stub_user'] ?? '');
        if (!isset($levels[$role])) return null;
        $user = new stdClass();
        $user->user_id = 7;
        $user->name = 'tester ' . $role;
        $user->permission = $levels[$role];
        return $user;
    }
}
function userPermission() { global $user; return isset($user->permission) ? (int) $user->permission : PERMISSION_NONE; }
function adminUser() { return userPermission() >= PERMISSION_ADMIN; }
function modifyOk() { return userPermission() >= PERMISSION_READ_MODIFY; }
