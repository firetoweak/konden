const { randomUUID } = require('node:crypto')
const fs = require('node:fs')
const net = require('node:net')
const path = require('node:path')
const { z } = require('zod')

const endpoint = process.env.KONDEN_DESKTOP_LINK
const workspacePath = z.string().min(1).max(2048).refine(value =>
  value.trim() === value && !/[:\\\x00-\x1f]/.test(value) &&
  value.split('/').every(part => part && part !== '.' && part !== '..'),
  '请使用工作区内以正斜杠分隔的相对文件路径。')
const fraction = z.number().min(0).max(1)
const extent = z.number().positive().max(1)
const rect = z.object({x:fraction, y:fraction, width:extent, height:extent}).strict()
  .refine(r => r.x + r.width <= 1 && r.y + r.height <= 1, '选区必须位于页面内。')
const page = z.number().int().min(1).max(Number.MAX_SAFE_INTEGER)
const anchor = z.object({
  selector:z.string().max(384).regex(/^[^\x00-\x1f]+$/).refine(value=>!!value.trim()),
  text:z.string().max(160).regex(/^[^\x00-\x1f]*$/), inset:fraction.optional(),
}).strict()
const placement = {
  page: page.optional().describe('从 1 开始的页码、幻灯片序号或工作表序号。DOCX 按预览分页。'),
  zoom: z.number().min(0.25).max(4).nullable().optional().describe('缩放倍数，1 为原尺寸，null 为适宽。'),
  offset: fraction.optional().describe('页内纵向位置，0 为页首，1 为页底。有 rect 时优先定位到选区。'),
  rect: rect.optional().describe('定位并标出选区。原点为整页左上角，x、width 按页宽，y、height 按页高，取 0 到 1 的比例。请勿填截图像素。'),
  anchor: anchor.optional().describe('仅 HTML。原样使用批注的 selector、text 和可选 inset。优先于 rect。'),
}
const version = z.string().min(1).max(128).regex(/^[^\x00-\x1f]+$/)
const expectedVersion = version.optional()
  .describe('仅接受指定文件版本时原样传入，含引号。默认最新版。')
const snapshot = z.string().regex(/^[a-f0-9]{64}$/)
const task = z.string().regex(/^command_[0-9a-f]{32}$/, '请原样使用外部任务通知中的 task。')
const position = z.object({
  snapshot:snapshot.optional(), task:task.optional(),
  path:workspacePath, name:z.string().min(1), version:z.string().min(1), title:z.string().max(90).optional(),
  page:page.optional(), pages:page.optional(), zoom:z.number().finite().positive().nullable().optional(),
  offset:fraction.optional(), rect:rect.optional(), anchor:anchor.optional(),
  delivery:z.enum(['opened','current','card','deferred']).optional(),
})
const documentResult = z.union([position, z.object({error:z.string().min(1)})])
const actions = {
  inspect: {
    path: workspacePath.optional().describe('工作目录内的相对路径，用 / 分隔。省略则查看当前文档或用户已共享的网页。'),
    version: expectedVersion, ...placement,
    snapshot: snapshot.optional().describe('仅非 HTML 文档可查看历史结果，原样传入批注或交付中的 path、version、snapshot 和已有的 task。'),
    task: task.optional().describe('仅随关联了外部助手的 snapshot 一起传入。'),
    screenshot: z.boolean().optional().describe('默认附图，false 只取位置或网页文字。文档独立渲染，交互状态以批注截图为准。'),
  },
  operate: {
    goal: z.string().trim().min(1).max(4096).describe('用户交办的任务目标、必要数据和停止条件。'),
    delivery: z.string().min(1),
    model: z.string().min(1),
    effort: z.string().nullable(),
  },
  present: {
    path: workspacePath.describe('已完成的工作区文件，相对工作目录，用 / 分隔。后续修改沿用同一路径。'),
    replaces: workspacePath.optional().describe('另存新版时对应的原文件相对路径。单一批注文件默认沿用。仅在用户仍查看原文件时替换当前标签，不改磁盘原件。'),
    task: task.optional().describe('可选的来源任务编号。可确认唯一来源时自动关联，不指定后续执行者。'),
    version: expectedVersion, ...placement,
  },
}
const request = z.discriminatedUnion('action', Object.entries(actions).map(([name, fields]) =>
  z.object({ action: z.literal(name), ...fields }).strict()))

// Run only in the granted page's isolated world. Read visible text nodes,
// never form values, subframes, URL parameters or the user's annotation UI.
function readPage() {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  const range = new Range()
  // A visible line does not grant the rest of the same text node. Split
  // only ranges crossing the viewport or a scroll container's edge.
  function fragment(node, start, end, clip) {
    range.setStart(node, start)
    range.setEnd(node, end)
    const r = range.getBoundingClientRect()
    if (!r.width || !r.height || r.bottom <= clip.top || r.top >= clip.bottom ||
        r.right <= clip.left || r.left >= clip.right) return ''
    if (end - start === 1 || (r.left >= clip.left && r.right <= clip.right &&
        r.top >= clip.top && r.bottom <= clip.bottom)) return node.data.slice(start,end)
    let mid = Math.floor((start + end) / 2)
    if (/[\uDC00-\uDFFF]/.test(node.data[mid])) mid++
    if (mid === end) return node.data.slice(start,end)
    return fragment(node,start,mid,clip) + fragment(node,mid,end,clip)
  }
  const lines = []
  for (let node; (node = walker.nextNode());) {
    const el = node.parentElement
    if (!node.data.trim() || el.closest('input,textarea,select,[contenteditable],[role=textbox],iframe,object,embed,script,style,noscript')) continue
    if (!el.checkVisibility({opacityProperty:true,visibilityProperty:true})) continue
    const clip = {left:0, top:0, right:innerWidth, bottom:innerHeight}
    for (let parent = el; parent; parent = parent.parentElement) {
      const style = getComputedStyle(parent)
      if (style.overflowX === 'visible' && style.overflowY === 'visible') continue
      const box = parent.getBoundingClientRect()
      if (style.overflowX !== 'visible') {
        clip.left = Math.max(clip.left,box.left)
        clip.right = Math.min(clip.right,box.right)
      }
      if (style.overflowY !== 'visible') {
        clip.top = Math.max(clip.top,box.top)
        clip.bottom = Math.min(clip.bottom,box.bottom)
      }
    }
    if (clip.left >= clip.right || clip.top >= clip.bottom) continue
    const visible = fragment(node,0,node.length,clip).trim()
    if (visible) lines.push(visible)
  }
  const text = lines.join('\n')
  return {kind:'web',scope:'仅当前共享视口。文字和截图均已排除输入框和嵌入页面，不能据此判断是否已填写。',title:document.title.slice(0,180),page:(location.origin+location.pathname).slice(0,512),text}
}

function listen(current, document, captureSelection, operate) {
  const token = randomUUID()
  const pipe = '\\\\.\\pipe\\konden-nim-' + randomUUID()
  let closed = false

  async function run(command, controller) {
    if (command.action === 'operate') return operate(command, controller)
    if (command.action !== 'inspect' || command.path !== undefined) return document(command)
    const grant = current()
    if (!grant) return document(command)
    if (grant.error) return grant
    if (Object.keys(command).some(key => key !== 'action' && key !== 'screenshot')) {
      return {error:'网页只支持查看当前画面。要定位文档，请指定工作区文件 path。'}
    }
    const stale = {error:'网页共享状态已变化，请重新查看。'}
    try {
      const result = await grant.wc.executeJavaScriptInIsolatedWorld(2071,[{code:'('+readPage.toString()+')()'}])
      if (closed || current() !== grant) return stale
      if (command.screenshot) {
        const image = await captureSelection(grant.wc)
        if (closed || current() !== grant) return stale
        result.image = image.slice('data:image/png;base64,'.length)
      }
      return result
    } catch (error) {
      if (closed || current() !== grant) return stale
      throw error
    }
  }

  const server = net.createServer(socket => {
    socket.setTimeout(5000, () => socket.destroy())
    socket.on('error', () => socket.destroy())
    socket.setEncoding('utf8')
    let input = ''
    socket.on('data', function receive(chunk) {
      input += chunk
      if (input.length > 32768) return socket.destroy()
      if (!input.includes('\n')) return
      socket.off('data', receive)
      let message
      try { message = JSON.parse(input) } catch { return socket.destroy() }
      if (closed || message?.token !== token) return socket.destroy()
      const parsed = request.safeParse(message.command)
      if (!parsed.success) return socket.destroy()
      socket.setTimeout(0)
      const controller = new AbortController()
      socket.once('close', () => controller.abort('连接已断开'))
      run(parsed.data, controller).then(
        result => socket.end(JSON.stringify(result)),
        error => {
          console.error(error)
          socket.end(JSON.stringify({ error: '未能确认操作结果，请先检查当前视图。' }))
        })
    })
  })
  if (!endpoint || !path.isAbsolute(endpoint)) throw new Error('请使用 scripts/start.ps1 启动工作区')
  server.listen(pipe, () => {
    if (!closed) fs.writeFileSync(endpoint, JSON.stringify({ token, pipe }))
  })
  function cleanup() {
    closed = true
    server.close()
    if (fs.existsSync(endpoint) && JSON.parse(fs.readFileSync(endpoint, 'utf8')).token === token) {
      fs.unlinkSync(endpoint)
    }
  }
  return cleanup
}

module.exports = { actions, documentResult, listen }
