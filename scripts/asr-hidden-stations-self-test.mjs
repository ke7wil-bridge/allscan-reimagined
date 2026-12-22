import assert from 'node:assert/strict'
import { isHiddenConnectionRow, isHiddenTalker } from '../src/lib/hiddenStations.ts'

const row = (node, info = '', extra = {}) => ({ node, info, mode: 'T', state: 'idle', ...extra })
const talker = (node, info = '') => ({ node, info, description: '', location: '', source: 'ALLSTAR', duration: '', eventEpoch: 1, startedEpoch: 1 })
const list = ['SRVPROB', '555123', 'kf0wss']

assert.equal(isHiddenConnectionRow(row('555123', 'Some Probe'), list, '641893'), true, 'node number')
assert.equal(isHiddenConnectionRow(row('400001', 'SRVPROB monitoring'), list, '641893'), true, 'callsign from info')
assert.equal(isHiddenConnectionRow(row('KF0WSS', 'IaxRpt', { mode: 'IAXRPT' }), list, '641893'), true, 'named IAX, case-insensitive list')
assert.equal(isHiddenConnectionRow(row('400002', 'KE7WIL Phoenix SRVPROB'), list, '641893'), false, 'description words never match')
assert.equal(isHiddenConnectionRow(row('555123'), list, '555123'), false, 'local node never hidden')
assert.equal(isHiddenConnectionRow(row('555123', '', { state: 'message' }), list, '1'), false, 'messages stay')
assert.equal(isHiddenConnectionRow(row('555123'), [], '1'), false, 'setting off sends an empty list')
assert.equal(isHiddenConnectionRow(row('555123'), undefined, '1'), false, 'older API without the field')

assert.equal(isHiddenTalker(talker('555123'), list, '1'), true)
assert.equal(isHiddenTalker(talker('400001', 'SRVPROB'), list, '1'), true)
assert.equal(isHiddenTalker(talker('M7TEST-L'), ['M7TEST'], '1'), true)
assert.equal(isHiddenTalker(talker('400001', 'KE7WIL SRVPROB'), list, '1'), false)
assert.equal(isHiddenTalker(talker('555123'), list, '555123'), false)
assert.equal(isHiddenTalker(null, list, '1'), false)

// Built-in prefix family (SRVPROB*): probe servers append letters.
const builtIn = ['RFCKRD0', 'YSF-LIVE', 'KF0WSS', 'SRVPROB', 'SRVPROB*', 'M7TEST']
assert.equal(isHiddenTalker(talker('1889', 'SRVPROBA'), builtIn, '641890'), true, 'SRVPROBA bridge talker card')
assert.equal(isHiddenTalker(talker('3100002', 'SRVPROBB Belgrade'), builtIn, '1'), true, 'SRVPROBB talker')
assert.equal(isHiddenConnectionRow(row('400003', 'SRVPROBA monitoring'), builtIn, '1'), true, 'SRVPROBA connection row')
assert.equal(isHiddenTalker(talker('400004', 'SRVPRO'), builtIn, '1'), false, 'shorter than the prefix stays')
assert.equal(isHiddenTalker(talker('400005', 'KE7WIL SRVPROBA'), builtIn, '1'), false, 'prefix never matches description words')
assert.equal(isHiddenTalker(talker('400006', 'KF0WSSA'), builtIn, '1'), false, 'exact entries stay exact')
assert.equal(isHiddenTalker(talker('400007', 'ABCDEFG'), ['ABC*', '*'], '1'), false, 'short or bare wildcards ignored')
console.log('hidden stations self-test: PASS')
