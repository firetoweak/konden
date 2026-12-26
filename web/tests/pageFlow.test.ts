import { expect, it } from "vitest";
import { rangeLabel, readingIndex, visiblePages } from "../src/nim/pageFlow";

function documentView(heights:number[], scrollTop:number) {
  const host = document.createElement("div");
  host.scrollTop = scrollTop;
  Object.defineProperty(host,"clientHeight",{value:600});
  let y = -scrollTop;
  const pages = heights.map((height,i)=>{
    const node = document.createElement("div");
    const top = y;
    node.dataset.pageLabel = "第 "+(i+1)+" 页";
    node.getBoundingClientRect = () => new DOMRect(0,top,500,height);
    y += height;
    return node;
  });
  Object.defineProperty(host,"scrollHeight",{value:y+scrollTop});
  return {pages,host};
}

it("长页末尾尚未露出下一页时不提前跳页，滚入短页后按实际位置更新",()=>{
  for(const [offset,index] of [[800,0],[1250,1],[1450,2],[1600,2]]){
    const {pages,host} = documentView([1200,300,700],offset);
    expect(readingIndex(pages,host,0)).toBe(index);
  }
});

it("跨页框选保留首尾页，紧贴页边界的单页截图不带上下一页",()=>{
  const {pages,host} = documentView([900,300,700],800);
  const visible = visiblePages(pages,host);
  expect(rangeLabel(visible,100,300)).toBe("第 2 页");
  expect(rangeLabel(visible,80,400)).toBe("第 1 页 – 第 3 页");
});
