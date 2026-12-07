<?php
require_once dirname(__DIR__).'/compat/allscan-v1.02/astapi/asrEchoLink.php';
function checkSession($v,$m) { if(!$v) throw new RuntimeException($m); }
$now=2000000;
$n='3939269';
$row=['node'=>$n,'source'=>'EchoLink','info'=>'N0DIR','started_epoch'=>$now-3,'event_epoch'=>$now-1];
$entry=['node'=>$n,'uid'=>($now-5).'.1','start'=>$now-5,'last'=>$now,'call'=>'N0REAL'];
$feed=['schema'=>1,'authority'=>'asr_echolink_session','node'=>'674982','generated'=>$now,'current'=>[$n=>$entry],'sessions'=>['one'=>$entry]];
foreach([true,false] as $active) {
    $out=asrEchoLinkSessionTalker($row,$feed,'674982',$active,$now);
    checkSession($out['info']==='N0REAL' && $out['identity_provenance']==='asr_echolink_session','verified caller lost');
    checkSession($out['started_epoch']===$row['started_epoch'] && $out['event_epoch']===$row['event_epoch'],'timing changed');
    foreach([[],array_replace($feed,['generated'=>$now-5]),array_replace($feed,['node'=>'123456']),array_replace($feed,['generated'=>$now+1])] as $bad)
        checkSession(asrEchoLinkSessionTalker($row,$bad,'674982',$active,$now)['info']==='Unknown EchoLink','untrusted feed accepted');
    $marker=array_replace($entry,['call'=>'OUTBOUND']);
    $bad=array_replace($feed,['current'=>[$n=>$marker],'sessions'=>['one'=>$marker]]);
    checkSession(asrEchoLinkSessionTalker($row,$bad,'674982',$active,$now)['info']==='Unknown EchoLink','direction marker accepted');
}
$other=array_replace($entry,['uid'=>($now-4).'.2','start'=>$now-4,'call'=>'N0OTHER']);
$bad=array_replace($feed,['sessions'=>['one'=>$entry,'two'=>$other]]);
checkSession(asrEchoLinkSessionCall($bad,'674982',$row,false,$now)==='','ambiguous historical session');
$allstar=['node'=>'63916','source'=>'AllStar','info'=>'NY7S'];
checkSession(asrEchoLinkSessionTalker($allstar,$feed,'674982',true,$now)===$allstar,'non-EchoLink changed');
echo "ASR EchoLink session resolver fixtures PASS\n";
