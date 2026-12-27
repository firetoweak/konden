const { app, BrowserWindow } = require('electron')
const path = require('node:path')
const { mount } = require('./browser.cjs')
const target = new URL(process.argv.find(arg => arg.startsWith('http://')) ?? 'http://127.0.0.1:8765')
if (!['localhost', '127.0.0.1', '[::1]'].includes(target.hostname) || target.protocol !== 'http:') {
  throw Error('请使用 konden 本机 HTTP 地址')
}
const icon = path.join(__dirname, 'icon.ico')
const appId = process.platform === 'win32' && !app.isPackaged ? require('./package.json').build.appId : null
if (appId) app.setAppUserModelId(appId)

app.whenReady().then(async () => {
  const win = new BrowserWindow({
    icon,
    width: 1500, height: 960, autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true, nodeIntegration: false, sandbox: true,
    },
  })
  if (appId) win.setAppDetails({ appId, appIconPath: icon, appIconIndex: 0 })
  win.webContents.setWindowOpenHandler(() => ({action:'deny'}))
  for (const event of ['will-navigate','will-redirect']) {
    win.webContents.on(event, (e,url) => {
      if (new URL(url).origin !== target.origin) e.preventDefault()
    })
  }
  mount(win,target.origin,require('./share.cjs').listen)
  // The demo server starts alongside the desktop process.
  const deadline = Date.now() + 20000
  for (;;) {
    try {
      await fetch(target, { signal: AbortSignal.timeout(1000) })
      break
    } catch (error) {
      if (Date.now() >= deadline || error.cause?.code !== 'ECONNREFUSED') throw error
      await new Promise(resolve => setTimeout(resolve, 250))
    }
  }
  await win.loadURL(target.href)
}).catch(error => { console.error(error); app.exit(1) })
app.on('window-all-closed', () => app.quit())
