(() => {
  const hubsElement = document.querySelector('#hubs')
  const errorElement = document.querySelector('#error')
  const summaryElement = document.querySelector('#summary')
  const updatedElement = document.querySelector('#updated')
  const talkerCardsElement = document.querySelector('#talker-cards')
  const menuToggle = document.querySelector('#menu-toggle')
  const topbar = document.querySelector('.topbar')
  const preferencesMenu = document.querySelector('#preferences-menu')
  const appearanceDialog = document.querySelector('#appearance-settings-dialog')
  const stickyHeaderToggle = document.querySelector('#sticky-header-toggle')
  let stickyHeader = true
  try { stickyHeader = localStorage.getItem('asrplus.stickyHeader') !== '0' } catch {}
  function applyStickyHeader() {
    document.documentElement.dataset.stickyHeader = stickyHeader ? 'on' : 'off'
    stickyHeaderToggle.checked = stickyHeader
    syncCompactHeader()
  }
  // The shared menu closes itself; Preferences opens here, also from
  // another page's menu (#preferences).
  preferencesMenu.addEventListener('click', () => appearanceDialog.showModal())
  if (location.hash === '#preferences') {
    history.replaceState(null, '', location.pathname + location.search)
    appearanceDialog.showModal()
  }
  appearanceDialog.addEventListener('close', () => {
    if (document.querySelector('.topbar').getBoundingClientRect().bottom > 0) menuToggle.focus({preventScroll:true})
  })
  stickyHeaderToggle.addEventListener('change', () => {
    stickyHeader = stickyHeaderToggle.checked
    try { localStorage.setItem('asrplus.stickyHeader', stickyHeader ? '1' : '0') } catch {}
    applyStickyHeader()
  })
  const headerSpace = elementHeaderSpace()
  function elementHeaderSpace() {
    const space = document.createElement('div')
    space.className = 'header-space'
    space.hidden = true
    space.setAttribute('aria-hidden','true')
    topbar.after(space)
    return space
  }
  const compactHeaderViewport = window.matchMedia('(max-width: 760px)')
  function syncCompactHeader() {
    if (!stickyHeader || !compactHeaderViewport.matches || window.scrollY <= 8) {
      topbar.classList.remove('is-compact')
      headerSpace.hidden = true
      return
    }
    if (!topbar.classList.contains('is-compact')) {
      const fullHeaderHeight = topbar.getBoundingClientRect().height
      headerSpace.style.setProperty('--asrp-full-header-height', fullHeaderHeight + 'px')
      headerSpace.hidden = false
      topbar.classList.add('is-compact')
    }
  }
  window.addEventListener('scroll',syncCompactHeader,{passive:true})
  window.addEventListener('resize',syncCompactHeader)
  compactHeaderViewport.addEventListener('change',syncCompactHeader)
  const moduleRoot = document.querySelector('#modules')
  const mapDialog = document.querySelector('#network-map-dialog')
  const mapImage = document.querySelector('#network-map-image')
  const graphSvg = document.querySelector('#network-map-graph')
  let graphHub = null
  const graphPositions = new Map()
  const graphManualPositions = new Set()
  let graphCanvasWidth = 1000, graphCanvasHeight = 700
  const graphCollapsed = new Set()
  let graphDrag = null
  let graphRedraw = null
  const graphInfo = document.querySelector('#network-node-info')
  let infoRequest = 0
  const mapLoading = document.querySelector('#network-map-loading')
  const mapTitle = document.querySelector('#network-map-title')
  const mapViewport = mapDialog.querySelector('.network-map-viewport')
  let mapZoom = 1
  let mapPinchDistance = 0
  let mapPinchStartZoom = 1
  let mapScrollY = 0
  let mapPreviousFocus = null
  const isBridgeConnection = (hub, connection) => {
    const node = String(connection.node || '').trim()
    const label = String(connection.label || '')
    return (hub.bridges || []).some(b => String(b.node) === node) ||
      /^(?:100[1-6]|1999|BCSTFY)$/i.test(node) ||
      /(?:\bbridge\b|broadcastify|\bBCSTFY\b)/i.test(label)
  }
  // A digital source row is authoritative only while its native sample is fresh.
  const digitalRowTransmitting = (hub, connection) => {
    if (!statusUsable || !hub.available || hub.stale) return false
    const matches = (hub.bridges || []).filter(b => String(b.node) === String(connection.node))
    if (matches.length !== 1) return false
    const b = matches[0]
    const deadline = Number(b.gridTxUntilEpoch)
    return b.status === 'online' && b.active === true && b.relay !== true &&
      Number.isFinite(deadline) && deadline >= Date.now()/1000
  }
  // Local link TX is independent of the network-wide talker/pill.
  const linkRowTransmitting = (hub, connection) => {
    if (!statusUsable || !hub.available || hub.stale || isBridgeConnection(hub, connection)) return false
    const deadline = Number(connection.gridLinkTxUntilEpoch)
    return Number.isFinite(deadline) && deadline > 0 && deadline >= Date.now()/1000
  }
  function clearExpiredLinkRows() {
    for (const [id, cached] of hubRenderCache) {
      const hub = currentHubs.find(h => h.id === id)
      cached.node.querySelectorAll('tr.link-source-keyed').forEach(row => {
        const connection = hub && (hub.connections || []).find(c => String(c.node) === row.dataset.node)
        if (!connection || !linkRowTransmitting(hub, connection)) {
          row.classList.remove('link-source-keyed', 'is-keyed')
          cached.key = null
        }
      })
    }
  }
  function clearExpiredDigitalRows() {
    for (const [id, cached] of hubRenderCache) {
      const hub = currentHubs.find(h => h.id === id)
      cached.node.querySelectorAll('tr.digital-source-keyed').forEach(row => {
        const connection = hub && (hub.connections || []).find(c => String(c.node) === row.dataset.node)
        if (!connection || !digitalRowTransmitting(hub, connection)) {
          row.classList.remove('digital-source-keyed', 'is-keyed')
          cached.key = null
        }
      })
    }
  }
  const isMapEligible = (hub, connection) =>
    /^\d{3,7}$/.test(String(connection.node || '')) &&
    !/^3\d{6}$/.test(String(connection.node)) &&
    !/echolink/i.test(String(connection.mode || '')) &&
    !isBridgeConnection(hub, connection)
  function applyMapZoom() {
    graphSvg.style.width = `${Math.round(graphCanvasWidth * mapZoom)}px`
    graphSvg.style.height = `${Math.round(graphCanvasHeight * mapZoom)}px`
  }
  function closeNetworkMap() { if (mapDialog.open) mapDialog.close() }
  async function openNetworkMap(node, hub) {
    if (!/^\d{3,7}$/.test(String(node))) return
    mapPreviousFocus = document.activeElement
    mapScrollY = window.scrollY
    mapZoom = 1
    mapTitle.textContent = `AllStarLink Network Map · ${node}`
    mapLoading.hidden = false
    mapLoading.textContent = 'Loading map…'
    applyMapZoom()
    mapDialog.showModal()
    document.documentElement.classList.add('network-map-open')
    document.body.classList.add('network-map-open')
    mapViewport.scrollTop = 0
    mapViewport.scrollLeft = 0
    graphHub = hub
    graphPositions.clear(); graphManualPositions.clear(); graphCollapsed.clear(); graphInfo.hidden = true
    graphSvg.removeAttribute('hidden')
    mapImage.hidden = true
    void renderCustomGraph(String(node), hub)
  }
  mapDialog.querySelector('#network-map-close').addEventListener('click', closeNetworkMap)
  mapDialog.querySelector('#network-map-zoom-in').addEventListener('click', () => { mapZoom = Math.min(5, mapZoom * 1.25); applyMapZoom() })
  mapDialog.querySelector('#network-map-zoom-out').addEventListener('click', () => { mapZoom = Math.max(0.5, mapZoom / 1.25); applyMapZoom() })
  mapDialog.querySelector('#network-map-fill').addEventListener('click', () => { mapZoom = 1; applyMapZoom(); mapViewport.scrollTo(0, 0) })
  const touchDistance = touches => Math.hypot(touches[0].clientX - touches[1].clientX, touches[0].clientY - touches[1].clientY)
  mapViewport.addEventListener('touchstart', event => {
    if (event.touches.length !== 2) return
    mapPinchDistance = touchDistance(event.touches)
    mapPinchStartZoom = mapZoom
  }, { passive: true })
  mapViewport.addEventListener('touchmove', event => {
    if (event.touches.length !== 2 || !mapPinchDistance) return
    event.preventDefault()
    const next = Math.max(0.5, Math.min(8, mapPinchStartZoom * touchDistance(event.touches) / mapPinchDistance))
    const midpointX = (event.touches[0].clientX + event.touches[1].clientX) / 2 - mapViewport.getBoundingClientRect().left
    const midpointY = (event.touches[0].clientY + event.touches[1].clientY) / 2 - mapViewport.getBoundingClientRect().top
    const ratio = next / mapZoom
    const targetX = (mapViewport.scrollLeft + midpointX) * ratio - midpointX
    const targetY = (mapViewport.scrollTop + midpointY) * ratio - midpointY
    mapZoom = next
    applyMapZoom()
    mapViewport.scrollLeft = targetX
    mapViewport.scrollTop = targetY
  }, { passive: false })
  mapViewport.addEventListener('touchend', event => { if (event.touches.length < 2) mapPinchDistance = 0 }, { passive: true })
  mapViewport.addEventListener('touchcancel', () => { mapPinchDistance = 0 }, { passive: true })
  mapViewport.addEventListener('wheel', event => {
    if (event.shiftKey && !event.ctrlKey && !event.metaKey) { event.preventDefault();mapViewport.scrollLeft+=event.deltaY;return }
    if (!event.ctrlKey && !event.metaKey) return
    event.preventDefault()
    mapZoom = Math.max(0.5, Math.min(8, mapZoom * (event.deltaY < 0 ? 1.1 : 0.9)))
    applyMapZoom()
  }, { passive: false })
  async function renderCustomGraph(root, hub) {
    const known = new Map()
    const edges = new Set()
    const children = new Map()
    const add = (n, label, kind) => { if (!known.has(n)) known.set(n, { id:n, label:label || n, kind:kind || 'node' }) }
    const edge = (a,b) => { if (a !== b) { edges.add([a,b].sort((x,y)=>x.localeCompare(y)).join(':')); for (const [from,to] of [[a,b],[b,a]]) { if (!children.has(from)) children.set(from,new Set()); children.get(from).add(to) } } }
    add(root, root, 'root')
    for (const h of currentHubs) {
      const hNode = String(h.node || '')
      if (!hNode) continue
      add(hNode, h.name || hNode, hNode === root ? 'root' : 'hub')
      for (const c of h.connections || []) {
        const n = String(c.node || '')
        if (!n) continue
        add(n, c.label || n, isBridgeConnection(h,c) ? 'bridge' : 'node')
        edge(hNode,n)
      }
    }
    const drawGraph = () => {
    if (!mapDialog.open) return
    const svgNS = 'http://www.w3.org/2000/svg'
    const create = (tag, attrs, parent = graphSvg) => { const el = document.createElementNS(svgNS, tag); for (const [k,v] of Object.entries(attrs)) el.setAttribute(k, String(v)); parent.append(el); return el }
    graphSvg.replaceChildren()
    graphSvg.setAttribute('preserveAspectRatio', 'xMidYMid meet')
    const nodes = [...known.values()]
    // Layered breadth-first layout groups connected stations by hop distance.
    const positions = new Map()
    const depth = new Map([[root,0]])
    const q=[root]
    while(q.length){const id=q.shift();for(const next of children.get(id)||[]){if(!depth.has(next)){depth.set(next,depth.get(id)+1);q.push(next)}}}
    for(const n of nodes) if(!depth.has(n.id)) depth.set(n.id,Math.max(1,...depth.values())+1)
    const layers=new Map()
    for(const n of nodes){const d=depth.get(n.id);if(!layers.has(d))layers.set(d,[]);layers.get(d).push(n.id)}
    // Adaptive lanes: cap vertical stacking, wrap busy layers into adjacent columns.
    // Keep canvas dimensions independent of viewport, so nodes never collapse to a line.
    const maxDepth=Math.max(...layers.keys(),1)
    const maxPerColumn=11, laneWidth=158, rowHeight=66
    const layerWidths=new Map()
    for(const [level,ids] of layers){ids.sort((a,b)=>a.localeCompare(b,undefined,{numeric:true}));layerWidths.set(level,Math.max(1,Math.ceil(ids.length/maxPerColumn)))}
    const offsets=new Map();let nextX=95
    for(let level=0;level<=maxDepth;level++){offsets.set(level,nextX);nextX+=(layerWidths.get(level)||1)*laneWidth+95}
    const graphWidth=Math.max(1000,nextX+80)
    const graphHeight=Math.max(700,130+maxPerColumn*rowHeight)
    graphCanvasWidth=graphWidth;graphCanvasHeight=graphHeight
    graphSvg.setAttribute('viewBox',`0 0 ${graphWidth} ${graphHeight}`)
    for(const [level,ids] of layers){const count=layerWidths.get(level);ids.forEach((id,i)=>{
      const column=Math.floor(i/maxPerColumn),row=i%maxPerColumn
      const inColumn=Math.min(maxPerColumn,ids.length-column*maxPerColumn)
      const x=offsets.get(level)+column*laneWidth
      const y=(graphHeight-(inColumn-1)*rowHeight)/2+row*rowHeight
      if(!graphManualPositions.has(id))graphPositions.set(id,[x,y])
      positions.set(id,graphPositions.get(id))
    })}
    // Extend the drawable area for manually moved stations; never clip dragged nodes.
    const furthestX=Math.max(graphWidth,...[...positions.values()].map(p=>p[0]+95))
    const furthestY=Math.max(graphHeight,...[...positions.values()].map(p=>p[1]+95))
    graphCanvasWidth=furthestX;graphCanvasHeight=furthestY
    graphSvg.setAttribute('viewBox',`0 0 ${furthestX} ${furthestY}`)
    const colors = {
      standard: ['#e1ad45','#87929b','#3bc48a','#4ab9e6','#809ca9','#edf5f8','#172833'],
      dark: ['#ffc45a','#a5acb7','#61d6a4','#78bfff','#8298ac','#f4f8ff','#141b29'],
      light: ['#a96713','#626e7d','#167c53','#1765a8','#667b90','#142a3b','#f4f8fc'],
      ocean: ['#f5c56b','#85b3c5','#4be0b6','#50c6ed','#5697b1','#e4faff','#0a2c40'],
      matrix: ['#b9f74d','#69976d','#30ef69','#79ff9d','#438b58','#d9ffdf','#07180e']
    }
    const [rootColor, bridgeColor, hubColor, nodeColor, lineColor, textColor, bgColor] = colors[document.documentElement.dataset.theme] || colors.standard
    graphSvg.style.background = bgColor
    // Collapse hides descendants reached through this node, but preserves shared nodes
    // that remain reachable by another expanded path.
    const visible = new Set([root]); const queue = [root]
    while (queue.length) {
      const parent = queue.shift()
      if (graphCollapsed.has(parent)) continue
      for (const child of children.get(parent) || []) {
        if (!visible.has(child)) { visible.add(child); queue.push(child) }
      }
    }
    for (const key of edges) {
      const [a,b] = key.split(':'); const p=positions.get(a), q=positions.get(b)
      if (p && q && visible.has(a) && visible.has(b) && !graphCollapsed.has(a)) create('line',{x1:p[0],y1:p[1],x2:q[0],y2:q[1],stroke:lineColor,'stroke-opacity':'.6','stroke-width':'1.6'})
    }
    for (const n of nodes) {
      if (!visible.has(n.id)) continue
      const [x,y] = positions.get(n.id)
      const fill = n.kind === 'root' ? rootColor : n.kind === 'bridge' ? bridgeColor : n.kind === 'hub' ? hubColor : nodeColor
      const group = create('g',{'data-graph-node':n.id,tabindex:'0',role:'button','aria-label':`Node ${n.id}: Enter for details, C to toggle children`})
      create('circle',{cx:x,cy:y,r:n.kind==='root'?26:16,fill,stroke:bgColor,'stroke-width':2},group)
      const title = create('title',{},group);title.textContent = `${n.id} · ${n.label} (click for details, double-click to toggle children)`
      const label = create('text',{x,y:y+(n.kind==='root'?45:33),'text-anchor':'middle',fill:textColor,'font-size':'13','font-weight':'700'},group);label.textContent=n.id
    }
    mapLoading.hidden = true
    mapLoading.textContent = ''
    graphSvg.setAttribute('aria-label', `${nodes.length} stations and ${edges.size} connections; discovery continues while open`)
    applyMapZoom()
    }
    mapLoading.hidden = false; mapLoading.textContent = 'Rendering network…'
    try { drawGraph() } catch (error) { mapLoading.hidden = false; mapLoading.textContent = `Chart error: ${error.message}`; console.error('ASRPlus chart', error) } // Always render local graph first.
    // Progressive breadth-first discovery: follow every newly discovered station,
    // within a safety ceiling. The server enforces a shared 12/minute upstream budget.
    const visited=new Set(), pending=[root,...known.keys()]
    // Discovery is resumable across openings and page reloads; no fixed node ceiling.
    const cacheKey=`asrplus-network-${root}`
    try { const saved=JSON.parse(localStorage.getItem(cacheKey)||'null');if(saved&&Date.now()-saved.saved<86400000){
      for(const [a,b] of saved.edges||[]){if(/^\d{3,7}$/.test(a)&&/^\d{3,7}$/.test(b)){add(a,a,'node');add(b,b,'node');edge(a,b)}}
      pending.push(...known.keys())
    }}catch(_){}
    let unchanged=0
    const save=()=>{try{const pairs=[...edges].map(k=>k.split(':'));localStorage.setItem(cacheKey,JSON.stringify({saved:Date.now(),edges:pairs}))}catch(_){}}
    const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms))
    const discover=async()=>{
      while(pending.length && mapDialog.open){
        const batch=[]
        while(pending.length && batch.length<4){const n=String(pending.shift());if(visited.has(n)||!/^\d{4,7}$/.test(n)||/^100[1-6]$/.test(n))continue;visited.add(n);batch.push(n)}
        if(!batch.length)break
        const results=await Promise.all(batch.map(async n=>{
          try{const r=await fetch(`network-graph.php?node=${encodeURIComponent(n)}`,{credentials:'same-origin'});return r.ok?{n,data:await r.json()}:null}catch{return null}
        }))
        let discovered=false
        for(const result of results){if(!result)continue;const {n,data}=result
          if(!data.reported)continue
          for(const raw of (data.links||[])){
            const linked=String(raw);if(!/^\d{3,7}$/.test(linked))continue
            if(!known.has(linked)){add(linked,linked,'node');pending.push(linked);discovered=true}
            edge(n,linked)
          }
        }
        if(discovered){unchanged=0;save()}else unchanged++
        if(mapDialog.open)drawGraph()
        // Respect the shared upstream request budget. Pause instead of terminating discovery.
        if(unchanged>=2){await wait(61000);unchanged=0}else await wait(1200)
      }
    }
    void discover().catch(error=>console.warn('Network discovery paused',error))
    drawGraph.connectionsFor=id=>[...(children.get(id)||[])].sort((a,b)=>a.localeCompare(b,undefined,{numeric:true}))
    graphRedraw = drawGraph
  }
  const showNodeInfo = async id => {
    const request = ++infoRequest
    graphInfo.hidden = false
    graphInfo.replaceChildren()
    const heading=document.createElement('strong');heading.textContent=`Node ${id}`;graphInfo.append(heading)
    const dismiss=document.createElement('button');dismiss.type='button';dismiss.textContent='×';dismiss.setAttribute('aria-label','Close node details');dismiss.addEventListener('click',()=>{graphInfo.hidden=true;infoRequest++});graphInfo.append(dismiss)
    const details=document.createElement('div');details.textContent='Loading cached AllStarLink details…';graphInfo.append(details)
    if (!/^\d{3,7}$/.test(id)) {details.textContent='Local bridge or non-AllStar connection; no AllStarLink record.';return}
    try {
      const response=await fetch(`node-info.php?node=${encodeURIComponent(id)}`,{credentials:'same-origin'})
      if(!response.ok)throw Error(`HTTP ${response.status}`)
      const data=await response.json();if(request!==infoRequest)return
      details.replaceChildren()
      const graphLabel=graphSvg.querySelector(`[data-graph-node="${id}"] text`)?.textContent?.trim()||''
      const displayName=[data.callsign,data.name,data.description].find(v=>v&&String(v)!==id)||((graphLabel&&graphLabel!==id)?graphLabel:'')
      if(displayName)heading.textContent=`${displayName} · ${id}`
      const graphLinks=typeof graphRedraw?.connectionsFor==='function'?graphRedraw.connectionsFor(id):[]
      const reportedLinks=Array.isArray(data.links)?data.links:[]
      const visibleLinks=reportedLinks.length?reportedLinks:graphLinks
      const description=data.description||data.name||null
      const fields=[['Callsign',data.callsign],['Description',description],['Location',data.location],['Connections',visibleLinks.length?visibleLinks.join(', '):(data.status==='ok'&&data.reported?'None reported':'Not currently available')]]
      for(const [key,value] of fields){if(value==null||value==='')continue;const row=document.createElement('div');const label=document.createElement('b');label.textContent=key+':';row.append(label,document.createTextNode(' '+String(value)));details.append(row)}
      if(data.status!=='ok' && !data.callsign && !visibleLinks.length){const note=document.createElement('p');note.textContent='Additional node information is temporarily unavailable.';details.append(note)}
    }catch(error){if(request===infoRequest)details.textContent='Unable to load node details right now.'}
  }
  // Pointer drag repositions nodes; a stationary click toggles their children.
  const svgPoint = event => { const p=graphSvg.createSVGPoint(); p.x=event.clientX; p.y=event.clientY; const matrix=graphSvg.getScreenCTM(); return matrix ? p.matrixTransform(matrix.inverse()) : p }
  graphSvg.addEventListener('pointerdown', event => {
    const group=event.target.closest('[data-graph-node]'); if (!group || event.button !== 0) return
    const id=group.dataset.graphNode, pos=graphPositions.get(id), pt=svgPoint(event)
    if (!pos) return
    graphDrag={id,start:pt,original:[...pos],moved:false,pointer:event.pointerId}
    graphSvg.setPointerCapture(event.pointerId)
  })
  graphSvg.addEventListener('pointermove', event => {
    if (!graphDrag || graphDrag.pointer !== event.pointerId) return
    const pt=svgPoint(event),dx=pt.x-graphDrag.start.x,dy=pt.y-graphDrag.start.y
    if (Math.hypot(dx,dy)>4) graphDrag.moved=true
    if (graphDrag.moved) { graphManualPositions.add(graphDrag.id); graphPositions.set(graphDrag.id,[Math.max(25,graphDrag.original[0]+dx),Math.max(25,graphDrag.original[1]+dy)]); graphRedraw?.() }
  })
  // Pointer capture retargets click events to the SVG; use the node saved on pointerdown.
  let graphClickTimer = null
  let lastNodeTap = null
  graphSvg.addEventListener('pointerup', event => {
    if (!graphDrag || graphDrag.pointer !== event.pointerId) return
    const {id,moved}=graphDrag;graphDrag=null
    if (graphSvg.hasPointerCapture(event.pointerId)) graphSvg.releasePointerCapture(event.pointerId)
    if (moved) return
    const now=performance.now()
    if (lastNodeTap && lastNodeTap.id===id && now-lastNodeTap.time<360) {
      clearTimeout(graphClickTimer);graphClickTimer=null;lastNodeTap=null
      graphCollapsed.has(id)?graphCollapsed.delete(id):graphCollapsed.add(id);graphRedraw?.()
    } else {
      lastNodeTap={id,time:now}
      clearTimeout(graphClickTimer)
      graphClickTimer=setTimeout(()=>{lastNodeTap=null;void showNodeInfo(id)},370)
    }
  })
  graphSvg.addEventListener('pointercancel', () => { graphDrag=null })
  graphSvg.addEventListener('keydown', event => {
    const group=event.target.closest('[data-graph-node]'); if (!group) return
    const id=group.dataset.graphNode
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); void showNodeInfo(id) }
    const step={ArrowLeft:[-20,0],ArrowRight:[20,0],ArrowUp:[0,-20],ArrowDown:[0,20]}[event.key]
    if (event.key === 'c' || event.key === 'C') { event.preventDefault(); graphCollapsed.has(id) ? graphCollapsed.delete(id) : graphCollapsed.add(id); graphRedraw?.() }
    if (step) { event.preventDefault(); const [x,y]=graphPositions.get(id); graphManualPositions.add(id); graphPositions.set(id,[Math.max(25,x+step[0]),Math.max(25,y+step[1])]); graphRedraw?.(); graphSvg.querySelector(`[data-graph-node="${id}"]`)?.focus() }
  })
  mapDialog.addEventListener('click', event => { if (event.target === mapDialog) closeNetworkMap() })
  mapDialog.addEventListener('close', () => {
    document.documentElement.classList.remove('network-map-open')
    document.body.classList.remove('network-map-open')
    window.scrollTo(0, mapScrollY)
    mapPreviousFocus?.focus?.({ preventScroll: true })
  })
  const sortState = new Map()
  let currentHubs = []
  let controllerVersion = ''
  let refreshInFlight = false
  let lastRenderedGeneration = 0
  let statusRevision = ''
  let cachedStatus = null

  const element = (tag, className, value) => {
    const node = document.createElement(tag)
    if (className) node.className = className
    if (value != null) node.textContent = value
    return node
  }

  const columns = [
    ['node', 'Node'], ['label', 'Node Info'], ['received', 'Received'],
    ['direction', 'Dir'], ['connected', 'Connected'], ['mode', 'Mode'], ['actions', 'Actions'],
  ]

  const sortableColumns = columns.filter(([key]) => key !== 'actions')
  const sortOptions = sortableColumns.flatMap(([key, label]) => ['asc', 'desc'].map(direction => ({
    value: `${key}:${direction}`, label: `${label} ${direction === 'asc' ? '↑' : '↓'}`,
  })))

  function duration(value) {
    const match = String(value || '').match(/^(?:(\d+)d\s+)?(\d+):(\d{2}):(\d{2})$/)
    return match ? (Number(match[1] || 0) * 86400) + (Number(match[2]) * 3600) + (Number(match[3]) * 60) + Number(match[4]) : Number.POSITIVE_INFINITY
  }

  function currentSort(hubId) {
    if (sortState.has(hubId)) return sortState.get(hubId)
    try {
      const saved = JSON.parse(localStorage.getItem(`asrplus.sort.v2.${hubId}`) || '{}')
      if (columns.some(([key]) => key === saved.key) && ['asc', 'desc'].includes(saved.direction)) {
        sortState.set(hubId, saved); return saved
      }
    } catch {}
    const initial = { key: 'received', direction: 'asc' }; sortState.set(hubId, initial); return initial
  }

  function setHubSort(hubId, key, direction) {
    const next = { key, direction }
    sortState.set(hubId, next)
    try {
      localStorage.setItem(`asrplus.sort.v2.${hubId}`, JSON.stringify(next))
    } catch {}
    void refresh()
  }

  function sortedConnections(hub) {
    const sort = currentSort(hub.id)
    const factor = sort.direction === 'asc' ? 1 : -1
    return [...hub.connections].sort((a, b) => {
      let left = a[sort.key] || '', right = b[sort.key] || ''
      if (sort.key === 'node') { left = Number(left); right = Number(right) }
      if (sort.key === 'received' || sort.key === 'connected') { left = duration(left); right = duration(right) }
      if (typeof left === 'number' && typeof right === 'number' && left !== right) return (left - right) * factor
      return String(left).localeCompare(String(right), undefined, { numeric: true, sensitivity: 'base' }) * factor
    })
  }

  const commandHub = document.querySelector('#command-hub')
  const commandNode = document.querySelector('#command-node')
  const commandAction = document.querySelector('#command-action')
  const commandGo = document.querySelector('#command-go')
  const commandPerm = document.querySelector('#command-perm')
  const commandHistory = document.querySelector('#command-message-history')
  const commandPreview = document.querySelector('#command-message-preview')
  const commandLogs = new Map()
  const pendingLinkObservations = new Map()
  const activeLinkRequests = new Map()
  const bridgeRequests = new Map()
  const bridgeObservations = new Map()
  const linkObservationTimeout = 60000
  const canModify = document.body.dataset.commandModify === '1'
  let commandInventoryKey = ''
  let commandPending = false
  let statusUsable = false
  // Per-hub permissions come from this node's network file.
  const LINK_MODES = new Set(['monitor','local-monitor'])
  const hubAllows = (hub, action) => {
    const controls = hub?.controls || {}
    if (LINK_MODES.has(action)) action = 'connect'
    return action === 'drop-client' ? controls.dropClient === true : controls[action] === true
  }
  function selectedCommandHub() { return currentHubs.find(hub => hub.id === commandHub.value) }
  function commandAvailable(hub) { return !!(canModify && statusUsable && hub && hub.available && !hub.stale && hub.controlsAvailable !== false) }
  function commandMessageKey(hub) { return hub ? hub.id + ':' + String(hub.node) : '' }
  function commandMessages(hub) { return commandLogs.get(commandMessageKey(hub)) || [] }
  function latestCommandMessage(hub) { return commandMessages(hub).at(-1)?.message }
  function updateCommandMessages() {
    const hub = selectedCommandHub()
    const messages = commandMessages(hub)
    commandPreview.textContent = latestCommandMessage(hub) || (hub ? 'No command responses' : 'Select a hub')
    commandHistory.replaceChildren(element('div','command-history-note','Command responses and link changes seen on this page.'))
    for(const entry of messages) {
      const row=element('div','command-history-entry')
      row.append(element('time','',new Date(entry.time).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'})),element('span','',entry.message))
      commandHistory.append(row)
    }
    commandHistory.scrollTop = commandHistory.scrollHeight
  }
  // ASR Assist follows what happens to the commands it sent.
  const commandWatchers = new Set()
  function recordCommandMessage(hub, message) {
    if(!canModify||!hub)return
    const key=commandMessageKey(hub)
    const messages=commandMessages(hub)
    messages.push({time:Date.now(),message:String(message).slice(0,400)})
    commandLogs.set(key,messages.slice(-30))
    for(const watcher of commandWatchers)watcher(hub,String(message))
    if(commandMessageKey(selectedCommandHub())===key)updateCommandMessages()
  }
  function linkTargetKey(hub,node) { return commandMessageKey(hub)+':'+String(node) }
  function bridgeTargetKey(hub,bridge) { return commandMessageKey(hub)+':bridge:'+String(bridge) }
  function linkBusy(hub,node) {
    const key=linkTargetKey(hub,node)
    return activeLinkRequests.has(key)||pendingLinkObservations.has(key)
  }
  function disconnectPending(hub,node) {
    return pendingLinkObservations.get(linkTargetKey(hub,node))?.action==='disconnect'
  }
  function rowAction(hub, connection) { return isCallsignClient(connection) ? 'drop-client' : 'disconnect' }
  function updateLinkButtons() {
    for(const button of hubsElement.querySelectorAll('button.disconnect[data-link-node]')) {
      const target=liveRowTarget(button)
      const key=target?linkTargetKey(target.hub,target.connection.node):''
      const working=activeLinkRequests.has(key)
      const waiting=target&&disconnectPending(target.hub,target.connection.node)
      button.disabled=!target||!commandAvailable(target.hub)||!hubAllows(target.hub,rowAction(target.hub,target.connection))||!!(target&&linkBusy(target.hub,target.connection.node))
      const label=working?'Working…':waiting?'Pending…':'Disconnect'
      if(button.textContent!==label)button.textContent=label
      button.setAttribute('aria-busy',String(!!(working||waiting)))
      button.title=working?'Disconnect request in progress':waiting?'Waiting for newer hub status':'Disconnect'
    }
  }
  function observeLinkRequest(hub,action,node,baselineGeneration,wasPresent) {
    pendingLinkObservations.set(linkTargetKey(hub,node),{hub,action,node,baselineGeneration,wasPresent,deadline:Date.now()+linkObservationTimeout})
  }
  function updateLinkObservations() {
    for(const [key,request] of pendingLinkObservations) {
      const hub=currentHubs.find(h=>commandMessageKey(h)===commandMessageKey(request.hub))
      if(!hub||!canModify){pendingLinkObservations.delete(key);continue}
      if(Date.now()>=request.deadline) {
        pendingLinkObservations.delete(key)
        recordCommandMessage(hub,'Node '+request.node+': link change not seen within 60 seconds. Check live status before retrying.')
        continue
      }
      // Only the hub's own newer status snapshot counts as evidence.
      const generation=Number(hub.statusGeneratedEpoch)
      if(!commandAvailable(hub)||!Number.isFinite(generation)||generation<=request.baselineGeneration||!Array.isArray(hub.connections))continue
      const present=hub.connections.some(c=>String(c.node)===request.node)
      if(present===(request.action==='connect')) {
        pendingLinkObservations.delete(key)
        const state=present?'listed as connected':'not listed as connected'
        recordCommandMessage(hub,'Node '+request.node+': '+state+(present===request.wasPresent?' (already in requested state).':' in a newer status snapshot.'))
      }
    }
  }
  function updateCommandControls() {
    const hub = selectedCommandHub()
    const allowed = commandAvailable(hub)
    commandHub.disabled = !currentHubs.length || commandPending
    for (const option of commandAction.options) option.disabled = !!hub && !hubAllows(hub, option.value)
    commandNode.disabled = commandAction.disabled = !allowed || commandPending
    const actionAllowed = hubAllows(hub, commandAction.value)
    const waiting = !!hub && linkBusy(hub,commandNode.value)
    commandGo.disabled = !allowed || !actionAllowed || commandPending || waiting
    commandGo.textContent = commandPending || waiting ? '…' : 'Go'
    commandGo.setAttribute('aria-busy',String(commandPending||waiting))
    const permAllowed = hub?.controls?.permanent === true
    if (!permAllowed) commandPerm.checked = false
    commandPerm.disabled = !allowed || !permAllowed || commandPending || commandAction.value === 'disconnect'
    commandHub.title = hub ? hub.name + ' · ' + hub.node + (allowed ? '' : ' · Monitoring only / controls unavailable') : 'Choose a hub'
    commandGo.title = !allowed || !actionAllowed ? 'Selected action unavailable' : 'Run selected action on ' + hub.name
    const preview = !hub ? 'Select a hub' : !allowed ? 'Monitoring only — controls unavailable' : latestCommandMessage(hub) || 'No command responses'
    if (commandPreview.textContent !== preview) commandPreview.textContent = preview
  }
  function syncCommandHubs() {
    // Hubs arrive in the network file's order, the controller first.
    const hubs = [...currentHubs].sort((a,b) => Number(b.controller === true) - Number(a.controller === true))
    const key = JSON.stringify(hubs.map(h => [h.id,h.name,h.node]))
    if (key !== commandInventoryKey) {
      const previous = commandHub.value
      commandHub.replaceChildren(element('option','','Select hub'), ...hubs.map(h => {const option=element('option','',h.name);option.value=h.id;option.title=h.name+' · '+h.node;return option}))
      commandHub.options[0].value = ''
      commandHub.options[0].disabled = true
      commandHub.value = hubs.some(h => h.id === previous) ? previous : ''
      if (!commandInventoryKey && !commandPending) commandHub.value = hubs.find(h=>h.controller===true)?.id || ''
      // A disappeared selected hub must never silently route the next command elsewhere.
      if (!commandHub.value) commandHub.selectedIndex = 0
      commandInventoryKey = key
      updateCommandMessages()
    }
    updateCommandControls()
  }
  commandHub.addEventListener('change', () => {updateCommandMessages();updateCommandControls()})
  commandAction.addEventListener('change', updateCommandControls)
  commandNode.addEventListener('input', () => {commandNode.value=commandNode.value.replace(/[^0-9]/g,'').slice(0,10);updateCommandControls()})
  document.querySelector('#network-command-form').addEventListener('submit', async event => {
    event.preventDefault()
    const hub = selectedCommandHub()
    const action = commandAction.value
    if (commandPending || !commandAvailable(hub) || !['connect','disconnect','monitor','local-monitor'].includes(action) || !hubAllows(hub, action)) return
    const node = commandNode.value.trim()
    if (!/^[0-9]{3,10}$/.test(node)) return
    commandPending=true;updateCommandControls()
    const isMode = LINK_MODES.has(action)
    try { await control(hub,isMode ? 'connect' : action,node,action !== 'disconnect' && commandPerm.checked,isMode ? action : '') }
    finally {commandPending=false;updateCommandControls()}
  })
  // ASR Assist panel (assist.js): typed or spoken node commands run through control() above.
  if (typeof window.asrplusAssistInit === 'function') window.asrplusAssistInit({ hubs: () => currentHubs, talkers: () => (cachedStatus?.talkers) || [], selectedHub: selectedCommandHub, hubAllows, commandAvailable, linkBusy, control, bridgeControl, bansCall, schedCall, watch: fn => commandWatchers.add(fn) })
  // A web transceiver / IaxRpt client row carries a callsign, not a node.
  const isCallsignClientNode = node => /^[A-Za-z0-9]{1,3}[0-9][A-Za-z0-9]{1,7}$/.test(String(node)) && /[A-Za-z]/.test(String(node))
  const isCallsignClient = connection => isCallsignClientNode(connection?.node) &&
    (String(connection?.label || '') === 'IaxRpt / Web Transceiver client' || String(connection?.mode || '') === 'IAX')
  // Same request the Bans page sends (administrators only; the bans helper decides and checks everything again).
  async function bansCall(body) {
    const response = await fetch('bans/api.php', { method: 'POST', cache: 'no-store', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control' }, body: JSON.stringify(body) })
    const data = await response.json().catch(() => ({ ok: false, error: 'The server gave no answer.' }))
    if (!data.ok) throw new Error(data.error || 'Request failed.')
    return data
  }
  // Same requests the Schedules page sends: GET for the list, POST for one fixed operation.
  async function schedCall(body) {
    const init = body ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control' }, body: JSON.stringify(body) } : {}
    const response = await fetch('schedules/api.php', { cache: 'no-store', credentials: 'same-origin', ...init })
    const data = await response.json().catch(() => ({ ok: false, error: 'The server gave no answer.' }))
    if (!data.ok) throw new Error(data.error || 'Request failed.')
    return data
  }
  async function control(hub, action, node, permanent = false, linkMode = '') {
    // Resolve the latest hub state instead of trusting a captured table snapshot.
    hub = currentHubs.find(h => h.id === hub.id)
    if (!commandAvailable(hub)) { recordCommandMessage(hub,'Remote controls are not available for this hub.'); return }
    if (!['connect','disconnect','drop-client'].includes(action)) return
    if (linkMode && (action !== 'connect' || !['monitor','local-monitor'].includes(linkMode))) return
    if (!hubAllows(hub, action)) { recordCommandMessage(hub,'That action is turned off for '+hub.name+'.'); return }
    if (permanent && hub.controls?.permanent !== true) { recordCommandMessage(hub,'Permanent links are turned off for '+hub.name+'.'); return }
    const verb = action === 'connect' ? 'Connect' : action === 'drop-client' ? 'Drop client' : 'Disconnect'
    if(linkBusy(hub,node))return
    if(activeLinkRequests.size+pendingLinkObservations.size>=60){recordCommandMessage(hub,'Too many pending link requests; wait for live status.');return}
    if (action === 'drop-client' ? !isCallsignClientNode(node) : (!/^\d{3,10}$/.test(node) || String(node)===String(hub.node))) return
    const requestKey=linkTargetKey(hub,node)
    activeLinkRequests.set(requestKey,action)
    recordCommandMessage(hub,verb+' '+node+': submitting request…')
    updateLinkButtons()
    updateCommandControls()
    const baselineGeneration=Number(hub.statusGeneratedEpoch)||0
    const wasPresent=(hub.connections||[]).some(c=>String(c.node)===String(node))
    // A sent command is not proof of a link. A lost answer may follow a
    // command that did run: watch live status, never resend.
    const observe=()=>{
      const latest=currentHubs.find(h=>commandMessageKey(h)===commandMessageKey(hub))
      observeLinkRequest(hub,action==='drop-client'?'disconnect':action,String(node),Math.max(baselineGeneration,Number(latest?.statusGeneratedEpoch)||0),wasPresent)
      void refresh()
    }
    const uncertain=()=>{
      recordCommandMessage(hub,verb+' '+node+': no clear answer; checking live status. Do not retry yet.')
      observe()
    }
    const abort=new AbortController()
    const timeout=window.setTimeout(()=>abort.abort(),20000)
    try {
      const response = await fetch('api.php', {
        method: 'POST', credentials: 'same-origin', signal:abort.signal,
        headers: { 'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control' },
        body: JSON.stringify(linkMode ? { hub: hub.id, action, node, permanent, linkMode } : { hub: hub.id, action, node, permanent }),
      })
      const payload = await response.json()
      if(!payload||typeof payload!=='object'||Array.isArray(payload)){uncertain();return}
      if(payload.outcome==='uncertain'){uncertain();return}
      // A clear refusal is final. A server failure or odd answer cannot prove nothing was sent.
      if(payload.ok===false&&(payload.outcome==='rejected'||[401,403].includes(response.status))){
        recordCommandMessage(hub,verb+' '+node+': '+(payload.error||'Request refused.'))
        return
      }
      if(!response.ok||payload.ok!==true){uncertain();return}
      const message=payload.message||(payload.queued===true?'Command queued; checking live status.':'Request acknowledged; checking live status.')
      recordCommandMessage(hub,verb+' '+node+': '+message)
      observe()
      if(payload.queued===true&&/^[a-f0-9]{32}$/.test(String(payload.id||''))&&(action==='connect'||action==='disconnect'))void watchLinkReceipt(hub,verb+' '+node,payload.id)
    } catch {
      uncertain()
    } finally {
      window.clearTimeout(timeout)
      activeLinkRequests.delete(requestKey)
      updateLinkButtons()
      updateCommandControls()
    }
  }
  // Ask the controller what the node itself reported for a queued link command.
  // Read-only; the answer is signed on the node and re-checked on the controller.
  async function watchLinkReceipt(hub,label,id){
    const deadline=Date.now()+200000
    let pause=300
    while(Date.now()<deadline){
      await new Promise(resolve=>window.setTimeout(resolve,pause))
      // Ask quickly at first (most nodes answer within a second), then ease off to every 3 seconds.
      pause=Math.min(3000,pause*1.3)
      let payload=null
      try{
        const response=await fetch('api.php',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-ASRPlus-Requested-With':'control'},
          body:JSON.stringify({hub:hub.id,action:'link-result',id})})
        payload=await response.json()
      }catch{continue}
      const state=payload&&typeof payload==='object'?payload.state:''
      if(state==='pending'||!state)continue
      const text={confirmed:'confirmed by the node.',failed:'the node reported it failed.',uncertain:'the node could not tell; check live status before retrying.',
        refused:'the node\'s receipt did not verify and was ignored.','not-confirmed':'not confirmed by the node; check live status before retrying.'}[state]
      if(!text)return
      const detail=state==='failed'&&payload.message?' '+String(payload.message).slice(0,160):''
      recordCommandMessage(hub,label+': '+text+detail)
      return
    }
    recordCommandMessage(hub,label+': not confirmed by the node; check live status before retrying.')
  }
  function bridgeConfirmed(card, request) {
    if (!card) return false
    if (request.operation === 'connect') return request.matches.includes(String(card.destination || '').toLowerCase())
    if (request.operation === 'disconnect') return !card.destination || card.status === 'offline'
    if (request.operation === 'mode') return (card.activeKey || card.activeMode) === request.value
    if (request.operation === 'kick') return !(card.clients || []).some(client => client.identity === request.value)
    return false
  }
  function updateBridgeObservations() {
    for (const [key, request] of bridgeObservations) {
      const hub=currentHubs.find(item=>commandMessageKey(item)===commandMessageKey(request.hub))
      const card=hub?.bridgeCards?.find(item=>item.id===request.bridgeId)
      if (!hub || Date.now() >= request.deadline) {
        bridgeObservations.delete(key)
        if (hub) recordCommandMessage(hub,`${request.label}: change not confirmed within 2 minutes; check live status before retrying.`)
      } else if (Number(hub.statusGeneratedEpoch)>request.baseline && bridgeConfirmed(card,request)) {
        bridgeObservations.delete(key)
        recordCommandMessage(hub,`${request.label}: confirmed by newer bridge status.`)
      }
    }
  }
  async function bridgeControl(hub, card, operation, value='', extra={}) {
    hub=currentHubs.find(item=>item.id===hub.id)
    card=hub?.bridgeCards?.find(item=>item.id===card.id)
    if (!commandAvailable(hub) || !hubAllows(hub,'bridgeControl') || !card) return
    const key=bridgeTargetKey(hub,card.id)
    if (bridgeRequests.has(key)||bridgeObservations.has(key)) return
    const label=`${card.title} ${operation}`
    bridgeRequests.set(key,true);recordCommandMessage(hub,`${label}: submitting request…`);renderHubs(currentHubs)
    const request={hub:hub.id,action:'bridge-control',node:'',permanent:false,operation,
      bridgeId:card.id,destination:operation==='connect'?value:'',client:operation==='kick'?value:'',bridgeMode:operation==='mode'?value:''}
    if(operation==='kick'&&extra.clientId)request.clientId=extra.clientId
    const matches=[value,...(extra.matches||[])].map(item=>String(item).toLowerCase())
    const observe=()=>{bridgeObservations.set(key,{hub,bridgeId:card.id,operation,value,matches,label,
      baseline:Number(hub.statusGeneratedEpoch)||0,deadline:Date.now()+120000});void refresh()}
    try {
      const response=await fetch('api.php',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-ASRPlus-Requested-With':'control'},body:JSON.stringify(request)})
      const payload=await response.json()
      if(!response.ok||payload?.ok!==true){recordCommandMessage(hub,`${label}: ${payload?.error||'request refused.'}`);return}
      recordCommandMessage(hub,`${label}: ${payload.message||'queued; awaiting live status.'}`);observe()
    } catch {recordCommandMessage(hub,`${label}: no clear answer; checking live status. Do not retry yet.`);observe()}
    finally {bridgeRequests.delete(key);renderHubs(currentHubs)}
  }
  // Count user connections, not internal transport links or monitoring feeds.
  function hubUserConnections(hub, hubs) {
    if (!hub.available || hub.stale) return 0
    const internalNodes = new Set(hubs.map(h => String(h.node || "")))
    for (const b of hubs.flatMap(h => h.bridges || [])) {
      if (b.node) internalNodes.add(String(b.node))
    }
    return (hub.connections || []).filter(c => {
      const node = String(c.node || "").trim().toUpperCase()
      return node && !internalNodes.has(node) && !/^(?:100[1-6]|1999|BCSTFY)$/.test(node)
    }).length
  }
  function reconcileChildren(parent, nodes) {
    const retained = new Set(nodes)
    for (const child of [...parent.children]) if (!retained.has(child)) child.remove()
    for (let i = 0; i < nodes.length; i++) {
      if (parent.children[i] !== nodes[i]) parent.insertBefore(nodes[i], parent.children[i] || null)
    }
  }

  // Preserve exact row/button identity across telemetry changes. A duplicate
  // display identity is not a safe reconciliation key; recreate such rows.
  const rowTargets=new WeakMap()
  function liveRowTarget(button) {
    const row=button.closest('tr')
    const target=row&&rowTargets.get(row)
    if(!row?.isConnected||!target)return null
    const hub=currentHubs.find(h=>h.id===target.hub.id&&String(h.node)===String(target.hub.node))
    if(!hub||!(hub.connections||[]).some(c=>String(c.node)===String(target.connection.node)))return null
    return {hub,connection:target.connection}
  }
  function reconcileConnectionTable(table,incoming) {
    const oldHead=table.tHead,newHead=incoming.tHead
    if(oldHead.innerHTML!==newHead.innerHTML)oldHead.replaceWith(newHead)
    const oldBody=table.tBodies[0],newBody=incoming.tBodies[0]
    const uniqueRows=body=>{
      const map=new Map()
      for(const row of body.rows) {
        const key=row.dataset.node
        if(key)map.set(key,map.has(key)?null:row)
      }
      return map
    }
    const oldRows=uniqueRows(oldBody),newRows=uniqueRows(newBody)
    const rows=[...newBody.rows].map(fresh=>{
      const key=fresh.dataset.node
      const retained=key&&newRows.get(key)===fresh?oldRows.get(key):null
      if(!retained||retained.cells.length!==fresh.cells.length)return fresh
      const oldTarget=rowTargets.get(retained),newTarget=rowTargets.get(fresh)
      if(!oldTarget||!newTarget||commandMessageKey(oldTarget.hub)!==commandMessageKey(newTarget.hub))return fresh
      rowTargets.set(retained,newTarget)
      retained.className=fresh.className
      const cells=[...fresh.cells]
      for(let i=0;i<cells.length-1;i++){
        if(retained.cells[i].innerHTML!==cells[i].innerHTML)retained.cells[i].replaceWith(cells[i])
      }
      return retained
    })
    reconcileChildren(oldBody,rows)
  }
  let hubRenderCache = new Map()
  function renderHubs(hubs) {
    const next = new Map()
    const nodes = hubs.map(hub => {
      const pending = hub.txState === 'pending' && Date.now() < Number(hub.identityPendingUntilEpochMs || 0)
      const key = JSON.stringify([hub.name, hub.node, hub.available, hub.stale, hub.controlsAvailable, hub.controls, canModify,
        hub.txState, hub.txLabel, pending, hub.asrplusVersion, hub.settingsState, hub.settingsBackup, controllerVersion, hubUserConnections(hub, hubs), currentSort(hub.id),
        hub.connections, hub.pendingConnections, hub.bridgeCards, (hub.bridges || []).map(b => b.node),
        hub.connections.map(c => digitalRowTransmitting(hub, c)), hub.connections.map(c => linkRowTransmitting(hub, c))])
      const previous = hubRenderCache.get(hub.id)
      if (previous?.key === key) {
        next.set(hub.id, previous)
        return previous.node
      }
      const fresh = renderHub(hub, hubs)
      // Keep per-hub sorting and scroll containers mounted while data changes.
      const node = previous?.node || fresh
      if (previous) {
        const heading = node.querySelector('.node-heading')
        const freshHeading = fresh.querySelector('.node-heading')
        // Keep the mobile sort picker mounted and focused during telemetry.
        for(const selector of ['h2','.tx-status','.connection-count']){
          if(!heading.querySelector(selector)||!freshHeading.querySelector(selector))continue
          const oldPart=heading.querySelector(selector),newPart=freshHeading.querySelector(selector)
          if(oldPart.outerHTML!==newPart.outerHTML)oldPart.replaceWith(newPart)
        }
        const select = node.querySelector('.mobile-sort select')
        const selected = fresh.querySelector('.mobile-sort select').value
        if (select.value !== selected) select.value = selected
        const oldPending = node.querySelector('.pending-connections')
        const newPending = fresh.querySelector('.pending-connections')
        if (oldPending && newPending) {
          if (oldPending.outerHTML !== newPending.outerHTML) oldPending.replaceWith(newPending)
        } else if (oldPending) oldPending.remove()
        else if (newPending) node.insertBefore(newPending, node.querySelector('.table-shell'))
        const oldBridges=node.querySelector('.bridge-grid'),newBridges=fresh.querySelector('.bridge-grid')
        if(oldBridges&&newBridges)oldBridges.replaceWith(newBridges)
        else if(oldBridges)oldBridges.remove()
        else if(newBridges)node.insertBefore(newBridges,node.querySelector('.table-shell'))
        const shell = node.querySelector('.table-shell')
        const scrollLeft = shell.scrollLeft
        reconcileConnectionTable(shell.querySelector('.connection-table'),fresh.querySelector('.connection-table'))
        shell.scrollLeft = scrollLeft
      }
      next.set(hub.id, {key, node})
      return node
    })
    reconcileChildren(hubsElement, nodes)
    hubRenderCache = next
    updateLinkButtons()
  }


  // Each node's ASRPlus version; a node behind the controller's is still waiting
  // for its ASR update, which brings ASRPlus with it.
  function versionLabel(hub) {
    const own = typeof hub.asrplusVersion === 'string' ? hub.asrplusVersion : ''
    if (!own && (!controllerVersion || !hub.available || hub.stale)) return null
    const behind = !!controllerVersion && own !== controllerVersion && hub.available && !hub.stale
    const label = element('small', `asrplus-version${behind ? ' is-behind' : ''}`,
      behind ? `ASRPlus ${own || 'older'} · update pending` : `ASRPlus ${own}`)
    label.title = behind ? `This node gets ASRPlus ${controllerVersion} with its next ASR update.` : 'ASRPlus version on this node'
    return label
  }

  // Per-node settings from the master: nothing shown while a node just runs its defaults.
  const SETTINGS_TEXT = {
    pending: ['Settings pending', 'The master has new settings for this node; it applies them the next time it is reached.'],
    failed: ['Settings failed', 'This node refused the latest settings and keeps the previous ones. See: asrplus policy show'],
    drift: ['Settings differ', 'This node is not running the settings the master issued. See: asrplus policy show'],
  }
  function settingsLabel(hub) {
    const entry = SETTINGS_TEXT[hub.settingsState]
    if (!entry || !hub.available || hub.stale) return null
    const label = element('small', `asrplus-version is-behind settings-${hub.settingsState}`, entry[0])
    label.title = entry[1]
    return label
  }

  function backupLabel(hub) {
    const backup = hub.settingsBackup && typeof hub.settingsBackup === 'object' ? hub.settingsBackup : {state: 'off'}
    const state = ['off', 'waiting', 'saved', 'failed', 'stale'].includes(backup.state) ? backup.state : 'failed'
    if (state === 'off') return null
    const text = {waiting: 'Backup waiting', saved: 'Backup current',
      failed: 'Backup failed', stale: 'Backup stale'}[state]
    const label = element('small', `backup-status is-${state}`)
    label.append(element('span', 'backup-light'), document.createTextNode(text))
    const schedule = `${String(Number(backup.scheduleHour ?? 3)).padStart(2, '0')}:00 node local time${backup.zone ? ` (${backup.zone})` : ''}`
    const latest = backup.latestLocal ? ` Latest verified: ${backup.latestLocal}.` : ''
    const checked = backup.verify && backup.verify.result ? ` Test restore check: ${backup.verify.result === 'ok' ? 'passed' : 'failed'}${backup.verify.atLocal ? ` (${backup.verify.atLocal})` : ''}.` : ''
    label.title = `${text}.${checked} Schedule: ${schedule}; retention: ${Number(backup.retention ?? 7)}; saved copies: ${Number(backup.copies ?? 0)}.${latest}`
    return label
  }

  function renderHub(hub, hubs) {
    const section = element('section', 'node-section')
    const heading = element('header', 'node-heading')
    const identityPending = hub.txState === 'pending' && Date.now() < Number(hub.identityPendingUntilEpochMs || 0)
    const txState = identityPending ? 'relay' : (hub.txState === 'pending' ? 'unknown' : (hub.txState || 'idle'))
    const status = element('span', `tx-status is-${txState}`, identityPending ? 'RELAY · Origin pending' : (hub.txState === 'pending' ? 'RELAY · Origin unconfirmed' : (hub.txLabel || 'Idle')))
    status.title=status.textContent
    const displayName=hub.name
    const count = hubUserConnections(hub, hubs)
    const title = element('h2', '', `${displayName} · Node ${hub.node}`)
    const version = versionLabel(hub)
    if (version) title.append(' ', version)
    const settings = settingsLabel(hub)
    if (settings) title.append(' ', settings)
    const backup = backupLabel(hub)
    if (backup) title.append(' ', backup)
    heading.append(title, status,
      element('span', 'connection-count', `${count} ${count === 1 ? 'connection' : 'connections'}`))
    section.append(heading)
    const pending = hub.available && !hub.stale && Array.isArray(hub.pendingConnections) ? hub.pendingConnections : []
    if (pending.length) {
      const notice = element('div', 'pending-connections')
      notice.setAttribute('role', 'status')
      notice.append(element('strong', '', 'Not established: '))
      pending.forEach((connection, index) => {
        if (index) notice.append(document.createTextNode(' · '))
        const state = connection.state === 'stale' ? 'Stale / timed out' :
          connection.state === 'connecting' ? 'Connecting' : 'Unknown'
        notice.append(element('span', `pending-connection is-${connection.state || 'unknown'}`,
          `${connection.node}${connection.label ? ` — ${connection.label}` : ''}: ${state}${connection.elapsed ? ` (${connection.elapsed})` : ''}`))
      })
      section.append(notice)
    }
    const visibleBridgeCards=(hub.bridgeCards||[]).filter(card=>card.cardType==='standard'||card.selected)
    if(visibleBridgeCards.length) {
      const grid=element('div','bridge-grid')
      for(const card of visibleBridgeCards) {
        const box=element('article',`bridge-card is-${card.status||'unknown'}`)
        const head=element('div','bridge-card-heading')
        head.append(element('strong','',card.title),element('span','bridge-card-state',card.bridgeState||card.status||'Unknown'))
        box.append(head,element('div','bridge-card-destination',card.destination||'Disconnected'))
        const key=bridgeTargetKey(hub,card.id),busy=bridgeRequests.has(key)||bridgeObservations.has(key)
        const netModes=(hub.bridgeCards||[]).filter(item=>item.cardType!=='standard').map(item=>({key:item.netKey||item.mode,label:item.netLabel||item.mode.toUpperCase()}))
        if(card.cardType!=='standard'&&card.linkControl&&hubAllows(hub,'bridgeControl')) {
          const controls=element('div','bridge-card-controls')
          if(netModes.length>1){const mode=element('select');mode.setAttribute('aria-label',`${card.title} mode`);for(const item of netModes){const option=element('option','',item.label);option.value=item.key;mode.append(option)}mode.value=card.activeKey||card.activeMode;mode.disabled=busy||!commandAvailable(hub);mode.addEventListener('change',()=>void bridgeControl(hub,card,'mode',mode.value));controls.append(mode)}
          const destination=card.destinations?.length?element('select'):element('input')
          destination.setAttribute('aria-label',`${card.title} destination`)
          if(destination.tagName==='SELECT'){destination.append(element('option','','Destination'));destination.options[0].value='';for(const item of card.destinations){const option=element('option','',item.label);option.value=item.value;destination.append(option)}}else{destination.maxLength=80;destination.value=card.destination||''}
          const connect=element('button','','Connect');connect.type='button';connect.disabled=busy||!commandAvailable(hub);connect.addEventListener('click',()=>{const value=destination.value.trim();const shown=destination.tagName==='SELECT'?destination.selectedOptions[0]?.textContent||'':'';if(value)void bridgeControl(hub,card,'connect',value,{matches:shown?[shown,shown.replace(/\s+\(\d{5}\)$/,'')]:[]})})
          const disconnect=element('button','','Disconnect');disconnect.type='button';disconnect.disabled=busy||!commandAvailable(hub);disconnect.addEventListener('click',()=>void bridgeControl(hub,card,'disconnect'))
          controls.append(destination,connect,disconnect);box.append(controls)
        }
        if((card.clients||[]).length){const clients=element('div','bridge-card-clients');for(const client of card.clients){const row=element('div','bridge-client-row');row.append(element('span','',client.identity));if(card.kickControl&&hubAllows(hub,'bridgeControl')){const zello=card.mode==='zello';const kick=element('button','','Kick');kick.type='button';kick.title=zello?'Kick this Zello talker from this bridge; silences their audio here and does not remove or ban them in Zello':card.mode==='dmr'?'Mute this station on this bridge for one minute; for TGIF it also disconnects the station':'Disconnect this station and refuse it for one minute';kick.disabled=busy||!commandAvailable(hub)||(zello&&!/^[A-Z0-9 @._#/+:-]{1,48}$/.test(String(client.identity||'').toUpperCase()));kick.addEventListener('click',()=>void bridgeControl(hub,card,'kick',client.identity,{clientId:client.clientId||''}));row.append(kick)}clients.append(row)}box.append(clients)}
        if(busy)box.append(element('div','bridge-card-pending','Pending confirmation…'))
        grid.append(box)
      }
      section.append(grid)
    }
    const shell = element('div', 'table-shell')
    const table = element('table', 'connection-table')
    const tableHead = element('thead')
    const headerRow = element('tr')
    const sort = currentSort(hub.id)
    const sortBar = element('label', 'mobile-sort')
    const sortCaption=element('span','','Sort ▾')
    sortCaption.setAttribute('aria-hidden','true')
    sortBar.append(sortCaption)
    const sortSelect = element('select')
    sortSelect.setAttribute('aria-label', `Sort connections for ${displayName}`)
    sortSelect.title='Sort connections'
    for (const { value, label } of sortOptions) {
      const option = element('option', '', label)
      option.value = value
      sortSelect.append(option)
    }
    sortSelect.value = `${sort.key}:${sort.direction}`
    sortSelect.addEventListener('change', () => {
      const [key, direction] = sortSelect.value.split(':')
      setHubSort(hub.id, key, direction)
    })
    sortBar.append(sortSelect)
    heading.append(sortBar)
    columns.forEach(([key, label]) => {
      const cell = element('th')
      cell.scope = 'col'
      if (key === 'actions') cell.textContent = label
      else {
        cell.setAttribute('aria-sort',sort.key===key ? (sort.direction==='asc'?'ascending':'descending') : 'none')
        const button = element('button', sort.key === key ? 'is-active' : '', `${label}${sort.key === key ? (sort.direction === 'asc' ? ' ▲' : ' ▼') : ' ↕'}`)
        button.type = 'button'
        button.addEventListener('click', () => {
          setHubSort(hub.id, key, sort.key === key && sort.direction === 'asc' ? 'desc' : 'asc')
        })
        cell.append(button)
        if (['node', 'label', 'received'].includes(key)) {
          cell.append(element('span', 'mobile-field', key === 'received' ? 'Times' : label))
        }
      }
      headerRow.append(cell)
    })
    tableHead.append(headerRow); table.append(tableHead)
    const body = element('tbody')
    if (!hub.connections.length) {
      const row = element('tr', 'empty-row')
      const cell = element('td', '', hub.available ? 'No connections reported.' : 'Connection data unavailable.')
      cell.colSpan = 7; row.append(cell); body.append(row)
    } else {
      sortedConnections(hub).forEach((connection) => {
        const row = element('tr', digitalRowTransmitting(hub, connection) ? 'is-keyed digital-source-keyed' : linkRowTransmitting(hub, connection) ? 'is-keyed link-source-keyed' : '')
        row.dataset.node=String(connection.node)
        rowTargets.set(row,{hub,connection})
        ;[connection.node, connection.label || 'Unknown node', connection.received || 'Never', connection.direction || '—', connection.connected || '—', connection.mode || '—'].forEach((value, index) => {
          const cell = element('td')
          if (index === 0 && canModify && isMapEligible(hub, connection)) {
            const selectNode = element('button','command-node-select',value)
            selectNode.type='button';selectNode.title='Select this hub and node in Command Center'
            selectNode.addEventListener('click', event => {
              const target=liveRowTarget(event.currentTarget)
              if (commandPending || !target) return
              commandHub.value=target.hub.id;commandNode.value=String(target.connection.node)
              updateCommandMessages();updateCommandControls()
              if (!commandNode.disabled) commandNode.focus({preventScroll:true})
            })
            cell.append(selectNode)
          } else if ((index === 0 || index === 1) && isMapEligible(hub, connection)) {
            const link = element('a', 'node-map-link', value)
            link.href = '#network-map-dialog'
            link.title = 'View AllStarLink bubble network map'
            link.addEventListener('click', event => { event.preventDefault(); const target=liveRowTarget(event.currentTarget); if(target)void openNetworkMap(target.connection.node,target.hub) })
            cell.append(link)
          } else cell.textContent = value
          if (index === 0) {
            cell.append(element('span', 'mobile-field mobile-meta', connection.mode || '—'),
              element('span', 'mobile-field mobile-meta', connection.direction || '—'))
          } else if (index === 2) {
            cell.prepend(element('span', 'mobile-field mobile-time-label', 'Received'))
            cell.append(element('span', 'mobile-field mobile-time-label', 'Connected'),
              element('span', 'mobile-field', connection.connected || '—'))
          }
          row.append(cell)
        })
        const actions = element('td')
        const disconnect = element('button', 'disconnect', 'Disconnect')
        disconnect.type = 'button'
        disconnect.dataset.linkNode = String(connection.node)
        disconnect.disabled = !commandAvailable(hub) || !hubAllows(hub, rowAction(hub, connection))
        disconnect.addEventListener('click', event => {
          const target = liveRowTarget(event.currentTarget)
          if (!target) return
          if (isCallsignClient(target.connection)) {
            if (window.confirm('Drop web client '+target.connection.node+' from this hub?')) {
              void control(target.hub, 'drop-client', String(target.connection.node))
            }
          } else {
            void control(target.hub, 'disconnect', String(target.connection.node))
          }
        })
        actions.append(disconnect)
        row.append(actions)
        body.append(row)
      })
    }
    table.append(body); shell.append(table); section.append(shell)
    return section
  }

  // Show the hub name a talker was heard on, as reported; never guess it.
  function talkerHubDisplay(value) {
    return String(value || '').trim()
  }

  let talkerRenderKey = null
  function renderTalkers(sourceTalkers, unavailable = false) {
    const source = Array.isArray(sourceTalkers) ? sourceTalkers : []
    const current = source.find((talker) => talker.current) || null
    // Keep observed relay activity visible without attributing an unverified station.
    const pendingCurrent = Number(current?.identityPendingUntilEpochMs || 0)
    let visibleCurrent = current
    if (pendingCurrent) {
      visibleCurrent = Date.now() < pendingCurrent
        ? {
            ...current,
            node: '',
            displayNode: '',
            callsign: '',
            heardOn: '',
            source: 'Relay',
            description: 'Origin pending',
            location: '',
          }
        : null
    }
    const talkers = [visibleCurrent, ...source.filter((talker) => !talker.current).slice(0, 5)]
    const key = JSON.stringify([unavailable, talkers.map(t => t && [t.current, t.callsign, t.source, t.node, t.displayNode, t.heardOn, t.hubId,
      t.description, t.location, t.eventEpoch, t.duration, t.startedEpoch]),
      visibleCurrent?.startedEpoch ? Math.floor(Date.now() / 1000) : null])
    if (key === talkerRenderKey) return
    const cards = Array.from({ length: 6 }, (_, index) => {
      const talker = talkers[index]
      const card = element('article', `talker-card${index === 0 && talker ? ' is-current' : ''}${talker ? '' : ' is-empty'}`)
      let lastHeard = '--:--'
      if (talker?.eventEpoch) lastHeard = new Date(talker.eventEpoch * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })
      const protocol = String(talker?.source || 'AllStar')
      const bridge = /^(dmr|ysf|p25|m17|nxdn|beacon)$/i.test(protocol)
      const controllerHub = currentHubs.find(h => h.controller === true)
      const origin = controllerHub && talker?.hubId === controllerHub.id ? '' : talkerHubDisplay(talker?.heardOn)
      const via = !bridge && origin ? ` · via ${origin}` : ''
      const sourceText = talker ? (bridge ? (/^beacon$/i.test(protocol) ? 'Beacon' : protocol.toUpperCase()) : `${protocol}${talker.node ? ` · ${talker.displayNode || talker.node}` : ''}${via}`) : (index === 0 ? (unavailable ? 'Talker status unavailable' : 'No one talking') : 'No recent talker')
      const sourceLine = element('div', 'talker-source', sourceText)
      sourceLine.title = sourceText
      card.append(
        element('div', 'talker-title', index === 0 ? 'Current Talker' : `Last Talker ${index} · ${lastHeard}`),
        element('div', 'talker-callsign', talker?.callsign || '\u00a0'),
        sourceLine,
        element('div', 'talker-description', bridge || /^echolink$/i.test(protocol) && /^echolink\s+\d+$/i.test(String(talker?.description || '').trim()) ? '\u00a0' : (talker?.description || '\u00a0')),
        element('div', 'talker-location', talker?.location || '\u00a0'),
      )
      let talkerDuration = talker?.duration || '—'
      if (talker?.current && talker.startedEpoch) {
        const seconds = Math.max(0, Math.floor(Date.now() / 1000) - Number(talker.startedEpoch))
        talkerDuration = `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`
      }
      const durationRow = element('div', 'talker-duration')
      durationRow.append(element('span', '', 'Duration'), element('strong', '', talkerDuration))
      card.append(durationRow)
      return card
    })
    talkerCardsElement.replaceChildren(...cards)
    talkerRenderKey = key
  }
  // shell.js applies and saves the theme; the open map redraws in its colors.
  document.addEventListener('asrplus-theme', () => {
    if (mapDialog.open && graphHub) void renderCustomGraph(String(mapTitle.textContent.split(' · ').pop()), graphHub)
  })

  function saveModuleOrder() {
    const order = [...moduleRoot.querySelectorAll('[data-module]')].map((module) => module.dataset.module)
    try { localStorage.setItem('asrplus.moduleOrder', JSON.stringify(order)) } catch {}
  }

  function initializeModuleOrder() {
    const modules = [...moduleRoot.querySelectorAll('[data-module]')]
    try {
      const saved = JSON.parse(localStorage.getItem('asrplus.moduleOrder') || '[]')
      saved.forEach((id) => { const module = modules.find((item) => item.dataset.module === id); if (module) moduleRoot.append(module) })
      modules.filter((module) => !saved.includes(module.dataset.module)).forEach((module) => moduleRoot.append(module))
    } catch {}
    // Keep the original layout stable until release. Native HTML drag images
    // can exceed the viewport for long modules and prevent reliable scrolling.
    let drag = null
    let frame = 0
    let preview = null
    function clearTarget() {
      if (drag.target) drag.target.classList.remove('module-drop-before', 'module-drop-after')
      drag.target = null
    }
    function updateTarget() {
      clearTarget()
      const source = drag.module.getBoundingClientRect()
      const y = drag.y
      if (y >= source.top && y <= source.bottom) return
      const visible = [...moduleRoot.querySelectorAll('[data-module]')].filter(
        (module) => module !== drag.module && module.getClientRects().length
      )
      if (!visible.length) return
      const next = visible.find((module) => {
        const rect = module.getBoundingClientRect()
        return y < rect.top + rect.height / 2
      })
      drag.target = next || visible[visible.length - 1]
      drag.before = Boolean(next)
      drag.target.classList.add(drag.before ? 'module-drop-before' : 'module-drop-after')
    }
    function tick() {
      if (!drag?.active) return
      const header = document.querySelector('.topbar')
      const headerRect = header?.getBoundingClientRect()
      const top = headerRect && headerRect.top <= 0 && headerRect.bottom > 0
        ? Math.min(headerRect.bottom, window.innerHeight / 2) : 0
      const edge = Math.min(72, (window.innerHeight - top) / 4)
      const up = Math.max(0, Math.min(1, (top + edge - drag.y) / edge))
      const down = Math.max(0, Math.min(1, (drag.y - window.innerHeight + edge) / edge))
      if (up || down) window.scrollBy({top: Math.round((down - up) * 24), behavior: 'instant'})
      updateTarget()
      if (preview) {
        preview.style.left = Math.max(4, Math.min(window.innerWidth - preview.offsetWidth - 4, drag.clientX + 14)) + 'px'
        preview.style.top = Math.max(4, Math.min(window.innerHeight - preview.offsetHeight - 4, drag.y + 14)) + 'px'
      }
      frame = window.requestAnimationFrame(tick)
    }
    function finish(commit) {
      if (!drag) return
      const {module, handle, pointerId, active} = drag
      if (active && commit) updateTarget()
      const {target, before} = drag
      clearTarget()
      drag = null
      window.cancelAnimationFrame(frame)
      module.classList.remove('is-dragging')
      preview?.remove()
      preview = null
      if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId)
      if (active && commit && target) {
        moduleRoot.insertBefore(module, before ? target : target.nextSibling)
        saveModuleOrder()
      }
    }
    // Observe release at document capture phase, even outside the original
    // handle. A mouse move with no pressed primary button recovers a missed
    // release; it must never activate a new drag or move to the hover location.
    function move(event) {
      if (!drag || drag.pointerId !== event.pointerId) return
      if (drag.pointerType === 'mouse' && !(event.buttons & 1)) {
        finish(true)
        return
      }
      drag.clientX = event.clientX
      drag.y = event.clientY
      if (!drag.active && Math.hypot(event.clientX - drag.x, drag.y - drag.startY) >= 5) {
        drag.active = true
        drag.module.classList.add('is-dragging')
        preview = document.createElement('div')
        preview.className = 'module-drag-preview'
        preview.textContent = drag.module.getAttribute('aria-label') || drag.module.dataset.module
        preview.setAttribute('aria-hidden', 'true')
        document.body.append(preview)
        tick()
      }
      if (drag.active) event.preventDefault()
    }
    function release(event) {
      if (!drag || drag.pointerId !== event.pointerId || event.button !== 0) return
      drag.y = event.clientY
      finish(true)
    }
    document.addEventListener('pointermove', move, {capture: true, passive: false})
    document.addEventListener('pointerup', release, true)
    document.addEventListener('mouseup', (event) => {
      if (drag?.pointerType === 'mouse' && event.button === 0) {
        drag.y = event.clientY
        finish(true)
      }
    }, true)
    document.addEventListener('pointercancel', (event) => {
      if (drag?.pointerId === event.pointerId) finish(false)
    }, true)
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) finish(false)
    })
    modules.forEach((module) => {
      const handle = module.querySelector('.module-handle')
      handle.addEventListener('pointerdown', (event) => {
        if (!event.isPrimary || event.button !== 0 || !(event.buttons & 1)) return
        if (drag) finish(false)
        drag = {module, handle, pointerId: event.pointerId, pointerType: event.pointerType,
          x: event.clientX, clientX: event.clientX, startY: event.clientY,
          y: event.clientY, active: false, target: null}
        // Document listeners remain effective if capture is not available.
        try { handle.setPointerCapture(event.pointerId) } catch {}
      })
      handle.addEventListener('lostpointercapture', (event) => {
        if (drag?.pointerId === event.pointerId) finish(false)
      })
      handle.addEventListener('dragstart', (event) => event.preventDefault())
    })
    document.addEventListener('keydown', (event) => {
      if (drag && event.key === 'Escape') { event.preventDefault(); finish(false) }
    })
    window.addEventListener('blur', () => finish(false))
  }

  // ASR favicon semantics, scoped to this node's own hub (the controller)
  // rather than mixing keyed connections from every hub.
  function asrFaviconState(hubs) {
    const local = hubs.find((hub) => hub.controller === true)
    if (!local || local.stale) return 'idle'
    const keyed = (local.connections || []).filter((connection) => connection.keyed)
    const ptt = keyed.some((connection) => connection.direction === 'OUT')
    const cos = keyed.some((connection) => connection.direction !== 'OUT')
    return ptt && cos ? 'both' : ptt ? 'ptt' : cos ? 'cos' : 'idle'
  }

  let faviconRevision = 0
  let faviconState = null
  function setFavicon(hubs) {
    const favicon = document.querySelector('link[rel~="icon"]')
    if (!favicon) return
    const normal = favicon.dataset.normalHref || favicon.href
    favicon.dataset.normalHref = normal
    const state = asrFaviconState(hubs)
    if (state === faviconState) return
    faviconState = state
    const revision = ++faviconRevision
    if (state === 'idle') { favicon.href = normal; return }
    const colors = {
      ptt: { ring: '#ff2b2b', shadow: '#ff0000', gradient: ['rgba(255, 45, 45, 0.72)', 'rgba(255, 0, 0, 0.5)'] },
      cos: { ring: '#31e86d', shadow: '#00d64a', gradient: ['rgba(49, 232, 109, 0.68)', 'rgba(0, 214, 74, 0.46)'] },
      both: { ring: '#ffd447', shadow: '#ffb000', gradient: ['rgba(255, 212, 71, 0.72)', 'rgba(255, 176, 0, 0.48)'] },
    }[state]
    const image = new Image()
    image.onload = () => {
      if (revision !== faviconRevision) return
      const canvas = document.createElement('canvas'); canvas.width = 64; canvas.height = 64
      const context = canvas.getContext('2d'); if (!context) { faviconState = null; return }
      const gradient = context.createRadialGradient(32, 32, 11, 32, 32, 32)
      gradient.addColorStop(0, colors.gradient[0]); gradient.addColorStop(0.58, colors.gradient[1]); gradient.addColorStop(1, 'rgba(255, 0, 0, 0)')
      context.fillStyle = gradient; context.fillRect(0, 0, 64, 64)
      context.beginPath(); context.arc(32, 32, 27, 0, Math.PI * 2)
      context.strokeStyle = colors.ring; context.lineWidth = 5
      context.shadowColor = colors.shadow; context.shadowBlur = 12; context.stroke()
      context.shadowBlur = 0; context.drawImage(image, 2, 1, 60, 62)
      favicon.href = canvas.toDataURL('image/png')
    }
    image.onerror = () => { if (revision === faviconRevision) faviconState = null }
    image.src = normal
  }

  // Signed out, or ASRPlus not set up: say so plainly and stop polling.
  let stopped = false
  function stopWithNotice(text) {
    stopped = true
    statusUsable = false
    summaryElement.classList.add('status-unavailable')
    summaryElement.textContent = 'ASRPlus is not available'
    errorElement.textContent = text
    updateCommandControls()
    updateLinkButtons()
  }
  async function refresh() {
    if (refreshInFlight || stopped) return
    refreshInFlight = true
    const abort = new AbortController()
    const timeout = window.setTimeout(() => abort.abort(), 4000)
    try {
      const headers = statusRevision ? {'X-ASRPlus-Known-Revision': statusRevision} : {}
      const response = await fetch('api.php', { credentials: 'same-origin', cache: 'no-store', headers, signal: abort.signal })
      if (response.status === 403) {
        cachedStatus = null; statusRevision = ''
        const denied = await response.json().catch(() => ({}))
        stopWithNotice(denied?.error || 'Sign in to ASR with an administrator account to use ASRPlus.')
        return
      }
      const unchanged = response.status === 204
      const payload = unchanged ? cachedStatus : await response.json()
      if (payload && payload.ok === false && typeof payload.setup === 'string') { stopWithNotice(payload.error || 'ASRPlus is not set up on this node.'); return }
      if (!response.ok || !payload || payload.ok === false) throw new Error(payload?.error || 'Status unavailable.')
      const generation = Number(payload.generatedEpoch || 0) * 1000
      if (generation && generation < lastRenderedGeneration) throw new Error('Status timestamp moved backwards.')
      const generationChanged = generation !== lastRenderedGeneration || summaryElement.classList.contains('status-unavailable')
      currentHubs = payload.hubs
      controllerVersion = typeof payload.asrplusVersion === 'string' ? payload.asrplusVersion : ''
      statusUsable = true
      summaryElement.classList.remove('status-unavailable')
      syncCommandHubs()
      updateBridgeObservations()
      updateLinkObservations()
      updateCommandControls()
      renderHubs(payload.hubs)
      renderTalkers(payload.talkers, payload.hubs.some(h => h.stale || h.talkerDataAvailable === false))
      setFavicon(payload.hubs)
      if (generationChanged) {
        const connected = payload.hubs.reduce((sum, hub) => sum + hubUserConnections(hub, payload.hubs), 0)
        summaryElement.title = 'Counts connections on every hub. Links between your own hubs are not counted. Counts sessions, not unique operators.'
        summaryElement.replaceChildren(
          element('span', 'summary-availability', `● ${payload.hubs.filter(h => h.available && !h.stale).length} of ${payload.hubs.length} Hubs Online`),
          element('span', 'summary-divider', ' · '),
          element('span', 'summary-connections', `${connected} ${connected === 1 ? 'Connection' : 'Connections'}`)
        )
      }
      updatedElement.textContent = `Updated ${new Date(payload.generatedEpoch * 1000).toLocaleTimeString()}`
      lastRenderedGeneration = Math.max(lastRenderedGeneration, generation)
      if (!unchanged) {
        cachedStatus = payload
        statusRevision = response.headers.get('X-ASRPlus-Revision') || ''
      }
      errorElement.textContent = ''
    } catch (error) {
      cachedStatus = null
      statusRevision = ''
      statusUsable = false
      clearExpiredLinkRows()
      clearExpiredDigitalRows()
      lastRenderedGeneration = 0
      currentHubs = currentHubs.map(h => ({...h, available:false, stale:true,
        txState:'unknown', txLabel:'Unavailable', currentTalker:'', relayOrigin:null, relayUpstream:null,
        connections:(h.connections || []).map(c => ({...c,keyed:false}))}))
      renderTalkers([], true)
      renderHubs(currentHubs)
      setFavicon(currentHubs)
      summaryElement.classList.add('status-unavailable')
      summaryElement.textContent = 'Network status unavailable'
      updateLinkObservations()
      updateCommandControls()
      updateLinkButtons()
      hubsElement.querySelectorAll('.disconnect').forEach(button => {button.disabled=true})
      for (const entry of hubRenderCache.values()) entry.key = null
      errorElement.textContent = error instanceof Error ? error.message : 'Status unavailable.'
    } finally { window.clearTimeout(timeout); refreshInFlight = false; scheduleHiddenPoll() }
  }
  initializeModuleOrder()
  // Keep foreground responsiveness. Background tabs still monitor the
  // favicon, but do not quadruple the request rate.
  let lastStatusPoll = -Infinity
  // Hidden tabs throttle repeating timers; a timer set after each fetch
  // keeps the favicon live about once a second.
  let hiddenPollTimer = 0
  function scheduleHiddenPoll() {
    if (stopped || !document.hidden || hiddenPollTimer) return
    hiddenPollTimer = window.setTimeout(() => { hiddenPollTimer = 0; pollStatus(true) }, 1000)
  }
  function pollStatus(force = false) {
    const now = performance.now()
    if (stopped || refreshInFlight || (!force && now - lastStatusPoll < (document.hidden ? 1000 : 240))) return
    lastStatusPoll = now
    void refresh()
  }
  pollStatus(true)
  window.setInterval(()=>{clearExpiredLinkRows();clearExpiredDigitalRows();pollStatus()},250)
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) pollStatus(true)
  })
  applyStickyHeader()
})()
