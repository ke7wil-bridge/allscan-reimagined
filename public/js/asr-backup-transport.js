(function () {
  'use strict'
  var forms = [document.getElementById('asrBackupCreateForm'), document.getElementById('asrBackupInspectForm')].filter(Boolean)
  if (!forms.length) return
  var status = document.querySelector('[data-backup-transport-status]')
  var utf8 = typeof TextEncoder === 'function' ? new TextEncoder() : null

  function bytesFromBase64Url(value) {
    var padded = value.replace(/-/g, '+').replace(/_/g, '/')
    while (padded.length % 4) padded += '='
    var binary = atob(padded)
    return Uint8Array.from(binary, function (character) { return character.charCodeAt(0) })
  }
  function bigInteger(bytes) {
    var hex = Array.from(bytes, function (byte) { return byte.toString(16).padStart(2, '0') }).join('')
    return BigInt('0x' + (hex || '0'))
  }
  function fixedBytes(value, length) {
    var hex = value.toString(16).padStart(length * 2, '0')
    if (hex.length > length * 2) throw new Error('RSA output overflow')
    return Uint8Array.from(hex.match(/../g) || [], function (pair) { return parseInt(pair, 16) })
  }
  function power(base, exponent, modulus) {
    var result = 1n
    base %= modulus
    while (exponent > 0n) {
      if (exponent & 1n) result = (result * base) % modulus
      exponent >>= 1n
      base = (base * base) % modulus
    }
    return result
  }
  function rotateLeft(value, bits) { return (value << bits) | (value >>> (32 - bits)) }
  function sha1(bytes) {
    var paddedLength = Math.ceil((bytes.length + 9) / 64) * 64
    var padded = new Uint8Array(paddedLength)
    padded.set(bytes); padded[bytes.length] = 0x80
    var bitLength = BigInt(bytes.length) * 8n
    for (var lengthIndex = 0; lengthIndex < 8; lengthIndex++)
      padded[paddedLength - 1 - lengthIndex] = Number((bitLength >> BigInt(lengthIndex * 8)) & 255n)
    var hash = [0x67452301,0xefcdab89,0x98badcfe,0x10325476,0xc3d2e1f0]
    var words = new Uint32Array(80)
    for (var offset = 0; offset < padded.length; offset += 64) {
      for (var word = 0; word < 16; word++) {
        var at = offset + word * 4
        words[word] = ((padded[at] << 24) | (padded[at + 1] << 16) | (padded[at + 2] << 8) | padded[at + 3]) >>> 0
      }
      for (var expanded = 16; expanded < 80; expanded++)
        words[expanded] = rotateLeft(words[expanded - 3] ^ words[expanded - 8] ^ words[expanded - 14] ^ words[expanded - 16], 1) >>> 0
      var a=hash[0], b=hash[1], c=hash[2], d=hash[3], e=hash[4]
      for (var round = 0; round < 80; round++) {
        var f, k
        if (round < 20) { f=(b & c) | ((~b) & d); k=0x5a827999 }
        else if (round < 40) { f=b ^ c ^ d; k=0x6ed9eba1 }
        else if (round < 60) { f=(b & c) | (b & d) | (c & d); k=0x8f1bbcdc }
        else { f=b ^ c ^ d; k=0xca62c1d6 }
        var next = (rotateLeft(a,5) + f + e + k + words[round]) >>> 0
        e=d; d=c; c=rotateLeft(b,30) >>> 0; b=a; a=next
      }
      hash[0]=(hash[0]+a)>>>0; hash[1]=(hash[1]+b)>>>0; hash[2]=(hash[2]+c)>>>0
      hash[3]=(hash[3]+d)>>>0; hash[4]=(hash[4]+e)>>>0
    }
    var output = new Uint8Array(20)
    hash.forEach(function (value, index) {
      output[index*4]=value>>>24; output[index*4+1]=value>>>16; output[index*4+2]=value>>>8; output[index*4+3]=value
    })
    return output
  }
  function mask(seed, length) {
    var output = new Uint8Array(length)
    for (var counter = 0, offset = 0; offset < length; counter++) {
      var input = new Uint8Array(seed.length + 4)
      input.set(seed); input[input.length - 4]=counter>>>24; input[input.length - 3]=counter>>>16
      input[input.length - 2]=counter>>>8; input[input.length - 1]=counter
      var digest = sha1(input)
      output.set(digest.slice(0, Math.min(digest.length, length - offset)), offset)
      offset += digest.length
    }
    return output
  }
  function base64Url(bytes) {
    var binary = ''
    bytes.forEach(function (byte) { binary += String.fromCharCode(byte) })
    return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
  }
  function rsaEncrypt(message, modulusBytes, exponentBytes) {
    var size = modulusBytes.length
    var hashLength = 20
    if (message.length > size - 2 * hashLength - 2) throw new Error('RSA message too long')
    var data = new Uint8Array(size - hashLength - 1)
    data.set(sha1(new Uint8Array()), 0)
    data[data.length - message.length - 1] = 1
    data.set(message, data.length - message.length)
    var seed = crypto.getRandomValues(new Uint8Array(hashLength))
    var dataMask = mask(seed, data.length)
    var maskedData = data.map(function (byte, index) { return byte ^ dataMask[index] })
    var seedMask = mask(maskedData, hashLength)
    var encoded = new Uint8Array(size)
    encoded.set(seed.map(function (byte, index) { return byte ^ seedMask[index] }), 1)
    encoded.set(maskedData, 1 + hashLength)
    return fixedBytes(power(bigInteger(encoded), bigInteger(exponentBytes), bigInteger(modulusBytes)), size)
  }
  function protect(value, modulusBytes, exponentBytes) {
    var secret = utf8.encode(value)
    if (secret.length > 4096) throw new Error('Protected request is too long')
    var chunks = []
    for (var offset = 0; offset < secret.length; offset += 160) chunks.push(secret.slice(offset, offset + 160))
    if (!chunks.length) chunks.push(new Uint8Array())
    var transaction = base64Url(crypto.getRandomValues(new Uint8Array(16)))
    return chunks.map(function (chunk, index) {
      var prefix = utf8.encode('ASR1|' + transaction + '|' + (index + 1) + '|' + chunks.length + '|')
      var message = new Uint8Array(prefix.length + chunk.length)
      message.set(prefix); message.set(chunk, prefix.length)
      return base64Url(rsaEncrypt(message, modulusBytes, exponentBytes))
    }).join('.')
  }
  function hidden(form, name, value) {
    var input = document.createElement('input')
    input.type = 'hidden'; input.name = name; input.value = value; input.dataset.backupTransport = '1'
    form.appendChild(input)
  }
  function supported(form) {
    return utf8 && typeof BigInt === 'function' && typeof crypto !== 'undefined'
      && typeof crypto.getRandomValues === 'function' && form.dataset.backupTransportModulus
      && form.dataset.backupTransportExponent
  }

  forms.forEach(function (form) {
    form.addEventListener('submit', function (event) {
      form.querySelectorAll('[data-backup-transport="1"]').forEach(function (input) { input.remove() })
      var secrets = Array.from(document.querySelectorAll('[form="' + form.id + '"][data-backup-secret]'))
      secrets.forEach(function (input) { input.removeAttribute('name') })
      if (!supported(form)) {
        if (location.protocol === 'https:') {
          secrets.forEach(function (input) { input.name = input.dataset.backupSecret })
          return
        }
        event.preventDefault()
        if (status) status.textContent = 'This browser cannot protect a passphrase over HTTP. Use a current browser, HTTPS, or the local backup utility.'
        return
      }
      try {
        var modulus = bytesFromBase64Url(form.dataset.backupTransportModulus)
        var exponent = bytesFromBase64Url(form.dataset.backupTransportExponent)
        if (modulus.length < 256 || exponent.length < 1) throw new Error('Invalid transport key')
        var action = event.submitter && event.submitter.value
          ? event.submitter.value : (form.elements.asrAction ? form.elements.asrAction.value : '')
        var bundle = {asrAction:action}
        secrets.forEach(function (input) { bundle[input.dataset.backupSecret] = input.value })
        hidden(form, 'backupSecretEnvelope', protect(JSON.stringify(bundle), modulus, exponent))
        secrets.forEach(function (input) { input.value = '' })
        if (status) status.textContent = 'Passphrase protected for submission.'
      } catch (error) {
        event.preventDefault()
        if (status) status.textContent = 'The passphrase could not be protected. Reload Settings, use HTTPS, or use the local backup utility.'
      }
    })
  })
})()
