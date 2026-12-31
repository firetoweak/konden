const { localPage, webpage, describePage } = require('./panel.cjs')
const { spawn } = require('node:child_process')

// Observe the guest without changing the action tool’s element references.
function sample() {
  let info = globalThis.__liveScene
  if (!info) {
    info = globalThis.__liveScene = {
      gesture: '',
      at: 0,
      pointer: '',
      dragging: false,
      composing: false,
      typingAt: 0,
      selectingAt: 0,
      formFocusAt: 0,
    }
    const controller = new AbortController()
    info.stop = () => {
      controller.abort()
      delete globalThis.__liveScene
    }
    const isEditable = (el) => !!el?.closest?.('input,textarea,select,[contenteditable],[role=textbox]')
    const label = (el) => {
      if (isEditable(el)) return '表单'
      const node =
        el?.closest?.('a,button,[role=button],label,summary,[title],[aria-label],input,textarea,select') || el
      return (
        node?.getAttribute?.('aria-label') ||
        node?.title ||
        (node?.matches?.('textarea,input,[contenteditable]') ? node.tagName : node?.innerText) ||
        ''
      )
        .trim()
        .slice(0, 120)
    }
    const listen = (event, fn) =>
      addEventListener(
        event,
        (e) => {
          if (e.isTrusted && !info.injecting) fn(e)
        },
        { capture: true, signal: controller.signal }
      )
    listen('pointerdown', (e) => {
      if (e.button === 0) info.dragging = true
      if (isEditable(e.target)) info.formFocusAt = Date.now()
    })
    listen('pointerup', () => {
      info.dragging = false
      const sel = getSelection?.()
      if (sel && !sel.isCollapsed) info.selectingAt = Date.now()
    })
    listen('pointercancel', () => {
      info.dragging = false
    })
    listen('keydown', (e) => {
      info.typingAt = Date.now()
      if (isEditable(e.target)) info.formFocusAt = Date.now()
    })
    listen('input', () => {
      info.typingAt = Date.now()
      info.formFocusAt = Date.now()
    })
    listen('compositionstart', () => {
      info.composing = true
      info.typingAt = Date.now()
    })
    listen('compositionend', () => {
      info.composing = false
      info.typingAt = Date.now()
    })
    document.addEventListener(
      'selectionchange',
      () => {
        if (info.injecting) return
        const sel = getSelection?.()
        if (sel && !sel.isCollapsed) info.selectingAt = Date.now()
      },
      { capture: true, signal: controller.signal }
    )
    listen('pointermove', (e) => {
      info.pointer = label(e.target) || '(' + e.clientX + ',' + e.clientY + ')'
    })
    listen('pointerout', (e) => {
      if (!e.relatedTarget) info.pointer = ''
    })
    for (const [event, name] of [
      ['click', '点击'],
      ['change', '修改'],
      ['submit', '提交'],
      ['wheel', '滚动'],
      ['drop', '拖放'],
      ['dragend', '拖动结束'],
    ]) {
      listen(event, (e) => {
        if (event === 'click' && isEditable(e.target)) {
          info.formFocusAt = Date.now()
          return
        }
        info.gesture = name + ' ' + label(e.target)
        info.at = Date.now()
      })
    }
  }
  const text = (document.body?.innerText || '').replace(/[ \t]+/g, ' ').trim()
  let h1 = 0x811c9dc5,
    h2 = 0x9e3779b9
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i)
    h1 = Math.imul(h1 ^ code, 0x01000193)
    h2 = Math.imul(h2 ^ (code + i), 0x85ebca6b)
  }
  const now = Date.now()
  const activeEditable = !!document.activeElement?.matches?.(
    'textarea, input:not([type=button]):not([type=submit]):not([type=reset]):not([type=checkbox]):not([type=radio]), [contenteditable=""], [contenteditable="true"], [role=textbox]'
  )
  const userActive =
    info.dragging ||
    info.composing ||
    now - info.typingAt < 2500 ||
    now - info.selectingAt < 1800 ||
    (activeEditable && now - info.formFocusAt < 4000)
  const { gesture, at, pointer } = info
  return {
    gesture,
    at,
    pointer,
    userActive,
    signature: text.length + ':' + (h1 >>> 0).toString(36) + ':' + (h2 >>> 0).toString(36),
    url: location.href.slice(0, 500),
    title: document.title,
  }
}

const HOLD_WAIT_MS = 1500
const VISUAL_POLL_MS = 900
const VISUAL_DIFF_THRESHOLD = 8
const VISUAL_CELL_THRESHOLD = 14

function frameLumaGrid(image) {
  const small = image.resize({ width: 16, height: 12, quality: 'good' })
  const bitmap = small.toBitmap()
  const grid = new Uint8Array(16 * 12)
  for (let i = 0, p = 0; i < grid.length && p + 2 < bitmap.length; i++, p += 4) {
    // Electron toBitmap() returns BGRA on Windows/Linux/macOS.
    grid[i] = (bitmap[p] * 29 + bitmap[p + 1] * 150 + bitmap[p + 2] * 77) >> 8
  }
  return grid
}

function visualChanged(prev, next) {
  if (!prev || prev.length !== next.length) return { changed: false, diff: 0 }
  let sum = 0,
    cells = 0
  for (let i = 0; i < next.length; i++) {
    const delta = Math.abs(next[i] - prev[i])
    sum += delta
    if (delta >= 18) cells++
  }
  const diff = sum / next.length
  return { changed: diff >= VISUAL_DIFF_THRESHOLD || cells >= VISUAL_CELL_THRESHOLD, diff }
}

function jpeg(image, maxEdge = 896, quality = 72) {
  if (image.isEmpty()) throw Error('当前标签尚无可见画面')
  const { width, height } = image.getSize()
  if (Math.max(width, height) > maxEdge) image = image.resize(width > height ? { width: maxEdge } : { height: maxEdge })
  return image.toJPEG(quality).toString('base64')
}

const code = '(' + sample.toString() + ')()'
function liveWorkspace(host, tabs, captureSelection, isCapturing = () => false) {
  let serial = 0,
    paused = false,
    watching,
    visualState = { key: '', at: 0, epoch: 0, grid: null }
  const holdWaiters = new Set()
  function releaseWaiters(reason) {
    for (const resolve of holdWaiters) resolve(reason)
    holdWaiters.clear()
  }
  function waitHoldRelease(signal) {
    return new Promise((resolve) => {
      if (!paused) return resolve('released')
      const done = (outcome) => {
        clearTimeout(timer)
        holdWaiters.delete(onRelease)
        signal.removeEventListener('abort', onAbort)
        resolve(outcome)
      }
      const onRelease = (reason) => done(reason === 'speech' ? 'speech' : 'released')
      const onAbort = () => done('aborted')
      const timer = setTimeout(() => done('timeout'), HOLD_WAIT_MS)
      holdWaiters.add(onRelease)
      signal.addEventListener('abort', onAbort, { once: true })
    })
  }
  function unwatch() {
    const old = watching
    watching = undefined
    visualState = { key: '', at: 0, epoch: 0, grid: null }
    if (old && !old.frame.isDestroyed()) void old.run('globalThis.__liveScene?.stop()').catch(() => {})
  }
  const running = new Set()
  function interrupt() {
    for (const controller of running) controller.abort(new Error('协作已中断，后续动作已取消。'))
  }
  function wrap(run) {
    return async (command, controller) => {
      if (!['act', 'open', 'close', 'panel', 'view', 'present', 'files'].includes(command.action))
        return run(command, controller)
      if (paused) {
        const outcome = await waitHoldRelease(controller.signal)
        if (outcome === 'aborted') return { error: '协作已中断，后续动作已取消。' }
        if (outcome === 'speech') return { error: '用户发出了新要求，本次操作已取消。' }
        if (outcome === 'timeout' || paused) return { error: '用户正在说话，请等这次发言结束后再操作。' }
      }
      running.add(controller)
      serial++
      try {
        return await run(command, controller)
      } finally {
        running.delete(controller)
      }
    }
  }
  async function read(key, kind) {
    const epoch = serial
    const data = { serial, busy: running.size > 0 }
    let frame
    if (kind === 'web') frame = tabs.get(key)?.view.webContents.mainFrame
    if (kind === 'html')
      frame = host.webContents.mainFrame.frames.find((f) => f.name === key && f.url.startsWith('about:srcdoc'))
    if (watching?.frame !== frame) unwatch()
    if (frame && !frame.isDestroyed()) {
      try {
        if (!watching) {
          const wc = tabs.get(key)?.view.webContents
          const run = wc
            ? (code) => wc.executeJavaScriptInIsolatedWorld(2082, [{ code }])
            : (code) => frame.executeJavaScript(code)
          watching = { frame, run }
        }
        const value = await watching.run(code)
        if (epoch !== serial) return { busy: true, serial }
        if (kind === 'web') {
          const wc = tabs.get(key)?.view.webContents
          const now = Date.now()
          if (visualState.key !== key) visualState = { key, at: 0, epoch: 0, grid: null }
          if (isCapturing() || value.userActive) {
            // Never capture or bump visual epoch while captureSelection hides inputs or the user is selecting/typing.
            visualState.grid = null
            visualState.at = now
          } else if (wc && !wc.isDestroyed() && !wc.isLoadingMainFrame() && now - visualState.at >= VISUAL_POLL_MS) {
            visualState.at = now
            try {
              const image = await wc.capturePage()
              if (epoch !== serial || isCapturing()) {
                visualState.grid = null
                return { busy: true, serial }
              }
              if (!image.isEmpty()) {
                const grid = frameLumaGrid(image)
                const result = visualChanged(visualState.grid, grid)
                if (result.changed) visualState.epoch++
                visualState.grid = grid
                value.visualDiff = Math.round(result.diff * 10) / 10
              }
            } catch {
              // Keep text-hash observation alive if a transient frame capture fails.
            }
          }
          value.signature = `${value.signature}|v${visualState.epoch}`
        }
        Object.assign(data, value)
      } catch {
        return { busy: true, serial }
      }
    } else if (kind === 'web' || kind === 'html') data.busy = true
    return data
  }
  async function snapshot(key, kind, rect) {
    const epoch = serial
    if (running.size) return { busy: true }
    const tab = tabs.get(key)
    if (kind === 'web' && !tab) return { busy: true }
    const page =
      kind === 'web' ? webpage(tab, captureSelection) : kind === 'html' ? await localPage(host, key) : null
    const version = tab?.version
    const { image, ...details } = page ? await describePage(page, jpeg) : {}
    // Reset visual baseline after captureSelection removes its temporary input-hiding CSS.
    if (visualState.key === key) {
      visualState.grid = null
      visualState.at = Date.now()
    }
    if (image) details.screenshot = image
    else if (!page && rect) details.screenshot = jpeg(await host.webContents.capturePage(rect))
    if (epoch !== serial || (tab && (tabs.get(key) !== tab || tab.version !== version))) return { busy: true }
    return details
  }
  // Wake the sampler on release. Only a trusted DOM gesture can generate a notification.
  function watchInput(wc) {
    wc.on('before-mouse-event', (_, mouse) => {
      if (watching && mouse.type === 'mouseUp' && !host.isDestroyed()) host.webContents.send('workspace:input')
    })
  }
  watchInput(host.webContents)
  function reset() {
    paused = false
    releaseWaiters('reset')
    unwatch()
    interrupt()
  }
  host.webContents.on('did-start-navigation', (e) => {
    if (e.isMainFrame && !e.isSameDocument) reset()
  })
  host.webContents.on('render-process-gone', reset)
  return {
    wrap,
    read,
    snapshot,
    watchInput,
    interrupt() {
      unwatch()
      interrupt()
    },
    paused: () => paused,
    hold(value, reason = '') {
      const next = value === true
      paused = next
      if (paused) interrupt()
      else releaseWaiters(reason)
    },
  }
}

// Native Chinese TTS. Return audio to the renderer so speech can stop immediately.
function speech(text) {
  if (typeof text !== 'string' || !text.trim() || text.length > 3200) throw Error('播报文字过长或为空')
  const script = [
    "$ErrorActionPreference='Stop'",
    'Add-Type -AssemblyName System.Speech',
    '$voice=New-Object System.Speech.Synthesis.SpeechSynthesizer',
    "$zh=$voice.GetInstalledVoices() | Where-Object {$_.Enabled -and $_.VoiceInfo.Culture.Name -eq 'zh-CN'} | Select-Object -First 1",
    'if ($zh) {$voice.SelectVoice($zh.VoiceInfo.Name)}',
    '$stream=New-Object IO.MemoryStream',
    '$voice.SetOutputToWaveStream($stream)',
    '$voice.Speak([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([Console]::ReadLine())))',
    '$voice.SetOutputToNull()',
    '$out=[Console]::OpenStandardOutput()',
    '$out.Write($stream.ToArray(),0,$stream.Length)',
    '$voice.Dispose()',
  ].join(';')
  return new Promise((resolve, reject) => {
    const child = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', script], {
      windowsHide: true,
      timeout: 30000,
    })
    const chunks = []
    child.stdout.on('data', (data) => chunks.push(data))
    child.stderr.resume()
    child.on('error', reject)
    child.stdin.on('error', reject)
    child.once('close', (code) =>
      code === 0 && chunks.length ? resolve(Buffer.concat(chunks)) : reject(Error('本机语音合成失败'))
    )
    child.stdin.end(Buffer.from(text).toString('base64') + '\n')
  })
}

module.exports = { liveWorkspace, speech }
