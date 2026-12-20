'use strict';
// Logo & name page. The picked picture is shrunk here, in the browser, to a
// small PNG; the node decodes and re-encodes that PNG itself before saving it.
// Every value from the server is shown with textContent.
(() => {
  const $ = (id) => document.getElementById(id)
  const TYPES = ['image/png', 'image/jpeg', 'image/webp']
  const MAX_FILE = 10 * 1024 * 1024
  const DEFAULT_LOGO = '/asr/asr-logo-bright-r-tight.png'
  let limits = { width: 1536, height: 512 }
  let busy = false

  function notice(text, kind = 'error') {
    const box = $('notice')
    box.className = kind
    box.textContent = text || ''
  }

  async function call(body) {
    const options = { credentials: 'same-origin', cache: 'no-store' }
    if (body) {
      options.method = 'POST'
      options.headers = { 'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control' }
      options.body = JSON.stringify(body)
    }
    const response = await fetch('api.php', options)
    let answer
    try { answer = await response.json() } catch { answer = { ok: false, error: 'The server gave no answer.' } }
    if (!answer.ok) throw new Error(answer.error || 'Request failed.')
    return answer
  }

  const logoUrl = (logo) => logo ? `../logo.php?v=${encodeURIComponent(logo.sha256.slice(0, 16))}` : DEFAULT_LOGO

  // The page header follows the saved settings at once.
  function showInHeader(data) {
    const img = document.querySelector('.page-logo img')
    const title = document.querySelector('.page-header h1')
    const custom = data.on && data.logo
    if (img) {
      img.src = logoUrl(custom ? data.logo : null)
      img.classList.toggle('custom-logo', Boolean(custom))
      if (custom) { img.width = data.logo.width; img.height = data.logo.height } else { img.removeAttribute('width'); img.removeAttribute('height') }
    }
    if (title) title.textContent = (data.on && data.name) || document.querySelector('[data-network-name]').dataset.networkName
  }

  function render(data) {
    if (data.limits) limits = data.limits
    $('branding-on').checked = Boolean(data.on)
    $('branding-name').value = data.name || ''
    $('logo-preview').src = logoUrl(data.logo)
    $('logo-preview').classList.toggle('custom-logo', Boolean(data.logo))
    $('logo-status').textContent = data.logo ? `Your logo, ${data.logo.width} × ${data.logo.height} pixels` : 'ASR logo'
    $('reset-logo').disabled = !data.logo
    showInHeader(data)
  }

  async function act(body) {
    if (busy) return
    busy = true
    const controls = [$('save'), $('reset-logo'), $('logo-file'), $('branding-on')]
    controls.forEach((c) => { c.disabled = true })
    try {
      const answer = await call(body)
      render(answer)
      notice(answer.message || 'Done.', 'info')
    } catch (error) {
      notice(error.message)
    } finally {
      busy = false
      controls.forEach((c) => { c.disabled = false })
      $('reset-logo').disabled = $('logo-status').textContent === 'ASR logo'
    }
  }

  // Shrink to fit the header limits and make a PNG, as base64.
  async function shrink(file) {
    let bitmap
    try { bitmap = await createImageBitmap(file) } catch { throw new Error('That picture could not be opened. Try a PNG, JPEG or WebP copy.') }
    const scale = Math.min(1, limits.width / bitmap.width, limits.height / bitmap.height)
    const width = Math.max(1, Math.round(bitmap.width * scale))
    const height = Math.max(1, Math.round(bitmap.height * scale))
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = height
    const context = canvas.getContext('2d')
    context.imageSmoothingQuality = 'high'
    context.drawImage(bitmap, 0, 0, width, height)
    bitmap.close()
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'))
    if (!blob) throw new Error('That picture could not be shrunk. Try another one.')
    if (blob.size > 4 * 1024 * 1024) throw new Error('That picture is still too large after shrinking. Try a simpler one.')
    const bytes = new Uint8Array(await blob.arrayBuffer())
    let binary = ''
    for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
    return btoa(binary)
  }

  $('logo-file').addEventListener('change', async (event) => {
    const file = event.target.files[0]
    event.target.value = ''
    if (!file || busy) return
    if (!TYPES.includes(file.type)) return notice('Use a PNG, JPEG or WebP picture.')
    if (file.size > MAX_FILE) return notice('That picture is over 10 MB. Pick a smaller one.')
    notice('Shrinking and saving the logo…', 'info')
    let image
    try { image = await shrink(file) } catch (error) { return notice(error.message) }
    await act({ action: 'logo', image })
  })
  $('reset-logo').addEventListener('click', () => act({ action: 'resetlogo' }))
  const save = () => act({ action: 'save', settings: { on: $('branding-on').checked, name: $('branding-name').value } })
  $('save').addEventListener('click', save)
  $('branding-on').addEventListener('change', save)

  call().then(render).catch((error) => notice(error.message))
})()
