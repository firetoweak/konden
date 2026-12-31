// Adapted from Nimbalyst 2ce2db3 BrowserSessionService.ts and BrowserSurface.tsx.
// Copyright (c) 2024-2026 Nimbalyst Inc. See Nimbalyst.LICENSE.
const { WebContentsView, session, ipcMain, dialog, shell } = require('electron')
const { randomUUID } = require('node:crypto')
const { readFile, stat } = require('node:fs/promises')
const { basename, isAbsolute, normalize, relative } = require('node:path')
const mime = require('mime-types')
const { createPanel, parkTabs } = require('./panel.cjs')

async function chooseFiles(host, suggested) {
  if (suggested !== undefined) {
    const local = process.platform === 'win32' ? /^[a-z]:[\\/][^:]+$/i : /^\/[^/]/
    if (typeof suggested !== 'string' || !local.test(suggested) || /[\x00-\x1f]/.test(suggested)) {
      throw Error('请选择本机文件。')
    }
  }
  // Parent the Windows dialog to this window. Never activate it on a late cloud read.
  const { canceled, filePaths } = await dialog.showOpenDialog(host, suggested
    ? { title: '确认打开工作区外的文件', defaultPath: normalize(suggested), properties: ['openFile'] }
    : { title: '打开工作区文档', properties: ['openFile', 'multiSelections'] })
  if (canceled) return []
  if (suggested && (filePaths.length !== 1 || relative(suggested, filePaths[0]) !== '')) {
    throw Error('所选文件与引用不一致，请选择引用中的原文件。')
  }
  const files = []
  for (const path of filePaths) {
    const name = basename(path)
    try {
      const info = await stat(path)
      if (!info.isFile()) throw Error('请选择文件')
      files.push({ name, type: mime.lookup(name) || '', lastModified: info.mtimeMs, bytes: await readFile(path) })
    } catch (error) {
      if (!error.code) throw error
      throw Error(`无法读取 ${name}，请检查访问权限或云端文件是否已同步（${error.code}）`)
    }
  }
  return files
}
function scaleBoundsForZoom(bounds, zoomFactor) {
    const factor = Number.isFinite(zoomFactor) && zoomFactor > 0 ? zoomFactor : 1;
    if (factor === 1) return bounds;
    return {
        x: bounds.x * factor,
        y: bounds.y * factor,
        width: bounds.width * factor,
        height: bounds.height * factor
    };
}
function visibleRect(host, bounds) {
  if (![bounds.x,bounds.y,bounds.width,bounds.height].every(Number.isFinite)) throw Error('位置无效')
  const scaled = scaleBoundsForZoom(bounds,host.webContents.getZoomFactor())
  const [width,height] = host.getContentSize()
  const x = Math.max(0, Math.floor(scaled.x))
  const y = Math.max(0, Math.floor(scaled.y))
  const right = Math.min(width, Math.ceil(scaled.x + scaled.width))
  const bottom = Math.min(height, Math.ceil(scaled.y + scaled.height))
  if (x >= right || y >= bottom || bounds.width <= 0 || bounds.height <= 0) return null
  return { x, y, width:right-x, height:bottom-y }
}

async function capture(wc, rect, encode) {
  const image = rect ? await wc.capturePage(rect) : await wc.capturePage()
  if (image.isEmpty()) throw Error('未能截取页面，请稍后重试')
  return encode ? encode(image) : image.toDataURL()
}
const { pickElement } = require('./selection.cjs')

function checkProjectOrigin(tab, origin) {
  const wc = tab.view.webContents
  const current = new URL(wc.getURL())
  if (wc.isLoadingMainFrame() || tab.error || !valid(current.href) ||
      current.origin !== origin || !['localhost','127.0.0.1','[::1]'].includes(current.hostname)) {
    throw Error('仅可关联当前本地开发页。')
  }
}
function associate(tab, {origin,path}) {
  checkProjectOrigin(tab,origin)
  if (path !== null && path !== '.' && (typeof path !== 'string' || /[:\\\x00-\x1f]/.test(path) ||
      path.split('/').some(part => !part || part === '.' || part === '..'))) throw Error('请选择工作区内的目录。')
  tab.choosing = null
  tab.project = path === null ? null : {origin,path}
  tab.emit()
}

let activeCaptures = 0
let lastCaptureEndedAt = 0

async function captureSelection(wc,encode) {
  // Do not ship form contents or embedded page pixels with a crop, and hide the virtual cursor during capture.
  activeCaptures++
  const mask = await wc.insertCSS(`
    input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role=textbox],
    iframe, object, embed, #__konden_agent_cursor { opacity:0!important; transition:none!important; animation:none!important }
  `, {cssOrigin:'user'})
  try {
    await wc.executeJavaScriptInIsolatedWorld(101,[{
      code:'new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true))))',
    }])
    return await capture(wc,undefined,encode)
  } finally {
    if (!wc.isDestroyed()) await wc.removeInsertedCSS(mask)
    activeCaptures = Math.max(0, activeCaptures - 1)
    lastCaptureEndedAt = Date.now()
  }
}

function isCapturing() {
  return activeCaptures > 0 || Date.now() - lastCaptureEndedAt < 350
}

function valid(url) {
  return typeof url === 'string' && URL.canParse(url) && ['http:', 'https:'].includes(new URL(url).protocol)
}

function mount(host, origin, listen) {
  const tabs = new Map()
  // Nimbalyst 534f67f BrowserSessionService uses a persistent partition.
  // Konden already scopes Electron's profile to the personal data directory.
  const ses = session.fromPartition('persist:konden-guests')
  ses.setPermissionRequestHandler((_wc,_permission,result) => result(false))
  ses.setPermissionCheckHandler(() => false)
  let active = null
  const documents = require('./documents.cjs').mountDocuments(host, origin)
  const park = parkTabs(host)
  const live = require('./live.cjs').liveWorkspace(host,tabs,captureSelection,isCapturing)
  const dispose = listen(live.wrap(createPanel({host,held:live.paused, documents, tabs, create, close, navigate, park,
    foreground: () => active, captureSelection, associate, chooseProject, pick, cancel})))

  async function chooseProject(tab, origin) {
    checkProjectOrigin(tab,origin)
    const ticket = Symbol()
    tab.choosing = ticket
    try {
      const { canceled, filePaths } = await dialog.showOpenDialog(host, {
        title:'选择本机项目', properties:['openDirectory'],
      })
      // Switching away and back must invalidate even a same-origin result.
      if (canceled || tab.choosing !== ticket || active !== tab || host.isDestroyed()) return false
      checkProjectOrigin(tab,origin)
      const [path] = filePaths
      if (filePaths.length !== 1 || !isAbsolute(path)) throw Error('请选择一个项目目录。')
      tab.project = {origin,path,local:true,name:basename(path) || '本机根目录'}
      tab.emit()
      return true
    } finally {
      if (tab.choosing === ticket) tab.choosing = null
    }
  }
  function hide(tab) {
    if (!tab || active !== tab) return
    tab.choosing = null
    if (tab.picking) cancel(tab)
    if (!host.isDestroyed()) {
      host.contentView.removeChildView(tab.view)
      if (tabs.has(tab.key)) park(tab)
    }
    active = null
  }

  function create(key, options = {}) {
    const view = new WebContentsView({
      ...options,
      webPreferences: {
        ...options.webPreferences,
        contextIsolation: true, sandbox: true, nodeIntegration: false,
        webSecurity: true, session: ses,
      },
    })
    const wc = view.webContents
    live.watchInput(wc)
    // Adopt Chromium's child so form POSTs, window.opener and postMessage survive.
    wc.setWindowOpenHandler(({ url, disposition }) => {
      if (!valid(url) && url !== 'about:blank') return { action:'deny' }
      return {
        action: 'allow', outlivesOpener: true,
        createWindow(options) {
          const key = 'browser:' + randomUUID()
          const child = create(key, options)
          child.url = url
          child.opener = tab.key
          park(child)
          host.webContents.send('workspace:opened', {
            key, url, opener: tab.key, background: active !== tab || disposition === 'background-tab',
          })
          return child.view.webContents
        },
      }
    })
    const tab = { key, view, url:'', version:0, emit() {
      if (host.isDestroyed() || tabs.get(key) !== tab) return
      host.webContents.send('workspace:state', {
        key, url:tab.url, title:wc.getTitle(), project:tab.project,
        loading:wc.isLoadingMainFrame() || (!tab.error && tab.url !== wc.getURL()),
        canGoBack:wc.navigationHistory.canGoBack(), canGoForward:wc.navigationHistory.canGoForward(), error:tab.error, picking:!!tab.picking,
      })
    }}
    tabs.set(key, tab)
    wc.once('destroyed', () => {
      if (tabs.get(key) !== tab) return
      tabs.delete(key)
      if (active === tab) active = null
      if (!host.isDestroyed()) host.webContents.send('workspace:closed', key)
    })
    wc.on('close', () => {
      if (tabs.get(key) !== tab) return
      close(tab)
      host.webContents.send('workspace:closed', key)
    })
    wc.on('render-process-gone', () => { tab.error = '网页已断开'; tab.emit() })
    wc.on('before-input-event', (event, input) => {
      if (active !== tab || input.type !== 'keyDown' || input.isAutoRepeat || input.isComposing) return
      const shortcut = input.control && input.shift && !input.alt && input.code === 'KeyM'
      if (shortcut || (tab.picking && input.key === 'Escape')) {
        event.preventDefault()
        if (tab.picking) cancel(tab)
        else pick(tab)
      }
    })
    for (const event of ['will-navigate','will-redirect']) {
      wc.on(event, e => {
        if (!valid(e.url)) e.preventDefault()
      })
    }
    wc.on('did-start-navigation', ({isMainFrame}) => {
      if (!isMainFrame) return
      tab.version++
      tab.choosing = null
      if (tab.picking) cancel(tab)
      tab.error = undefined
      tab.emit()
    })
    for (const event of ['did-navigate','did-navigate-in-page']) {
      wc.on(event, (_event, _url, main) => {
        if (event === 'did-navigate-in-page' && !main) return
        tab.version++
        tab.url = wc.getURL()
        if (tab.project && new URL(tab.url).origin !== tab.project.origin) tab.project = null
        tab.emit()
      })
    }
    wc.on('did-fail-load', (_,code,description,url,main) => {
      if (main && code !== -3) {
        tab.error = description
        tab.emit()
      }
    })
    for (const event of ['page-title-updated','did-start-loading','did-stop-loading']) wc.on(event,tab.emit)
    return tab
  }

  function navigate(tab,url) {
    if (!valid(url)) throw Error('仅支持 HTTP 或 HTTPS 地址')
    tab.url = url
    tab.error = undefined
    tab.emit()
    tab.view.webContents.loadURL(url).catch(error => {
      if (error.code !== 'ERR_ABORTED' && tab.url === url) { tab.error = error.message; tab.emit() }
    })
  }

  function execute(tab, code) {
    return tab.view.webContents.executeJavaScriptInIsolatedWorld(101, [{ code }])
  }
  function cancel(tab) {
    tab.picking = null
    tab.emit()
    execute(tab, 'globalThis.cancelPicker?.()').catch(error => {
      if (!tab.view.webContents.isDestroyed()) console.error(error)
    })
  }
  function pick(tab) {
    const wc = tab.view.webContents
    if (tab.picking || !valid(wc.getURL()) || wc.isLoadingMainFrame() || tab.error) return
    const ticket = Symbol()
    tab.picking = ticket
    tab.emit()
    execute(tab,'('+pickElement.toString()+')()').then(async result => {
      if (!result || tab.picking !== ticket || active !== tab) return
      const src = await captureSelection(wc)
      if (tab.picking !== ticket || active !== tab) return
      tab.picking = null
      tab.emit()
      host.webContents.focus()
      host.webContents.send('workspace:mark',{...result,key:tab.key,url:tab.url,project:tab.project,src})
    }).catch(error => {
      if (tab.picking === ticket) { tab.picking = null; tab.error = error.message; tab.emit() }
    })
  }

  function close(tab) {
    tabs.delete(tab.key)
    hide(tab)
    tab.view.webContents.close()
  }
  function reset() { for (const tab of tabs.values()) close(tab) }
  host.webContents.on('did-start-navigation', (_event,_url,inPlace,main) => {
    if (main && !inPlace) reset()
  })
  host.webContents.on('render-process-gone', reset)
  host.on('closed', () => { reset(); dispose(); ipcMain.removeHandler('workspace') })

  ipcMain.handle('workspace', async (event,operation,key,arg,bounds) => {
    if (event.sender !== host.webContents || event.senderFrame !== host.webContents.mainFrame ||
        new URL(event.senderFrame.url).origin !== origin || typeof key !== 'string') throw Error('来源无效')
    if (operation === 'snapshot') return live.snapshot(key,arg,bounds && visibleRect(host,bounds))
    if (operation === 'scene') return live.read(key,arg)
    if (operation === 'interrupt') return live.interrupt()
    if (operation === 'hold') return live.hold(arg, typeof bounds === 'string' ? bounds : '')
    if (operation === 'speak') return require('./live.cjs').speech(arg)
    if (operation === 'choose-files') return chooseFiles(host, arg)
    if (operation === 'open-external') {
      if (!valid(arg)) throw Error('仅支持 HTTP 或 HTTPS 地址')
      return shell.openExternal(new URL(arg).href)
    }
    if (operation === 'capture') {
      const rect = visibleRect(host,bounds)
      if (!rect) throw Error('截图区域不可见')
      return capture(host.webContents,rect)
    }
    let tab = tabs.get(key)
    if (operation === 'show') {
      const rect = visibleRect(host,bounds)
      if (!rect) return hide(tab)
      if (!tab) {
        if (!valid(arg)) throw Error('地址无效')
        tab = create(key)
        navigate(tab,arg)
      }
      tab.rect = rect
      if (active !== tab) {
        hide(active)
        host.contentView.addChildView(tab.view)
        active = tab
        tab.emit()
      }
      tab.view.setBounds(rect)
      tab.view.setVisible(true)
      return
    }
    if (!tab) return
    if (operation === 'close') return close(tab)
    if (operation === 'hide') return hide(tab)
    if (active !== tab) return
    if (operation === 'navigate') return navigate(tab,arg)
    if (operation !== 'action') throw Error('操作无效')
    const wc = tab.view.webContents
    switch (arg) {
      case 'associate': return associate(tab,bounds)
      case 'choose-project': return chooseProject(tab,bounds)
      case 'annotate': return tab.view.setVisible(false)
      case 'pins': {
        if (!tab.picking) return
        if (!Array.isArray(bounds) || bounds.some(pin => !Number.isSafeInteger(pin.index) ||
            !Number.isFinite(pin.x) || !Number.isFinite(pin.y))) throw Error('批注位置无效')
        return execute(tab,'globalThis.markPins?.('+JSON.stringify(bounds)+')')
      }
      case 'pick': return pick(tab)
      case 'cancel': return cancel(tab)
      case 'reload': return wc.reload()
      case 'back': if (wc.navigationHistory.canGoBack()) wc.navigationHistory.goBack(); return
      case 'forward': if (wc.navigationHistory.canGoForward()) wc.navigationHistory.goForward(); return
      default: throw Error('操作无效')
    }
  })
}
module.exports = { mount }
