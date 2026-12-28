// jsdom implements native selection but has no layout engine.
export function selectText(element: HTMLElement, text: string) {
  const node = element.firstChild!;
  const start = node.textContent!.indexOf(text);
  const selection = window.getSelection()!;
  selection.setBaseAndExtent(node, start, node, start + text.length);
  const range = selection.getRangeAt(0);
  range.getBoundingClientRect = () => new DOMRect(90, 150, 80, 20);
  range.getClientRects = () => Object.assign([range.getBoundingClientRect()], {item: () => range.getBoundingClientRect()});
}
