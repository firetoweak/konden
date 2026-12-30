const path = require('node:path')
const { randomUUID } = require('node:crypto')
const { BrowserWindow } = require('electron')
const { documentResult } = require('./workspace.cjs')

// Requests and replies are bound to one window's main frame. A cancelled
// request cannot be resolved by a late response or by another tab.
function renderer(window, origin, agent) {
  const wc = window.webContents
  let ready = false
  let pending = null
  function trusted(frame) {
    if (wc.isDestroyed() || !frame || frame !== wc.mainFrame) return false
    const url = new URL(frame.url)
    return url.origin === origin && url.pathname === '/' &&
      (url.searchParams.get('workspace-agent') === '1') === agent
  }
  function reset() {
    ready = false
    pending?.finish({error:'文档视图已关闭或重新加载，请重新检查当前文档。'})
  }
  function dispatch() {
    if (!pending || pending.sent || !ready || !trusted(wc.mainFrame)) return
    pending.sent = true
    wc.mainFrame.send('document:request', pending.id, pending.command)
  }
  wc.ipc.on('document:ready', (event, value) => {
    if (!trusted(event.senderFrame)) return
    ready = value === true
    dispatch()
  })
  wc.ipc.on('document:result', (event, id, value) => {
    if (trusted(event.senderFrame) && pending?.id === id) pending.finish(value)
  })
  wc.on('did-start-navigation', event => {
    if (event.isMainFrame && !event.isSameDocument) reset()
  })
  wc.on('render-process-gone', reset)
  wc.on('destroyed', reset)
  // Preview frames are inline documents. Actual sites use separate WebContents.
  wc.on('will-frame-navigate', event => {
    if (!event.isMainFrame && !/^about:(blank|srcdoc)(?:#|$)/.test(event.url)) event.preventDefault()
  })
  return async command => {
    if (wc.isDestroyed()) return {error:'请先打开工作区。'}
    const result = await new Promise(resolve => {
      const timer = setTimeout(() => pending.finish({error:'文档视图未及时响应，请检查当前文件。'}), 20000)
      pending = {
        id:randomUUID(), command, sent:false,
        finish(value) {
          clearTimeout(timer)
          pending = null
          resolve(value)
        },
      }
      dispatch()
    })
    return command.action === "panel" ? result : documentResult.parse(result)
  }
}

function mountDocuments(host, origin) {
  const foreground = renderer(host,origin,false)
  let preview
  let busy = false

  function destroyPreview() {
    if (preview && !preview.window.isDestroyed()) preview.window.destroy()
    preview = undefined
  }
  host.on('closed',destroyPreview)
  host.webContents.on('render-process-gone',destroyPreview)

  async function createPreview() {
    const window = new BrowserWindow({
      show:false, focusable:false, skipTaskbar:true, useContentSize:true,
      width:1280, height:900, autoHideMenuBar:true,
      webPreferences:{
        preload:path.join(__dirname,'preload.cjs'), offscreen:true, backgroundThrottling:false,
        sandbox:true, contextIsolation:true, nodeIntegration:false, disableDialogs:true,
      },
    })
    const wc = window.webContents
    wc.setAudioMuted(true)
    wc.setWindowOpenHandler(() => ({action:'deny'}))
    wc.on('will-navigate',event => event.preventDefault())
    wc.on('will-redirect',event => event.preventDefault())
    wc.on('render-process-gone',destroyPreview)
    window.on('closed',() => { if (preview?.window === window) preview = undefined })
    preview = { window, request:renderer(window,origin,true) }
    try {
      await window.loadURL(origin+'/?workspace-agent=1')
    } catch (error) {
      destroyPreview()
      throw error
    }
  }

  async function run({action, path, version, task, snapshot, screenshot, replaces, ...location}) {
    const latest = '请用 workspace_inspect 指定 path 查看最新版，再核对批注位置。'
    if (action === 'inspect' && path && /\.html?$/i.test(path) && (snapshot || task)) {
      return {error:'查看 HTML 请传 path，省略 snapshot 和 task。可传 version 核对当前文件。'}
    }
    if (snapshot && (!path || !version) || action === 'inspect' && task && !snapshot) {
      return {error:'查看历史结果请原样传入 path、version、snapshot 和已有的 task。'}
    }
    if (!path) {
      const source = await foreground({action:'inspect'})
      if (source.error) return source
      if (version && version !== source.version) return {error:'当前文档版本与指定版本不符。' + latest}
      if (!screenshot && !Object.keys(location).length) return source
      path = source.path
      version = source.version
      snapshot = source.snapshot
      task = source.task
      const {page, zoom, offset, rect, anchor} = source
      const keep = !location.page && !location.rect && !location.anchor && location.offset === undefined
      location = {page, zoom, ...(keep && {offset,rect,anchor}), ...location}
    }
    if (location.anchor && !/\.html?$/i.test(path)) return {error:'anchor 仅适用于 HTML。其他文档请用 page 和 rect 定位。'}
    if (!preview) await createPreview()
    const current = preview
    if (!current) return {error:'预览已关闭，请重试。'}
    const deliver = action === 'present'
    const position = await current.request({
      action:deliver ? 'prepare' : 'open', path, version, ...location,
      task, snapshot,
    })
    if (position.error) return position
    if (position.path !== path) return {error:'返回的文档与指定路径不符，请重新检查目标文件。'}
    if (version && position.version !== version) return {error:'文件版本与指定版本不符。' + latest}
    if (deliver) {
      if ((!/\.html?$/i.test(path) && !position.snapshot) || (task && task !== position.task)) return {error:'未能确认交付的文件和任务，请核对结果。'}
      return foreground({action:'present',replaces,locate:!!Object.keys(location).length,...position})
    }
    if (!screenshot) return position
    if (preview !== current) return {error:'预览已关闭，请重试。'}
    const wc = current.window.webContents
    if (wc.getURL() !== origin+'/?workspace-agent=1') throw Error('预览页面已变化')
    const image = await wc.capturePage()
    if (image.isEmpty()) return {error:'未能截取文档预览，请稍后重试。'}
    return {...position, image:image.toPNG().toString('base64')}
  }

  return async command => {
    if (busy) return {error:'上一项文档操作尚未结束，请稍后重试。'}
    busy = true
    try { return await (command.action === "panel" ? foreground(command) : run(command)) }
    finally { busy = false }
  }
}

module.exports = { mountDocuments }
