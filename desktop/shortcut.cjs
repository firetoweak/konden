const { app, shell } = require('electron')
const fs = require('node:fs')
const path = require('node:path')

app.whenReady().then(() => {
  const root = path.dirname(__dirname)
  const dir = process.argv[2] || app.getPath('desktop')
  fs.mkdirSync(dir, { recursive: true })
  const file = path.join(dir, 'Konden.lnk')
  const script = path.join(root, 'scripts', 'start.ps1')
  const options = {
    target: path.join(process.env.SystemRoot, 'System32/WindowsPowerShell/v1.0/powershell.exe'),
    args: `-NoProfile -WindowStyle Hidden -File "${script}" -FromShortcut`,
    cwd: root, description: 'Konden',
    icon: path.join(__dirname, 'icon.ico'), iconIndex: 0,
    appUserModelId: require('./package.json').build.appId,
  }
  if (fs.existsSync(file) && shell.readShortcutLink(file).cwd !== root) {
    throw Error(`请保留原快捷方式并用 -ShortcutDirectory 指定其他目录，或移走 ${file} 后重试`)
  }
  if (!shell.writeShortcutLink(file, 'create', options)) throw Error(`无法写入 ${file}`)
  console.log(file)
  app.exit()
}).catch(error => { console.error(error); app.exit(1) })
