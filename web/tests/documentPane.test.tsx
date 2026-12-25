import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { VirtuosoMockContext } from "react-virtuoso";
import { App } from "../src/App";
import { Material, type Attachment } from "../src/Attachments";
import { DocumentPane } from "../src/features/document/DocumentPane";
import {
  classifyAttachment,
  formatDocumentCitation,
  MAX_TEXT_PREVIEW_BYTES,
} from "../src/features/document/preview";
import { conversationResponse } from "./conversationFixture";
import { mockViewport } from "./mockViewport";

window.matchMedia = (media) =>
  Object.assign(new EventTarget(), {
    media,
    matches: false,
    onchange: null,
    addListener() {},
    removeListener() {},
  });

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("document preview classification and citation formatting", () => {
  it("按扩展名和 MIME 准确区分预览类型", () => {
    expect(classifyAttachment("README.md").kind).toBe("markdown");
    expect(classifyAttachment("draft.html").kind).toBe("html");
    expect(classifyAttachment("report.pdf").kind).toBe("pdf");
    expect(classifyAttachment("app.tsx")).toMatchObject({ kind: "code", language: "typescript" });
    expect(classifyAttachment("Makefile")).toMatchObject({ kind: "code", language: "makefile" });
    expect(classifyAttachment("archive.zip").kind).toBe("binary");
    expect(classifyAttachment("photo.png", "image/png", true).kind).toBe("image");
  });

  it("格式化文档引用块并保留已有输入", () => {
    expect(formatDocumentCitation("spec.md", "第一行\n第二行", "")).toBe(
      "> [文档：spec.md]\n> 第一行\n> 第二行\n\n",
    );
    expect(formatDocumentCitation("spec.md", "要点", "请改一下这里")).toBe(
      "请改一下这里\n\n> [文档：spec.md]\n> 要点\n\n",
    );
  });
});

describe("DocumentPane", () => {
  function mockAttachmentFetch(content: string, contentType = "text/plain") {
    return vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(content, { status: 200, headers: { "Content-Type": contentType } }),
    );
  }

  it("静态 HTML 在安全沙箱 iframe 中渲染，严禁 allow-same-origin，并支持切源码", async () => {
    mockAttachmentFetch("<h1>Hello Draft</h1><button id='cta'>Go</button>", "text/html");
    const file: Attachment = { id: "file:11111111111111111111111111111111", name: "draft.html", image: false, size: 48 };
    render(
      <DocumentPane file={file} width={48} onResize={vi.fn()} onClose={vi.fn()} onCite={vi.fn()} />,
    );

    const frame = await screen.findByTitle("预览 draft.html");
    expect(frame.tagName).toBe("IFRAME");
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts");
    expect(frame.getAttribute("sandbox")).not.toContain("allow-same-origin");
    expect(frame.getAttribute("srcdoc")).toContain("Hello Draft");

    fireEvent.click(screen.getByRole("button", { name: "源码" }));
    await waitFor(() => expect(screen.queryByTitle("预览 draft.html")).not.toBeInTheDocument());
    expect(await screen.findByText(/Hello Draft/)).toBeInTheDocument();
  });

  it("Markdown 可在预览与源码之间切换，并支持划选文字引用并批注", async () => {
    mockAttachmentFetch("# 标题\n\n关键设计约束在这里。", "text/markdown");
    const onCite = vi.fn();
    const file: Attachment = { id: "file:22222222222222222222222222222222", name: "spec.md", image: false, size: 40 };
    render(
      <DocumentPane file={file} width={48} onResize={vi.fn()} onClose={vi.fn()} onCite={onCite} />,
    );

    const paragraph = await screen.findByText("关键设计约束在这里。");
    const textNode = paragraph.firstChild!;
    vi.spyOn(window, "getSelection").mockReturnValue({
      isCollapsed: false,
      anchorNode: textNode,
      focusNode: textNode,
      toString: () => "关键设计约束",
      removeAllRanges: vi.fn(),
    } as unknown as Selection);

    fireEvent.mouseUp(paragraph, { button: 0, clientX: 200, clientY: 160 });
    const citeButton = await screen.findByRole("button", { name: "引用并批注" });
    fireEvent.click(citeButton);
    expect(onCite).toHaveBeenCalledWith("spec.md", "关键设计约束");

    fireEvent.click(screen.getByRole("button", { name: "源码" }));
    expect(await screen.findByText("1")).toBeInTheDocument();
  });

  it("不可在线预览的二进制或超大文件显示降级提示且不强行读取全文", async () => {
    const spy = vi.spyOn(globalThis, "fetch");
    const zipFile: Attachment = { id: "file:33333333333333333333333333333333", name: "bundle.zip", image: false, size: 1024 };
    const { rerender } = render(
      <DocumentPane file={zipFile} width={48} onResize={vi.fn()} onClose={vi.fn()} onCite={vi.fn()} />,
    );
    expect(await screen.findByText(/暂不支持在线展开 ZIP 格式/)).toBeInTheDocument();
    expect(spy).not.toHaveBeenCalled();

    const hugeLog: Attachment = {
      id: "file:44444444444444444444444444444444",
      name: "huge.log",
      image: false,
      size: MAX_TEXT_PREVIEW_BYTES + 1,
    };
    rerender(
      <DocumentPane file={hugeLog} width={48} onResize={vi.fn()} onClose={vi.fn()} onCite={vi.fn()} />,
    );
    expect(await screen.findByText(/文件超过 2 MB/)).toBeInTheDocument();
    expect(spy).not.toHaveBeenCalled();
  });

  it("Material 在传入 onPreview 时点击文件名触发预览而非直接下载", () => {
    const onPreview = vi.fn();
    const file: Attachment = { id: "file:55555555555555555555555555555555", name: "notes.md", image: false, size: 128 };
    render(<Material file={file} onPreview={onPreview} />);
    fireEvent.click(screen.getByTitle("预览 notes.md"));
    expect(onPreview).toHaveBeenCalledWith(file);
    expect(screen.getByRole("button", { name: "下载 notes.md" })).toBeInTheDocument();
  });

  it("在对话中点击文档附件会展开右侧预览窗，划词引用可直接带入输入框并可按 Escape 关闭", async () => {
    mockViewport();
    const attachment: Attachment = {
      id: "file:66666666666666666666666666666666",
      name: "guide.md",
      image: false,
      size: 64,
    };
    const msg = {
      id: "m1",
      text: "请看这份设计说明",
      parent: null,
      topic: "m1",
      sequence: 1,
      at: "2026-12-24T12:00:00Z",
      user: false,
      keepTail: false,
      branch: false,
      attachments: [attachment],
    };
    vi.stubGlobal("fetch", async (url: string) => {
      if (url.includes("/api/attachments/")) {
        return new Response("# 设计说明\n\n右侧工作窗默认收起。", {
          status: 200,
          headers: { "Content-Type": "text/markdown" },
        });
      }
      return conversationResponse(
        { space: "doc-pane", revision: 1, head: "m1", messages: { m1: msg }, marks: ["m1"] },
        url,
      );
    });

    render(
      <VirtuosoMockContext.Provider value={{ viewportHeight: 800, itemHeight: 120 }}>
        <App />
      </VirtuosoMockContext.Provider>,
    );

    const trigger = await screen.findByTitle("预览 guide.md");
    fireEvent.click(trigger);

    const paragraph = await screen.findByText("右侧工作窗默认收起。");
    expect(screen.getByRole("region", { name: "文档预览：guide.md" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "对话导航" })).not.toBeInTheDocument();

    const textNode = paragraph.firstChild!;
    vi.spyOn(window, "getSelection").mockReturnValue({
      isCollapsed: false,
      anchorNode: textNode,
      focusNode: textNode,
      toString: () => "默认收起",
      removeAllRanges: vi.fn(),
    } as unknown as Selection);
    fireEvent.mouseUp(paragraph, { button: 0, clientX: 260, clientY: 180 });
    fireEvent.click(await screen.findByRole("button", { name: "引用并批注" }));

    const composer = screen.getByLabelText("消息") as HTMLTextAreaElement;
    expect(composer.value).toContain("> [文档：guide.md]");
    expect(composer.value).toContain("> 默认收起");

    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "文档预览：guide.md" })).not.toBeInTheDocument(),
    );
  });
});
