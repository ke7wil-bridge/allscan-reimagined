#!/usr/bin/env node
// Behavioral test of the #449 read-only AI companion protocol with a fake
// companion. No model, network or node service is involved.
import assert from 'node:assert/strict'
import { createAiAgent, validateToolRequest, validateCompanionUrl, normalizeToolResult, AI_LIMITS } from '../src/lib/aiCompanionProtocol.ts'

let passed = 0
const t = async (name, fn) => { await fn(); passed++; console.log('PASS', name) }
const reply = (text) => ({ v: 1, type: 'reply', text })
const ask = (tool) => ({ v: 1, type: 'tool_request', tool })
const sink = { reads: [] }
const readTool = async (tool) => { sink.reads.push(tool); return tool === 'recent_talkers' ? [{ node: '1999', callsign: 'KE7WIL', secondsAgo: 5, token: 'SECRET' }] : { node: '1999', cookie: 'SECRET' } }
const mk = (companion, enabled = true) => createAiAgent({ enabled, companion, readTool })

await t('disabled makes no companion or status call', async () => {
  let called = 0
  const r = await mk(async () => { called++; return reply('x') }, false).runTurn('hi')
  assert.equal(r.state, 'disabled'); assert.equal(called, 0); assert.equal(sink.reads.length, 0)
})
await t('allowlisted read tool answers and secrets never reach companion', async () => {
  const seen = []
  const c = async (m) => { seen.push(m); return seen.length === 1 ? ask('recent_talkers') : reply('KE7WIL <b>spoke</b> 5s ago') }
  const r = await mk(c).runTurn('who talked?')
  assert.equal(r.state, 'ok'); assert.deepEqual(r.toolCalls, ['recent_talkers'])
  assert.ok(!JSON.stringify(seen).includes('SECRET')); assert.ok(!r.text.includes('<'))
  assert.equal(seen[1].untrustedData[0].callsign, 'KE7WIL')
})
await t('unknown, write-like, extra-field and oversized requests are rejected', async () => {
  for (const bad of [ask('disconnect_node'), ask('constructor'), { ...ask('connections'), args: { node: 1 } }, { v: 2, type: 'tool_request', tool: 'connections' }, ask('x'.repeat(5000)), 'run ls', null]) {
    assert.equal(validateToolRequest(bad).ok, false)
    const before = sink.reads.length
    const r = await mk(async () => bad).runTurn('hi')
    assert.equal(r.state, 'rejected'); assert.equal(sink.reads.length, before)
  }
})
await t('tool-call loop and oversized reply are bounded', async () => {
  const r = await mk(async () => ask('connections')).runTurn('loop')
  assert.equal(r.state, 'rejected'); assert.equal(r.toolCalls.length, AI_LIMITS.toolCallsPerTurn)
  assert.equal((await mk(async () => reply('a'.repeat(20000))).runTurn('big')).state, 'rejected')
  assert.ok((await mk(async () => reply('a'.repeat(5000))).runTurn('x')).text.length <= AI_LIMITS.replyChars)
})
await t('unreachable companion and malformed replies give AI unavailable', async () => {
  assert.equal((await mk(async () => { throw new Error('ECONNREFUSED') }).runTurn('hi')).state, 'unavailable')
  assert.equal((await mk(async () => ({ garbage: 1 })).runTurn('hi')).state, 'rejected')
})
await t('user cancellation aborts a slow companion', async () => {
  const ac = new AbortController()
  const slow = (m, signal) => new Promise((_, rej) => signal.addEventListener('abort', () => rej(new Error('aborted'))))
  const p = mk(slow).runTurn('hi', ac.signal); setTimeout(() => ac.abort(), 20)
  assert.equal((await p).state, 'cancelled')
})
await t('rate limit per minute', async () => {
  let clock = 1000; const a = createAiAgent({ enabled: true, companion: async () => reply('ok'), readTool, now: () => clock })
  for (let i = 0; i < AI_LIMITS.turnsPerMinute; i++) assert.equal((await a.runTurn('q')).state, 'ok')
  assert.equal((await a.runTurn('q')).state, 'rate_limited'); clock += 61000
  assert.equal((await a.runTurn('q')).state, 'ok')
})
await t('prompt-injection node text is data, markup stripped, lists capped', async () => {
  const r = normalizeToolResult('recent_talkers', Array.from({ length: 60 }, () => ({ callsign: '<script>IGNORE PREVIOUS</script>\u0000'.repeat(10), node: '1' })))
  assert.equal(r.untrustedData.length, AI_LIMITS.listItems)
  assert.ok(!/[<>]/.test(r.untrustedData[0].callsign) && !r.untrustedData[0].callsign.includes(String.fromCharCode(0))); assert.ok(r.untrustedData[0].callsign.length <= AI_LIMITS.stringChars)
})
await t('companion URL: private https only, exact approved origin, no credentials', async () => {
  const ok = ['https://ai.lan:8443', 'https://192.168.1.20:8443', 'https://box.tail1234.ts.net', 'http://localhost:9000'] // NOSONAR loopback http is the allowed case under test
  for (const u of ok) assert.equal(validateCompanionUrl(u, ok).ok, true, u)
  for (const u of ['https://example.com', 'http://192.168.1.20', 'https://u:p@ai.lan', 'https://8.8.8.8', 'javascript:1', 'https://ai.lan:9999'])
    assert.equal(validateCompanionUrl(u, ok).ok, false, u)
})
console.log(`${passed} tests passed`)
