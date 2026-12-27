import type { PreviewRect } from "../location";

type Fragment = PreviewRect & { text: string };

// Freeze visible text with the screenshot, before the user adjusts the crop.
// Do not copy input values, script source or an unbounded DOM across the frame.
export function visibleText() {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const fragments: Fragment[] = [];
  const range = document.createRange();
  for (let i = 0; i < 1600 && fragments.length < 64; i++) {
    const text = walker.nextNode();
    if (!text) break;
    const el = text.parentElement;
    if (!el || el.closest("script,style,input,textarea,select,[contenteditable],[hidden]")) continue;
    const line = text.textContent?.trim().replace(/\s+/g, " ").slice(0, 120).replace(/[\uD800-\uDBFF]$/, "");
    if (!line || !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
    range.selectNodeContents(text);
    const r = range.getBoundingClientRect();
    const left = Math.max(r.left,0), right = Math.min(r.right,innerWidth);
    const top = Math.max(r.top,0), bottom = Math.min(r.bottom,innerHeight);
    if (left >= right || top >= bottom || !el.contains(document.elementFromPoint((left+right)/2, (top+bottom)/2))) continue;
    fragments.push({
      x: left/innerWidth, y: top/innerHeight, width: (right-left)/innerWidth, height: (bottom-top)/innerHeight,
      text: line,
    });
  }
  return fragments;
}

export function contextLabel(items: unknown, rect: PreviewRect) {
  if (!Array.isArray(items)) return "HTML";
  const lines = new Set<string>();
  for (const item of items.slice(0,64)) {
    const { x, y, width, height, text } = item ?? {};
    if (typeof text !== "string" || !text.trim() || text.length > 120 ||
        ![x, y, width, height].every(n => Number.isFinite(n) && n >= 0 && n <= 1)) continue;
    if (x < rect.x + rect.width && x + width > rect.x &&
        y < rect.y + rect.height && y + height > rect.y) lines.add(text.replace(/\s+/g, " ").trim());
    if (lines.size === 5) break;
  }
  return lines.size ? "HTML · 区域文字摘录「" + [...lines].join(" / ").slice(0,240).replace(/[\uD800-\uDBFF]$/, "") + "」" : "HTML";
}
