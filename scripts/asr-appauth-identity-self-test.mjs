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
const { exactNamedClientMatches, identityFromConnection, isBannableConnection, isBridgeTransportNode } = exports
const row = (node, info = '') => ({ node, info, state: 'connected' })
const client = (label, channel) => ({ label, channel })
let checks = 0
const check = (actual, expected, reason) => { assert.deepEqual(actual, expected, reason); checks++ }
const good = client('K7ABC (Web Transceiver)', 'IAX2/peer-123')
check(exactNamedClientMatches('K7ABC', [good]), [good])
check(exactNamedClientMatches('k7abc', [client('K7ABC', 'IAX2/peer-123')]).length, 1)
for (const bad of [client('K7ABCX', 'IAX2/peer-123'), client('K7ABC', 'SIP/peer-123'), client('K7ABC', 'IAX2/peer-other'), client('K7ABC', 'IAX2/peer-123;bad')]) check(exactNamedClientMatches('K7ABC', [bad]).length, 0)
check(exactNamedClientMatches('123456', [good]).length, 0)
check(identityFromConnection(row('K7ABC')).network, 'iax')
check(identityFromConnection(row('K7ABC')).callsign, 'K7ABC')
check(isBannableConnection(row('IAX-SERVICE')), false)
check(isBannableConnection(row('K7ABC')), true)
for (const n of ['1001', '1006', '1009', '1999']) { check(isBridgeTransportNode(n), true); check(isBannableConnection(row(n)), false) }
check(isBridgeTransportNode('1010'), false)
check(isBridgeTransportNode('641890'), false)
check(exactNamedClientMatches('K7ABC', [good, good]).length, 2) // Caller must reject ambiguous matches.
for (const name of ['K7ABC', 'k7abc', ' K7ABC ']) check(exactNamedClientMatches(name, [good]).length, 1)
for (const label of ['K7ABC (Web Transceiver)', 'k7abc (web transceiver)']) check(exactNamedClientMatches('K7ABC', [client(label, 'IAX2/peer-123')]).length, 1)
for (const channel of ['IAX2/peer-0', 'IAX2/peer-999', 'IAX2/peer@example-12']) check(exactNamedClientMatches('K7ABC', [client('K7ABC', channel)]).length, 1)
for (const channel of ['PJSIP/peer-12', 'IAX2/peer-12x', 'IAX2/peer', 'IAX2/peer-12\n']) check(exactNamedClientMatches('K7ABC', [client('K7ABC', channel)]).length, 0)
check(identityFromConnection(row('641890')).network, 'allstar')
check(identityFromConnection(row('3123456', 'K7ABC [EchoLink 123456]')).network, 'echolink')
check(isBannableConnection(row('IAX-SERVICE')), false)
console.log(`PASS: ${checks} offline AppAuth-adjacent identity assertions (no live auth claimed)`)
