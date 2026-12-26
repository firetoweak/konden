/**
 * Nimbalyst mockuplm, 2ce2db3 (MIT, see LICENSE).
 * Reuse the upstream selector inside the unprivileged preview document.
 */
import { generateSelector } from "./generateSelector";
import { parseAnchor, type PreviewAnchor } from "../location";

export function cleanTitle(value: unknown) {
  if (typeof value !== "string") return "";
  return value.slice(0, 512).replace(/[\p{Cc}\p{Cf}\s]+/gu, " ").trim()
    .slice(0, 90).replace(/[\uD800-\uDBFF]$/, "").trimEnd();
}

function labelOf(node: Element) {
  const label = node.getAttribute("aria-label") || node.getAttribute("alt");
  const editable = node.closest("input,textarea,select,[contenteditable]") ||
    node.querySelector("textarea,[contenteditable]");
  const text = label || (editable ? "" : node instanceof HTMLElement ? node.innerText : node.textContent);
  return (text ?? "").replace(/\s+/g, " ").trim().slice(0,160);
}

export function anchorOf(node: Element, inset?: number) {
  if (node === document.documentElement || node === document.body) return;
  return parseAnchor({ selector: generateSelector(node), text: labelOf(node), inset });
}

// Only explicit id identity survives a rewrite of the label. A positional
// selector alone may silently select the adjacent item after reordering.
export function resolveAnchor(anchor: PreviewAnchor) {
  let matches: NodeListOf<Element>;
  try {
    matches = document.querySelectorAll(anchor.selector);
  } catch (error) {
    if (error instanceof DOMException && error.name === "SyntaxError") return;
    throw error;
  }
  if (matches.length !== 1) return;
  const node = matches[0];
  if (node.id && anchor.selector.startsWith("#") && anchor.selector === generateSelector(node)) return node;
  if (anchor.text && anchor.text === labelOf(node)) return node;
}

export function readingAnchor() {
  if (window.scrollY <= 0 || !innerHeight) return;
  for (const fraction of [.15, .32, .5]) {
    const node = document.elementFromPoint(innerWidth * .4, innerHeight * fraction);
    if (!node || node.closest("input,textarea,select,[contenteditable]")) continue;
    const top = node.getBoundingClientRect().top;
    if (top < 0 || top > innerHeight || ["fixed","sticky"].includes(getComputedStyle(node).position)) continue;
    const anchor = anchorOf(node, top / innerHeight);
    if (anchor && (node.id || anchor.text)) return anchor;
  }
}

export function describe(element: Element | null) {
  if (!element || element === document.documentElement || element === document.body) return "页面背景";
  return [generateSelector(element), labelOf(element)].filter(Boolean).join(" · ");
}
