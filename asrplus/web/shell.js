// The ASRPlus header and menu, shared by every page. Loaded in <head>
// without defer so the saved theme applies before the first paint.
(() => {
  // Old addresses (bookmarks, links in alert emails) that now live on a page of their own.
  const MOVED = [
    ['/capacity/', '#idle-title', '../idle/'],
    ['/capacity/', '#exempt-title', '../exempt/'],
    ['/updates/', '#fast-title', '../fast/'],
  ]
  const moved = MOVED.find(([page, hash]) => location.pathname.endsWith(page) && location.hash === hash)
  if (moved) { location.replace(new URL(moved[2], location.href).href); return }
  const root = document.documentElement
  const THEMES = ['standard', 'dark', 'light', 'ocean', 'matrix']
  const read = (key, fallback) => { try { return localStorage.getItem(key) ?? fallback } catch { return fallback } }
  const savedTheme = read('asrplus.theme', 'standard')
  root.dataset.theme = THEMES.includes(savedTheme) ? savedTheme : 'standard'
  root.dataset.stickyHeader = read('asrplus.stickyHeader', '1') === '0' ? 'off' : 'on'

  function start() {
    const toggle = document.querySelector('#menu-toggle')
    const panel = document.querySelector('#menu-panel')
    if (!toggle || !panel) return
    const header = toggle.closest('header')
    const groups = [...panel.querySelectorAll('.menu-group-toggle')]
    const items = [...document.querySelectorAll('[data-menu-item]')]
    const crumb = document.querySelector('#page-crumb-current')

    function setOpen(open, restoreFocus = false) {
      if (open) root.style.setProperty('--menu-top', `${Math.round(toggle.getBoundingClientRect().bottom + 8)}px`)
      panel.hidden = !open
      toggle.setAttribute('aria-expanded', String(open))
      if (restoreFocus) toggle.focus()
    }
    function setGroup(button, open) {
      button.setAttribute('aria-expanded', String(open))
      document.getElementById(button.getAttribute('aria-controls')).hidden = !open
    }
    toggle.addEventListener('click', () => setOpen(panel.hidden))
    document.addEventListener('click', event => {
      if (!panel.hidden && !event.target.closest('.menu-wrap')) setOpen(false)
    })
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !panel.hidden) { event.preventDefault(); setOpen(false, true) }
    })
    // One group open at a time, as in ASR's menu.
    groups.forEach(button => button.addEventListener('click', () => {
      const open = button.getAttribute('aria-expanded') !== 'true'
      groups.forEach(other => setGroup(other, other === button && open))
    }))
    panel.addEventListener('click', event => {
      const row = event.target.closest('.menu-row')
      if (row && !row.matches('.menu-group-toggle, [data-theme-choice]')) setOpen(false)
    })

    const themeButtons = [...panel.querySelectorAll('[data-theme-choice]')]
    function markTheme() {
      themeButtons.forEach(b => b.setAttribute('aria-checked', String(b.dataset.themeChoice === root.dataset.theme)))
    }
    themeButtons.forEach(button => button.addEventListener('click', () => {
      root.dataset.theme = button.dataset.themeChoice
      try { localStorage.setItem('asrplus.theme', root.dataset.theme) } catch {}
      markTheme()
      document.dispatchEvent(new CustomEvent('asrplus-theme', { detail: root.dataset.theme }))
    }))
    markTheme()

    // Mark where you are: the item for this page and, among a page's
    // sections, the one in view (or named by the address).
    const here = items.map(a => ({ a, url: new URL(a.href) })).filter(x => x.url.pathname === location.pathname)
    const sections = here.filter(x => x.url.hash && document.getElementById(x.url.hash.slice(1)))
    function mark(current) {
      items.forEach(a => a.removeAttribute('aria-current'))
      if (!current) return
      here.filter(x => x.url.hash === current.url.hash).forEach(x => x.a.setAttribute('aria-current', 'page'))
      if (crumb) crumb.textContent = current.a.textContent
      const chip = document.querySelector('.chips [aria-current]')
      if (chip) chip.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    }
    function fromAddress() {
      return here.find(x => x.url.hash && x.url.hash === location.hash) || here.find(x => !x.url.hash) || here[0]
    }
    function fromScroll() {
      const line = (header?.getBoundingClientRect().bottom || 0) + 24
      let current = here.find(x => !x.url.hash) || here[0]
      for (const x of sections) if (document.getElementById(x.url.hash.slice(1)).getBoundingClientRect().top <= line) current = x
      return current
    }
    function setHeaderSpace() {
      root.style.setProperty('--page-header-h', `${Math.ceil(header?.getBoundingClientRect().height || 0)}px`)
    }
    let ticking = false
    if (sections.length) addEventListener('scroll', () => {
      if (ticking) return
      ticking = true
      requestAnimationFrame(() => { ticking = false; mark(fromScroll()) })
    }, { passive: true })
    addEventListener('hashchange', () => mark(fromAddress()))
    document.addEventListener('asrplus-nav-sync', () => mark(fromAddress()))
    addEventListener('resize', setHeaderSpace)
    setHeaderSpace()
    mark(fromAddress())
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start)
  else start()
})()
