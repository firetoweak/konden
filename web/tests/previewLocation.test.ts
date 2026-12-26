import { expect, it } from "vitest";
import {
  checkLocation, locationFor, parseSnapshot, regionLocator, reveal, waitPreview, type Snapshot,
} from "../src/nim/location";

// The reading indicator still says page 3, but the next sheet is narrower and
// visible at the bottom. Coordinates from it must not be scaled against page 3.
const view: Snapshot = {
  location: { page: 3, pages: 8, zoom: null, offset: .5 },
  sheets: [
    { page: 3, x: -40, y: -250, width: 600, height: 500 },
    { page: 4, x: 40, y: 270, width: 400, height: 200 },
  ],
};

it("文字批注由实际选区定位，跨页只高亮首个相交页内的部分", () => {
  expect(locationFor(view, { x: 140, y: 320, width: 100, height: 50 })).toEqual({
    page: 4, pages: 8, zoom: null, offset: .25, rect: { x: .25, y: .25, width: .25, height: .25 },
  });
  const span = locationFor(view, { x: 110, y: 125, width: 300, height: 200 });
  expect(span.page).toBe(3);
  expect(span.rect).toEqual({ x: .25, y: .75, width: .5, height: .25 });
});

it("截图后调整框选范围，仍按当时视口与最终裁切位置定位", () => {
  const el = document.createElement("div");
  el.getBoundingClientRect = () => new DOMRect(80, 110, 500, 400);
  const locate = regionLocator(view, el, [{top:-250,label:"第 3 页"}, {top:270,label:"第 4 页"}]);
  el.getBoundingClientRect = () => new DOMRect(0, 0, 1000, 800);
  const final = locate({ x: .28, y: .8, width: .2, height: .125 });
  expect(final.page).toBe(4);
  expect(final).toHaveProperty("label", "第 4 页");
  expect(final.rect).toEqual({ x: .25, y: .25, width: .25, height: .25 });
});

it("恢复到同一页内位置时按新尺寸和当前滚动量进行换算", () => {
  const host = document.createElement("div");
  host.scrollTop = 310;
  reveal(host, { x: 0, y: -100, width: 300, height: 800 }, { page: 3, offset: .5 }, 16);
  expect(host.scrollTop).toBe(594);
});

it("拒绝越界位置和畸形的沙箱坐标，隐藏期间的定位不会悬挂", async () => {
  expect(() => checkLocation({ page: 9 }, 8)).toThrow("页码");
  expect(() => checkLocation({ rect: { x: .9, y: .1, width: .4, height: .2 } }, 8)).toThrow("选区");
  expect(parseSnapshot({ ...view, sheets: [{ ...view.sheets[0], width: Infinity }] })).toBeUndefined();
  const el = document.body.appendChild(document.createElement("div"));
  el.hidden = true;
  await expect(waitPreview(el, () => true)).rejects.toThrow("隐藏");
  el.remove();
});
