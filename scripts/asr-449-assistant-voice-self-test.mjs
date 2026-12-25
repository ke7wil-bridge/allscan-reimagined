// Run: node --experimental-strip-types scripts/asr-449-assistant-voice-self-test.mjs
import assert from 'node:assert/strict'
const { spokenDigits, plainDigits, speechChunks, rankVoices, pickVoices } = await import('../src/lib/assistantVoice.ts')
assert.equal(plainDigits('Node 641,890 is up'), 'Node 641890 is up')
assert.equal(spokenDigits('Connected to node 641890.'), 'Connected to node six four one eight nine zero.')
assert.equal(spokenDigits('Node 53,430 and 2000 and TG 91'), 'Node five three four three zero and two zero zero zero and TG nine one')
assert.equal(spokenDigits('Net Bridge on 1999'), 'Net Bridge on one nine nine nine')
assert.ok(speechChunks('One. Two is here. Three!').length >= 1)
const best = rankVoices([{ name: 'eSpeak English', lang: 'en-US' }, { name: 'Google US English', lang: 'en-US' }, { name: 'Microsoft Aria Online (Natural)', lang: 'en-US' }])[0].name
assert.equal(best, 'Microsoft Aria Online (Natural)')
const all = [{ name: 'Google US English', lang: 'en-US' }, { name: 'Microsoft Aria Online (Natural)', lang: 'en-US' }, { name: 'Google UK English Male', lang: 'en-GB' }, { name: 'Google UK English Female', lang: 'en-GB' }, { name: 'Google español', lang: 'es-ES' }]
const p = pickVoices(all)
assert.deepEqual(p.list.map(v => v.name), ['Google UK English Female', 'Google US English', 'Google UK English Male']); assert.equal(p.preferred, true)
const f = pickVoices([{ name: 'Alex', lang: 'en-US' }, { name: 'Samantha', lang: 'en-US' }])
assert.equal(f.preferred, false); assert.equal(f.list.length, 2)
console.log('assistant voice self-test passed')
