// Runs in the isolated world of the selected tab. No host APIs are accessible here.
function pickElement() {
  globalThis.cancelPicker?.()
  return new Promise(resolve => {
    // A transparent hit target keeps ordinary links and buttons inert while marking.
    const layer = document.createElement('div')
    layer.style.cssText = 'all:initial;display:block;position:fixed;inset:0;cursor:crosshair;touch-action:none;z-index:2147483647'
    const box = document.createElement('div')
    box.style.cssText = 'all:initial;position:fixed;pointer-events:none;outline:2px solid #3979ff;background:#3979ff22;border-radius:3px'
    const shadow = layer.attachShadow({mode:'closed'})
    const badges = document.createElement('div')
    badges.style.pointerEvents = 'none'
    shadow.append(box,badges)
    globalThis.markPins = pins => {
      badges.replaceChildren()
      const offsets = new Map()
      for (const {x,y,index} of pins) {
        const key = x+','+y
        const n = offsets.get(key) ?? 0
        offsets.set(key,n+1)
        const badge = document.createElement('span')
        badge.textContent = String(index)
        badge.style.cssText = 'position:absolute;display:grid;place-items:center;box-sizing:border-box;min-width:23px;height:23px;padding:0 4px;border:2px solid white;border-radius:14px;background:#c76b28;color:white;box-shadow:0 2px 5px #1234;font:600 12px system-ui'
        const left = x - scrollX >= 28
        badge.style.left = Math.max(0,x-(left?26:6))+'px'
        badge.style.top = Math.max(0,y-(left?8:26))+n*24+'px'
        badges.append(badge)
      }
    }
    function placePins() { badges.style.transform = 'translate('+(-scrollX)+'px,'+(-scrollY)+'px)' }
    addEventListener('scroll',placePins)
    placePins()
    document.documentElement.append(layer)
    let start = null
    const clamp = (n,max) => Math.max(0,Math.min(n,max))
    function target(event) {
      layer.style.pointerEvents = 'none'
      const el = document.elementFromPoint(event.clientX,event.clientY)
      layer.style.pointerEvents = 'auto'
      return el
    }
    function dragged(event) {
      if (!start) return null
      const x = clamp(event.clientX,innerWidth), y = clamp(event.clientY,innerHeight)
      const width = Math.abs(x-start.x), height = Math.abs(y-start.y)
      return width >= 5 && height >= 5
        ? { x:Math.min(start.x,x), y:Math.min(start.y,y), width, height }
        : null
    }
    function relative({x,y,width,height}) {
      const left = clamp(x,innerWidth), top = clamp(y,innerHeight)
      return {
        x:left/innerWidth, y:top/innerHeight,
        width:(clamp(x+width,innerWidth)-left)/innerWidth,
        height:(clamp(y+height,innerHeight)-top)/innerHeight,
      }
    }
    const privateField = 'input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role=textbox],iframe,object,embed'
    function describe(element) {
      const path = []
      for (let node = element; node && path.length < 6; node = node.parentElement) {
        if (node.id && document.querySelectorAll('#'+CSS.escape(node.id)).length === 1) {
          path.unshift('#'+CSS.escape(node.id)); break
        }
        const i = node.parentElement ? [...node.parentElement.children].indexOf(node) : 0
        path.unshift(node.localName+':nth-child('+(i+1)+')')
      }
      const selector = path.join(' > ').slice(0,512)
      const attrs = ['role','class','data-testid','data-component']
        .filter(key => element.hasAttribute(key))
        .map(key => key+'='+JSON.stringify(element.getAttribute(key).slice(0,100)))
      const dom = '<'+[element.localName,...attrs].join(' ')+'>'
      let source
      for (const key of ['data-source','data-v-inspector','data-astro-source-file','data-source-file']) {
        const value = element.closest('['+key+']')?.getAttribute(key)
        if (value && /^[\w./ @\u4e00-\u9fff-]+\.(?:[jt]sx?|svelte|vue|astro|html)(?::\d+){0,2}$/i.test(value) &&
            !value.startsWith('/') && !value.split('/').includes('..')) {
          source = key+'='+value.slice(0,240)
          break
        }
      }
      return {selector,dom,source}
    }
    // Keep the geometry and text from the same frame as the screenshot.
    // A subsequent HMR update must not reassign a crop to different elements.
    function visibleNodes(root) {
      const nodes = []
      if (root.closest(privateField)) return nodes
      function add(el,r,text) {
        if (r.width <= 0 || r.height <= 0 || r.bottom <= 0 || r.top >= innerHeight || r.right <= 0 || r.left >= innerWidth) return
        const hit = document.elementFromPoint((Math.max(0,r.left)+Math.min(innerWidth,r.right))/2,
          (Math.max(0,r.top)+Math.min(innerHeight,r.bottom))/2)
        if (!el.contains(hit) || !el.checkVisibility({opacityProperty:true,visibilityProperty:true})) return
        nodes.push({...describe(el),rect:relative(r),text:text.trim().replace(/\s+/g,' ').slice(0,200)})
      }
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
      const range = document.createRange()
      for(let t; nodes.length < 500 && (t = walker.nextNode());) {
        const el = t.parentElement
        if (!t.data.trim() || el.closest(privateField+',script,style,noscript')) continue
        range.selectNodeContents(t)
        add(el,range.getBoundingClientRect(),t.data)
      }
      for (const el of root.querySelectorAll('img,svg,canvas,video,button[aria-label]')) {
        if (nodes.length >= 500) break
        if (el.closest(privateField) || el.textContent.trim()) continue
        add(el,el.getBoundingClientRect(),el.getAttribute('aria-label') || el.getAttribute('alt') || '')
      }
      return nodes
    }
    function finish(result) {
      layer.remove()
      delete globalThis.cancelPicker
      delete globalThis.markPins
      removeEventListener('scroll',placePins)
      if (!result) return resolve(null)
      const {element,rect} = result
      const nodes = visibleNodes(element || document.body || document.documentElement)
      const label = element && !element.closest(privateField) && (element.getAttribute('aria-label') || element.getAttribute('alt'))
      const text = nodes.map(n => n.text).join(' ') || label || ''
      const target = element && {...describe(element),text:text.slice(0,500)}
      resolve({
        target, rect, nodes:element ? [] : nodes,
        viewport:{width:innerWidth,height:innerHeight,x:scrollX,y:scrollY},
      })
    }
    globalThis.cancelPicker = () => finish(null)
    layer.onpointerdown = e => {
      if (!e.isTrusted || !e.isPrimary || e.button !== 0) return
      e.preventDefault()
      layer.setPointerCapture(e.pointerId)
      start = {x:e.clientX,y:e.clientY,element:target(e)}
    }
    layer.onpointermove = e => {
      const rect = dragged(e) || (start?.element || target(e))?.getBoundingClientRect()
      if (!rect) return
      const {x,y,width,height} = rect
      Object.assign(box.style, {left:x+'px',top:y+'px',width:width+'px',height:height+'px'})
      box.style.boxShadow = dragged(e) ? '0 0 0 200vmax #14264738' : 'none'
    }
    layer.onpointercancel = () => { start = null }
    layer.onpointerup = e => {
      if (!start || !e.isTrusted || !e.isPrimary || e.button !== 0) return
      e.preventDefault()
      const rect = dragged(e)
      const el = start.element
      start = null
      if (rect) finish({rect:relative(rect)})
      else if (el) finish({rect:relative(el.getBoundingClientRect()),element:el})
    }
  })
}
module.exports = { pickElement }
