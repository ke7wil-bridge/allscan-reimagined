#!/usr/bin/env python3
"""Net Bridge cards record connect/disconnect (digital link up/down) in Recent Activity (#777).

Runs the real asr_net_bridge_link_events() from asr-api.php offline.
"""
import re
import subprocess
import tempfile
from pathlib import Path

source = (Path(__file__).resolve().parent.parent / 'asr-api.php').read_text()
match = re.search(r'\nfunction asr_net_bridge_link_events\(.*?\n}\n', source, re.S)
assert match, 'asr_net_bridge_link_events missing'
with tempfile.TemporaryDirectory() as tmp:
    store = Path(tmp) / 'events.json'
    runner = Path(tmp) / 'runner.php'
    runner.write_text('<?php\ndefine("ASR_NET_BRIDGE_LINK_EVENTS", ' + repr(str(store)).replace("'", '"') + ');\n'
        + match.group(0) + r'''
$modes = ['dmr', 'ysf', 'p25', 'nxdn', 'm17'];
$cards = [];
foreach ($modes as $m) $cards[] = ['id' => $m . '_net', 'cardType' => $m . '_net', 'node' => '1999'];
$cards[] = ['id' => 'std', 'cardType' => 'standard'];
$step = function (bool $up) use ($cards) {
    $controls = [];
    foreach ($cards as $c) $controls[$c['id']] = ['digitalLinked' => $up];
    return asr_net_bridge_link_events($cards, $controls);
};
$first = $step(true);
foreach ($first as $id => $events) if ($events) { fwrite(STDERR, "$id invented an event on first sighting\n"); exit(1); }
$step(true);
$step(false);
$out = $step(true);
foreach ($modes as $m) {
    $kinds = array_column($out[$m . '_net'] ?? [], 'event');
    sort($kinds);
    if ($kinds !== ['connect', 'disconnect']) { fwrite(STDERR, "$m Net Bridge events: " . json_encode($kinds) . "\n"); exit(1); }
}
if (isset($out['std'])) { fwrite(STDERR, "standard card got net events\n"); exit(1); }
echo "ok\n";
''')
    result = subprocess.run(['php', str(runner)], capture_output=True, text=True)
    assert result.returncode == 0 and result.stdout.strip() == 'ok', result.stderr or result.stdout
print('Net Bridge connect/disconnect events self-test: ok')
