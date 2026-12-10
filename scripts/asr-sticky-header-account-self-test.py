#!/usr/bin/env python3
"""Real SQLite/HTTP test of the exact account preference handler.
Use PHP with sqlite3 and an optional verified AllScan include directory.
All authentication here is synthetic, deliberately not a live session test.
"""
import argparse, http.client, json, os, re, socket, sqlite3, subprocess, tempfile, time
from pathlib import Path
parser=argparse.ArgumentParser()
parser.add_argument('api',type=Path)
parser.add_argument('--stock-includes',type=Path)
args=parser.parse_args()
api=args.api.read_text()
helper=re.search(r'function dashboard_sticky_header\(.*?\n}\n',api,re.S).group()
with tempfile.TemporaryDirectory(prefix='sticky-account-') as directory:
    root=Path(directory)
    database=root/'fixture.db'
    with sqlite3.connect(database) as db:
        db.executescript("CREATE TABLE user(user_id INTEGER PRIMARY KEY,name TEXT,hash TEXT,permission INTEGER); INSERT INTO user VALUES(1,'A','fixture-a',10),(2,'B','fixture-b',2),(3,'C','fixture-c',0);")
    if args.stock_includes:
        db_class='require '+json.dumps(str((args.stock_includes/'DB.php').resolve()))+';'
    else:
        db_class="""class DB {
            public $error;
            private $db;
            function __construct($path){$this->db=new SQLite3($path);$this->db->busyTimeout(2000);}
            function exec($sql){return $this->db->exec($sql);}
            function getRecords($table,$where){$rows=[];$r=$this->db->query("SELECT * FROM $table WHERE $where");while($row=$r->fetchArray(SQLITE3_ASSOC))$rows[]=(object)$row;return $rows;}
            function getColList($table){$cols=[];$r=$this->db->query("PRAGMA table_info($table)");while($row=$r->fetchArray(SQLITE3_ASSOC))$cols[]=$row['name'];return $cols;}
        }"""
    (root/'index.php').write_text('<?php\n'+db_class+'\n'+helper+'''
$db=new DB(__DIR__.'/fixture.db');
$id=(int)($_SERVER['HTTP_X_FIXTURE_USER']??0);
$rows=$db->getRecords('user',"user_id=$id");
$user=$rows[0]??null;
// Test stale authenticated row after a concurrent identity change.
if ($user && isset($_SERVER['HTTP_X_FIXTURE_STALE'])) $user->hash='stale-hash';
[$data,$status]=dashboard_sticky_header($db,$user,($_GET['scope']??'')==='asrplus'?'asrplus_sticky_header':'asr_sticky_header');
http_response_code($status);header('Content-Type: application/json');echo json_encode($data);
''')
    with socket.socket() as listener:
        listener.bind(('127.0.0.1',0)); port=listener.getsockname()[1]
    server=subprocess.Popen(['php','-S',f'127.0.0.1:{port}','-t',str(root)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    host=f'127.0.0.1:{port}'
    def request(user,method='GET',body=None,scope='asr',extra=None):
        headers={'X-Fixture-User':str(user),'X-ASR-Requested-With':'account-preference','Origin':'http://'+host,'Content-Type':'application/json'}
        headers.update(extra or {})
        c=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
        try:
            c.request(method,'/?scope='+scope,None if body is None else json.dumps(body),headers)
            r=c.getresponse();return r.status,json.loads(r.read())
        finally:c.close()
    def check(label,user,method='GET',body=None,scope='asr',extra=None,status=200,value=None):
        actual,data=request(user,method,body,scope,extra)
        assert actual==status,(label,actual,data)
        if status==200:assert data=={'ok':True,'stickyHeader':value},(label,data)
        else:assert data['ok'] is False,(label,data)
        print('PASS',label,flush=True)
    try:
        for _ in range(50):
            try:request(1);break
            except OSError:time.sleep(.1)
        check('default A',1,value=True)
        check('default B',2,value=True)
        check('anonymous denied',0,status=403)
        check('disabled denied',3,status=403)
        check('bearer denied',1,extra={'Authorization':'Bearer fixture'},status=403)
        check('cross-origin denied',1,'POST',{'stickyHeader':False},extra={'Origin':'https://other.invalid'},status=403)
        check('missing control header denied',1,'POST',{'stickyHeader':False},extra={'X-ASR-Requested-With':''},status=403)
        check('foreign account selector denied',1,'POST',{'stickyHeader':False,'user_id':2},status=400)
        check('nonboolean denied',1,'POST',{'stickyHeader':0},status=400)
        check('stale account denied',1,'POST',{'stickyHeader':False},extra={'X-Fixture-Stale':'1'},status=403)
        check('A saves off',1,'POST',{'stickyHeader':False},value=False)
        check('A fresh request persists',1,value=False)
        check('B remains on',2,value=True)
        check('ASRPlus independent default',1,scope='asrplus',value=True)
        check('read-only B saves own ASRPlus',2,'POST',{'stickyHeader':False},scope='asrplus',value=False)
        check('A ASRPlus unchanged',1,scope='asrplus',value=True)
        check('B ASR unchanged',2,value=True)
        check('A reenables',1,'POST',{'stickyHeader':True},value=True)
        check('A saves off before deletion',1,'POST',{'stickyHeader':False},value=False)
        with sqlite3.connect(database) as db:
            db.execute("DELETE FROM user WHERE user_id=1")
            db.execute("INSERT INTO user(user_id,name,hash,permission) VALUES(1,'New A','fixture-new',10)")
            db.execute("UPDATE user SET hash='fixture-b-new' WHERE user_id=2")
        check('recreated account default',1,value=True)
        check('password change preserves B',2,scope='asrplus',value=False)
        check('unsupported method',1,'PUT',status=405)
        print('Account preference isolation and lifecycle PASS')
    finally:
        server.terminate();server.wait(timeout=5)
