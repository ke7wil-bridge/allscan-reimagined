#!/usr/bin/env node
// Offline identity contract tests. No authentication traffic or live channel mutation.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
const require = createRequire(import.meta.url)
const ts = require('typescript')
const source = readFileSync(new URL('../src/lib/participantIdentity.ts', import.meta.url), 'utf8')
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
const exports = {}
new Function('exports', 'require', js)(exports, require)
const { exactNamedClientMatches, identityFromConnection, isBannableConnection } = exports
const row = (node, info = '') => ({ node, info, state: 'connected' })
const client = (label, channel) => ({ label, channel })
const good = client('K7ABC (Web Transceiver)', 'IAX2/peer-123')
assert.deepEqual(exactNamedClientMatches('K7ABC', [good]), [good])
assert.deepEqual(exactNamedClientMatches('k7abc', [client('K7ABC', 'IAX2/peer-123')]).length, 1)
for (const bad of [client('K7ABCX', 'IAX2/peer-123'), client('K7ABC', 'SIP/peer-123'), client('K7ABC', 'IAX2/peer-other'), client('K7ABC', 'IAX2/peer-123;bad')]) assert.equal(exactNamedClientMatches('K7ABC', [bad]).length, 0)
assert.equal(exactNamedClientMatches('123456', [good]).length, 0)
assert.equal(identityFromConnection(row('K7ABC')).network, 'iax')
assert.equal(identityFromConnection(row('K7ABC')).callsign, 'K7ABC')
assert.equal(isBannableConnection(row('IAX-SERVICE')), false)
assert.equal(isBannableConnection(row('K7ABC')), true)
assert.equal(exactNamedClientMatches('K7ABC', [good, good]).length, 2) // Caller must reject ambiguous matches.
console.log('PASS: 12 offline AppAuth-adjacent identity assertions (no live auth claimed)')
