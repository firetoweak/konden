import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { VirtuosoMockContext } from "react-virtuoso";
import { App } from "../src/App";
import { Material, type Attachment } from "../src/Attachments";
import { DocumentPane } from "../src/features/document/DocumentPane";
import {
  classifyAttachment,
  docFromAttachment,
  formatDocumentCitation,
  MAX_TEXT_PREVIEW_BYTES,
  parseQuickUrl,
  type WorkbenchDoc,
} from "../src/features/document/preview";
import { splitQuotes, withQuotes } from "../src/features/conversation/quote";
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
    expect(parseQuickUrl("https://example.com")).toBe("https://example.com");
    expect(parseQuickUrl("example.com/docs")).toBe("https://example.com/docs");
    expect(parseQuickUrl("localhost:8765")).toBe("http://localhost:8765");
    expect(parseQuickUrl("127.0.0.1:8089")).toBe("http://127.0.0.1:8089");
    expect(parseQuickUrl("交接信.md")).toBeNull();
    expect(parseQuickUrl("README.md")).toBeNull();
    expect(parseQuickUrl("app.tsx")).toBeNull();
  });

  it("格式化多条独立引用批注（含网页元素结构化锚点）并可无损解析还原", () => {
    const serialized = withQuotes("请一并修改", [
      { kind: "message", sequence: 3, author: "Konden", text: "仅凭记忆回答", comment: "请联网核实" },
      { kind: "document", fileName: "spec.md", text: "第一行\n第二行", comment: "这里重写" },
      {
        kind: "element",
        url: "http://127.0.0.1:8089/login",
        selector: 'button[data-testid="submit"]',
        text: "立即登录",
        xpath: '//*[@data-testid="submit"]',
        htmlSnippet: '<button data-testid="submit" disabled>立即登录</button>',
        styles: { display: "inline-block", pointerEvents: "none" },
        consoleErrors: ["TypeError: cannot read property click"],
        networkFailures: ["500 http://127.0.0.1:8089/api/login"],
        comment: "按钮点了没反应",
      },
    ]);
    const parsed = splitQuotes(serialized);
    expect(parsed.body).toBe("请一并修改");
    expect(parsed.quotes).toEqual([
      { kind: "message", sequence: 3, author: "Konden", text: "仅凭记忆回答", comment: "请联网核实" },
      { kind: "document", fileName: "spec.md", text: "第一行\n第二行", comment: "这里重写" },
      {
        kind: "element",
        url: "http://127.0.0.1:8089/login",
        selector: 'button[data-testid="submit"]',
        text: "立即登录",
        xpath: '//*[@data-testid="submit"]',
        htmlSnippet: '<button data-testid="submit" disabled>立即登录</button>',
        styles: { display: "inline-block", pointerEvents: "none" },
        consoleErrors: ["TypeError: cannot read property click"],
        networkFailures: ["500 http://127.0.0.1:8089/api/login"],
        comment: "按钮点了没反应",
      },
    ]);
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

  function renderSingleDoc(doc: WorkbenchDoc, onCite = vi.fn()) {
    return render(
      <DocumentPane
        tabs={[doc]}
        activeKey={doc.key}
        width={48}
        onSelectTab={vi.fn()}
        onOpenDoc={vi.fn()}
        onCloseTab={vi.fn()}
        onResize={vi.fn()}
        onClose={vi.fn()}
        onCite={onCite}
      />,
    );
  }

  it("静态 HTML 在安全沙箱 iframe 中渲染，严禁 allow-same-origin，并支持切源码", async () => {
    mockAttachmentFetch("<h1>Hello Draft</h1><button id='cta'>Go</button>", "text/html");
    const doc = docFromAttachment({
      id: "file:11111111111111111111111111111111",
      name: "draft.html",
      image: false,
      size: 48,
    });
    renderSingleDoc(doc);

    const frame = await screen.findByTitle("预览 draft.html");
    expect(frame.tagName).toBe("IFRAME");
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts");
    expect(frame.getAttribute("sandbox")).not.toContain("allow-same-origin");
    expect(frame.getAttribute("srcdoc")).toContain("Hello Draft");

    fireEvent.click(screen.getByRole("button", { name: "源码" }));
    await waitFor(() => expect(screen.queryByTitle("预览 draft.html")).not.toBeInTheDocument());
    expect(await screen.findByText(/Hello Draft/)).toBeInTheDocument();
  });

  it("Markdown 可在预览与源码之间切换，并支持划选文字输入可选评论后批注", async () => {
    mockAttachmentFetch("# 标题\n\n关键设计约束在这里。", "text/markdown");
    const onCite = vi.fn();
    const doc = docFromAttachment({
      id: "file:22222222222222222222222222222222",
      name: "spec.md",
      image: false,
      size: 40,
    });
    renderSingleDoc(doc, onCite);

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
    const commentField = await screen.findByPlaceholderText("添加可选评论...");
    fireEvent.change(commentField, { target: { value: "改成硬约束" } });
    fireEvent.click(screen.getByRole("button", { name: "引用选中文字" }));
    expect(onCite).toHaveBeenCalledWith("spec.md", "关键设计约束", "改成硬约束");

    fireEvent.click(screen.getByRole("button", { name: "源码" }));
    expect(await screen.findByText("1")).toBeInTheDocument();
  });

  it("不可在线预览的二进制或超大文件显示降级提示且不强行读取全文", async () => {
    const spy = vi.spyOn(globalThis, "fetch");
    const zipDoc = docFromAttachment({
      id: "file:33333333333333333333333333333333",
      name: "bundle.zip",
      image: false,
      size: 1024,
    });
    const { rerender } = renderSingleDoc(zipDoc);
    expect(await screen.findByText(/暂不支持在线展开 ZIP 格式/)).toBeInTheDocument();
    expect(spy).not.toHaveBeenCalled();

    const hugeDoc = docFromAttachment({
      id: "file:44444444444444444444444444444444",
      name: "huge.log",
      image: false,
      size: MAX_TEXT_PREVIEW_BYTES + 1,
    });
    rerender(
      <DocumentPane
        tabs={[hugeDoc]}
        activeKey={hugeDoc.key}
        width={48}
        onSelectTab={vi.fn()}
        onOpenDoc={vi.fn()}
        onCloseTab={vi.fn()}
        onResize={vi.fn()}
        onClose={vi.fn()}
        onCite={vi.fn()}
      />,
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

  it("顶栏无历史按钮且随左侧列一起移动，工作面板支持打开工作区文件、拖拽本地文件渲染与内嵌网页精准元素批注", async () => {
    mockViewport();
    const msg = {
      id: "m1",
      text: "纯文字对话",
      parent: null,
      topic: "m1",
      sequence: 1,
      at: "2026-12-25T07:00:00Z",
      user: false,
      keepTail: false,
      branch: false,
    };

    const wsSent: Record<string, unknown>[] = [];
    class FakeWebSocket {
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: (() => void) | null = null;
      constructor(public url: string) {
        queueMicrotask(() => this.onopen?.());
      }
      send(raw: string) {
        const payload = JSON.parse(raw) as Record<string, unknown>;
        wsSent.push(payload);
        if (payload.type === "navigate") {
          queueMicrotask(() => {
            this.onmessage?.({
              data: JSON.stringify({
                type: "frame",
                data: "ZmFrZQ==",
                width: 800,
                height: 600,
                url: payload.url,
                title: "智蓝引擎",
              }),
            });
            this.onmessage?.({
              data: JSON.stringify({
                type: "meta",
                url: `${payload.url}/?redirected=1`,
                title: "智蓝引擎",
              }),
            });
          });
        } else if (payload.type === "pick") {
          queueMicrotask(() => {
            this.onmessage?.({
              data: JSON.stringify({
                type: "picked",
                requestId: payload.requestId,
                element: {
                  url: "http://127.0.0.1:8089/?redirected=1",
                  title: "智蓝引擎",
                  selector: "#login-btn",
                  xpath: '//*[@id="login-btn"]',
                  tag: "button",
                  text: "登录/注册",
                  html_snippet: '<button id="login-btn">登录/注册</button>',
                  computed_styles: { display: "inline-block" },
                  rect: { x: 400, y: 120, width: 100, height: 36 },
                  viewport: { width: 800, height: 600 },
                  console_errors: [],
                  network_failures: [],
                },
              }),
            });
          });
        }
      }
      close() {}
    }
    vi.stubGlobal("WebSocket", FakeWebSocket);

    vi.stubGlobal("fetch", async (url: string) => {
      if (url.startsWith("/api/workbench/files")) {
        return Response.json({
          root_name: "workspace",
          path: "",
          parent: null,
          entries: [{ name: "交接信.md", path: "交接信.md", is_dir: false, size: 42 }],
        });
      }
      if (url.startsWith("/api/workbench/file")) {
        return new Response("# 交接信\n\n右侧工作区直开内容。", {
          status: 200,
          headers: { "Content-Type": "text/markdown" },
        });
      }
      return conversationResponse(
        { space: "workbench", revision: 1, head: "m1", messages: { m1: msg }, marks: [] },
        url,
      );
    });

    const { container } = render(
      <VirtuosoMockContext.Provider value={{ viewportHeight: 800, itemHeight: 120 }}>
        <App />
      </VirtuosoMockContext.Provider>,
    );

    const toggle = await screen.findByRole("button", { name: "工作面板" });
    expect(screen.queryByRole("button", { name: "历史" })).not.toBeInTheDocument();

    fireEvent.click(toggle);
    const pane = await screen.findByRole("region", { name: "工作面板" });
    const leftPane = container.querySelector(".conversation-pane");
    const header = container.querySelector("header");
    expect(leftPane!.contains(header)).toBe(true);
    expect(leftPane!.parentElement).toBe(pane.parentElement);

    // 1) 从启动页点开工作区文件并添加带专属评论的文档批注 #1
    fireEvent.click(await screen.findByRole("button", { name: /交接信\.md/ }));
    const docPara = await screen.findByText("右侧工作区直开内容。");
    vi.spyOn(window, "getSelection").mockReturnValue({
      isCollapsed: false,
      anchorNode: docPara.firstChild!,
      focusNode: docPara.firstChild!,
      toString: () => "工作区直开",
      removeAllRanges: vi.fn(),
    } as unknown as Selection);
    fireEvent.mouseUp(docPara, { button: 0, clientX: 260, clientY: 160 });
    fireEvent.change(await screen.findByPlaceholderText("添加可选评论..."), { target: { value: "这里改文案" } });
    fireEvent.click(screen.getByRole("button", { name: "引用选中文字" }));
    expect(await screen.findByText("这里改文案")).toBeInTheDocument();
    expect(screen.getByLabelText("消息")).toHaveValue("");

    // 2) 直接拖拽一个本地 Markdown 文件到右侧面板即时渲染（无需上传到聊天待发区）
    const dropped = new File(["# 本地拖入\n\n直接渲染成功。"], "dropped.md", { type: "text/markdown" });
    Object.defineProperty(dropped, "text", { value: async () => "# 本地拖入\n\n直接渲染成功。" });
    fireEvent.drop(pane, { dataTransfer: { types: ["Files"], files: [dropped] } });
    expect(await screen.findByText("直接渲染成功。")).toBeInTheDocument();

    // 3) 点 "+" 回启动页，直接输入 127.0.0.1:8089 打开内嵌浏览器并精准批注页面元素 #2
    fireEvent.click(screen.getByRole("button", { name: "新标签" }));
    const omni = await screen.findByLabelText("搜索文件或输入 URL");
    fireEvent.change(omni, { target: { value: "127.0.0.1:8089" } });
    fireEvent.submit(omni.closest("form")!);

    const img = await screen.findByAltText("内嵌网页画面");
    vi.spyOn(img, "getBoundingClientRect").mockReturnValue({
      left: 0,
      top: 0,
      width: 800,
      height: 600,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });

    // 开启「批注元素」并点击页面上的按钮
    const annotateBtn = screen.getByRole("button", { name: /批注元素/ });
    fireEvent.click(annotateBtn);
    fireEvent.mouseDown(img.closest(".live-browser-stage")!, { button: 0, clientX: 420, clientY: 135 });

    const commentBox = await screen.findByPlaceholderText("添加可选评论...");
    fireEvent.change(commentBox, { target: { value: "把这个登录按钮改成暖橙色" } });
    fireEvent.click(screen.getByRole("button", { name: "引用选中文字" }));

    expect(await screen.findByText("把这个登录按钮改成暖橙色")).toBeInTheDocument();
    // 网页发生重定向后绝不能再次触发 navigate 导致死循环刷新
    expect(wsSent.filter((m) => m.type === "navigate")).toEqual([
      { type: "navigate", url: "http://127.0.0.1:8089" },
    ]);
    expect(wsSent.some((m) => m.type === "pick")).toBe(true);
    // 网页画面上渲染了第 2 号暖橙定位图钉
    expect(container.querySelector(".live-el-pin-badge")?.textContent).toBe("2");
  });
});
