#!/usr/bin/env node
// Issue #136: bridge Settings meters must name the bridge's own mode and direction,
// so "keying on DMR" clearly maps to the "DMR → AllStar" meter and gain.
import { readFileSync } from 'node:fs'
import vm from 'node:vm'

const source = readFileSync(new URL('../public/js/asr-settings-modern.js', import.meta.url), 'utf8')
const start = source.indexOf('  var meterModeNames')
const end = source.indexOf('  function startMeters(row) {')
if (start < 0 || end < start) throw new Error('Meter label helpers were not found.')
const helpers = source.slice(start, end)

class Node {
  constructor(tag, attrs = {}) { this.tag = tag; this.attrs = { ...attrs }; this.children = []; this.parentNode = null; this.dataset = {}; this.className = ''; this.text = '' }
  appendChild(child) { child.parentNode = this; this.children.push(child); return child }
  setAttribute(name, value) { this.attrs[name] = String(value) }
  getAttribute(name) { return this.attrs[name] ?? null }
  set textContent(value) { this.text = String(value) }
  get textContent() { return this.text }
  get value() { return this.attrs.value ?? '' }
  // Minimal HTML parser for the meter template: elements with attributes, no nesting surprises.
  set innerHTML(html) {
    this.children = []
    const stack = [this]
    for (const token of html.match(/<[^>]+>|[^<]+/g) || []) {
      if (token.startsWith('</')) { stack.pop(); continue }
      if (!token.startsWith('<')) { stack[stack.length - 1].text += token; continue }
      const [, tag, rest] = token.match(/^<(\w+)([^>]*)>$/)
      const attrs = {}
      for (const [, name, , value] of rest.matchAll(/([\w-]+)(="([^"]*)")?/g)) attrs[name] = value ?? ''
      const child = stack[stack.length - 1].appendChild(new Node(tag, attrs))
      stack.push(child)
    }
  }
  all() { return this.children.flatMap((child) => [child, ...child.all()]) }
  matches(selector) {
    const attr = selector.match(/^\[([\w-]+)(?:="([^"]*)")?\]$/)
    if (attr) {
      const [, name, value] = attr
      if (name.startsWith('data-') && this.dataset[name.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase())] !== undefined) return true
      return this.attrs[name] !== undefined && (value === undefined || this.attrs[name] === value)
    }
    return this.tag === selector
  }
  querySelector(selector) { return this.all().find((node) => node.matches(selector)) || null }
}

function editor(mode) {
  const body = new Node('div')
  body.appendChild(new Node('select', { name: 'bridgeMode[]', value: mode }))
  for (const [name, caption] of [['bridgeGainInDb[]', 'Bridge → AllStar gain (dB)'], ['bridgeGainOutDb[]', 'AllStar → Bridge gain (dB)']]) {
    const label = body.appendChild(new Node('label'))
    label.appendChild(new Node('span')).textContent = caption
    label.appendChild(new Node('input', { name }))
  }
  return body
}

const context = { document: { createElement: (tag) => new Node(tag) } }
vm.createContext(context)
vm.runInContext(helpers + '\nthis.installMeters = installMeters', context)

let failures = 0
const check = (ok, message) => { if (!ok) { failures++; console.error('FAIL: ' + message) } }

for (const [mode, name] of [['dmr', 'DMR'], ['ysf', 'YSF'], ['p25', 'P25'], ['nxdn', 'NXDN'], ['m17', 'M17'], ['beacon', 'Beacon'], ['', 'Bridge']]) {
  const body = editor(mode)
  let displays = context.installMeters(body)
  displays = context.installMeters(body) // reopening the editor must not duplicate meters
  const labels = body.children.filter((node) => node.tag === 'label')
  check(labels.every((label) => label.all().filter((node) => node.dataset.bridgeVu !== undefined).length === 1), `${mode}: one meter per gain field`)
  // Index 0 is fed by inbound (bridge → AllStar) PCM, index 1 by outbound (AllStar → bridge).
  check(displays[0].querySelector('[data-vu-title]').textContent === `Live audio · ${name} → AllStar`, `${mode}: inbound meter title`)
  check(displays[1].querySelector('[data-vu-title]').textContent === `Live audio · AllStar → ${name}`, `${mode}: outbound meter title`)
  check(labels[0].querySelector('span').textContent === `${name} → AllStar gain (dB)`, `${mode}: inbound gain label`)
  check(labels[1].querySelector('span').textContent === `AllStar → ${name} gain (dB)`, `${mode}: outbound gain label`)
  check(displays[0].querySelector('[role="meter"]').getAttribute('aria-label') === `${name} → AllStar audio VU level`, `${mode}: inbound aria label`)
  const inHint = displays[0].querySelector('[data-vu-hint]').textContent
  const outHint = displays[1].querySelector('[data-vu-hint]').textContent
  check(inHint === `Shows audio from ${name} stations going into AllStar, after gain. Key up on ${name} to test it.`, `${mode}: inbound help text`)
  check(outHint === `Shows audio going out to ${name} from AllStar and the other bridges, before gain. It stays still while you key ${name}, because AllStar does not echo a station back to its own bridge; key AllStar or another mode to test it.`, `${mode}: outbound help text`)
  check(inHint.split('. ').length <= 2 && outHint.split('. ').length <= 2, `${mode}: help stays within two sentences`)
}
// The in-app instructions explain the same behaviour in every Settings compatibility copy.
for (const version of ['1.02', '1.03', '1.04', '1.05', '1.06', '1.07', '1.08', '1.09', '1.10', '1.11', '1.12']) {
  const help = readFileSync(new URL(`../compat/allscan-v${version}/asr-instructions/index.php`, import.meta.url), 'utf8')
  check(help.includes('<dt>Live Audio Meters</dt>'), `${version}: instructions list the live audio meters`)
  check(help.includes('stays still while you key the same mode, because AllStar does not echo a station back to its own bridge, so test it by keying AllStar or a different mode'), `${version}: instructions explain the AllStar meter test`)
}
// The polling loop still maps meter 0 to inbound and meter 1 to outbound values.
check(source.includes("var values = [['inboundrms','inboundpeak'],['outboundrms','outboundpeak']]"), 'meter value mapping unchanged')

if (failures) process.exit(1)
console.log('Bridge meter direction labels self-test: PASS')
