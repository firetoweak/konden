// Adapted from Nimbalyst 534f67f browserPageInfoScript.ts and BrowserSessionService.ts.
// Copyright (c) 2024-2026 Nimbalyst Inc. (MIT, see Nimbalyst.LICENSE).
// Runs in the selected page, independently of which tab currently has focus.
function readPage(first = 1) {
  // An inactive HTML tab keeps its frame, but Chromium stops laying it out.
  const noLayout = !document.documentElement.getClientRects().length
  const inDocument = (el) => {
    for (let node = el; node; node = node.parentElement) {
      const style = getComputedStyle(node)
      if (node.hidden || style.visibility === 'hidden' || style.display === 'none' || style.opacity === '0')
        return false
    }
    return true
  }
  const sel =
    'a[href], button, input, textarea, select, [role=button], [role=link], [onclick], [role=tab], [role=checkbox], summary, [contenteditable=""], [contenteditable="true"]'
  const isVisible = (el) => {
    if (noLayout) return inDocument(el)
    const r = el.getBoundingClientRect()
    if (r.width <= 0 || r.height <= 0) return false
    return el.checkVisibility({ opacityProperty: true, visibilityProperty: true })
  }
  /** Input types whose value is an author-written caption, not user input. */
  const CAPTION_TYPES = ['submit', 'button', 'reset']
  const attr = (el, name) => el.getAttribute(name) || ''
  const isCaptionInput = (tag, type) => tag === 'input' && CAPTION_TYPES.indexOf(type) !== -1
  /**
   * A label for the element -- never its value. Form controls skip the
   * innerText branch entirely: an input has none, and a textarea's innerText is
   * its default value.
   */
  const labelFor = (el, tag, type) => {
    if (el.isContentEditable || el.matches('[role=textbox]'))
      return attr(el, 'aria-label') || attr(el, 'title') || tag
    if (tag === 'select') {
      const opt = el.options ? el.options[el.selectedIndex] : null
      const optText = opt ? (opt.textContent || '').trim() : ''
      if (optText) return optText
    } else if (isCaptionInput(tag, type)) {
      const caption = (el.value || '').trim()
      if (caption) return caption
    } else if (tag !== 'input' && tag !== 'textarea') {
      const own = (el.innerText || '').trim()
      if (own) return own
    }
    const labelled = el.labels && el.labels[0]
    const labelText = labelled ? (labelled.innerText || labelled.textContent || '').trim() : ''
    if (labelText) return labelText
    return (attr(el, 'aria-label') || attr(el, 'title') || attr(el, 'placeholder') || attr(el, 'name')).trim()
  }

  const visible = (el) => {
    const r = el.getBoundingClientRect()
    return r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth
  }
  const nativeElements = [...document.querySelectorAll(sel)].filter(isVisible)
  const nativeSet = new Set(nativeElements)
  const pointerCandidates = []
  if (!noLayout) {
    const maxArea = innerWidth * innerHeight * 0.35
    const extraSel = 'div, span, li, svg, img, i, p, section, article, label, a:not([href])'
    for (const el of document.querySelectorAll(extraSel)) {
      if (nativeSet.has(el) || !visible(el) || !isVisible(el)) continue
      if (getComputedStyle(el).cursor !== 'pointer') continue
      const r = el.getBoundingClientRect()
      if (r.width * r.height > maxArea || (r.width > innerWidth * 0.85 && r.height > innerHeight * 0.45)) continue
      const text = (el.innerText || '').trim()
      const meta = (attr(el, 'aria-label') || attr(el, 'title')).trim()
      const hasIcon = !!(el.matches('svg, img') || el.querySelector('svg, img'))
      if (!text && !meta && !(hasIcon && r.width >= 12 && r.width <= 120 && r.height >= 12 && r.height <= 120)) continue
      if (text.length > 160) continue
      pointerCandidates.push({ el, area: r.width * r.height })
    }
    pointerCandidates.sort((a, b) => a.area - b.area)
  }
  const selectedPointer = []
  for (const { el } of pointerCandidates) {
    // Skip wrappers that contain an already-selected interactive element, or children inside a native control.
    if (nativeElements.some((n) => el.contains(n) || n.contains(el))) continue
    if (selectedPointer.some((p) => el.contains(p))) continue
    selectedPointer.push(el)
  }
  const elements = nativeElements.concat(selectedPointer)
  const sorted = elements.filter(visible).concat(elements.filter((el) => !visible(el)))
  // References address the same DOM node until the page replaces it.
  const state = (globalThis.__kondenTargets ??= { ids: new WeakMap(), next: first })
  state.nodes = new Map()
  const norm = (value, limit) => Math.max(0, Math.min(1000, Math.round((value / Math.max(1, limit)) * 1000)))
  const items = sorted.slice(0, 90).map((el) => {
    if (!state.ids.has(el)) state.ids.set(el, state.next++)
    const id = state.ids.get(el)
    const tag = el.tagName.toLowerCase(),
      type = (el.type || '').toLowerCase()
    const rawLabel = labelFor(el, tag, type).replace(/\s+/g, ' ').slice(0, 100)
    const label = rawLabel || (el.matches('svg, img') || el.querySelector('svg, img') ? 'icon' : '')
    state.nodes.set(id, { el, label })
    const role = (attr(el, 'role') || (tag === 'a' ? 'link' : nativeSet.has(el) ? tag : 'button')).slice(0, 80)
    const item = { id, role, label }
    if (['checkbox', 'radio'].includes(type)) item.checked = el.checked
    else if (tag === 'textarea' || (tag === 'input' && !isCaptionInput(tag, type))) item.filled = !!el.value
    if (el.matches(':disabled, [aria-disabled=true]')) item.disabled = true
    if (!noLayout) {
      if (!visible(el)) item.outside = true
      else {
        const r = el.getBoundingClientRect()
        const left = Math.max(r.left, 0),
          right = Math.min(r.right, innerWidth)
        const top = Math.max(r.top, 0),
          bottom = Math.min(r.bottom, innerHeight)
        if (right > left && bottom > top) item.center = [norm((left + right) / 2, innerWidth), norm((top + bottom) / 2, innerHeight)]
      }
    }
    return item
  })
  const walker = document.createTreeWalker(document.body ?? document.documentElement, NodeFilter.SHOW_TEXT)
  const range = new Range()
  // Split only text that crosses a viewport or scroll container edge.
  function fragment(node, start, end, clip) {
    range.setStart(node, start)
    range.setEnd(node, end)
    const r = range.getBoundingClientRect()
    if (
      !r.width ||
      !r.height ||
      r.bottom <= clip.top ||
      r.top >= clip.bottom ||
      r.right <= clip.left ||
      r.left >= clip.right
    )
      return ''
    if (
      end - start === 1 ||
      (r.left >= clip.left && r.right <= clip.right && r.top >= clip.top && r.bottom <= clip.bottom)
    )
      return node.data.slice(start, end)
    let mid = Math.floor((start + end) / 2)
    if (/[\uDC00-\uDFFF]/.test(node.data[mid])) mid++
    if (mid === end) return node.data.slice(start, end)
    return fragment(node, start, mid, clip) + fragment(node, mid, end, clip)
  }
  const lines = []
  for (let node; (node = walker.nextNode()); ) {
    const el = node.parentElement
    if (
      !node.data.trim() ||
      el.closest(
        'input,textarea,select,[contenteditable],[role=textbox],iframe,object,embed,script,style,noscript'
      )
    )
      continue
    if (noLayout) {
      if (inDocument(el)) lines.push(node.data.trim())
      continue
    }
    if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue
    const clip = { left: 0, top: 0, right: innerWidth, bottom: innerHeight }
    for (let parent = el; parent; parent = parent.parentElement) {
      const style = getComputedStyle(parent)
      if (style.overflowX === 'visible' && style.overflowY === 'visible') continue
      const box = parent.getBoundingClientRect()
      if (style.overflowX !== 'visible') {
        clip.left = Math.max(clip.left, box.left)
        clip.right = Math.min(clip.right, box.right)
      }
      if (style.overflowY !== 'visible') {
        clip.top = Math.max(clip.top, box.top)
        clip.bottom = Math.min(clip.bottom, box.bottom)
      }
    }
    if (clip.left >= clip.right || clip.top >= clip.bottom) continue
    const visible = fragment(node, 0, node.length, clip).trim()
    if (visible) lines.push(visible)
  }
  const text = lines.join('\n')
  const result = {
    title: document.title,
    viewport: [innerWidth, innerHeight],
    scrollY: Math.round(scrollY),
    text,
    elements: items,
    next: state.next,
  }
  if (noLayout) result.view = '后台 HTML，可按元素编号点击。看图、输入或使用坐标前请先展示。'
  if (elements.length > items.length) result.truncated = true
  return result
}

function locate(ref) {
  let el, x, y, label
  if (typeof ref === 'number') {
    const entry = globalThis.__kondenTargets?.nodes.get(ref)
    if (!entry?.el.isConnected) return { error: '原元素已变化。请按新的页面内容选择。' }
    el = entry.el
    label = entry.label
    if (el.matches(':disabled, [aria-disabled=true]')) return { error: '该元素当前不可用。' }
    el.scrollIntoView({ behavior: 'instant', block: 'nearest', inline: 'nearest' })
    const pick = () => {
      for (const r of el.getClientRects()) {
        const left = Math.max(r.left, 0),
          right = Math.min(r.right, innerWidth)
        const top = Math.max(r.top, 0),
          bottom = Math.min(r.bottom, innerHeight)
        if (right <= left || bottom <= top) continue
        x = Math.floor((left + right) / 2)
        y = Math.floor((top + bottom) / 2)
        if (el.contains(document.elementFromPoint(x, y))) return true
      }
    }
    if (!pick()) {
      el.scrollIntoView({ behavior: 'instant', block: 'center', inline: 'center' })
      if (!pick()) return { error: '当前未能定位到可点击的位置。请查看画面或滚动后重试。' }
    }
  } else {
    if (ref.x < 0 || ref.x > 1000 || ref.y < 0 || ref.y > 1000) return { error: '坐标必须在 0 到 1000 的视口比例范围内。' }
    x = Math.round((ref.x / 1000) * Math.max(0, innerWidth - 1))
    y = Math.round((ref.y / 1000) * Math.max(0, innerHeight - 1))
    el = document.elementFromPoint(x, y)
    if (!el) return { error: '目标在页面范围之外。' }
    label = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || el.localName).trim().slice(0, 100)
  }
  if (el.matches('input[type=password],input[autocomplete=one-time-code]'))
    return { error: '请由用户填写登录信息。' }
  return { x, y, label, tag: el.localName }
}

function clickBackgroundHtml(id) {
  const entry = globalThis.__kondenTargets?.nodes.get(id)
  if (!entry?.el.isConnected || entry.el.matches(':disabled, [aria-disabled=true]'))
    return { error: '元素已变化或当前不可点击。' }
  entry.el.click()
  return { click: id, label: entry.label }
}

module.exports = { readPage, locate, clickBackgroundHtml }
