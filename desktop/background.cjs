// Adapted from Nimbalyst 534f67f BrowserSessionService.ts (MIT).
// Copyright (c) 2024-2026 Nimbalyst Inc. See Nimbalyst.LICENSE.
const { BrowserWindow } = require('electron')

// The caller lends a detached view, never a second copy of the page. There is
// deliberately no renderer IPC or read-only workspace_inspect route to this.
async function withBackgroundPage(view, operate) {
  const bounds = view.getBounds()
  const { width, height } = bounds
  const parking = new BrowserWindow({
    width, height, show: false, focusable: false, frame: false, skipTaskbar: true,
    x: -32000, y: -32000, opacity: 0,
  })
  const dbg = view.webContents.debugger
  let attached = false
  try {
    parking.setIgnoreMouseEvents(true)
    parking.contentView.addChildView(view)
    view.setBounds({ x: 0, y: 0, width, height })
    dbg.attach('1.3')
    attached = true
    await dbg.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: true })
    return await operate({
      async click(x, y) {
        for (const event of [
          { type:'mouseMoved', x, y },
          { type:'mousePressed', x, y, button:'left', buttons:1, clickCount:1 },
          { type:'mouseReleased', x, y, button:'left', buttons:0, clickCount:1 },
        ]) await dbg.sendCommand('Input.dispatchMouseEvent', event)
      },
      async type(text) {
        for (const ch of text.replace(/\r\n?/g, '\n')) {
          const key = ch === '\n' ? { key:'Enter', code:'Enter', windowsVirtualKeyCode:13 } : { key:ch }
          await dbg.sendCommand('Input.dispatchKeyEvent', { type:'keyDown', ...key, text:ch === '\n' ? '\r' : ch })
          await dbg.sendCommand('Input.dispatchKeyEvent', { type:'keyUp', ...key })
        }
      },
      async capture() {
        const { data } = await dbg.sendCommand('Page.captureScreenshot', { format:'png' })
        return Buffer.from(data, 'base64')
      },
    })
  } finally {
    if (!view.webContents.isDestroyed()) {
      if (attached && dbg.isAttached()) dbg.detach()
      parking.contentView.removeChildView(view)
      view.setBounds(bounds)
    }
    parking.destroy()
  }
}

module.exports = { withBackgroundPage }
