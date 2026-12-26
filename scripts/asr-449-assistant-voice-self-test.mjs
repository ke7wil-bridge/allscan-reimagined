// Run: node --experimental-strip-types scripts/asr-449-assistant-voice-self-test.mjs
import assert from 'node:assert/strict'
const { spokenDigits, plainDigits, speechChunks, rankVoices, pickVoices, chooseVoice } = await import('../src/lib/assistantVoice.ts')
assert.equal(plainDigits('Node 641,890 is up'), 'Node 641890 is up')
assert.equal(spokenDigits('Connected to node 641890.'), 'Connected to node six four one eight nine zero.')
assert.equal(spokenDigits('Node 53,430 and 2000 and TG 91'), 'Node five three four three zero and two zero zero zero and TG nine one')
assert.equal(spokenDigits('This is how ASR Assist sounds. ASRPlus and asr help; ASRock stays.'), 'This is how A S R Assist sounds. A S R Plus and A S R help; ASRock stays.')
assert.equal(spokenDigits('Net Bridge on 1999'), 'Net Bridge on one nine nine nine')
assert.ok(speechChunks('One. Two is here. Three!').length >= 1)
const best = rankVoices([{ name: 'eSpeak English', lang: 'en-US' }, { name: 'Google US English', lang: 'en-US' }, { name: 'Microsoft Aria Online (Natural)', lang: 'en-US' }])[0].name
assert.equal(best, 'Microsoft Aria Online (Natural)')
const all = [{ name: 'Google US English', lang: 'en-US' }, { name: 'Microsoft Aria Online (Natural)', lang: 'en-US' }, { name: 'Google UK English Male', lang: 'en-GB' }, { name: 'Google UK English Female', lang: 'en-GB' }, { name: 'Google español', lang: 'es-ES' }]
const p = pickVoices(all)
assert.deepEqual(p.list.map(v => v.name), ['Google UK English Female', 'Google US English', 'Google UK English Male']); assert.equal(p.preferred, true)
const f = pickVoices([{ name: 'Alex', lang: 'en-US' }, { name: 'Samantha', lang: 'en-US' }])
assert.equal(f.preferred, false); assert.equal(f.list.length, 2)
// A saved British voice that is not installed keeps the British language; nothing saved gives the normal preferred voice.
const gb = [{ name: 'Google US English', lang: 'en-US' }, { name: 'Daniel', lang: 'en-GB' }, { name: 'Google UK English Female', lang: 'en-GB' }]
assert.equal(chooseVoice(gb, 'Google UK English Male', 'en-GB')?.name, 'Google UK English Female')
assert.equal(chooseVoice(gb, 'Daniel', 'en-GB')?.name, 'Daniel')
assert.equal(chooseVoice([{ name: 'Google US English', lang: 'en-US' }], 'Daniel', 'en-GB')?.name, 'Google US English')
assert.equal(chooseVoice(gb, '', '')?.name, 'Google UK English Female')
assert.equal(chooseVoice([], 'x', 'en-GB'), undefined)
console.log('assistant voice self-test passed')
