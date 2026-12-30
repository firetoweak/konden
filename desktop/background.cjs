// Adapted from Nimbalyst 534f67f BrowserSessionService.ts (MIT).
// Copyright (c) 2024-2026 Nimbalyst Inc. See Nimbalyst.LICENSE.
const { BrowserWindow } = require('electron')

// The caller lends a detached view, never a second copy of the page. There is
// deliberately no renderer IPC or read-only workspace_inspect route to this.
async function withBackgroundPage(view, operate, beforeInput, stop) {
  const bounds = view.getBounds()
  const { width, height } = bounds
  const parking = new BrowserWindow({
    width, height, show: false, focusable: false, frame: false, skipTaskbar: true,
    x: -32000, y: -32000, opacity: 0,
  })
  const wc = view.webContents
  const dbg = wc.debugger
  const throttle = wc.getBackgroundThrottling()
  const session = wc.session
  const excluded = 'input[type=password], input[autocomplete=one-time-code], iframe, object, embed'
  async function protectedTarget(x, y) {
    const target = x === undefined ? 'document.activeElement' : 'document.elementFromPoint(' + x + ',' + y + ')'
    return wc.executeJavaScriptInIsolatedWorld(101, [{code:target + "?.matches('" + excluded + "')"}])
  }
  function download(event, _item, contents) {
    if (contents !== wc) return
    event.preventDefault()
    stop('下载需要用户接管')
  }
  let attached = false
  function onMessage(_event, method) {
    if (method === 'Page.fileChooserOpened') stop('文件选择需要用户接管')
    if (method === 'Page.javascriptDialogOpening') {
      stop('网页对话框需要用户接管')
      void dbg.sendCommand('Page.handleJavaScriptDialog', {accept:false}).catch(console.error)
    }
  }
  try {
    session.on('will-download', download)
    view.webContents.setBackgroundThrottling(false)
    parking.setIgnoreMouseEvents(true)
    parking.contentView.addChildView(view)
    view.setBounds({ x: 0, y: 0, width, height })
    // Windows may never composite a second capture for a never-shown HWND.
    // This transparent off-screen window cannot activate or take mouse events.
    parking.showInactive()
    dbg.attach('1.3')
    attached = true
    dbg.on('message', onMessage)
    await dbg.sendCommand('Page.enable')
    await dbg.sendCommand('Page.setInterceptFileChooserDialog', {enabled:true})
    await dbg.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: true })
    const input = (method, event) => {
      beforeInput()
      return dbg.sendCommand(method, event)
    }
    const mouse = event => input('Input.dispatchMouseEvent', event)
    return await operate({
      async click(x, y) {
        if (await protectedTarget(x, y)) return stop('凭据或嵌入页面需要用户接管')
        for (const event of [
          { type:'mouseMoved', x, y },
          { type:'mousePressed', x, y, button:'left', buttons:1, clickCount:1 },
          { type:'mouseReleased', x, y, button:'left', buttons:0, clickCount:1 },
        ]) await mouse(event)
      },
      async scroll(x, y, deltaY) {
        await mouse({ type:'mouseWheel', x, y, deltaX:0, deltaY })
      },
      async drag(x, y, endX, endY) {
        if (await protectedTarget(x, y) || await protectedTarget(endX, endY)) return stop('凭据或嵌入页面需要用户接管')
        await mouse({ type:'mouseMoved', x, y })
        await mouse({ type:'mousePressed', x, y, button:'left', buttons:1, clickCount:1 })
        try {
          for (let i=1; i<=8; i++) {
            await mouse({ type:'mouseMoved', x:x+(endX-x)*i/8, y:y+(endY-y)*i/8, button:'left', buttons:1 })
          }
        } finally {
          await mouse({ type:'mouseReleased', x:endX, y:endY, button:'left', buttons:0, clickCount:1 })
        }
      },
      async type(text) {
        if (await protectedTarget()) return stop('凭据或嵌入页面需要用户接管')
        const enter = text.endsWith('\n')
        const content = enter ? text.slice(0,-1) : text
        if (content) await input('Input.insertText', {text:content})
        if (enter) {
          const key = {key:'Enter', code:'Enter', windowsVirtualKeyCode:13}
          await input('Input.dispatchKeyEvent', {type:'keyDown', ...key, text:'\r'})
          await input('Input.dispatchKeyEvent', {type:'keyUp', ...key})
        }
      },
      async capture() {
        const mask = await wc.insertCSS(excluded + ' {opacity:0!important; transition:none!important; animation:none!important}', {cssOrigin:'user'})
        // A committed navigation can abandon Chromium's pending screenshot of
        // the old document. Discard that frame without replaying the input.
        const replaced = Promise.withResolvers()
        const discard = () => replaced.resolve(null)
        wc.once('did-navigate', discard)
        let timer
        try {
          if (wc.isLoadingMainFrame()) return null
          const shot = await Promise.race([
            replaced.promise,
            dbg.sendCommand('Page.captureScreenshot', {format:'png'}),
            new Promise((_, reject)=>{ timer = setTimeout(()=>reject(Error('后台截图超时')), 8000) }),
          ])
          return shot && Buffer.from(shot.data, 'base64')
        } finally {
          wc.off('did-navigate', discard)
          clearTimeout(timer)
          if (!wc.isDestroyed()) await wc.removeInsertedCSS(mask)
        }
      },
    })
  } finally {
    session.off('will-download', download)
    dbg.off('message', onMessage)
    if (!view.webContents.isDestroyed()) {
      if (attached && dbg.isAttached()) dbg.detach()
      parking.contentView.removeChildView(view)
      view.setBounds(bounds)
      view.webContents.setBackgroundThrottling(throttle)
    }
    parking.destroy()
  }
}

module.exports = { withBackgroundPage }
