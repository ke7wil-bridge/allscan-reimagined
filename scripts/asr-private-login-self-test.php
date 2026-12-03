<?php
// Exercise the same packaged model against an isolated session database.
require $argv[1] ?? __DIR__.'/../compat/allscan-v1.06/include/UserModel.php';
function check($condition, $label) {
    if (!$condition) throw new RuntimeException($label);
}
function arrayToObj($a,$keys) {
    return (object)array_intersect_key($a,array_flip($keys));
}
function validDbID($id) { return $id === 1; }
function validIpAddr($ip) { return filter_var($ip,FILTER_VALIDATE_IP)!==false; }
function diffSecs($stamp) { return time() - (int)$stamp; }
function checkIntVals($obj,$keys) {}
function arrayToCsv($values) { return is_array($values) ? implode(',', $values) : $values; }
class FakeDb {
    public $error;
    public $updates=[];
    function getColList($table) { return ['auth_revision']; }
    function exec($sql) { return true; }
    function updateRow($table,$cols,$vals,$where) {
        $this->updates=array_combine($cols,$vals);
        return 1;
    }
}
class FakePrivateUserModel extends UserModel {
    public $account;
    function getUsers($where=null,$orderBy=null,$minPermission=PERMISSION_NONE) {
        return $this->account ? [clone $this->account] : null;
    }
}
$dir=sys_get_temp_dir().'/asr-login-test-'.bin2hex(random_bytes(12));
mkdir($dir,0700);
$urlbase='/asr';
$_SERVER['ASR_PRIVATE_SESSION_DB']=$dir.'/sessions.sqlite3';
$_SERVER['SERVER_ADDR']='127.0.0.1';
$_SERVER['REMOTE_ADDR']='127.0.0.1';
$_SERVER['HTTP_HOST']='private.invalid';
$_SERVER['HTTP_ASR_PRIVATE_LOGIN']='1';
check(!asrPrivateLoginEnabled(),'HTTP header must not enable policy');
$_SERVER['ASR_PRIVATE_LOGIN']='1';
$_SERVER['REMOTE_ADDR']='192.0.2.10';
$_SERVER['HTTP_X_FORWARDED_FOR']='127.0.0.1';
check(!asrPrivateLoginEnabled(),'forwarded address must not enable policy');
$_SERVER['REMOTE_ADDR']='127.0.0.1';
$_SERVER['SERVER_ADDR']='192.0.2.11';
check(!asrPrivateLoginEnabled(),'non-loopback listener must not enable policy');
$_SERVER['SERVER_ADDR']='127.0.0.1';
check(asrPrivateLoginEnabled(),'trusted configured listener');
$fakeDb=new FakeDb();
$model=new FakePrivateUserModel($fakeDb);
$model->account=(object)['name'=>'TestUser','hash'=>password_hash('test-pass',PASSWORD_BCRYPT),'email'=>'','location'=>'','nodenums'=>[],'permission'=>PERMISSION_ADMIN,'user_id'=>1,'timezone_id'=>0,'last_login'=>0,'last_ip_addr'=>'','auth_revision'=>0];
$issue=new ReflectionMethod(UserModel::class,'issuePrivateLogin');
try {
    $token=$issue->invoke($model,$model->account);
    check(preg_match('/^asrp1[.][0-9a-f]{64}$/D',$token)===1,'opaque token format');
    $db=new PDO('sqlite:'.$_SERVER['ASR_PRIVATE_SESSION_DB']);
    $digest=hash('sha256',$token);
    $row=$db->query('SELECT * FROM private_login')->fetch(PDO::FETCH_ASSOC);
    check($row['token']===$digest && $row['account']!==hash('sha256',$model->account->hash),'stored digest and isolated fingerprint');
    check((int)$row['expires']>=time()+364*86400,'initial lifetime');
    $_COOKIE=['name'=>'TestUser','cpass'=>$token,'lexp'=>time()+900*86400];
    check($model->validate()!==null,'private token accepted');
    unset($_SERVER['ASR_PRIVATE_LOGIN']);
    check($model->validate()===null,'private token rejected by public path');
    $model->error=null;
    $_SERVER['ASR_PRIVATE_LOGIN']='1';
    $_COOKIE['cpass']=hash('sha256',$model->account->hash);
    check($model->validate()===null,'public token rejected on private ingress');
    $_COOKIE['cpass']=$token;
    $db->exec('UPDATE private_login SET expires='.(time()+334*86400));
    check($model->validate()!==null,'rolling renewal');
    check((int)$db->query('SELECT expires FROM private_login')->fetchColumn()>=time()+364*86400,'renewed expiry');
    $db->exec('UPDATE private_login SET expires='.(time()-1));
    check($model->validate()===null,'expired token rejected despite forged client expiry');
    $token=$issue->invoke($model,$model->account);
    $_COOKIE['cpass']=$token;
    $model->logout();
    check($model->validate()===null,'logout revokes replay');
    $_COOKIE['cpass']=$issue->invoke($model,$model->account);
    $model->account->hash=password_hash('new-pass',PASSWORD_BCRYPT);
    check($model->validate()===null,'password change revokes token');
    $_COOKIE['cpass']=$issue->invoke($model,$model->account);
    $model->account->permission=PERMISSION_NONE;
    check($model->validate()===null,'disabled account denied');
    $model->account->permission=PERMISSION_ADMIN;
    check($model->validate()===null,'observed disabled session revoked');
    $_COOKIE['cpass']=$issue->invoke($model,$model->account);
    $changed=clone $model->account;
    $changed->permission=PERMISSION_NONE;
    $model->update($changed);
    check(($fakeDb->updates['auth_revision'] ?? null)===1,'permission change advances account revision');
    $model->account->auth_revision=1;
    $model->account->permission=PERMISSION_ADMIN;
    check($model->validate()===null,'disable and re-enable cannot revive unobserved token');
    $_COOKIE['cpass']=$issue->invoke($model,$model->account);
    chmod($dir,0755);
    check($model->validate()===null,'unsafe store fails closed');
    chmod($dir,0700);
    // Normal login continues to use its existing cookie credential.
    unset($_SERVER['ASR_PRIVATE_LOGIN']);
    $_COOKIE=['name'=>'TestUser','cpass'=>hash('sha256',$model->account->hash),'lexp'=>time()+8*3600];
    $model->error=null;
    check($model->validate()!==null,'ordinary authentication unchanged');
} finally {
    unset($db);
    foreach(glob($dir.'/*') as $file) unlink($file);
    rmdir($dir);
}
echo "Private session lifecycle PASS\n";
