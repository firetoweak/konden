// One task owns the original view until the last input has settled.
const { spawn } = require('node:child_process')
const { once } = require('node:events')
const path = require('node:path')
const { createInterface } = require('node:readline')
const { withBackgroundPage } = require('./background.cjs')

async function drive(tab, { goal, model, effort }, controller) {
  const wc = tab.view.webContents
  const { signal } = controller
  const { origin } = tab.operation
  let frameVersion, previous, scaleX, scaleY, skipped = false
  const check = () => {
    if (wc.isDestroyed() || !URL.canParse(wc.getURL()) || new URL(wc.getURL()).origin !== origin) controller.abort('网页已关闭或离开原网站')
    signal.throwIfAborted()
  }
  const beforeInput = () => {
    check()
    if (tab.version !== frameVersion) {
      controller.abort('输入期间页面发生跳转，请核对已执行的操作')
      signal.throwIfAborted()
    }
  }

  return withBackgroundPage(tab.view, async page => {
    check()
    const child = spawn(process.env.KONDEN_DESKTOP_PYTHON, ['-u', '-X', 'utf8', '-m', 'konden.mcp.workspace_actor'], {
      cwd: path.resolve(__dirname, '..'), windowsHide: true, stdio: ['pipe','pipe','inherit'],
    })
    const stop = () => {
      child.stdin.end()
      if (child.exitCode === null && !child.killed) child.kill()
    }
    const lines = createInterface({input: child.stdout, crlfDelay: Infinity})
    child.stdin.on('error', () => controller.abort('网页执行连接已关闭'))
    child.on('error', () => controller.abort('未能运行网页操作，请检查本机安装'))
    signal.addEventListener('abort', stop, {once:true})
    const send = value => child.stdin.write(JSON.stringify(value) + '\n')
    try {
      send({goal, model, effort})
      for await (const line of lines) {
        check()
        const { op, args, result } = JSON.parse(line)
        if (op === 'capture') {
          let image, viewport
          for (;;) {
            if (wc.isLoadingMainFrame()) await once(wc, 'did-stop-loading', {signal})
            check()
            frameVersion = tab.version
            image = await page.capture()
            check()
            if (!image || frameVersion !== tab.version) continue
            viewport = await wc.executeJavaScriptInIsolatedWorld(101, [{code:'[innerWidth,innerHeight]'}])
            check()
            if (frameVersion === tab.version) break
          }
          const [width, height] = [image.readUInt32BE(16), image.readUInt32BE(20)]
          const [w,h] = viewport
          // CDP consumes viewport CSS coordinates. Screenshots use physical pixels.
          scaleX = w / width
          scaleY = h / height
          const png = previous?.equals(image) ? null : image.toString('base64')
          if (png) {
            previous = image
            tab.operation.preview = 'data:image/png;base64,' + png
            tab.emit()
          }
          send({width, height, png, skipped})
          skipped = false
        } else if (op === 'result') {
          if (tab.version !== frameVersion) return {error:'画面已变化，操作结果尚未确认。'}
          return result
        } else if (frameVersion !== tab.version) {
          skipped = true
        } else if (op === 'type') {
          await page.type(args[0])
        } else if (op === 'click' || op === 'drag' || op === 'scroll') {
          await page[op](...args.map((n, i) => n * (i === 0 || (op === 'drag' && i === 2) ? scaleX : scaleY)))
        } else {
          throw Error('未知网页操作')
        }
      }
      return {error:'网页操作中断，结果未确认。请核对原页，不要重复提交。'}
    } finally {
      signal.removeEventListener('abort', stop)
      lines.close()
      stop()
    }
  }, beforeInput, reason => controller.abort(reason))
}

module.exports = { drive }
