import ts from 'typescript'
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import assert from 'node:assert/strict'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const dir = mkdtempSync(join(tmpdir(), 'asr-mode-order-'))
const out = join(dir, 'live.mjs')
const source = readFileSync(join(root, 'src/lib/allscanLive.ts'), 'utf8')
writeFileSync(out, ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText.replace('import.meta.env.BASE_URL', "'/'"))
globalThis.DOMParser = class {}
globalThis.window = { location: { href: 'http://localhost/' } }
const { netBridgeModeOptions } = await import(pathToFileURL(out).href)

const net = (cardType, network = '') => ({ id: `${cardType}_${network}`, mode: cardType.replace('_net', ''), node: '1999', cardType, title: 'n', detailTitle: 'd', dmrNetwork: network })
const std = (mode, network = '', extra = {}) => ({ id: `${mode}_${network}`, mode, node: '1001', cardType: 'standard', title: 't', detailTitle: 'd', dmrNetwork: network, ...extra })
const nets = [net('dmr_net', 'tgif'), net('ysf_net'), net('p25_net'), net('nxdn_net'), net('m17_net')]

// Josh's dashboard order: TGIF, FreeDMR, DMR+, System X, AmComm, VKDMR, ADN, YSF, P25, NXDN, M17.
const cards = [std('dmr', 'tgif'), std('dmr', 'freedmr'), std('dmr', 'dmrplus'), std('dmr', 'systemx'), std('dmr', 'amcomm'),
  std('dmr', 'vkdmr'), std('dmr', 'custom', { dmrNetworkLabel: 'ADN' }), std('ysf'), std('p25'), std('nxdn'), std('m17')]
let labels = netBridgeModeOptions([...nets, ...cards]).map((option) => option.label)
assert.deepEqual(labels, ['DMR – TGIF', 'DMR – FreeDMR', 'DMR – DMR+', 'DMR – System X', 'DMR – AmComm', 'DMR – VKDMR', 'DMR – ADN', 'YSF', 'P25', 'NXDN', 'M17'])

// Dragging cards reorders the list; Net rows' own position does not matter.
const dragged = [cards[7], cards[1], cards[0], ...cards.slice(2, 7), ...cards.slice(8)]
labels = netBridgeModeOptions([...dragged, ...nets]).map((option) => option.label)
assert.deepEqual(labels.slice(0, 3), ['YSF', 'DMR – FreeDMR', 'DMR – TGIF'])

// Modes with no Standard card follow in the built-in order; an unnamed custom network stays "Custom (ADN)".
labels = netBridgeModeOptions([...nets, std('dmr', 'systemx'), std('p25')]).map((option) => option.label)
assert.deepEqual(labels, ['DMR – System X', 'P25', 'DMR – TGIF', 'DMR – FreeDMR', 'DMR – DMR+', 'DMR – AmComm', 'DMR – VKDMR', 'DMR – Custom (ADN)', 'YSF', 'NXDN', 'M17'])
console.log('Net Bridge Mode box order and ADN name: PASS')
