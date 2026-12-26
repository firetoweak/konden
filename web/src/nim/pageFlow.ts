export type VisiblePage = { top: number; label: string };

// Pages can have different heights. Avoid measuring the entire document on scroll.
function at(pages: HTMLElement[], y: number) {
  let low = 0, high = pages.length;
  while (low + 1 < high) {
    const mid = (low + high) >> 1;
    if (pages[mid].getBoundingClientRect().top <= y) low = mid;
    else high = mid;
  }
  return low;
}

export function readingIndex(pages: HTMLElement[], host: HTMLElement, inset: number) {
  const top = host.getBoundingClientRect().top + inset;
  const i = at(pages, top + 1);
  if (i + 1 === pages.length || host.scrollTop <= 1) return i;
  if (host.scrollTop + host.clientHeight >= host.scrollHeight - 1) return pages.length - 1;
  const next = pages[i+1].getBoundingClientRect().top;
  return next - top < host.clientHeight / 2 && next - top < top - pages[i].getBoundingClientRect().top ? i+1 : i;
}

export function visiblePages(pages: HTMLElement[], host: HTMLElement) {
  if (!pages.length) return [];
  const { top, left } = host.getBoundingClientRect();
  const first = at(pages,top);
  return pages.slice(first,at(pages,top + host.clientHeight)+1).map((p,i)=>{
    const r = p.getBoundingClientRect();
    return { top:r.top-top, x:r.left-left, width:r.width, height:r.height, page:first+i+1, label:p.dataset.pageLabel! };
  });
}

export function rangeLabel(pages: VisiblePage[], y: number, height: number) {
  const labelAt = (pos:number) => ([...pages].reverse().find(p=>p.top<=pos) ?? pages[0])?.label;
  const first = labelAt(y), last = labelAt(y + Math.max(0,height-1));
  return first === last ? first : first + " – " + last;
}
