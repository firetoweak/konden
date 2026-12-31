// BrowserSessionService.ts (Nimbalyst 534f67f) input and background rendering adapted for Konden.
// Copyright (c) 2024-2026 Nimbalyst Inc. (MIT, see Nimbalyst.LICENSE).
const { BrowserWindow, nativeImage } = require('electron')
const { randomUUID } = require('node:crypto')
const { setTimeout: delay } = require('node:timers/promises')
const { readPage, locate, clickBackgroundHtml } = require('./page.cjs')

// The same WebContents remains live, whether the panel is visible or not.
function parkTabs(host) {
  let parking
  host.once('closed', () => parking?.destroy())
  return (tab) => {
    if (!parking) {
      parking = new BrowserWindow({
        show: false,
        width: 1200,
        height: 900,
        frame: false,
        skipTaskbar: true,
        focusable: false,
        x: -32000,
        y: -32000,
        opacity: 0,
      })
      parking.setIgnoreMouseEvents(true)
      parking.showInactive()
    }
    tab.view.webContents.setBackgroundThrottling(false)
    parking.contentView.addChildView(tab.view)
    tab.view.setBounds({ x: 0, y: 0, width: tab.rect?.width ?? 1100, height: tab.rect?.height ?? 800 })
    tab.view.setVisible(true)
  }
}

async function waitFor(fn, timeout) {
  const end = Date.now() + timeout
  do {
    const value = await fn()
    if (value) return value
    await delay(55)
  } while (Date.now() < end)
}

function drawMarkers(image, markers) {
  if (!markers?.length) return image
  const { width, height } = image.getSize()
  if (width < 4 || height < 4) return image
  const bitmap = Buffer.from(image.toBitmap())
  const plot = (px, py, b, g, r) => {
    if (px < 0 || px >= width || py < 0 || py >= height) return
    const idx = (py * width + px) * 4
    bitmap[idx] = b
    bitmap[idx + 1] = g
    bitmap[idx + 2] = r
    bitmap[idx + 3] = 255
  }
  for (const point of markers) {
    const cx = Math.round((Math.max(0, Math.min(1000, point.x)) / 1000) * (width - 1))
    const cy = Math.round((Math.max(0, Math.min(1000, point.y)) / 1000) * (height - 1))
    for (let dy = -10; dy <= 10; dy++) {
      for (let dx = -10; dx <= 10; dx++) {
        const dist = Math.hypot(dx, dy)
        if (dist <= 2.2) plot(cx + dx, cy + dy, 48, 48, 245)
        else if (dist >= 6.4 && dist <= 8.4) plot(cx + dx, cy + dy, 48, 48, 245)
        else if (dist > 8.4 && dist <= 9.6) plot(cx + dx, cy + dy, 255, 255, 255)
      }
    }
  }
  return nativeImage.createFromBitmap(bitmap, { width, height })
}

function encodeWebImage(image, { crop, markers } = {}) {
  if (image.isEmpty()) throw Error('当前标签尚无可见画面')
  let target = image
  if (crop) {
    const { width, height } = target.getSize()
    const x = Math.max(0, Math.min(width - 1, Math.floor((crop.x / 1000) * width)))
    const y = Math.max(0, Math.min(height - 1, Math.floor((crop.y / 1000) * height)))
    const right = Math.max(x + 1, Math.min(width, Math.ceil(((crop.x + crop.width) / 1000) * width)))
    const bottom = Math.max(y + 1, Math.min(height, Math.ceil(((crop.y + crop.height) / 1000) * height)))
    target = target.crop({ x, y, width: right - x, height: bottom - y })
    const size = target.getSize()
    if (Math.max(size.width, size.height) > 1120) {
      target = target.resize(size.width > size.height ? { width: 1120 } : { height: 1120 })
    }
    return target.toJPEG(85).toString('base64')
  }
  const { width, height } = target.getSize()
  if (Math.max(width, height) > 896) {
    target = target.resize(width > height ? { width: 896 } : { height: 896 })
  }
  target = drawMarkers(target, markers)
  return target.toJPEG(72).toString('base64')
}

function webpage(tab, captureSelection) {
  const wc = tab.view.webContents
  return {
    wc,
    tab,
    run: (code) => wc.executeJavaScriptInIsolatedWorld(2082, [{ code }]),
    bounds: async () => ({ x: 0, y: 0 }),
    shot: (encode) => captureSelection(wc, encode),
  }
}

// HTML remains in the user's existing sandbox frame, never a file reload.
async function localPage(host, key) {
  const wc = host.webContents
  const frame = await waitFor(
    () => wc.mainFrame.frames.find((f) => f.name === key && f.url.startsWith('about:srcdoc')),
    3000
  )
  if (!frame) throw Error('当前 HTML 尚未运行。')
  const bounds = async () => {
    const rect = await wc.executeJavaScriptInIsolatedWorld(2082, [
      {
        code:
          'Array.from(document.querySelectorAll("iframe.doc-html-frame")).find(el=>el.name===' +
          JSON.stringify(key) +
          ')?.getBoundingClientRect().toJSON()',
      },
    ])
    if (!rect || frame.isDestroyed()) throw Error('当前 HTML 已关闭或已重新加载。')
    return rect
  }
  return {
    wc,
    run: (code) => frame.executeJavaScript(code),
    bounds,
    async shot(encode) {
      const r = await bounds()
      if (!r.width || !r.height) throw Error('截图前请先在工作区展示这个 HTML 标签。')
      const zoom = wc.getZoomFactor()
      const rect = Object.fromEntries(['x', 'y', 'width', 'height'].map((k) => [k, Math.round(r[k] * zoom)]))
      const image = await wc.capturePage(rect)
      if (image.isEmpty()) throw Error('未能取得当前 HTML 画面。')
      return encode(image)
    },
  }
}

// A freshly loaded page must never accept an old number, even in a reused HTML frame.
let nextElement = 1
async function describePage(page, encode) {
  // The inline frame can update its DOM before the host presents it. Flush host layout
  // and let Chromium paint before pairing a screenshot with the element labels.
  if (encode && !page.tab) {
    await page.bounds()
    page.wc.invalidate()
    await paint(page)
  }
  const { next, ...result } = await page.run('(' + readPage.toString() + ')(' + nextElement + ')')
  nextElement = Math.max(nextElement, next)
  if (encode && !result.view) result.image = await page.shot(encode)
  return result
}

function showAgentCursor(x, y, clicked) {
  let root = document.getElementById('__konden_agent_cursor')
  if (!root) {
    root = document.createElement('div')
    root.id = '__konden_agent_cursor'
    root.setAttribute('aria-hidden', 'true')
    root.style.cssText =
      'position:fixed;left:0;top:0;width:0;height:0;pointer-events:none!important;user-select:none!important;z-index:2147483647;transition:opacity 220ms ease;opacity:0'
    const ptr = document.createElement('div')
    ptr.dataset.part = 'pointer'
    ptr.style.cssText =
      'position:fixed;left:0;top:0;pointer-events:none!important;transition:transform 90ms ease-out;filter:drop-shadow(0 2px 4px rgba(0,0,0,0.45))'
    ptr.innerHTML =
      '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">' +
      '<path d="M3 2L11 21L13.8 14.2L20.5 11.4L3 2Z" fill="#22d3ee" stroke="#083344" stroke-width="1.6" stroke-linejoin="round"/>' +
      '</svg>'
    const ring = document.createElement('div')
    ring.dataset.part = 'ring'
    ring.style.cssText =
      'position:fixed;left:0;top:0;width:28px;height:28px;margin-left:-14px;margin-top:-14px;border-radius:999px;border:2.5px solid #22d3ee;box-sizing:border-box;pointer-events:none!important;opacity:0'
    root.append(ring, ptr)
    ;(document.documentElement || document.body)?.appendChild(root)
  }
  const ptr = root.querySelector('[data-part="pointer"]')
  const ring = root.querySelector('[data-part="ring"]')
  root.style.opacity = '1'
  if (ptr) ptr.style.transform = 'translate3d(' + Math.round(x) + 'px,' + Math.round(y) + 'px,0)'
  if (clicked && ring) {
    ring.style.transition = 'none'
    ring.style.transform = 'translate3d(' + Math.round(x) + 'px,' + Math.round(y) + 'px,0) scale(0.35)'
    ring.style.opacity = '0.95'
    void ring.offsetWidth
    ring.style.transition = 'transform 380ms ease-out, opacity 380ms ease-out'
    ring.style.transform = 'translate3d(' + Math.round(x) + 'px,' + Math.round(y) + 'px,0) scale(1.45)'
    ring.style.opacity = '0'
  }
  clearTimeout(globalThis.__kondenCursorTimer)
  globalThis.__kondenCursorTimer = setTimeout(() => {
    const el = document.getElementById('__konden_agent_cursor')
    if (el) el.style.opacity = '0'
  }, 2500)
}

async function indicateCursor(page, x, y, clicked) {
  await page.run('(' + showAgentCursor.toString() + ')(' + x + ',' + y + ',' + Boolean(clicked) + ')').catch(() => {})
}

// Yield to rendering after input. Background or navigating frames may skip animation callbacks.
async function paint(page) {
  await page
    .run(
      'new Promise(done=>{const timer=setTimeout(done,120);requestAnimationFrame(()=>requestAnimationFrame(()=>{clearTimeout(timer);done()}))})'
    )
    .catch(() => {})
}

async function input(page, step, check) {
  const { wc, run, tab } = page
  if ('wait' in step) {
    const deadline = Date.now() + step.wait
    while (Date.now() < deadline) {
      check()
      await delay(Math.min(50, Math.max(1, deadline - Date.now())))
    }
    check()
    return { wait: step.wait }
  }
  const offset = await page.bounds()
  if (!tab && (!offset.width || !offset.height)) {
    if (typeof step.click !== 'number') throw Error('请先展示此 HTML 页面，或按元素编号点击。')
    check()
    const result = await run('(' + clickBackgroundHtml.toString() + ')(' + step.click + ')')
    if (result.error) throw Error(result.error)
    return result
  }
  let dragPixels
  if (step.drag) {
    const { x, y, toX, toY } = step.drag
    if (Math.min(x, y, toX, toY) < 0 || Math.max(x, y, toX, toY) > 1000)
      throw Error('拖动起点和终点必须在 0 到 1000 的视口比例范围内。')
    const [width, height] = await run('[innerWidth,innerHeight]')
    const mapX = (v) => Math.round((v / 1000) * Math.max(0, width - 1))
    const mapY = (v) => Math.round((v / 1000) * Math.max(0, height - 1))
    dragPixels = { x: mapX(x), y: mapY(y), toX: mapX(toX), toY: mapY(toY) }
  }
  const dbg = wc.debugger
  if (!dbg.isAttached()) dbg.attach('1.3')
  if (tab) await dbg.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: true })
  const send = (cmd, values) => {
    check()
    return dbg.sendCommand('Input.' + cmd, values)
  }
  const mouse = (type, x, y, props) =>
    send('dispatchMouseEvent', { type, x: x + offset.x, y: y + offset.y, ...props })
  const left = { button: 'left', clickCount: 1 }
  const ref = step.click ?? step.element
  const done = { ...step }
  if (ref !== undefined) {
    const point = await run('(' + locate.toString() + ')(' + JSON.stringify(ref) + ')')
    if (point.error) throw Error(point.error)
    const { x, y, label, tag } = point
    done.label = label
    if (typeof ref === 'object' && tag) done.tag = tag
    await indicateCursor(page, x, y, true)
    await mouse('mouseMoved', x, y)
    await mouse('mousePressed', x, y, { ...left, buttons: 1 })
    await mouse('mouseReleased', x, y, { ...left, buttons: 0 })
    if (typeof ref === 'object') {
      const focused = await run(
        '!!document.activeElement?.matches("textarea, input:not([type=password]):not([autocomplete=one-time-code]), [contenteditable=true], [contenteditable=\\"\\"]")'
      )
      if (focused) done.focused = true
    }
  }
  if (!tab && (step.press || 'type' in step) && !(await run('document.hasFocus()')))
    throw Error('请先点击 HTML 页面中的目标再输入。')
  if ('type' in step) {
    if (
      !(await run(
        '!!document.activeElement?.matches("textarea, input:not([type=password]):not([autocomplete=one-time-code]), [contenteditable=true], [contenteditable=\\"\\"]")'
      ))
    )
      throw Error('未选中可编辑的普通输入框。')
    await send('insertText', { text: step.type })
    done.type = step.type.length + ' 字符'
  } else if (step.press) {
    const key = step.press
    const code = {
      Enter: 13,
      Tab: 9,
      Backspace: 8,
      Escape: 27,
      ArrowLeft: 37,
      ArrowUp: 38,
      ArrowRight: 39,
      ArrowDown: 40,
    }[key]
    const props = { key, code: key, windowsVirtualKeyCode: code }
    await send('dispatchKeyEvent', { ...props, type: 'keyDown', text: key === 'Enter' ? '\r' : '' })
    await send('dispatchKeyEvent', { ...props, type: 'keyUp' })
  } else if (dragPixels) {
    const { x, y, toX, toY } = dragPixels
    await indicateCursor(page, x, y, true)
    await mouse('mouseMoved', x, y)
    await mouse('mousePressed', x, y, { ...left, buttons: 1 })
    for (let i = 1; i <= 8; i++)
      await mouse('mouseMoved', x + ((toX - x) * i) / 8, y + ((toY - y) * i) / 8, { button: 'left', buttons: 1 })
    await indicateCursor(page, toX, toY, false)
    await mouse('mouseReleased', toX, toY, { ...left, buttons: 0 })
  } else if ('scroll' in step) {
    const [x, y] = await run('[innerWidth/2,innerHeight/2]')
    await indicateCursor(page, x, y, false)
    await mouse('mouseWheel', x, y, { deltaY: step.scroll, deltaX: 0 })
  }
  return done
}

function createPanel({
  host,
  held,
  documents,
  tabs,
  create,
  close,
  navigate,
  park,
  foreground,
  captureSelection,
  associate,
  chooseProject,
  pick,
  cancel,
}) {
  const list = (params = {}) => documents({ action: 'panel', ...params })
  const meta = (entry) => {
    const t = tabs.get(entry.tab)
    if (!t) return entry
    const wc = t.view.webContents
    return {
      ...entry,
      title: wc.getTitle() || entry.title,
      url: wc.getURL() || t.url,
      loading: wc.isLoadingMainFrame(),
      error: t.error,
      canGoBack: wc.navigationHistory.canGoBack(),
      canGoForward: wc.navigationHistory.canGoForward(),
      project: t.project?.path ?? t.project?.name,
      annotating: !!t.picking,
      displayed: foreground() === t,
    }
  }
  async function observe(page, entry, screenshot, options = {}) {
    const { wc, tab } = page
    if (tab) {
      await waitFor(() => wc.isDestroyed() || tab.error || (wc.getURL() && !wc.isLoadingMainFrame()), 9000)
      if (wc.isDestroyed()) throw Error('该标签已关闭。')
      if (tab.error || wc.isLoadingMainFrame()) return meta(entry)
    }
    const version = tab?.version
    const wantImage = Boolean(screenshot || options.crop)
    const encode = wantImage ? (img) => encodeWebImage(img, options) : undefined
    const result = await describePage(page, encode)
    if (tab && (tab.version !== version || wc.isDestroyed())) throw Error('页面已变化，请重新查看。')
    return {
      ...meta(entry),
      ...result,
      ...(result.image && { mimeType: 'image/jpeg' }),
      ...(options.crop && { crop: options.crop }),
    }
  }
  return async (command, controller) => {
    const { action, tab, path, url, attachment, foreground: focus = true, screenshot, actions, crop } = command
    if (action === 'present' || (action === 'inspect' && path && !tab)) {
      if (crop) return { error: '局部放大仅适用于网页或运行中的 HTML。' }
      return documents({ screenshot: true, ...command })
    }
    if (action === 'inspect' && path && tab) return { error: '请在文件路径和标签之间选择一项。' }
    const sent = []
    const markers = []
    try {
      let state
      if (['close', 'panel', 'files', 'view', 'realtime'].includes(action)) {
        const { action: operation, ...args } = command
        const result = await list({ operation, ...args })
        if (result.error) return result
        return { ...result, tabs: result.tabs.map(meta) }
      }
      if (action === 'open') {
        if ([tab, url, path, attachment].filter(Boolean).length !== 1)
          return { error: '请只指定一个网址、文件路径、附件或已有标签。' }
        let t
        if (url) {
          const key = 'browser:' + randomUUID()
          t = create(key)
          park(t)
          navigate(t, url)
        }
        state = await list({ tab: t?.key ?? tab, url, path, attachment, foreground: focus })
        if (t && state.error && tabs.get(t.key) === t) close(t)
      } else state = await list()
      if (state.error) return state
      if (action === 'tabs') return { ...state, tabs: state.tabs.map(meta) }
      const key = state.target ?? tab ?? state.active
      const entry = state.tabs.find((item) => item.tab === key)
      if (!entry) return { error: key ? '该标签已关闭或不存在。' : '工作区目前未展示内容。可打开网址或列出标签。' }
      if (
        action === 'inspect' &&
        entry.kind !== 'document' &&
        Object.keys(command).some((k) => !['action', 'tab', 'screenshot', 'crop'].includes(k))
      ) {
        return { error: '请用 path 定位文件版本、页码或批注。' }
      }
      if (action === 'act' && entry.kind !== 'web' && actions.length === 1 && actions[0].history === 'reload') {
        const result = await list({ operation: 'view', tab: key, mode: 'reload' })
        return result.error ? result : { ...entry, view: result.view, sent: actions, remaining: 0 }
      }
      if (entry.kind === 'document') {
        if (action === 'act') return { error: '此标签不是网页或运行中的 HTML。' }
        if (crop) return { error: '局部放大仅适用于网页或运行中的 HTML。' }
        if (action === 'open') return { ...entry, active: state.active }
        if (key !== state.active && !entry.path) return { error: '请先展示该文档。' }
        const args = { ...command, screenshot: screenshot ?? true }
        delete args.tab
        if (key !== state.active) args.path = entry.path
        const result = await documents(args)
        if (entry.path && result.path && entry.path !== result.path)
          return { error: '文档已切换，请重新查看目标标签。' }
        return { ...entry, ...result }
      }
      if (action === 'open' && focus && entry.kind === 'web') await waitFor(() => foreground()?.key === key, 1800)
      const t = tabs.get(key)
      if (!t && entry.kind === 'web') return { error: '目标网页已关闭。' }
      const page = t ? webpage(t, captureSelection) : await localPage(host, key)
      const opened = () => [...tabs.values()].filter((x) => x.opener === key && !previous.has(x.key))
      const previous = new Set(tabs.keys())
      let notice
      if (action === 'act') {
        const version = t?.version
        const check = () => {
          controller.signal.throwIfAborted()
          if (held()) throw Error('用户正在说话，已暂停后续动作。')
          if (t && tabs.get(key) !== t) throw Error('原标签已关闭。')
          if (t && version !== t.version) throw Error('页面已跳转，请按新页面继续。')
        }
        for (const step of actions) {
          if (sent.length && (version !== t?.version || opened().length)) break
          try {
            check()
            if ('project' in step || step.annotation || step.chooseProject) {
              if (!t) throw Error('此操作仅适用于网页。')
              if ('project' in step) associate(t, { origin: new URL(page.wc.getURL()).origin, path: step.project })
              else {
                if (state.active === key) await waitFor(() => foreground() === t, 1500)
                if (foreground() !== t) throw Error('请先展示该网页。')
                if (step.chooseProject) {
                  if (!['localhost', '127.0.0.1', '[::1]'].includes(new URL(page.wc.getURL()).hostname))
                    throw Error('仅可关联当前本地开发页。')
                  chooseProject(t, new URL(page.wc.getURL()).origin).catch((error) => console.error(error))
                  sent.push(step)
                  break
                }
                if (step.annotation === 'start') {
                  if (!t.picking) pick(t)
                  if (!t.picking) throw Error('网页尚未就绪，暂时无法批注。')
                } else if (t.picking) cancel(t)
              }
              sent.push(step)
              continue
            }
            if (step.history || step.navigate) {
              if (!t) throw Error('此操作仅适用于网页。')
              if (step.navigate) navigate(t, step.navigate)
              else if (step.history === 'reload') page.wc.reload()
              else {
                const history = page.wc.navigationHistory
                const back = step.history === 'back'
                if (!(back ? history.canGoBack() : history.canGoForward()))
                  throw Error(back ? '已无上一页。' : '已无下一页。')
                if (back) history.goBack()
                else history.goForward()
              }
              sent.push(step)
              break
            }
            // Only suppress the injected gesture. Human input while the tool waits
            // for a page to settle is a new observation, even before the reply.
            const observing = await page.run('!!globalThis.__liveScene && (__liveScene.injecting=true)')
            try {
              const executed = await input(page, step, check)
              sent.push(executed)
              if (typeof step.click === 'object') markers.push(step.click)
              else if (step.drag) markers.push({ x: step.drag.toX, y: step.drag.toY })
            } finally {
              if (observing)
                await page.run('globalThis.__liveScene && (__liveScene.injecting=false)').catch(() => {})
            }
            if (sent.length < actions.length) await paint(page)
          } catch (e) {
            notice = e.message
            break
          }
        }
      }
      if (action === 'act' && notice && !sent.length)
        return { error: notice, tab: key, sent, remaining: actions.length }
      if (action !== 'inspect' && !(screenshot && !t)) await paint(page)
      const current = await observe(page, entry, screenshot, {
        crop: action === 'inspect' ? crop : undefined,
        markers: action === 'act' ? markers : undefined,
      })
      const children = opened().map((x) => meta({ tab: x.key, opener: key, kind: 'web' }))
      return {
        ...current,
        active: (await list()).active,
        ...(actions && { sent, remaining: actions.length - sent.length, notice }),
        ...(children.length && { opened: children }),
      }
    } catch (e) {
      return { error: e.message, tab, sent }
    }
  }
}
module.exports = { createPanel, parkTabs, webpage, localPage, describePage }
