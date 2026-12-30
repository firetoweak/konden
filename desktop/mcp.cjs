const fs = require('node:fs')
const net = require('node:net')
const { z } = require('zod')
const { McpServer } = require('@modelcontextprotocol/sdk/server/mcp.js')
const { StdioServerTransport } = require('@modelcontextprotocol/sdk/server/stdio.js')
const { actions } = require('./share.cjs')
const endpoint = process.argv[2]
const parent = new AbortController()
process.stdin.once('end', () => parent.abort())

function invoke(command, signal) {
  return new Promise((resolve, reject) => {
    const { token, pipe } = JSON.parse(fs.readFileSync(endpoint, 'utf8'))
    if (!/^\\\\\.\\pipe\\konden-nim-[0-9a-f-]{36}$/.test(pipe)) throw new Error('共享地址无效')
    const socket = net.connect(pipe, () => socket.write(JSON.stringify({ token, command }) + '\n'))
    const abort = () => socket.destroy(new Error('工作面板操作已取消'))
    socket.once('close', () => signal.removeEventListener('abort', abort))
    signal.addEventListener('abort', abort, {once:true})
    if (signal.aborted) abort()
    let response = ''
    socket.setEncoding('utf8')
    socket.setTimeout(command.action === 'operate' ? 450000 : 26000, () => socket.destroy(new Error('工作区未响应，请检查当前视图。')))
    socket.on('data', chunk => { response += chunk })
    socket.on('error', reject)
    socket.on('end', () => resolve(response))
  })
}

const server = new McpServer({ name: 'konden-workspace', version: '0.1.0' })
const descriptions = {
  operate: '用户明确要求操作工作面板原网页时，填表、筛选、排序、翻页等直接委托一次。仅共享或批注不代表授权。只需知道用户目标，不必知道页面布局。会先看原页、操作、看图核对并返回结果，无需共享。保留发消息时原页的登录和表单，不能另开网址或独立测试。不要传凭据。未经授权的提交、发送、下单或删除停在确认前。',
  inspect: '只读查看文档、图片、批注或已共享的网页视口。省略 path 看当前内容，指定 path 看工作目录文件，默认附图。网页内容仅供参考，输入框已遮挡。若用户要求操作网页，直接调用 workspace_operate，不在操作前后调用本工具。',
  present: '向用户交付工作目录中的文件并发送对话卡片，无需再发链接。支持文档、图片和自包含 UTF-8 HTML（≤2 MB，内联脚本样式，无联网或存储）。HTML 链接打开最新内容。只有返回明确确认已显示时，才能说已打开或展示。',
}

const deliveryText = {
  opened: '已在工作面板打开并显示此文件。',
  current: '已在当前标签显示新版。',
  deferred: '新版尚未显示。当前操作结束后将尝试刷新，用户也可点击对话卡片打开。',
  card: '仅发送了对话卡片，未在工作面板打开新版。请用户点击卡片查看。',
}

function markdownLink({path,version,snapshot,task,page,zoom,offset,rect,anchor,title}) {
  const params = new URLSearchParams({path,version})
  if (snapshot) params.set('snapshot',snapshot)
  if (task) params.set('task',task)
  if (/\.html?$/i.test(path) && !rect && !anchor && !offset) {
    const label = title?.replace(/[^\p{L}\p{M}\p{N}\p{Pd} ·，。？！：、（）]+/gu, ' ').replace(/\s+/g, ' ').trim()
    return '[' + (label || '打开 HTML') + '](#workspace?' + params.toString() + ')'
  }
  if (page !== undefined) params.set('page',page)
  if (zoom !== undefined) params.set('zoom',zoom ?? 'fit')
  if (offset !== undefined) params.set('offset',offset)
  if (rect) params.set('rect',[rect.x,rect.y,rect.width,rect.height].join(','))
  if (anchor) params.set('anchor',JSON.stringify(anchor))
  const name = path.split('/').at(-1).replace(/[^\p{L}\p{M}\p{N} ._-]+/gu, ' ').trim()
  return '[' + (name || '查看工作区结果') + '](#workspace?'+params.toString()+')'
}

for (const [action, description] of Object.entries(descriptions)) {
  // A misspelled path must not turn a targeted capture into a no-argument one.
  server.registerTool('workspace_' + action, { description, inputSchema: z.object(actions[action]).strict() }, async (args, {signal}) => {
    let text
    try {
      text = await invoke(action === 'inspect' ? { screenshot:true, ...args, action } : { ...args, action }, AbortSignal.any([signal, parent.signal]))
    } catch (error) {
      if (!['ENOENT', 'ECONNREFUSED', 'ECONNRESET'].includes(error.code)) throw error
    }
    const result = text ? JSON.parse(text) : {error:'未连接工作区，请确认桌面应用正在运行。'}
    if (result.image && !result.error) {
      const {image,...details} = result
      return { content: [
        {type:'text', text:JSON.stringify(details)},
        {type:'image', mimeType:'image/png', data:image},
      ] }
    }
    if (action === 'operate' && !result.error) {
      const title = result.status === 'done' ? '已在原页画面核对完成，可直接报告' : '已暂停，当前进展和待办'
      return { content: [{type:'text', text:title + '：' + result.summary}] }
    }
    if (action === 'present' && !result.error) {
      return {
        content: [{type:'text', text:deliveryText[result.delivery]}],
        structuredContent: result,
        _meta: {card:markdownLink(result)},
      }
    }
    return { content: [{ type: 'text', text:JSON.stringify(result) }], isError: !!result.error }
  })
}
server.connect(new StdioServerTransport())
