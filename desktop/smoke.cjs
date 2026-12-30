const { app, BrowserWindow, nativeImage } = require('electron')
const { createServer } = require('node:http')
const assert = require('node:assert/strict')
const { once } = require('node:events')
const { setTimeout: wait } = require('node:timers/promises')
const { mount } = require('./browser.cjs')
const path = require('node:path')

const { Client } = require('@modelcontextprotocol/sdk/client/index.js')
const { StdioClientTransport } = require('@modelcontextprotocol/sdk/client/stdio.js')
const { mkdtempSync, readFileSync } = require('node:fs')
process.env.LOCALAPPDATA = mkdtempSync(path.join(app.getPath('temp'), 'konden-workspace-test-'))
// Keep frames flowing in this inactive smoke window behind other windows.
app.commandLine.appendSwitch('disable-backgrounding-occluded-windows')
app.setPath('userData', process.env.LOCALAPPDATA)
process.env.KONDEN_DESKTOP_LINK = path.join(process.env.LOCALAPPDATA, 'share.json')
const { listen } = require('./share.cjs')
async function check() {
  const methods = []
  const server = createServer((req,res) => {
    res.setHeader('Content-Type','text/html; charset=utf-8')
    if (req.url === '/download') {
      res.setHeader('Content-Disposition', 'attachment; filename="demo.txt"')
      return res.end('上传下载测试')
    }
    if (req.url.startsWith('/submitted')) methods.push(req.method)
    if (req.url === '/?workspace-agent=1') {
      return res.end(`<body style="background:#00ff00"><script>
        if (window.workBrowser.capture) throw Error("Agent must not capture the host")
        setTimeout(() => window.workBrowser.onDocument(async ({action,...data}) => {
          const file = data.path.endsWith('.html')
            ? {name:'demo.html',version:'"v2"',title:'阅读清单 [周末](example)'}
            : {name:'test.pdf',version:'"test"'}
          return {...data,...file,...(action==='prepare' && !data.path.endsWith('.html') && {snapshot:'a'.repeat(64)})}
        }),100)
      </script>`)
    }
    res.end('<button id="go" data-source="src/Go.tsx:24:9" onclick="this.innerText=&quot;Done&quot;">Test</button><input type="password"><a href="/next">Next</a><div style="height:4000px"></div>')
  }).listen(0,'127.0.0.1')
  await once(server,'listening')
  const url = 'http://127.0.0.1:'+server.address().port
  const win = new BrowserWindow({show:false,skipTaskbar:true,opacity:0.01,webPreferences:{backgroundThrottling:false,preload:path.join(__dirname,'preload.cjs')}})
  const painted = once(win,'ready-to-show')
  mount(win,url,listen)
  const client = new Client({name:'smoke',version:'1'})
  await client.connect(new StdioClientTransport({
    command:'node', args:[path.join(__dirname,'mcp.cjs'),process.env.KONDEN_DESKTOP_LINK],
    env:{LOCALAPPDATA:process.env.LOCALAPPDATA},
  }))
  async function tool(action,args={}) {
    const reply = await client.callTool({name:'workspace_'+action,arguments:args})
    if (action === 'operate' && !reply.isError) return reply.content[0].text
    if (action === 'present' && !reply.isError) {
      assert.match(reply.content[0].text, reply.structuredContent.delivery === 'card' ? /未在工作面板打开/ : /已在工作面板打开/)
      return {...reply.structuredContent, ...reply._meta}
    }
    return {...JSON.parse(reply.content[0].text), ...reply._meta}
  }
  const screenshot = () => client.callTool({name:'workspace_inspect', arguments:{screenshot:true}})
  async function assertNoScreenshot() {
    const result = await screenshot()
    assert.equal(result.isError,true)
    assert.deepEqual(result.content.map(part => part.type),['text'])
  }
  await win.loadURL(url)
  await painted
  win.showInactive()
  const run = code => win.webContents.executeJavaScript(code)
  await run('window.api=window.workBrowser; window.marks=[]; api.onMark(mark=>marks.push(mark)); void 0')
  await run(`window.presentations=[]
    const file = {path:'notes/test.pdf', name:'test.pdf', version:'"test"', page:2, offset:0.3, zoom:null}
    api.onDocument(async command => {
      if (command.action==='inspect') return file
      if (command.action==='present') {
        presentations.push(command)
        return {...command,delivery:command.task?'card':'opened'}
      }
      throw Error('Unexpected foreground action')
    }); void 0`)
  const names = (await client.listTools()).tools.map(t=>t.name)
  assert.deepEqual(names.sort(),['workspace_inspect','workspace_operate','workspace_present'])
  const before = await tool('inspect',{screenshot:false})
  assert.equal(before.page,2)
  // Document clipping uses the host surface before any guest view covers it.
  assert.match(await run("api.capture({x:0,y:0,width:90,height:40})"), /^data:image\/png;base64,/)
  async function invalid(action,args) {
    const result = await client.callTool({name:'workspace_'+action,arguments:args})
    assert.equal(result.isError,true)
    assert.deepEqual(result.content.map(block=>block.type),['text'])
  }
  await invalid('inspect',{filename:'notes/other.pdf'})
  await invalid('present',{})
  await invalid('inspect',{snapshot:'a'.repeat(64)})
  await invalid('inspect',{task:'command_'+'c'.repeat(32)})
  await invalid('present',{path:'notes/test.pdf',task:'wrong'})
  for (const path of ['../secret','C:/root.txt','/etc/file','a\\..\\b']) await invalid('inspect',{path})
  assert.equal(BrowserWindow.getAllWindows().length,1)
  const target = {path:'notes/other.pdf',page:4,rect:{x:0.1,y:0.2,width:0.5,height:0.4}}
  await invalid('inspect',{...target,screenshot:true,version:'"old"'})
  await invalid('present',{...target,version:'"old"'})
  await invalid('inspect',{...target,anchor:{selector:'#title',text:'title'}})
  await invalid('inspect',{offset:1.1})
  const direct = await client.callTool({name:'workspace_inspect',arguments:{...target,version:'"test"',screenshot:true}})
  assert.equal(direct.content[1].mimeType,'image/png')
  const position = JSON.parse(direct.content[0].text)
  assert.equal(position.path,target.path)
  assert.equal(position.page,4)
  assert.deepEqual(position.rect,target.rect)
  // An unqualified inspection always targets the user's document.
  assert.deepEqual(await tool('inspect'),before)
  const captured = await client.callTool({name:'workspace_inspect', arguments:{}})
  assert.deepEqual(JSON.parse(captured.content[0].text),before)
  const preview = nativeImage.createFromBuffer(Buffer.from(captured.content[1].data,'base64'))
  assert.deepEqual([...preview.toBitmap().subarray(0,4)],[0,255,0,255])
  const secondary = BrowserWindow.getAllWindows().find(window => window !== win)
  assert.equal(secondary.isVisible(),false)
  const presented = await tool('present',target)
  const query = new URLSearchParams(presented.card.split('?')[1].slice(0,-1))
  assert.equal(query.get('path'),target.path)
  assert.equal(query.get('version'),'"test"')
  assert.equal(query.get('rect'),'0.1,0.2,0.5,0.4')
  const html = {path:'books/示例 #1/demo.html'}
  const task = 'command_'+'b'.repeat(32)
  await invalid('inspect',{...html,version:'"v2"',snapshot:'a'.repeat(64)})
  await invalid('present',{...html,display:'card'})
  await invalid('present',{...html,replaces:'../original.html'})
  const card = await tool('present',{...html,task,replaces:'original.html'})
  assert.equal(await run('presentations[1].replaces'),'original.html')
  assert.equal(card.delivery,'card')
  assert.equal(card.card,'[阅读清单 周末 example](#workspace?'+new URLSearchParams({...html,version:'"v2"',task})+')')
  assert.equal((await tool('present',html)).delivery,'opened')
  assert.ok(await run('presentations.every(item=>!("display" in item))'))
  assert.deepEqual(await run('presentations.map(item=>item.locate)'),[true,false,false])
  assert.deepEqual(await tool('inspect'),before)
  assert.equal(secondary.isVisible(),false)
  const {dialog, shell} = require('electron')
  const originalPicker = dialog.showOpenDialog
  const originalExternal = shell.openExternal
  try {
    const suggested = JSON.stringify(__filename.replaceAll('\\','/'))
    dialog.showOpenDialog = async (parent, options) => {
      assert.equal(parent, win)
      if (options.defaultPath) {
        assert.equal(options.defaultPath, __filename)
        assert.deepEqual(options.properties, ['openFile'])
      }
      return { canceled:false, filePaths:[__filename] }
    }
    const picked = await run('api.chooseFiles()')
    assert.equal(picked[0].name, path.basename(__filename))
    assert.deepEqual(Buffer.from(picked[0].bytes),require('node:fs').readFileSync(__filename))
    assert.deepEqual(await run('api.chooseFiles('+suggested+')'), picked)
    dialog.showOpenDialog = async () => ({canceled:false,filePaths:[path.join(__dirname,'main.cjs')]})
    await assert.rejects(run('api.chooseFiles('+suggested+')'), /所选文件与引用不一致/)
    dialog.showOpenDialog = async () => ({canceled:true,filePaths:[]})
    assert.deepEqual(await run('api.chooseFiles()'),[])
    assert.deepEqual(await run('api.chooseFiles('+suggested+')'),[])
    await assert.rejects(run("api.chooseFiles('//remote/share/file')"))
    await assert.rejects(run("api.chooseFiles('local.txt')"))
    const opened = []
    shell.openExternal = async address => { opened.push(address) }
    await run("api.openExternal('https://example.org/source#L3')")
    await assert.rejects(run("api.openExternal('file:///C:/notes.txt')"))
    assert.deepEqual(opened, ['https://example.org/source#L3'])
  } finally {
    dialog.showOpenDialog = originalPicker
    shell.openExternal = originalExternal
  }
  async function show(key) {
    await run("api.show('"+key+"','"+url+"',{x:120,y:50,width:450,height:350})")
    const guest = win.contentView.children[0].webContents
    if (!guest.getURL() || guest.isLoadingMainFrame()) await once(guest,'did-finish-load')
    return guest
  }
  const guest = await show('a')
  await assertNoScreenshot()
  const share = () => run("api.action('a','share',"+JSON.stringify(guest.getURL())+")")
  await assert.rejects(run("api.action('a','associate',{origin:location.origin,path:'../private'})"))
  await assert.rejects(run(`api.action('a','associate',{origin:location.origin,local:true,path:${JSON.stringify(__dirname)}})`))
  const choose = () => run("api.action('a','choose-project',location.origin)")
  try {
    dialog.showOpenDialog = async (parent,options) => {
      assert.equal(parent,win)
      assert.deepEqual(options.properties,['openDirectory'])
      await show('b')
      await show('a')
      return { canceled:false, filePaths:[__dirname] }
    }
    assert.equal(await choose(),false)
    dialog.showOpenDialog = async () => {
      await guest.loadURL(url+'/other')
      await guest.loadURL(url)
      return { canceled:false, filePaths:[__dirname] }
    }
    assert.equal(await choose(),false)
  } finally {
    dialog.showOpenDialog = originalPicker
  }
  await run("api.action('a','associate',{origin:location.origin,path:'apps/demo'})")
  assert.ok((await tool('inspect')).error)
  assert.equal(await guest.executeJavaScript('typeof window.workBrowser'), 'undefined')
  await run("api.action('a','pick')")
  await guest.executeJavaScript('void 0')
  guest.debugger.attach('1.3')
  await guest.debugger.sendCommand('Emulation.setFocusEmulationEnabled',{enabled:true})
  await guest.executeJavaScript('document.querySelector("button").focus()')
  await guest.executeJavaScript('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))')

  for (const type of ['mousePressed','mouseReleased']) await guest.debugger.sendCommand('Input.dispatchMouseEvent',{type,x:22,y:14,button:'left',clickCount:1})
  for (let i=0; i<50 && !(await run('marks.length'));i++) await wait(30)
  const point = await run('marks[0]')
  assert.equal(point.target.selector,'#go')
  assert.equal(point.target.dom,'<button>')
  assert.equal(point.target.text,'Test')
  assert.match(point.target.source,/src\/Go.tsx:24:9/)
  assert.equal(point.project.path,'apps/demo')
  assert.match(await run('marks[0].src'),/^data:image\/png;base64,/)
  assert.equal(await guest.executeJavaScript('document.querySelector("button").innerText'),'Test')
  try {
    dialog.showOpenDialog = async () => ({canceled:false,filePaths:[__dirname]})
    assert.equal(await choose(),true)
    dialog.showOpenDialog = async () => ({canceled:true,filePaths:[]})
    assert.equal(await choose(),false)
  } finally {
    dialog.showOpenDialog = originalPicker
  }
  assert.ok(!(await guest.executeJavaScript('document.documentElement.outerHTML')).includes(__dirname))
  await share()
  await run("api.action('a','pick')")
  await run("api.action('a','pins',[{x:8,y:8,index:1}])")
  await guest.executeJavaScript("document.querySelector('input').value='not-for-annotations'")
  await guest.executeJavaScript('void 0')
  for (const [type,x,y] of [['mousePressed',235,200],['mouseMoved',10,25],['mouseReleased',10,25]]) {
    await guest.debugger.sendCommand('Input.dispatchMouseEvent',{type,x,y,button:'left',buttons:type==='mouseReleased'?0:1,clickCount:1})
  }
  for (let i=0; i<50 && await run('marks.length < 2');i++) await wait(30)
  const shot = await run('marks[1]')
  assert.deepEqual(shot.project,{origin:url,path:__dirname,local:true,name:path.basename(__dirname)})
  assert.match(shot.src, /^data:image\/png;base64,/)
  assert.equal(shot.target,undefined)
  assert.ok(shot.nodes.some(node => node.selector === '#go'))
  assert.ok(!JSON.stringify(shot.nodes).includes('not-for-annotations'))
  assert.ok(Math.abs(shot.rect.width - .5)<.01 && Math.abs(shot.rect.height - .5)<.01)
  guest.debugger.detach()
  await run("api.action('a','annotate')")
  assert.equal(win.contentView.children[0].getVisible(),false)
  await assertNoScreenshot()
  assert.equal(await show('a'),guest)
  await run("api.action('a','unshare')")
  assert.ok((await tool('inspect')).error)
  await assertNoScreenshot()
  await guest.executeJavaScript("document.querySelector('input').value='private';scrollTo(0,4)")
  const focus = BrowserWindow.getFocusedWindow()
  await share()
  assert.ok((await tool('inspect',{page:1})).error)
  await guest.executeJavaScript(`
    document.title = 'Active page'
    document.getElementById('go').innerText = 'Current'
    document.body.style.background = '#00ff00'
    const field = document.querySelector('input')
    field.value = 'private test'
    field.style.cssText = 'position:fixed;inset:30% auto auto 30%;height:40%;width:40%;background:red'
    document.body.insertAdjacentHTML('beforeend','<div role="textbox" style="position:fixed;top:75%;background:red">hidden value</div><div style="position:fixed;top:65%;opacity:0">transparent</div>')
  `)
  const plain = await client.callTool({name:'workspace_inspect',arguments:{screenshot:false}})
  assert.deepEqual(plain.content.map(part=>part.type),['text'])
  const center = image => {
    const {width,height} = image.getSize()
    return [...image.crop({x:Math.floor(width/2),y:Math.floor(height/2),width:1,height:1}).toBitmap().subarray(0,4)]
  }
  await guest.executeJavaScript('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true))))')
  assert.deepEqual(center(await guest.capturePage()),[0,0,255,255])
  const observed = await screenshot()
  assert.deepEqual(observed.content.map(part => part.type),['text','image'])
  assert.equal(observed.content[1].mimeType,'image/png')
  assert.deepEqual(center(nativeImage.createFromBuffer(Buffer.from(observed.content[1].data,'base64'))),[0,255,0,255])
  const snapshot = JSON.parse(observed.content[0].text)
  assert.deepEqual(snapshot,JSON.parse(plain.content[0].text))
  assert.deepEqual(Object.keys(snapshot).sort(),['kind','page','scope','text','title'])
  assert.equal(snapshot.kind,'web')
  assert.equal(snapshot.title,'Active page')
  assert.match(snapshot.text,/Current/)
  assert.doesNotMatch(snapshot.text,/private test|hidden value|transparent/)
  assert.equal(await guest.executeJavaScript("getComputedStyle(document.querySelector('input')).opacity"),'1')
  assert.equal(await guest.executeJavaScript('scrollY'),4)
  assert.equal(BrowserWindow.getFocusedWindow(),focus)
  assert.match(snapshot.scope,/当前共享视口/)
  await guest.executeJavaScript(`
    const sample = document.createElement('div')
    sample.id = 'sample'
    sample.style.cssText = 'position:fixed;top:40px;left:0;width:430px;height:220px;overflow:hidden;white-space:pre-wrap;word-break:break-all;font:1px/2px monospace'
    sample.textContent = 'x'.repeat(35000)+'可见末行'+'\\n'.repeat(130)+'裁剪外的隐私'
    document.body.appendChild(sample)
    void 0
  `)
  const longResult = await client.callTool({name:'workspace_inspect',arguments:{screenshot:false}})
  const long = JSON.parse(longResult.content[0].text)
  assert.ok(long.text.includes('x'.repeat(35000)+'可见末行'))
  assert.doesNotMatch(long.text,/裁剪外的隐私|private test|hidden value|transparent/)
  await guest.executeJavaScript("document.getElementById('sample').remove()")
  // A new grant for the very same URL must not release an in-flight frame.
  const capture = guest.capturePage
  try {
    guest.capturePage = async (...args) => {
      const frame = await capture.apply(guest,args)
      await run("api.action('a','unshare')")
      await share()
      return frame
    }
    await assertNoScreenshot()
  } finally {
    guest.capturePage = capture
  }
  assert.equal((await tool('inspect')).title,'Active page')
  await show('b')
  await assertNoScreenshot()
  assert.equal(await show('a'),guest)
  await assertNoScreenshot()
  await share()
  await guest.executeJavaScript("location.hash='changed'")
  await assertNoScreenshot()
  await assert.rejects(run("api.action('a','share',"+JSON.stringify(url+'/')+")"))
  const submitted = {postData:[{type:'rawData',bytes:Buffer.from('sample=1')}]}
  await guest.loadURL(url+'/submitted?token=private',submitted)
  await share()
  assert.equal((await tool('inspect')).page,url+'/submitted')
  assert.deepEqual(methods,['POST'])
  await guest.loadURL(url)
  await assertNoScreenshot()
  assert.ok(guest.session.isPersistent())
  await run('window.opened=[];window.closedKeys=[];api.onOpened(t=>opened.push(t));api.onClosed(k=>closedKeys.push(k));void 0')
  await guest.executeJavaScript(`
    window.addEventListener('message', e => window.received = e.data)
    window.child = window.open('/popup')
    void 0
  `, true)
  const child = await run('opened[0]')
  assert.equal(child.opener, 'a')
  const popup = await show(child.key)
  assert.equal(popup.getURL(), url+'/popup')
  assert.equal(popup.session, guest.session)
  assert.equal(await popup.executeJavaScript('typeof window.workBrowser'), 'undefined')
  await popup.executeJavaScript("opener.postMessage('logged-in', location.origin); window.close()")
  for (let i=0; i<50 && !(await run('closedKeys.length')); i++) await wait(30)
  assert.deepEqual(await run('closedKeys'), [child.key])
  assert.equal(await guest.executeJavaScript('window.received'), 'logged-in')
  await show('a')
  const dest = path.join(process.env.LOCALAPPDATA, 'download.txt')
  const download = new Promise(resolve => guest.session.once('will-download', (_, item) => {
    item.setSavePath(dest)
    item.once('done', (_, state) => resolve(state))
  }))
  await guest.executeJavaScript(`
    document.body.insertAdjacentHTML('beforeend', '<a download id="download" href="/download"></a><input type="file">')
    document.querySelector('#download').click()
  `, true)
  assert.equal(await download, 'completed')
  assert.equal(readFileSync(dest, 'utf8'), '上传下载测试')
  guest.debugger.attach('1.3')
  const { root } = await guest.debugger.sendCommand('DOM.getDocument')
  const { nodeId } = await guest.debugger.sendCommand('DOM.querySelector', { nodeId: root.nodeId, selector:'input[type=file]' })
  await guest.debugger.sendCommand('DOM.setFileInputFiles', { nodeId, files:[dest] })
  guest.debugger.detach()
  assert.equal(await guest.executeJavaScript("document.querySelector('input[type=file]').files[0].text()"), '上传下载测试')
  const view = win.contentView.children[0]
  await run("api.hide('a')")
  assert.deepEqual(await tool('inspect'), before)
  await run("document.querySelector('input').focus()")
  await guest.executeJavaScript(`
    document.body.innerHTML = '<input style="position:absolute;top:0;left:0;height:40px">'
    document.body.style.background = '#ffff00'
    document.querySelector('input').oninput = () => document.body.style.background = '#0080ff'
    void 0
  `)
  const originalFocus = BrowserWindow.getFocusedWindow()
  const { withBackgroundPage } = require('./background.cjs')
  await withBackgroundPage(view, async page => {
    await page.click(20, 18)
    for (const ch of '后台42') {
      await page.type(ch)
      await win.webContents.insertText('A')
    }
    assert.equal(await guest.executeJavaScript('document.activeElement.value'), '后台42')
    assert.equal(await run('document.activeElement.value'), 'AAAA')
    assert.equal(BrowserWindow.getFocusedWindow(), originalFocus)
    // Sensitive and embedded content is excluded even while normal form values remain visible.
    await guest.executeJavaScript(`document.body.insertAdjacentHTML('beforeend',
      '<input type="password" style="position:fixed;inset:25%;width:50%;height:50%;background:red">')`)
    assert.deepEqual(center(nativeImage.createFromBuffer(await page.capture())), [255,128,0,255])
    await guest.executeJavaScript("document.querySelector('input[type=password]').remove()")
  }, () => {}, assert.fail)
  assert.equal(guest.debugger.isAttached(), false)
  assert.equal(await show('a'),guest)
  assert.equal(await guest.executeJavaScript("document.querySelector('input').value"),'后台42')
  await assert.rejects(run("api.navigate('a','file:///C:/')"))
  await require('./test/operate.cjs').checkOperations({win, run, show, guest, client, tool})
  await client.close()
  assert.equal(win.contentView.children.length,0)
  win.destroy()
  assert.equal(secondary.isDestroyed(),true)
  server.close()
}
app.whenReady().then(check).then(() => { console.log('workspace smoke passed'); app.exit(0) }, error => {
  console.error(error); app.exit(1)
})
