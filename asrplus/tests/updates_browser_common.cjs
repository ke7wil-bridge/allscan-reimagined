// Shared setup for the Updates page browser checks.
const { createRequire } = require('module')
const fs = require('fs'); const os = require('os'); const path = require('path'); const net = require('net')
const { chromium } = createRequire(process.env.PLAYWRIGHT_FROM || __filename)('playwright')
const web = path.resolve(__dirname, '..', 'web'); const stub = path.resolve(__dirname, 'test_web_stub_asr.php')
const free = () => new Promise(r => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => r(p)) }) })

// Screenshot folder named on the command line: only under the home or temp folder.
function outputFolder (named) {
  if (!named) return ''
  const folder = path.resolve(named)
  if (![os.homedir(), os.tmpdir()].some(base => folder.startsWith(path.resolve(base) + path.sep))) throw new Error('The output folder must be under the home or temp folder.')
  fs.mkdirSync(folder, { recursive: true })
  return folder
}

// A temporary folder holding a three-node test network.
function realNetwork (prefix) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), prefix))
  fs.writeFileSync(tmp + '/network.json', JSON.stringify({ schema: 1, networkId: 'test-net', name: 'Test Network', hubs: [{ id: 'master', node: '2000', label: 'Master', controller: true }, { id: 'hub-b', node: '2001', label: 'Hub B' }, { id: 'hub-c', node: '2002', label: 'Hub C' }] }))
  return tmp
}

module.exports = { chromium, web, stub, free, outputFolder, realNetwork }
