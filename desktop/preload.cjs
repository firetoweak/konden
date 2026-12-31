const { contextBridge, ipcRenderer } = require('electron')

function subscribe(channel) {
  return callback => {
    const listener = (_event, value) => callback(value)
    ipcRenderer.on(channel, listener)
    return () => ipcRenderer.removeListener(channel, listener)
  }
}

function onDocument(handler) {
  const listener = async (_event, id, command) => {
    try {
      const result = await handler(command)
      ipcRenderer.send('document:result', id, result)
    } catch (error) {
      console.error(error)
      ipcRenderer.send('document:result', id, {error:'文档操作未能确认，请检查当前文件。'})
    }
  }
  ipcRenderer.on('document:request', listener)
  ipcRenderer.send('document:ready', true)
  return () => {
    ipcRenderer.removeListener('document:request', listener)
    ipcRenderer.send('document:ready', false)
  }
}

const agent = new URL(location.href).searchParams.get('workspace-agent') === '1'
if (!agent) {
  window.addEventListener('DOMContentLoaded', () => {
    const root = document.documentElement
    const attribute = 'data-mantine-color-scheme'
    const syncTheme = () => ipcRenderer.send('window:theme', root.getAttribute(attribute))
    new MutationObserver(syncTheme).observe(root, { attributeFilter: [attribute] })
    syncTheme()
  })
}

contextBridge.exposeInMainWorld('workBrowser', agent ? { onDocument } : {
  onDocument,
  onInput: subscribe('workspace:input'),
  snapshot: (key,kind,bounds) => ipcRenderer.invoke('workspace', 'snapshot', key, kind, bounds),
  scene: (key,kind) => ipcRenderer.invoke('workspace', 'scene', key, kind),
  interrupt: () => ipcRenderer.invoke('workspace', 'interrupt', ''),
  hold: (value, reason) => ipcRenderer.invoke('workspace', 'hold', '', value, reason),
  speak: text => ipcRenderer.invoke('workspace', 'speak', '', text),
  chooseFiles: path => ipcRenderer.invoke('workspace', 'choose-files', '', path),
  openExternal: url => ipcRenderer.invoke('workspace', 'open-external', '', url),
  capture: bounds => ipcRenderer.invoke('workspace', 'capture', '', null, bounds),
  show: (key, url, bounds) => ipcRenderer.invoke('workspace', 'show', key, url, bounds),
  hide: key => ipcRenderer.invoke('workspace', 'hide', key),
  close: key => ipcRenderer.invoke('workspace', 'close', key),
  navigate: (key, url) => ipcRenderer.invoke('workspace', 'navigate', key, url),
  action: (key, action, value) => ipcRenderer.invoke('workspace', 'action', key, action, value),
  onOpened: subscribe('workspace:opened'),
  onClosed: subscribe('workspace:closed'),
  onMark: subscribe('workspace:mark'),
  onState: subscribe('workspace:state'),
})
