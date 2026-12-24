#!/usr/bin/env node
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
const assert = (v,m) => { if (!v) throw new Error(m) }
const delay = ms => new Promise(r => setTimeout(r,ms))
const listener = createServer()
await new Promise((resolve,reject) => {listener.once('error',reject);listener.listen(0,'127.0.0.1',resolve)})
const port = listener.address().port
await new Promise(resolve => listener.close(resolve))
const url = `http://127.0.0.1:${port}/asr/`
const vite = spawn('./node_modules/.bin/vite',['--host','127.0.0.1','--port',String(port),'--strictPort'],{env:{...process.env,ASR_MOCK:'1'},stdio:'ignore'})
let browser
try {
  let ready=false
  for(let i=0;i<120;i++){try{if((await fetch(url,{signal:AbortSignal.timeout(2000)})).ok){ready=true;break}}catch{} await delay(100)}
  assert(ready,'Vite unavailable')
  browser=await chromium.launch({headless:true,...(process.env.CHROME_BIN?{executablePath:process.env.CHROME_BIN}:{})})
  const page=await browser.newPage()
  const cdp=await page.context().newCDPSession(page)
  const evaluate=expression=>page.evaluate(expression)
  for (const [name,width,height] of [['galaxy-s25',360,780],['galaxy-s25-landscape',780,360],['portrait',390,844],['landscape',844,390],['narrow',360,740],['narrow-boundary',361,740],['narrow-middle',375,812],['narrow-upper',388,844],['compact-boundary',389,844],['tablet-portrait',768,1024],['tablet-landscape',1024,768],['desktop-boundary',1200,900],['desktop',1440,900],['desktop-wide',1920,1080],['desktop-ultrawide',2560,1440]]) {
    await cdp.send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:width<1000})
    await page.goto(url,{waitUntil:'domcontentloaded',timeout:20000})
    let loaded=false
    for (let i=0;i<100;i++) { await delay(100); try { if (await evaluate("document.readyState === 'complete' && document.body.innerText.includes('Command Center')")) { loaded=true; break } } catch {} }
    assert(loaded, name + ': dashboard failed to load')
    await evaluate(`(() => {
      const button=[...document.querySelectorAll('button')].find(e=>e.textContent.includes('Connected Clients'));
      if (button && !document.querySelector('.allscan-bridge-detail-box')) button.click();
    })()`)
    await delay(50)
    const result=await evaluate(`(() => {
      const viewport=document.documentElement.clientWidth;
      const visible=[...document.querySelectorAll('button')].filter(e=>{const r=e.getBoundingClientRect();const s=getComputedStyle(e);return r.width>0&&r.height>0&&s.visibility!=='hidden'&&s.display!=='none'});
      const clientLists=[...document.querySelectorAll('.allscan-bridge-detail-box')].map(e=>getComputedStyle(e).overflowY);
      return {viewport,scrollWidth:document.documentElement.scrollWidth,buttons:visible.length,clientLists,clipped:visible.filter(e=>{const r=e.getBoundingClientRect();return r.left < -2 || r.right > viewport+2}).slice(0,8).map(e=>e.textContent.trim().slice(0,60))};
    })()`)
    if (width >= 361 && width <= 388 && height > width) {
      const manage = await page.locator('.allscan-connection-secondary-toolbar .allscan-kicks-bans-button').evaluate(button => {
        const rect=button.getBoundingClientRect();
        const row=button.closest('.allscan-connection-secondary-toolbar').getBoundingClientRect();
        const action=button.closest('.allscan-connection-controls').querySelector('.allscan-connection-command-bar').getBoundingClientRect();
        return {height:rect.height, width:rect.width, contained:rect.left>=row.left-1&&rect.right<=row.right+1, separateRow:rect.top>=action.bottom};
      });
      assert(manage.contained&&manage.separateRow&&manage.height>=25,name+': #329 management action overflow or lost touch target '+JSON.stringify(manage));
    }
    assert(result.buttons>0,name+': no visible controls')
    assert(result.scrollWidth<=result.viewport+2,name+': horizontal page overflow '+JSON.stringify(result))
    assert(result.clipped.length===0,name+': clipped controls '+JSON.stringify(result.clipped))
    assert(result.clientLists.every(value=>value!=='auto'&&value!=='scroll'),name+': bridge client list gained an internal scrollbar '+JSON.stringify(result.clientLists))

    assert(await evaluate("(() => { const button=document.querySelector('.allscan-menu-button'); button?.click(); return Boolean(button) })()"),name+': menu button missing')
    await delay(100)
    const menu = await evaluate(`(() => {
      const button=document.querySelector('.allscan-menu-button');
      const panel=document.querySelector('.allscan-menu-panel');
      if(!button||!panel) return {ok:false,reason:'missing'};
      const rect=panel.getBoundingClientRect();
      const visible=panel.getClientRects().length>0&&getComputedStyle(panel).visibility!=='hidden';
      const items=[...panel.querySelectorAll('a,button')].filter(item=>item.getClientRects().length>0).length;
      return {ok:visible&&items>0&&rect.left>=-2&&rect.right<=innerWidth+2&&rect.top>=-2&&rect.bottom<=innerHeight+2,rect:{left:rect.left,right:rect.right,top:rect.top,bottom:rect.bottom},items};
    })()`)
    assert(menu.ok,name+': menu missing, empty, or clipped '+JSON.stringify(menu))

    const dedicatedNetRows = await evaluate(`(() => {
      const existing=document.querySelector('.allscan-bridge-grid');
      if(!existing) return {ok:false,reason:'missing grid'};
      const widthForDesktop=()=>matchMedia('(min-width:1200px)').matches;
      const grid=document.createElement('div');
      grid.className='allscan-bridge-grid';
      existing.parentElement.append(grid);
      try {
        for(let count=0;count<=6;count++) {
          for(let slot=0;slot<=count;slot++) {
            grid.replaceChildren();
            const standards=Array.from({length:count},(_,i)=>{
              const el=document.createElement('article');el.className='allscan-bridge-card';
              el.textContent='Standard '+i;return el;
            });
            const net=document.createElement('article');
            net.className='allscan-bridge-card allscan-net-bridge-card';
            net.textContent='Net Bridge';
            const cards=[...standards];cards.splice(slot,0,net);grid.append(...cards);
            const r=net.getBoundingClientRect(),g=grid.getBoundingClientRect();
            const shared=standards.some(card=>{const c=card.getBoundingClientRect();return c.top<r.bottom-1&&c.bottom>r.top+1});
            const centered=Math.abs((r.left+r.right-g.left-g.right)/2)<=2;
            const contained=r.left>=g.left-1&&r.right<=g.right+1;
            if(widthForDesktop()) {
              const rows=[];
              for(const card of standards) {
                const c=card.getBoundingClientRect();
                let row=rows.find(x=>Math.abs(x.top-c.top)<=1);
                if(!row){row={top:c.top,left:c.left,right:c.right};rows.push(row)}
                else {row.left=Math.min(row.left,c.left);row.right=Math.max(row.right,c.right)}
              }
              if(rows.some(row=>Math.abs((row.left+row.right-g.left-g.right)/2)>2))
                return {ok:false,count,slot,reason:'uncentered Standard row'};
            }
            const equalWidth=standards.every(card=>Math.abs(card.getBoundingClientRect().width-r.width)<=2) && (!widthForDesktop() || Math.abs(r.width-226)<=1);
            if(shared||!centered||!contained||!equalWidth)
              return {ok:false,count,slot,shared,centered,contained,equalWidth,width:r.width,standardWidths:standards.map(c=>c.getBoundingClientRect().width),grid:g.width};
          }
        }
        // Render the actual control class structure rather than testing empty card boxes only.
        const base=existing.querySelector('.allscan-bridge-card:not(.allscan-net-bridge-card)');
        const standard=document.createElement('article');
        standard.className='allscan-bridge-card';
        standard.innerHTML=base.querySelector('.allscan-bridge-head').outerHTML+
          '<div class="allscan-bridge-row allscan-bridge-status-row allscan-standard-link-row"><span>Node 1005</span><i class="allscan-standard-link-dot"></i><b data-link-state="linked">Linked</b><button class="allscan-action-button">Disconnect</button></div>'+
          '<div class="allscan-bridge-body"><div class="allscan-bridge-row allscan-bridge-status-row"><span>Talking</span><b>–</b></div><div class="allscan-bridge-row allscan-bridge-status-row"><span>Last Talker</span><b>–</b></div></div>'+
          '<div class="allscan-bridge-detail-wrap"><button class="allscan-bridge-detail-title allscan-bridge-detail-toggle"><span>Connected Clients</span><b>0</b></button></div>'+
          '<div class="allscan-bridge-detail-wrap allscan-bridge-recent"><button class="allscan-bridge-detail-title allscan-bridge-detail-toggle"><span>Recent Activity</span><b>0</b></button></div>';
        const net=document.createElement('article');
        net.className='allscan-bridge-card allscan-net-bridge-card';
        for(const mode of ['dmr','ysf','p25','nxdn','m17']) {
          const m17=mode==='m17';
          const buttons='<div class="allscan-bridge-link-buttons'+(m17?' allscan-m17-link-buttons':'')+'"><button class="allscan-action-button">Connect</button><button class="allscan-action-button">Disconnect</button></div>';
          net.innerHTML=base.querySelector('.allscan-bridge-head').outerHTML+
            '<div class="allscan-bridge-body"><div class="allscan-bridge-row allscan-bridge-status-row"><span>Current Reflector</span><b>–</b></div><div class="allscan-bridge-row allscan-bridge-status-row"><span>Talking</span><b>–</b></div></div>'+
            '<div class="allscan-bridge-controls allscan-net-bridge-controls allscan-net-bridge-'+mode+'"><div class="allscan-bridge-tune allscan-net-bridge-mode-row"><label>Mode</label><select>'+['dmr','ysf','p25','nxdn','m17'].map(m=>'<option'+(m===mode?' selected':'')+'>'+m.toUpperCase()+'</option>').join('')+'</select>'+(!m17?buttons:'')+'</div>'+
            '<div class="allscan-bridge-tune allscan-net-bridge-destination-row'+(m17?' allscan-m17-net-tune':'')+'"><label>'+(m17?'Ref':mode==='ysf'?'Reflector':mode==='dmr'?'TG':'Target')+'</label><input value="'+(m17?'M17-WIL':'12345')+'">'+(m17?'<label>Mod</label><input class="allscan-m17-module-input" value="A">':'')+'</div>'+(m17?buttons:'')+'</div>';
          grid.replaceChildren(standard,net);
          const sr=standard.getBoundingClientRect(),nr=net.getBoundingClientRect();
          const fields=[...net.querySelectorAll('.allscan-net-bridge-controls :is(label,input,select)')].map(e=>e.getBoundingClientRect());
          const oneLine=fields.every(r=>Math.abs((r.top+r.bottom-fields[0].top-fields[0].bottom)/2)<=2);
          const controls=[...net.querySelectorAll('.allscan-net-bridge-controls :is(label,input,select,button)')].map(e=>e.getBoundingClientRect());
          const inside=controls.every(r=>r.left>=nr.left-1&&r.right<=nr.right+1&&r.width>0);
          // The selected mode name must fit beside the arrow, and a five-digit destination must still fit.
          const select=net.querySelector('select');
          const probe=select.cloneNode(true);
          for(const option of [...probe.options]) if(option.textContent!==mode.toUpperCase()) option.remove();
          probe.style.cssText='position:absolute;visibility:hidden;width:max-content!important';
          select.after(probe);
          const needed=probe.getBoundingClientRect().width;probe.remove();
          const modeWidth=select.getBoundingClientRect().width;
          const destination=net.querySelector('.allscan-net-bridge-destination-row input');
          const destinationFits=m17||destination.scrollWidth<=destination.clientWidth+1;
          if(modeWidth+.5<needed||!destinationFits) return {ok:false,mode,modeWidth,needed,destinationFits,destinationWidth:destination.clientWidth,width:nr.width};
          if(Math.abs(sr.height-nr.height)>2||!oneLine||!inside) return {ok:false,mode,standardHeight:sr.height,netHeight:nr.height,oneLine,inside,width:nr.width,bands:[...standard.children].map(e=>[e.className,e.getBoundingClientRect().height]),netBands:[...net.children].map(e=>[e.className,e.getBoundingClientRect().height])};
        }
        return {ok:true};
      }finally{grid.remove()}
    })()`)
    assert(dedicatedNetRows.ok,name+': #343 dedicated Net Bridge row '+JSON.stringify(dedicatedNetRows))

    if (width < 900 && name !== 'tablet-portrait') {
      const gridFixture = await evaluate(`(() => {
        const existing=document.querySelector('.allscan-bridge-grid');
        if(!existing) return {ok:false,reason:'missing grid'};
        const grid=document.createElement('div');
        grid.className='allscan-bridge-grid';
        existing.parentElement.append(grid);
        try {
          const make=(isNet=false)=>{const el=document.createElement('article');el.className='allscan-bridge-card'+(isNet?' allscan-net-bridge-card':'');el.textContent='Bridge';grid.append(el);return el};
          const cards=Array.from({length:6},()=>make());
          const tops=cards.map(x=>x.getBoundingClientRect().top);
          const pairs=[0,2,4].every(i=>Math.abs(tops[i]-tops[i+1])<=1)&&tops[2]>tops[0]+1&&tops[4]>tops[2]+1;
          cards[5].classList.add('allscan-net-bridge-card');
          const penultimate=getComputedStyle(cards[4]).gridColumn;
          const net=getComputedStyle(cards[5]).gridColumn;
          return {ok:pairs&&penultimate==='1 / -1'&&net==='1 / -1',tops,penultimate,net};
        }finally{grid.remove()}
      })()`)
      assert(gridFixture.ok,name+': six Standard Bridge cards must pair without breaking the centered trailing Net Bridge '+JSON.stringify(gridFixture))
    }
    // #354: standalone-only layouts were missing from the Net Bridge matrix.
    const standaloneLayout = width >= 1200 ? await page.evaluate(() => {
      const existing = document.querySelector('.allscan-bridge-grid');
      const grid = document.createElement('div');
      grid.className = 'allscan-bridge-grid';
      existing.parentElement.append(grid);
      const root = document.documentElement;
      const originalTheme = root.dataset.asrTheme, originalMode = root.dataset.asrMode;
      try {
        for (const [theme, mode] of [['standard','dark'],['standard','light'],['deep-ocean-animated','dark'],['matrix','dark'],['lcars-frame','dark']]) {
          root.dataset.asrTheme = theme; root.dataset.asrMode = mode;
          const expectedWidth = 226;
          for (const count of [6,5,4,3,2,1]) {
            const cards = Array.from({length:count}, () => {
              const card = existing.querySelector('.allscan-bridge-card:not(.allscan-net-bridge-card)').cloneNode(true);
              return card;
            });
            grid.replaceChildren(...cards);
            const bounds=grid.getBoundingClientRect();
            const rects=cards.map(card=>card.getBoundingClientRect());
            const rows=[];
            for (const r of rects) {
              let row=rows.find(x=>Math.abs(x.top-r.top)<=1);
              if (!row) {row={top:r.top,left:r.left,right:r.right};rows.push(row)}
              else {row.left=Math.min(row.left,r.left);row.right=Math.max(row.right,r.right)}
            }
            if (rects.some(r=>Math.abs(r.width-expectedWidth)>2||r.left<bounds.left-2||r.right>bounds.right+2) ||
                rows.some(r=>Math.abs((r.left+r.right-bounds.left-bounds.right)/2)>2))
              return {ok:false,theme,mode,count,expectedWidth,widths:rects.map(r=>r.width),rows,grid:bounds.width};
          }
        }
        return {ok:true};
      } finally {grid.remove();root.dataset.asrTheme=originalTheme;root.dataset.asrMode=originalMode}
    }) : {ok:true};
    assert(standaloneLayout.ok,name+': #354 standalone card geometry '+JSON.stringify(standaloneLayout))

    // #364: rendered geometry for both real header rows, with different count lengths.
    const aligned = await page.evaluate(() => {
      const cards=[...document.querySelectorAll('.allscan-bridge-grid > .allscan-bridge-card')];
      const card=cards.find(c=>c.querySelectorAll('.allscan-bridge-detail-toggle').length===2);
      if(!card) return {ok:false,reason:'no two-row card'};
      const fixture=card.cloneNode(true); card.parentElement.append(fixture);
      const root=document.documentElement, originalTheme=root.dataset.asrTheme, originalMode=root.dataset.asrMode;
      try {
        const [a,b]=fixture.querySelectorAll('.allscan-bridge-detail-toggle');
        for(const [theme,mode] of [['standard','dark'],['standard','light'],['deep-ocean-animated','dark'],['matrix','dark'],['lcars-frame','dark']]) {
          root.dataset.asrTheme=theme;root.dataset.asrMode=mode;
          for(const counts of [['0','100'],['12','1'],['–','…']]) {
            a.querySelector('b').textContent=counts[0]; b.querySelector('b').textContent=counts[1];
            for(const expanded of [false,true]) {
              fixture.classList.toggle('is-detail-expanded',expanded);
              b.querySelector('svg').classList.toggle('is-open',expanded);
              const x=[a,b].map(row=>['span','b','svg'].map(sel=>{const e=row.querySelector(sel),r=e.getBoundingClientRect();return {left:r.left,right:r.right,width:r.width,align:getComputedStyle(e).textAlign}}));
              if(x[0].some((r,i)=>Math.abs(r.left-x[1][i].left)>1||Math.abs(r.right-x[1][i].right)>1)||x.some(r=>r[0].align!=='right')) return {ok:false,theme,mode,counts,expanded,x};
            }
          }
        }
        return {ok:true};
      }finally{fixture.remove();root.dataset.asrTheme=originalTheme;root.dataset.asrMode=originalMode}
    });
    assert(aligned.ok,name+': #364 counter and label geometry '+JSON.stringify(aligned));

    if(width>=1440) {
      const bridgeLayout=await evaluate(`(() => {
        const grid=document.querySelector('.allscan-bridge-grid');
        if(!grid) return {ok:false,reason:'missing grid'};
        const existing=[...grid.querySelectorAll(':scope > .allscan-bridge-card')];
        if(!existing.length) return {ok:false,reason:'missing cards'};
        while(grid.querySelectorAll(':scope > .allscan-bridge-card').length<6) grid.append(existing[0].cloneNode(true));
        const cards=[...grid.querySelectorAll(':scope > .allscan-bridge-card')].slice(0,6);
        const rects=cards.map(card=>card.getBoundingClientRect());
        const widths=rects.map(rect=>rect.width);
        const tops=rects.map(rect=>rect.top);
        // #320 replaces the previous five-across desktop requirement.
        return {ok:cards.length===6&&Math.max(...widths)-Math.min(...widths)<=1&&Math.max(...tops)-Math.min(...tops)<=1&&rects.every(rect=>rect.right<=grid.getBoundingClientRect().right+1),count:cards.length,widths,tops};
      })()`)
      assert(bridgeLayout.ok,'desktop: bridge cards are not six uniform cards per row '+JSON.stringify(bridgeLayout))
    }
    console.log(name+': PASS '+result.viewport+'px, '+result.buttons+' visible controls')
  }
} finally {
  await browser?.close()
  vite.kill('SIGTERM')
  await delay(300)

}
