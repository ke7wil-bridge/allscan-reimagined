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
    checkSession($out['identity_authority']==='asr_echolink_session_v1','missing authority contract');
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

require_once dirname(__DIR__).'/compat/allscan-v1.02/astapi/asrTalkerIdentity.php';
checkSession(asrEchoLinkTrustedMetadata(['uid'=>0,'mode'=>0100640]),'root-owned regular file rejected');
checkSession(!asrEchoLinkTrustedMetadata(['uid'=>1000,'mode'=>0100640]),'untrusted owner accepted');
checkSession(!asrEchoLinkTrustedMetadata(['uid'=>0,'mode'=>0100660]),'group writable file accepted');
checkSession(!asrEchoLinkTrustedMetadata(['uid'=>0,'mode'=>0120777]),'symlink accepted');
checkSession(asrEchoLinkTrustedMetadata(['uid'=>0,'mode'=>0040750],true),'trusted directory rejected');
checkSession(!asrEchoLinkTrustedMetadata(['uid'=>0,'mode'=>0040770],true),'writable directory accepted');
$current=asrAdvanceTalkerState(null,$row,[],$now-3);
$state=asrEchoLinkSessionState($current,$feed,'674982',$now);
checkSession($state['current']['info']==='N0REAL','state pipeline did not resolve current');
$ended=asrAdvanceTalkerState($state['current'],null,[],$now);
$state=asrEchoLinkSessionState($ended,$feed,'674982',$now);
checkSession($state['history'][0]['info']==='N0REAL' && $state['history'][0]['identity_provenance']==='asr_echolink_session','early release not provisional');
$later=array_replace($feed,['generated'=>$now+4]);
$state=asrEchoLinkSessionState($state,$later,'674982',$now+4);
checkSession($state['history'][0]['identity_provenance']==='asr_echolink_session_final','completed evidence not finalized');
$state=asrEchoLinkSessionState($state,[],'674982',$now+100);
checkSession($state['history'][0]['info']==='N0REAL','confirmed history lost on producer outage');
checkSession(asrEnrichAllStarTalker($state['history'][0],[])===$state['history'][0],'restart directory enrichment erased session identity');
$state=asrEchoLinkSessionState($ended,[],'674982',$now+5);
checkSession($state['history'][0]['info']==='Unknown EchoLink','unconfirmed history retained identity');
echo "Opt-in ASTAPI session state and trust metadata fixtures PASS\n";

// Active connection identity must match a current verified channel, not a
// directory or a recent TX with the same transport ID.
$conn=['node'=>$n,'link'=>'Established','elapsed'=>'00:00:05','info'=>'N0DIR','direction'=>'IN'];
$unknown='Unknown EchoLink [EchoLink 939269]';
checkSession(asrEchoLinkSessionConnectionLabel($conn,$feed,'674982',$now)==='N0REAL [EchoLink 939269]','verified connection label lost');
foreach([[],array_replace($feed,['generated'=>$now-5]),array_replace($feed,['node'=>'123456']),array_replace($feed,['current'=>[]]),array_replace($feed,['current'=>[$n=>array_replace($entry,['call'=>'OUTBOUND'])]])] as $bad)
    checkSession(asrEchoLinkSessionConnectionLabel($conn,$bad,'674982',$now)===$unknown,'unverified connection label accepted');
foreach([['elapsed'=>'00:00:00'],['elapsed'=>'01:00:05'],['elapsed'=>'Never'],['link'=>'Connecting']] as $bad)
    checkSession(asrEchoLinkSessionConnectionLabel(array_replace($conn,$bad),$feed,'674982',$now)===$unknown,'reused or unestablished connection attributed');
checkSession(asrEchoLinkSessionConnectionLabel(['node'=>'63916'],$feed,'674982',$now)==='','non-EchoLink connection changed');
echo "EchoLink connection projection fixtures PASS\n";

$verified=asrEchoLinkSessionConnectionRow($conn,$feed,'674982',$now);
checkSession($verified['callsign']==='N0REAL' && $verified['source']==='EchoLink' && $verified['network_node']==='939269' && $verified['identity_authority']==='asr_echolink_session_v1' && $verified['identity_provenance']==='asr_echolink_session','verified connection metadata missing');
foreach([['direction'=>'OUT'],['direction'=>''],['direction'=>'RELAY'],['elapsed'=>'00:00:00'],['link'=>'Connecting']] as $bad) {
    $v=asrEchoLinkSessionConnectionRow(array_replace($conn,$bad),$feed,'674982',$now);
    checkSession($v['info']===$unknown && $v['callsign']==='' && $v['identity_authority']==='asr_echolink_session_v1' && $v['identity_provenance']==='echolink_transport','unproven peer or recycled connection accepted');
}
$stale=asrEchoLinkSessionConnectionRow($conn,array_replace($feed,['generated'=>$now-5]),'674982',$now);
checkSession($stale['callsign']==='' && $stale['identity_authority']==='asr_echolink_session_v1','stale identity authority lost');
checkSession(asrEchoLinkSessionConnectionRow($allstar,$feed,'674982',$now)===$allstar,'non-EchoLink metadata changed');
echo "EchoLink connection authority, direction and fail-closed fixtures PASS\n";
