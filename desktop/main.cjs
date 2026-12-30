const { app, BrowserWindow, nativeTheme, dialog } = require('electron')
const path = require('node:path')
const { mount } = require('./browser.cjs')
// The workspace still needs fresh frames for shared tabs behind other windows.
app.commandLine.appendSwitch('disable-backgrounding-occluded-windows')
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
      preload: path.join(__dirname, 'preload.cjs'), backgroundThrottling: false,
      contextIsolation: true, nodeIntegration: false, sandbox: true,
    },
  })
  if (appId) win.setAppDetails({ appId, appIconPath: icon, appIconIndex: 0 })
  win.webContents.ipc.on('window:theme', (event, scheme) => {
    if (event.senderFrame !== win.webContents.mainFrame) return
    if (scheme === 'dark' || scheme === 'light') nativeTheme.themeSource = scheme
  })
  win.webContents.on('will-prevent-unload', event => {
    const discard = dialog.showMessageBoxSync(win, {
      type: 'warning', message: '工作区有未保存的修改。放弃修改并离开？',
      buttons: ['继续编辑', '放弃修改'], defaultId: 0, cancelId: 0,
    })
    if (discard === 1) event.preventDefault()
  })
  win.webContents.setWindowOpenHandler(() => ({action:'deny'}))
  for (const event of ['will-navigate','will-redirect']) {
    win.webContents.on(event, (e,url) => {
      if (new URL(url).origin !== target.origin) e.preventDefault()
    })
  }
  mount(win,target.origin,require('./workspace.cjs').listen)
  await win.loadURL(target.href)
}).catch(error => { console.error(error); app.exit(1) })
app.on('window-all-closed', () => app.quit())
