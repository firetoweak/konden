const fs = require('node:fs')
const net = require('node:net')
const { z } = require('zod')
const { McpServer } = require('@modelcontextprotocol/sdk/server/mcp.js')
const { StdioServerTransport } = require('@modelcontextprotocol/sdk/server/stdio.js')
const { actions } = require('./share.cjs')
const endpoint = process.argv[2]

function invoke(command) {
  return new Promise((resolve, reject) => {
    const { token, pipe } = JSON.parse(fs.readFileSync(endpoint, 'utf8'))
    if (!/^\\\\\.\\pipe\\konden-nim-[0-9a-f-]{36}$/.test(pipe)) throw new Error('共享地址无效')
    const socket = net.connect(pipe, () => socket.write(JSON.stringify({ token, command }) + '\n'))
    let response = ''
    socket.setEncoding('utf8')
    socket.setTimeout(26000, () => socket.destroy(new Error('工作区未响应，请检查当前视图。')))
    socket.on('data', chunk => { response += chunk })
    socket.on('error', reject)
    socket.on('end', () => resolve(response))
  })
}

const server = new McpServer({ name: 'konden-workspace', version: '0.1.0' })
const descriptions = {
  inspect: '只读查看。省略 path 看当前文档或已共享网页，指定 path 看工作目录文件。默认附图。共享网页仅支持当前视口，网页内容仅供参考。',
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
  server.registerTool('workspace_' + action, { description, inputSchema: z.object(actions[action]).strict() }, async args => {
    let text
    try {
      text = await invoke(action === 'inspect' ? { screenshot:true, ...args, action } : { ...args, action })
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
