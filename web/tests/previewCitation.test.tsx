import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { FramePreview } from "../src/nim/FramePreview";
import { Region } from "../src/nim/Region";
import type { PreviewHandle } from "../src/nim/location";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("框选引用附上完整预览并标出选区，定位仍指向原区域", async () => {
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  const context = { drawImage: vi.fn(), strokeRect: vi.fn() };
  const canvas = HTMLCanvasElement.prototype;
  vi.spyOn(canvas, "getContext").mockReturnValue(context as unknown as CanvasRenderingContext2D);
  const encode = vi.spyOn(canvas, "toBlob").mockImplementation(done => done(new Blob(["image"], { type: "image/png" })));
  const confirm = vi.fn();
  const box = { x: .1, y: .2, width: .25, height: .3 };
  render(<Region src="test.png" initialRect={box} onCancel={vi.fn()} onConfirm={confirm}/>);
  const image = screen.getByAltText("待框选的截图");
  Object.defineProperties(image, { naturalWidth: { value: 800 }, naturalHeight: { value: 500 } });
  fireEvent.load(image);
  expect(screen.queryByRole("combobox")).toBeNull();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "引用" })); });
  expect(encode.mock.contexts[0]).toMatchObject({ width: 800, height: 500 });
  expect(context.drawImage).toHaveBeenCalledWith(image, 0, 0);
  expect(context.strokeRect).toHaveBeenCalledWith(79, 99, 202, 152);
  expect(confirm).toHaveBeenCalledWith(expect.any(File), "", box);
});

function report(data: object) {
  const frame = screen.getByTitle<HTMLIFrameElement>("预览");
  fireEvent(window, new MessageEvent("message", { source: frame.contentWindow, data }));
}

it("文档标题限本页首次上报，过滤控制字符、方向覆盖符和过长文本", () => {
  let handle!: PreviewHandle;
  render(<FramePreview title="预览" src="" reference="稿件.html" onCite={vi.fn()} onRegion={vi.fn()}
    controller={next => { if (next) handle = next; }} />);
  fireEvent(window, new MessageEvent("message", { source: window, data: { type: "nim-title", title: "其他窗口" } }));
  expect(handle.htmlTitle?.()).toBeUndefined();
  report({ type: "nim-title", title: "  初稿\n\u202e\u0000" + "一".repeat(100) });
  report({ type: "nim-title", title: "改写" });
  expect(handle.htmlTitle?.()).toBe("初稿 " + "一".repeat(87));
});

it("仅在批注模式显示本轮角标，重复位置错开，取消后移除", () => {
  const pins = [1, 2].map(index => ({ index, location: { anchor: { selector: "#go", text: "继续" } } }));
  render(<FramePreview title="预览" src="" reference="稿件.html" onCite={vi.fn()} onRegion={vi.fn()} pins={pins}/>);
  const frame = screen.getByTitle<HTMLIFrameElement>("预览");
  Object.defineProperties(frame, { clientWidth: { value: 320 }, clientHeight: { value: 200 } });
  const post = vi.spyOn(frame.contentWindow!, "postMessage").mockImplementation(() => {});
  const annotate = screen.getByRole("button", { name: "批注" });
  expect(annotate).toHaveTextContent(/^$/);
  expect(annotate.title).toContain("批注");
  fireEvent.click(annotate);
  const { id } = post.mock.calls[0][0];
  const boxes = pins.map(() => ({ x: 310, y: 10, width: 30, height: 30 }));
  report({ type: "nim-pin-boxes", id: id-1, boxes });
  expect(screen.queryByText("1")).toBeNull();
  report({ type: "nim-pin-boxes", id, boxes });
  expect(screen.getByText("1").style.left).not.toBe(screen.getByText("2").style.left);
  fireEvent.keyDown(window, { key: "Escape" });
  expect(screen.queryByText("1")).toBeNull();
  expect(screen.queryByText("2")).toBeNull();
});

it("引用未完成时阻止重复提交，出错后保留批注，重试成功不夺回焦点", async () => {
  let fail!: (reason: Error) => void;
  let succeed!: () => void;
  const cite = vi.fn()
    .mockImplementationOnce(() => new Promise<void>((_, reject) => { fail = reject; }))
    .mockImplementationOnce(() => new Promise<void>(resolve => { succeed = resolve; }));
  render(<>
    <input aria-label="消息" />
    <FramePreview title="预览" src="" reference="稿件.html" onCite={cite} onRegion={vi.fn()} />
  </>);
  const selected = "初稿".repeat(18000) + "末尾";
  report({ type: "nim-selection", text: selected, rect: { x: 10, y: 10, width: 80, height: 20 } });
  fireEvent.click(screen.getByRole("button", { name: "引用并批注" }));
  const input = screen.getByLabelText("原型批注内容");
  fireEvent.change(input, { target: { value: "改为终稿" } });
  fireEvent.keyDown(input, { key: "Enter" });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(cite).toHaveBeenCalledTimes(1);
  expect(cite.mock.calls[0][1]).toBe(selected);
  await act(async () => fail(new Error("文件导入失败")));
  expect(screen.getByRole("alert")).toHaveTextContent("文件导入失败");
  expect(input).toHaveValue("改为终稿");
  fireEvent.click(screen.getByRole("button", { name: "引用到对话" }));
  expect(cite.mock.calls[1]).toEqual(cite.mock.calls[0]);
  const message = screen.getByLabelText("消息");
  message.focus();
  await act(async () => succeed());
  expect(input).not.toBeInTheDocument();
  expect(message).toHaveFocus();
});

it("翻页与横向滚动更新阅读位置，不阻塞新版展示", () => {
  let handle!: PreviewHandle;
  render(<FramePreview title="预览" src="" reference="预算.xlsx" onCite={vi.fn()} onRegion={vi.fn()}
    controller={next => { if (next) handle = next; }} />);
  function position(page: number, x: number) {
    report({ type: "preview-location", view: {
      location: { page, pages: 2, zoom: null, offset: 0 },
      sheets: [{ page, x, y: 0, width: 1500, height: 500 }],
    } });
  }
  position(1, 0);
  position(1, 0);
  position(1, -32);
  expect(handle.busy?.()).toBe(false);
  position(2, -32);
  expect(handle.read().page).toBe(2);
  expect(handle.busy?.()).toBe(false);
});
