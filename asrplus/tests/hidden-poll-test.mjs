// Background tabs: Chrome throttles a hidden tab's repeating timers to about once a
// minute, which froze the activity favicon. Each finished status refresh must
// schedule the next hidden poll itself (an unchained timer), about a second later.
// Usage: node tests/hidden-poll-test.mjs web/asrplus.js [personal/web/asrplus.js]
import fs from 'node:fs'; import vm from 'node:vm'; import assert from 'node:assert/strict'
for (const file of process.argv.slice(2)) {
  const js = fs.readFileSync(file, 'utf8')
  const start = js.indexOf('  let hiddenPollTimer = 0')
  assert.ok(start > 0, `${file}: hidden poll scheduler missing`)
  const block = js.slice(start, js.indexOf('\n  }\n', start) + 4)
  const refreshStart = js.indexOf('  async function refresh()')
  const refresh = js.slice(refreshStart, js.indexOf('\n  }\n', refreshStart) + 5)
  assert.match(refresh, /} finally {[^\n]*scheduleHiddenPoll\(\) }\n  }\n/, `${file}: refresh() must schedule the next hidden poll when it finishes`)
  const timers = []; let polls = 0
  const ctx = { document: { hidden: true }, window: { setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length } },
    pollStatus: (force) => { assert.equal(force, true, `${file}: hidden poll must not be dropped by the rate gate`); polls++ }, refresh: async () => { polls++ } }
  vm.runInNewContext(block + '\nthis.schedule = scheduleHiddenPoll', ctx)
  ctx.schedule(); ctx.schedule()
  assert.equal(timers.length, 1, `${file}: one pending hidden poll at a time`)
  assert.equal(timers[0].ms, 1000, `${file}: hidden poll about once a second`)
  timers[0].fn(); assert.equal(polls, 1, `${file}: hidden timer must poll status`)
  ctx.schedule(); assert.equal(timers.length, 2, `${file}: next hidden poll scheduled after the previous fired`)
  ctx.document.hidden = false; timers[1].fn(); ctx.schedule()
  assert.equal(timers.length, 2, `${file}: visible tabs keep the normal interval only`)
  console.log(`PASS ${file}`)
}
