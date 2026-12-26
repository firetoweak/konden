import { afterEach, expect, it } from "vitest";
import { parseAnchor } from "../src/nim/location";
import { anchorOf, resolveAnchor } from "../src/nim/mockup";
import { contextLabel } from "../src/nim/mockup/regionContext";

afterEach(() => document.body.replaceChildren());

it("从沙箱只接纳有界的元素描述和归一化的阅读位置", () => {
  const anchor = { selector: "#checkout", text: "确认", inset: 0 };
  expect(parseAnchor({ ...anchor, markup: "ignored" })).toEqual(anchor);
  for (const change of [
    { selector: " " }, { selector: "a".repeat(385) }, { text: "a".repeat(161) },
    { text: "x\ny" }, { inset: NaN }, { inset: 1.01 }, { inset: -1 },
  ]) expect(parseAnchor({ ...anchor, ...change })).toBeUndefined();
});

it("稳定 ID 的按钮改文案、移动后仍可找到，删除或重名后不能指向其他按钮", () => {
  document.body.innerHTML = '<button id="checkout" aria-label="确认"></button>';
  const anchor = anchorOf(document.body.firstElementChild!)!;
  expect(anchor).toEqual({ selector: "#checkout", text: "确认" });
  document.body.innerHTML = '<aside></aside><button id="checkout" aria-label="购买"></button>';
  expect(resolveAnchor(anchor)).toBe(document.body.lastElementChild);
  document.body.append(document.body.lastElementChild!.cloneNode(true));
  expect(resolveAnchor(anchor)).toBeUndefined();
  document.body.replaceChildren();
  expect(resolveAnchor(anchor)).toBeUndefined();
});

it("位置选择器命中不同内容时拒绝错标，也不把可编辑内容带进批注", () => {
  document.body.innerHTML = '<p aria-label="第一行"></p><p aria-label="第二行"></p><div contenteditable>秘密</div>';
  const anchor = anchorOf(document.body.firstElementChild!)!;
  expect(resolveAnchor(anchor)).toBe(document.body.firstElementChild);
  document.body.prepend(document.body.children[1]);
  expect(resolveAnchor(anchor)).toBeUndefined();
  expect(anchorOf(document.body.lastElementChild!)!.text).toBe("");
});

it("移动裁切框后只携带最终范围相交的可见文字，忽略重复和非法片段", () => {
  const fragment = { x: .2, y: .2, width: .2, height: .08, text: "标题" };
  const items = [fragment, fragment, { ...fragment, y: .6, text: "段落" },
    { ...fragment, x: NaN, text: "越界" }, { ...fragment, text: "x".repeat(121) }, null];
  expect(contextLabel(items, fragment)).toBe("HTML · 区域相关文字「标题」");
  expect(contextLabel(items, { ...fragment, y: .55 })).toBe("HTML · 区域相关文字「段落」");
  expect(contextLabel(items, { ...fragment, x: .8 })).toBe("HTML");
});
