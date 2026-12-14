#!/usr/bin/env php
<?php
// Exercise the real model with an in-memory database fixture, never live accounts.
declare(strict_types=1);
$mode = $argv[2] ?? '';
if ($mode === 'json') define('ASR_JSON_API', true);
elseif ($mode !== 'legacy') throw new RuntimeException('Expected json or legacy mode.');
require $argv[1];
function validDbID($i) { return $i > 0 && ctype_digit((string)$i); }
function okMsg($msg) {
    if (defined('ASR_JSON_API') && ASR_JSON_API) throw new Error('HTML helper unavailable in JSON API');
    echo '<p>'.$msg.'</p>';
}
function check($ok, $msg) { if (!$ok) throw new RuntimeException($msg); }
class DeleteFixtureDb {
    public $error;
    private $db;
    function __construct() {
        $this->db = new SQLite3(':memory:');
        $this->db->exec('CREATE TABLE user (user_id INTEGER PRIMARY KEY)');
        $this->db->exec('INSERT INTO user VALUES (1),(2)');
    }
    function deleteRows($table, $where) {
        if ($where === 'user_id=3') { $this->error = 'fixture write failure'; return false; }
        return $this->db->exec("DELETE FROM $table WHERE $where");
    }
    function ids() {
        $r = $this->db->query('SELECT user_id FROM user ORDER BY user_id');
        $ids = [];
        while ($row = $r->fetchArray(SQLITE3_NUM)) $ids[] = $row[0];
        return $ids;
    }
}
$db = new DeleteFixtureDb();
$model = new UserModel($db);
ob_start();
$result = $model->delete((object)['user_id'=>2]);
$output = ob_get_clean();
check($result === true && $db->ids() === [1], 'Deletion or preservation failed');
check($output === ($mode === 'json' ? '' : '<p>Deleted user OK</p>'), 'Unexpected deletion response');
if ($mode === 'json') {
    $response = $output . json_encode(['ok'=>true,'users'=>$db->ids()]);
    check(json_decode($response, true) === ['ok'=>true,'users'=>[1]], 'JSON response corrupted');
}
ob_start();
$result = $model->delete((object)['user_id'=>3]);
$output = ob_get_clean();
check($result === false && $output === '' && str_contains($model->error, 'fixture write failure'), 'Failure not preserved');
check($db->ids() === [1], 'Unrelated user changed');
echo basename(dirname(dirname($argv[1]))) . " $mode user deletion PASS\n";

