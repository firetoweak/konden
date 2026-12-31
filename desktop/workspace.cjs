const { randomUUID } = require('node:crypto')
const fs = require('node:fs')
const net = require('node:net')
const path = require('node:path')
const { z } = require('zod')

const endpoint = process.env.KONDEN_DESKTOP_LINK
const workspacePath = z
  .string()
  .min(1)
  .max(2048)
  .refine(
    (value) =>
      value.trim() === value &&
      !/[:\\\x00-\x1f]/.test(value) &&
      value.split('/').every((part) => part && part !== '.' && part !== '..'),
    '请使用工作区内以正斜杠分隔的相对文件路径。'
  )
const fraction = z.number().min(0).max(1)
const extent = z.number().positive().max(1)
const rect = z
  .object({ x: fraction, y: fraction, width: extent, height: extent })
  .strict()
  .refine((r) => r.x + r.width <= 1 && r.y + r.height <= 1, '选区必须位于页面内。')
const page = z.number().int().min(1).max(Number.MAX_SAFE_INTEGER)
const anchor = z
  .object({
    selector: z
      .string()
      .max(384)
      .regex(/^[^\x00-\x1f]+$/)
      .refine((value) => !!value.trim()),
    text: z
      .string()
      .max(160)
      .regex(/^[^\x00-\x1f]*$/),
    inset: fraction.optional(),
  })
  .strict()
const placement = {
  page: page.optional().describe('从 1 开始的页码、幻灯片序号或工作表序号。DOCX 按预览分页。'),
  zoom: z.number().min(0.25).max(4).nullable().optional().describe('缩放倍数，1 为原尺寸，null 为适宽。'),
  offset: fraction.optional().describe('页内纵向位置，0 为页首，1 为页底。有 rect 时优先定位到选区。'),
  rect: rect
    .optional()
    .describe(
      '定位并标出选区。原点为整页左上角，x、width 按页宽，y、height 按页高，取 0 到 1 的比例。请勿填截图像素。'
    ),
  anchor: anchor.optional().describe('仅 HTML。原样使用批注的 selector、text 和可选 inset。优先于 rect。'),
}
const version = z
  .string()
  .min(1)
  .max(128)
  .regex(/^[^\x00-\x1f]+$/)
const expectedVersion = version.optional().describe('仅接受指定文件版本时原样传入，含引号。默认最新版。')
const snapshot = z.string().regex(/^[a-f0-9]{64}$/)
const task = z.string().regex(/^command_[0-9a-f]{32}$/, '请原样使用外部任务通知中的 task。')
const position = z.object({
  snapshot: snapshot.optional(),
  task: task.optional(),
  path: workspacePath,
  name: z.string().min(1),
  version: z.string().min(1),
  title: z.string().max(90).optional(),
  page: page.optional(),
  pages: page.optional(),
  zoom: z.number().finite().positive().nullable().optional(),
  offset: fraction.optional(),
  rect: rect.optional(),
  anchor: anchor.optional(),
  delivery: z.enum(['opened', 'current', 'card', 'deferred']).optional(),
})
const documentResult = z.union([position, z.object({ error: z.string().min(1) })])
const tab = z.string().min(1).describe('工作区返回的标签标识，原样使用。')
const url = z.url({ protocol: /^https?$/ })
const screenshot = z
  .boolean()
  .optional()
  .describe('设为 true 附上当前画面。网页和运行中的 HTML 默认返回文字和交互元素。')
const coord = z.number().min(0).max(1000)
const crop = z
  .object({
    x: coord,
    y: coord,
    width: z.number().positive().max(1000),
    height: z.number().positive().max(1000),
  })
  .strict()
  .refine((r) => r.x + r.width <= 1000 && r.y + r.height <= 1000, '裁剪区域必须位于视口内。')
const target = z.union([z.number().int().positive(), z.object({ x: coord, y: coord }).strict()])
const step = z.union([
  z.object({ click: target }).strict(),
  z.object({ type: z.string(), element: z.number().int().positive().optional() }).strict(),
  z
    .object({
      press: z.enum(['Enter', 'Escape', 'Tab', 'Backspace', 'ArrowUp', 'ArrowDown', 'ArrowRight', 'ArrowLeft']),
    })
    .strict(),
  z.object({ scroll: z.number().int() }).strict(),
  z
    .object({
      wait: z.number().int().min(100).max(5000).describe('等待页面异步响应的毫秒数（100–5000），可被用户新发言中断。'),
    })
    .strict(),
  z.object({ navigate: url }).strict(),
  z
    .object({
      project: z
        .union([workspacePath, z.literal('.'), z.null()])
        .describe('本地开发页关联的工作区目录，根目录用 .，解除关联用 null。'),
    })
    .strict(),
  z.object({ chooseProject: z.literal(true).describe('为用户打开本机项目目录选择框。') }).strict(),
  z
    .object({ annotation: z.enum(['start', 'cancel']).describe('让用户在当前网页选择批注区域，或取消选择。') })
    .strict(),
  z.object({ history: z.enum(['back', 'forward', 'reload']) }).strict(),
  z
    .object({ drag: z.object({ x: coord, y: coord, toX: coord, toY: coord }).strict() })
    .strict(),
])
const actions = {
  tabs: {},
  realtime: { enabled: z.boolean().optional() },
  close: { tab: z.union([tab, z.array(tab).min(1)]).describe('一个或多个要关闭的标签标识。') },
  panel: {
    visible: z.boolean().optional(),
    width: z.number().int().min(30).max(68).optional().describe('面板宽度百分比，默认宽度为 48。'),
    move: z
      .object({ tab, position: page.describe('从 1 开始的目标位置。') })
      .strict()
      .optional(),
  },
  files: {
    chooseLocal: z.boolean().optional().describe('设为 true 为用户打开系统文件选择框。选择完成后用 tabs 查看。'),
    directory: z.union([workspacePath, z.literal('.')]).optional(),
    query: z.string().optional(),
    foreground: z.boolean().optional().describe('设为 true 同时为用户展示文件列表。'),
  },
  view: {
    tab,
    ...placement,
    text: z.string().max(20000).optional().describe('仅 mode=edit 可提供完整草稿内容。更长文件请用文件工具编辑。'),
    mode: z
      .enum([
        'reload',
        'run',
        'select',
        'source',
        'preview',
        'online',
        'offline',
        'edit',
        'save',
        'saveCopy',
        'finish',
        'download',
      ])
      .optional(),
    lines: z.object({ start: page, end: page }).strict().optional().describe('展示源码行范围，首行是 1。'),
  },
  open: {
    url: url.optional(),
    path: workspacePath.optional(),
    tab: tab.optional(),
    attachment: z.string().min(1).optional(),
    foreground: z.boolean().optional().describe('默认展示给用户。后台查资料时设为 false。'),
    screenshot,
  },
  act: {
    tab,
    actions: z
      .array(step)
      .min(1)
      .max(12)
      .describe(
        '按顺序执行。click 用元素编号或 0..1000 归一化视口坐标（左上角 0,0，右下角 1000,1000）；drag 同用 0..1000；type 追加文字；wait 等待 100–5000 毫秒；scroll 按像素上下滚动，正值向下。跳转后按新画面再决定。'
      ),
    screenshot,
  },
  inspect: {
    tab: tab.optional(),
    path: workspacePath.optional().describe('工作目录里的相对路径。看正在运行的 HTML 请用 tab。'),
    version: expectedVersion,
    ...placement,
    crop: crop
      .optional()
      .describe('仅网页和运行中 HTML。用 0..1000 归一化视口坐标指定局部高清放大区域，会自动附带局部高清截图。'),
    snapshot: snapshot
      .optional()
      .describe('仅非 HTML 文档可查看历史结果，原样传入批注或交付中的 path、version、snapshot 和已有的 task。'),
    task: task.optional().describe('仅随关联了外部助手的 snapshot 一起传入。'),
    screenshot,
  },
  present: {
    path: workspacePath.describe('已完成的工作区文件，相对工作目录，用 / 分隔。后续修改沿用同一路径。'),
    replaces: workspacePath
      .optional()
      .describe(
        '另存新版时对应的原文件相对路径。单一批注文件默认沿用。仅在用户仍查看原文件时替换当前标签，不改磁盘原件。'
      ),
    task: task.optional().describe('可选的来源任务编号。可确认唯一来源时自动关联，不指定后续执行者。'),
    version: expectedVersion,
    ...placement,
  },
}
const request = z.discriminatedUnion(
  'action',
  Object.entries(actions).map(([name, fields]) => z.object({ action: z.literal(name), ...fields }).strict())
)

function listen(run) {
  const token = randomUUID()
  const pipe = '\\\\.\\pipe\\konden-nim-' + randomUUID()
  let closed = false

  const server = net.createServer((socket) => {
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
      try {
        message = JSON.parse(input)
      } catch {
        return socket.destroy()
      }
      if (closed || message?.token !== token) return socket.destroy()
      const parsed = request.safeParse(message.command)
      if (!parsed.success) return socket.destroy()
      socket.setTimeout(0)
      const controller = new AbortController()
      socket.once('close', () => controller.abort(new Error('连接已断开')))
      run(parsed.data, controller).then(
        (result) => socket.end(JSON.stringify(result)),
        (error) => {
          console.error(error)
          socket.end(JSON.stringify({ error: '未能确认操作结果，请先检查当前视图。' }))
        }
      )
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
