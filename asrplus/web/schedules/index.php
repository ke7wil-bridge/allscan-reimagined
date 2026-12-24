<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

$ok = asrplus_settings_page_begin('schedules/', 'Schedules', 'Pause and resume scheduled jobs on any node. Off unless you turn it on.', 'The Schedules page needs an ASR administrator account.');
if ($ok): ?>
  <section class="panel" aria-labelledby="share-title">
    <h2 id="share-title">Schedule control</h2>
    <p class="muted">Off by default. When on, you can pause and resume the scheduled jobs and timers that each node lists, from here. A node only lists what its own operator chose to allow, so nothing else can be touched, and a node never lets this page pause the timers that keep it connected to the master. Pausing a schedule keeps its jobs and only switches them off; resuming puts them back exactly as they were. A pause can have a length: the node then resumes by itself when the time is up, even if this page or the master is off. Pausing a timer stops it until that node restarts; disabling it also keeps it from starting at boot. Turning this off leaves schedules as they are.</p>
    <div class="updates-row">
      <label><input id="share-on" type="checkbox"> Allow schedule control across the network</label>
      <button id="share-save" type="button">Save</button>
    </div>
  </section>
  <section id="nodes" aria-live="polite"></section>
<?php endif;
asrplus_settings_page_end('schedules/', 'schedules.js', $ok);
