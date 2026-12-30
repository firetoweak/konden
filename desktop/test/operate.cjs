// Exercise the real worker, MCP transport and Chromium. Only the model is scripted.
const assert = require('node:assert/strict')
const { execFileSync } = require('node:child_process')
const { once } = require('node:events')
const { existsSync } = require('node:fs')
const { createServer } = require('node:http')
const path = require('node:path')
const { setTimeout: wait } = require('node:timers/promises')

async function until(predicate) {
  for (let i = 0; i < 300; i++) {
    if (await predicate()) return
    await wait(40)
  }
  throw Error('Timed out waiting for the page or worker')
}

async function checkOperations({win, run, show, guest, client, tool}) {
  const calls = []
  const server = createServer(async (request, response) => {
    let body = ''
    request.setEncoding('utf8')
    for await (const chunk of request) body += chunk
    response.writeHead(200, {'Content-Type':'text/event-stream'})
    const delta = content => response.write('data: ' + JSON.stringify({
      choices:[{delta:{content}}], usage:{prompt_tokens:10,completion_tokens:5},
    }) + '\n\n')
    calls.push({body:JSON.parse(body), delta, response, finish(content) {
      delta(content)
      response.end('data: [DONE]\n\n')
    }})
  }).listen(0, '127.0.0.1')
  await once(server, 'listening')
  const cwd = path.resolve(__dirname,'../..')
  const venv = path.join(cwd, 'konden-env/Scripts/python.exe')
  process.env.KONDEN_DESKTOP_CONNECTIONS = path.join(process.env.LOCALAPPDATA, 'connections.json')
  process.env.KONDEN_DESKTOP_PYTHON = execFileSync(existsSync(venv) ? venv : 'python', ['-c', [
    'import json, os, sys',
    'from konden.llm.config import initial_connections',
    'config = initial_connections()',
    'config["vllm"]["base_url"] = "http://127.0.0.1:' + server.address().port + '/v1"',
    'with open(os.environ["KONDEN_DESKTOP_CONNECTIONS"],"w") as f: json.dump(config,f)',
    'print(sys.executable)',
  ].join('\n')], {cwd, encoding:'utf8', windowsHide:true}).trim()
  const bind = async n => {
    const delivery = n.toString(16).padStart(32,'0')
    await run("api.bindPage('a','" + delivery + "')")
    return {delivery, model:'vllm/vision', effort:'high', goal:'填入答案，停在提交前'}
  }
  const contents = page => page.executeJavaScript("document.querySelector('input').value")
  const next = async () => {
    await until(() => calls.length)
    return calls.shift()
  }
  try {
    await run("window.stateA=null;api.onState(s=>{if(s.key==='a')stateA=s});void 0")
    // Two identical URLs. Switching before the model calls the tool must not retarget it.
    await guest.loadURL(await run('location.origin'))
    await guest.executeJavaScript("document.body.innerHTML='<input style=\"position:absolute;top:0;left:0;height:40px\">'; void 0")
    const first = await bind(1)
    const other = await show('other')
    assert.equal(guest.getURL(), other.getURL())
    const task = tool('operate',first)
    const stream = await next()
    assert.equal(stream.body.model,'vision')
    assert.equal(stream.body.reasoning_effort,'high')
    assert.match(stream.body.messages.at(-1).content[1].image_url.url,/^data:image\/png;base64,/)
    stream.delta('click 25 20\nty')
    stream.delta('pe 输入42\n')
    // The page must update before the model ends the stream.
    await until(async () => await contents(guest) === '输入42')
    assert.equal(await contents(other),'')
    stream.finish('')
    const verify = await next()
    assert.equal(verify.body.messages.at(-1).content[1].type,'image_url')
    verify.finish('done 已核对输入框，未提交')
    assert.match(await task, /原页画面核对完成，可直接报告：已核对输入框，未提交/)
    assert.equal(win.contentView.children[0].webContents,other)
    assert.match((await tool('operate',first)).error,/未找到/)
    assert.equal(await show('a'),guest)
    const stale = await bind(2)
    await guest.executeJavaScript("history.pushState({},'', '/next')")
    assert.match((await tool('operate',stale)).error,/未找到/)

    // An in-flight model must lose its input channel on takeover or cancellation.
    const takeover = tool('operate',await bind(3))
    const held = await next()
    assert.ok(await run('stateA.operation.preview.startsWith("data:image/png;")'))
    await run("api.action('a','takeover')")
    assert.match((await takeover).error,/已接管/)
    await until(() => held.response.destroyed)
    assert.equal(guest.debugger.isAttached(), false)
    const abort = new AbortController()
    const cancelled = client.callTool({name:'workspace_operate', arguments:await bind(4)}, undefined, {signal:abort.signal})
    const disconnected = await next()
    abort.abort()
    await assert.rejects(cancelled)
    await until(() => disconnected.response.destroyed && !guest.debugger.isAttached())
    assert.equal(await contents(guest),'输入42')

    // A delayed batch must not run on a different same-origin page.
    const navigate = tool('operate',await bind(5))
    const late = await next()
    await guest.executeJavaScript("history.pushState({},'', '/other')")
    late.finish('click 25 20\ntype 不能落下')
    const fresh = await next()
    assert.match(fresh.body.messages.at(-1).content[0].text,/已跳转/)
    fresh.finish('pause 请核对网页')
    assert.match(await navigate,/已暂停.+请核对网页/)
    assert.equal(await contents(guest),'输入42')

    const cross = tool('operate',await bind(6))
    await next()
    await guest.executeJavaScript("location.href='http://127.0.0.1:" + server.address().port + "/outside';void 0")
    assert.match((await cross).error,/跨站/)
    assert.equal(await contents(guest),'输入42')
    await guest.executeJavaScript("document.querySelector('input').type='password'")
    const credential = tool('operate',await bind(7))
    const typing = await next()
    typing.finish('click 20 15\ntype secret')
    assert.match((await credential).error,/凭据/)
    assert.equal(await contents(guest),'输入42')

    const popup = tool('operate',await bind(8))
    await next()
    await guest.executeJavaScript("window.open('/outside');void 0", true)
    assert.match((await popup).error,/新窗口/)
    await run("api.close('other')")

    // A same-origin document may replace the old renderer during the next screenshot.
    await guest.executeJavaScript(`
      document.body.innerHTML = '<button style="position:absolute;inset:0">Next</button>'
      document.querySelector('button').onclick = () => setTimeout(() => location.assign('/next'), 0)
      void 0
    `)
    const turn = tool('operate',await bind(9))
    const original = await next()
    original.finish('click 25 20')
    const landed = await next()
    assert.equal(new URL(guest.getURL()).pathname,'/next')
    assert.equal(landed.body.messages.at(-1).content[1].type,'image_url')
    landed.finish('done 已到下一页')
    assert.match(await turn,/已到下一页/)

    // Closing a parked tab must also dispose its hidden window and process.
    const closing = tool('operate',await bind(10))
    const last = await next()
    await run("api.close('a')")
    assert.match((await closing).error,/已关闭/)
    await until(() => guest.isDestroyed() && last.response.destroyed)
  } finally {
    server.close()
    server.closeAllConnections()
  }
}
module.exports = {checkOperations}
