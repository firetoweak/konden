import { connectHtmlLocation, connectPreview } from "../frameTarget";
import { anchorOf, cleanTitle, describe, resolveAnchor } from "./index";
import type { PreviewLocation } from "../location";
import { visibleText } from "./regionContext";

connectPreview(target=>{
  const node=target.closest("button,a,[role=button],label") ?? target;
  return {node,text:"点选 "+describe(node)};
}, undefined, anchorOf);

// Hide editable controls for the visible-frame snapshot without changing layout.
const mask = document.createElement("style");
mask.textContent = "input,textarea,select,[contenteditable],[role=textbox],iframe,object,embed{opacity:0!important;transition:none!important;animation:none!important}";
window.addEventListener("message", event => {
  if (event.source !== parent) return;
  const {type, id, region} = event.data ?? {};
  if (type === "nim-capture") {
    if (region) parent.postMessage({ type: "nim-region", id, items: visibleText() }, "*");
    mask.dataset.id = String(id);
    document.head.append(mask);
  } else if (type === "nim-capture-end" && mask.dataset.id === String(id)) mask.remove();
});

// Report editing state only. A focused browser window after a normal click
// does not by itself mean a person is still typing.
let pressed = false;
function interaction() {
  const editing = document.hasFocus() && !!document.activeElement?.closest(
    "input:not([readonly]),textarea:not([readonly]),select,[contenteditable]:not([contenteditable=false])",
  );
  parent.postMessage({ type: "nim-interaction", active: pressed || editing }, "*");
}
document.addEventListener("pointerdown", () => { pressed = true; interaction(); }, true);
document.addEventListener("pointerup", () => { pressed = false; interaction(); }, true);
document.addEventListener("pointercancel", () => { pressed = false; interaction(); }, true);
document.addEventListener("focusin", interaction);
document.addEventListener("focusout", () => queueMicrotask(interaction));
document.addEventListener("input", () => {
  parent.postMessage({ type: "nim-edited" }, "*");
  interaction();
});
document.addEventListener("click", event => {
  const href = event.target instanceof Element && event.target.closest("a[href],area[href]")?.getAttribute("href");
  if (typeof href !== "string" || href.startsWith("#")) return;
  event.preventDefault();
  if (event.isTrusted && /^https?:\/\//i.test(href)) parent.postMessage({ type: "nim-link", href }, "*");
}, true);
window.addEventListener("blur", () => { pressed = false; interaction(); });
window.addEventListener("focus", interaction);
function ready() {
  parent.postMessage({type:"nim-title", title:cleanTitle(document.title)}, "*");
  connectHtmlLocation();
}
if (document.readyState === "complete") ready();
else window.addEventListener("load", ready, { once: true });

// Only the sandbox resolves selectors. Track layout while badges are requested.
let stopPins: (() => void) | undefined;
window.addEventListener("message", event => {
  if (event.source !== parent || event.data?.type !== "nim-pins") return;
  stopPins?.();
  stopPins = undefined;
  const {id, locations} = event.data;
  if (!locations.length || !document.body) return;
  const root = document.documentElement;
  let frame = 0;
  function paint() {
    frame = 0;
    const boxes = locations.map(({anchor,rect}: PreviewLocation) => {
      if (anchor) {
        const node = resolveAnchor(anchor);
        return node?.checkVisibility({visibilityProperty:true, opacityProperty:true})
          ? node.getBoundingClientRect().toJSON() : null;
      }
      return rect && {
        x: rect.x * root.scrollWidth - scrollX, y: rect.y * root.scrollHeight - scrollY,
        width: rect.width * root.scrollWidth, height: rect.height * root.scrollHeight,
      };
    });
    parent.postMessage({type:"nim-pin-boxes", id, boxes}, "*");
  }
  const schedule = () => { if (!frame) frame = requestAnimationFrame(paint); };
  const mutations = new MutationObserver(schedule);
  mutations.observe(root, {subtree:true, childList:true, attributes:true, characterData:true});
  const resize = new ResizeObserver(schedule);
  resize.observe(root);
  resize.observe(document.body);
  window.addEventListener("scroll", schedule, true);
  window.addEventListener("resize", schedule);
  window.addEventListener("transitionend", schedule);
  schedule();
  stopPins = () => {
    mutations.disconnect();
    resize.disconnect();
    cancelAnimationFrame(frame);
    window.removeEventListener("scroll", schedule, true);
    window.removeEventListener("resize", schedule);
    window.removeEventListener("transitionend", schedule);
  };
});
