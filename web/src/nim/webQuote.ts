export type Bounds = { x: number; y: number; width: number; height: number };
export type Project = { origin: string; path: string } & ({ local?: false } | { local: true; name: string });
type NodeInfo = { selector: string; dom: string; text: string; source?: string };
export type Mark = {
  key: string; url: string; src: string; project?: Project | null;
  rect: Bounds; viewport: Bounds;
  target?: NodeInfo; nodes: (NodeInfo & { rect: Bounds })[];
};

export function webAddress(value: string) {
  const raw = /^(localhost|127\.0\.0\.1|\[::1\]):\d+(?:[/?#]|$)/i.test(value) ? "http://" + value : value;
  if (/^https?:\/\//i.test(raw) && URL.canParse(raw)) return new URL(raw);
}

export function citationUrl(raw: string) {
  if (!URL.canParse(raw)) return "";
  const address = new URL(raw);
  address.username = "";
  address.password = "";
  for (const key of [...address.searchParams.keys()]) {
    if (/token|passw|key|session|auth|secret|signature|credential|code|jwt/i.test(key)) address.searchParams.delete(key);
  }
  if (address.hash.includes("=")) address.hash = "";
  return address.href;
}

// Keep only text whose center is in the final crop. Moving the crop or an HMR
// refresh must not substitute unrelated text from the current live document.
function details(mark: Mark, box: Bounds): NodeInfo[] {
  if (mark.target) return [mark.target];
  return mark.nodes.filter(({rect: r}) => {
    const x = r.x + r.width / 2, y = r.y + r.height / 2;
    return x >= box.x && x <= box.x + box.width && y >= box.y && y <= box.y + box.height;
  }).slice(0, 6);
}

export function webQuote(mark: Mark, box = mark.rect, shared = false) {
  const view = mark.viewport;
  const x = Math.round(view.x + view.width * box.x), y = Math.round(view.y + view.height * box.y);
  const width = Math.round(view.width * box.width), height = Math.round(view.height * box.height);
  const nodes = details(mark, box);
  const summary = mark.target
    ? "网页元素 · " + (mark.target.text || mark.target.dom)
    : "网页区域 · " + (nodes.map(node => node.text).join(" ") || width + " × " + height);
  return [
    summary.replace(/\s+/g, " ").slice(0, 86),
    `页面位置 x=${x}, y=${y}, ${width}×${height} CSS px`,
    `视口 ${view.width}×${view.height}，滚动位置 (${Math.round(view.x)}, ${Math.round(view.y)})`,
    "附图为批注时的可见页面，蓝框标出选区。",
    ...(shared ? ["批注时已只读共享此页。"] : []),
    ...(mark.project ? [(mark.project.local ? "用户选择的本机项目（绝对路径） " : "用户关联的项目（工作区相对路径） ") + mark.project.path] : []),
    ...nodes.flatMap(node => [
      "DOM " + node.dom,
      "选择器 " + node.selector,
      ...(node.text ? ["文字 " + JSON.stringify(node.text)] : []),
      ...(node.source && mark.project ? ["页面标注的源码线索 " + node.source] : []),
    ]),
  ].join("\n");
}

export function webPins(quotes: { index: number; text: string }[]) {
  return quotes.flatMap(({ index, text }) => {
    const match = /^网页(?:元素|区域) · [^\n]*\n页面位置 x=(-?\d+), y=(-?\d+), /.exec(text);
    return match ? [{ index, x: Number(match[1]), y: Number(match[2]) }] : [];
  });
}
