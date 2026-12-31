import { selectText } from "./selectText";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { VirtuosoMockContext } from "react-virtuoso";
import { App } from "../src/App";
import { Material, type Attachment } from "../src/Attachments";
import { DocumentPane } from "../src/features/document/DocumentPane";
import { workspaceFile } from "../src/features/document/workspace";
import { FramePreview } from "../src/nim/FramePreview";
import {
  classifyAttachment,
  docFromAttachment,
  formatDocumentCitation,
  MAX_TEXT_PREVIEW_BYTES,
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
  });

  it("格式化多条独立引用批注并可无损解析还原，彼此不混淆", () => {
    const serialized = withQuotes("请一并修改", [
      { kind: "message", sequence: 3, author: "Konden", text: "仅凭记忆回答", comment: "请联网核实" },
      { kind: "document", fileName: "spec.md", text: "— 第一行\n第二行\n— 原文", comment: "这里重写\n— 还有这里" },
    ]);
    const parsed = splitQuotes(serialized);
    expect(parsed.body).toBe("请一并修改");
    expect(parsed.quotes).toEqual([
      { kind: "message", sequence: 3, author: "Konden", text: "仅凭记忆回答", comment: "请联网核实" },
      { kind: "document", fileName: "spec.md", text: "— 第一行\n第二行\n— 原文", comment: "这里重写\n— 还有这里" },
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

  function renderSingleDoc(doc: WorkbenchDoc, onCite = vi.fn(), onOpenDoc = vi.fn(), onLink = vi.fn()) {
    return render(
      <DocumentPane
        tabs={[doc]}
        activeKey={doc.key}
        width={48}
        onSelectTab={vi.fn()}
        onOpenDoc={onOpenDoc}
        onLink={onLink}
        onCloseTab={vi.fn()}
        onResize={vi.fn()}
        onClose={vi.fn()}
        onCite={onCite}
      />,
    );
  }

  it("HTML 地址栏可撤销输入，只打开工作区内的文件或桌面网页，不把无效路径当地址", async () => {
    const open = vi.fn();
    const request = vi.spyOn(globalThis, "fetch").mockImplementation(async () => new Response("<h1>第一页</h1>"));
    renderSingleDoc(workspaceFile("示例/入口.html"), vi.fn(), open);
    const frame = await screen.findByTitle("预览 入口.html");
    const address = screen.getByRole("textbox", { name: "当前地址" });
    function input(value: string, key = "Enter") {
      address.focus();
      fireEvent.change(address, { target: { value } });
      fireEvent.keyDown(address, { key });
    }
    address.focus();
    fireEvent.change(address, { target: { value: "临时输入" } });
    fireEvent.keyDown(address, { key: "Enter", isComposing: true });
    expect(address).toHaveFocus();
    expect(address).toHaveValue("临时输入");
    fireEvent.keyDown(address, { key: "Escape" });
    expect(address).toHaveValue("示例/入口.html");
    input("../别处.html");
    expect(await screen.findByRole("alert")).toHaveTextContent("工作区内");
    expect(request).toHaveBeenCalledTimes(1);
    expect(open).not.toHaveBeenCalled();
    input("示例\\下一页.html");
    await waitFor(() => expect(open).toHaveBeenCalledWith(expect.objectContaining({source:"workspace",path:"示例/下一页.html",name:"下一页.html"})));
    expect(request).toHaveBeenLastCalledWith(expect.stringContaining("/api/workbench/file?"), expect.objectContaining({ method: "HEAD" }));
    vi.stubGlobal("workBrowser", {});
    input("localhost:5173/preview");
    expect(open).toHaveBeenLastCalledWith(expect.objectContaining({ source: "browser", url: "http://localhost:5173/preview" }));
    expect(screen.getByTitle("预览 入口.html")).toBe(frame);
  });

  it("切换标签后取消未完成的地址检查，迟到的响应不能抢回工作区", async () => {
    const open = vi.fn();
    const a = workspaceFile("甲.html");
    const b = workspaceFile("乙.html");
    const pending = Promise.withResolvers<Response>();
    let signal: AbortSignal | null | undefined;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (_, options) => {
      if (options?.method === "HEAD") {
        signal = options.signal;
        return pending.promise;
      }
      return new Response("<p>已打开</p>");
    });
    const pane = (key: string) => <DocumentPane tabs={[a,b]} activeKey={key} width={48}
      onSelectTab={vi.fn()} onOpenDoc={open} onCloseTab={vi.fn()} onResize={vi.fn()} onClose={vi.fn()} onCite={vi.fn()} />;
    const { rerender } = render(pane(a.key));
    await screen.findByTitle("预览 甲.html");
    const address = screen.getByLabelText("当前地址");
    address.focus();
    fireEvent.change(address, { target: { value: "丙.html" } });
    fireEvent.keyDown(address, { key: "Enter" });
    expect(screen.getByRole("button", { name: "刷新" })).toBeDisabled();
    rerender(pane(b.key));
    expect(signal?.aborted).toBe(true);
    pending.resolve(new Response(null, { status: 200 }));
    await screen.findByTitle("预览 乙.html");
    expect(screen.getByLabelText("当前地址")).toHaveValue("乙.html");
    expect(open).not.toHaveBeenCalled();
  });

  it("手动刷新重新运行 HTML，失败保留原预览，只有工作文件确实变更才解除旧结果关联", async () => {
    // 普通局域网 HTTP 页面只有 getRandomValues 可用。
    vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
    const link = vi.fn();
    const doc = workspaceFile("入口.html", { version: '"v1"', task: "original" });
    const request = vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      new Response("<h1>第一版</h1>", { headers: { ETag: '"v1"' } }));
    renderSingleDoc(doc, vi.fn(), vi.fn(), link);
    const original = await screen.findByTitle("预览 入口.html");
    const refresh = screen.getByRole("button", { name: "刷新" });
    fireEvent.click(refresh);
    await waitFor(() => expect(screen.getByTitle("预览 入口.html")).not.toBe(original));
    const reloaded = screen.getByTitle("预览 入口.html");
    expect(request).toHaveBeenCalledWith(expect.stringContaining("/api/workbench/file?"), expect.objectContaining({ cache: "no-store" }));
    expect(link).not.toHaveBeenCalled();
    request.mockResolvedValueOnce(new Response(null, { status: 404 }));
    fireEvent.click(refresh);
    expect(await screen.findByRole("alert")).toHaveTextContent("找不到对应文件");
    expect(screen.getByTitle("预览 入口.html")).toBe(reloaded);
    expect(link).not.toHaveBeenCalled();
    request.mockResolvedValueOnce(new Response("<h1>第二版</h1>", { headers: { ETag: '"v2"' } }));
    fireEvent.click(refresh);
    await waitFor(() => expect(screen.getByTitle("预览 入口.html").getAttribute("srcdoc")).toContain("第二版"));
    expect(link).toHaveBeenCalledWith(doc, { ...doc, result:undefined });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("连续滚动时引用可见的下一张文字，不能套用顶部页码", () => {
    const cite = vi.fn();
    render(<FramePreview src="" title="幻灯片" reference="demo.pptx" onCite={cite} onRegion={vi.fn()}
      open={{kind:"pptx", blob:new Blob()}} />);
    const frame = screen.getByTitle<HTMLIFrameElement>("幻灯片");
    const receive = (data:object) => fireEvent(window, new MessageEvent("message", {source:frame.contentWindow, data}));
    receive({type:"page", current:2, count:8, label:"第 3 张"});
    receive({type:"visible-pages", pages:[{top:-90,label:"第 3 张"},{top:310,label:"第 4 张"}]});
    receive({type:"nim-selection", text:"下一张的标题", rect:{x:30,y:340,width:150,height:30}});
    fireEvent.click(screen.getByRole("button", {name:"引用并批注"}));
    fireEvent.click(screen.getByRole("button", {name:"引用到对话"}));
    expect(cite).toHaveBeenCalledWith("demo.pptx", "第 4 张 · 下一张的标题", undefined);
  });

  it("旧窗口加载不到演示文稿模块时保留标签和下载入口", async () => {
    mockAttachmentFetch("slides");
    vi.doMock("../src/nim/Office", () => { throw new TypeError("Failed to fetch dynamically imported module"); });
    try {
      renderSingleDoc({ source:"workspace", name:"demo.pptx", key:"ws:demo.pptx", path:"demo.pptx" });
      expect(await screen.findByRole("alert")).toHaveTextContent("文档预览加载失败");
      expect(screen.getByRole("button", {name:"下载 demo.pptx"})).toBeEnabled();
      expect(screen.getByRole("button", {name:"新标签"})).toBeEnabled();
    } finally {
      vi.doUnmock("../src/nim/Office");
    }
  });

  it("只有当前原型的批注可供确认，其他窗口和未经确认的内容不能写入对话", async () => {
    mockAttachmentFetch("<button>确认</button>", "text/html");
    const cite = vi.fn();
    renderSingleDoc({ source:"workspace", name:"index.html", key:"ws:a/index.html", path:"a/index.html" }, cite);
    const frame = await screen.findByTitle<HTMLIFrameElement>("预览 index.html");
    const data = { type:"nim-mark", text:"点选 #save", rect:{x:20,y:35,width:80,height:28} };
    fireEvent.click(screen.getByRole("button", { name:"批注" }));
    fireEvent(window, new MessageEvent("message", { source:frame.contentWindow, data }));
    expect(screen.queryByLabelText("原型批注内容")).toBeNull();
    const target = document.querySelector(".nim-target")!;
    Object.assign(target,{setPointerCapture: vi.fn()});
    fireEvent.pointerDown(target,{pointerId:1,button:0,isPrimary:true});
    fireEvent.pointerUp(target,{pointerId:1,button:0,isPrimary:true});
    fireEvent(window, new MessageEvent("message", { source:window, data }));
    expect(screen.queryByLabelText("原型批注内容")).toBeNull();
    fireEvent(window, new MessageEvent("message", { source:frame.contentWindow, data }));
    fireEvent.change(await screen.findByLabelText("原型批注内容"), { target:{ value:"修改颜色" } });
    expect(cite).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name:"引用到对话" }));
    expect(cite).toHaveBeenCalledWith("a/index.html", "点选 #save", "修改颜色", expect.any(Function));
  });

  it("切换标签时保留预览现场，Esc 分层撤销批注，不关闭面板", async () => {
    const a:WorkbenchDoc = {source:"workspace",name:"a.html",key:"a",path:"a.html"};
    const b:WorkbenchDoc = {source:"workspace",name:"b.html",key:"b",path:"b.html"};
    const close=vi.fn();
    const fetchDoc=vi.spyOn(globalThis,"fetch").mockImplementation(async()=>new Response("<p>内容</p>"));
    const pane=(activeKey:string)=><DocumentPane activeKey={activeKey} tabs={[a,b]} width={48}
      onSelectTab={vi.fn()} onOpenDoc={vi.fn()} onCloseTab={vi.fn()} onResize={vi.fn()} onClose={close} onCite={vi.fn()}/>;
    const {rerender}=render(pane("a"));
    const first=await screen.findByTitle("预览 a.html");
    fireEvent.keyDown(document.body,{key:"M",ctrlKey:true,shiftKey:true,code:"KeyM"});
    expect(screen.getByRole("button",{name:"批注"})).toHaveAttribute("aria-pressed","true");
    rerender(pane("b"));
    await screen.findByTitle("预览 b.html");
    expect(screen.getByRole("button",{name:"批注"})).toHaveAttribute("aria-pressed","false");
    rerender(pane("a"));
    expect(screen.getByTitle("预览 a.html")).toBe(first);
    expect(fetchDoc).toHaveBeenCalledTimes(2);
    fireEvent.keyDown(document,{key:"Escape"});
    expect(screen.getByRole("button",{name:"批注"})).toHaveAttribute("aria-pressed","false");
    expect(close).not.toHaveBeenCalled();
  });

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
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts allow-forms");
    expect(frame.getAttribute("sandbox")).not.toContain("allow-same-origin");
    expect(frame.getAttribute("srcdoc")).toContain("Hello Draft");

    fireEvent.click(screen.getByRole("button", { name: "源码" }));
    expect(frame).not.toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "预览" }));
    expect(screen.getByTitle("预览 draft.html")).toBe(frame);
    fireEvent.click(screen.getByRole("button", { name: "源码" }));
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
    expect(fireEvent.contextMenu(paragraph)).toBe(true);
    selectText(paragraph, "关键设计约束");
    expect(fireEvent.contextMenu(paragraph)).toBe(false);
    expect(screen.getByRole("button", {name: "复制"})).toBeVisible();
    fireEvent.click(screen.getByRole("button", {name: "添加到对话"}));
    const commentField = await screen.findByPlaceholderText("添加可选评论...");
    fireEvent.change(commentField, { target: { value: "改成硬约束" } });
    fireEvent.click(screen.getByRole("button", { name: "引用选中文字" }));
    expect(onCite).toHaveBeenCalledWith("spec.md", "关键设计约束", "改成硬约束", expect.any(Function));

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

  it("顶栏无历史按钮且随左侧列一起移动，工作面板支持打开工作区文件、拖拽本地文件渲染与多条独立批注", async () => {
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

    vi.stubGlobal("fetch", async (url: string) => {
      if (url.startsWith("/api/workbench/files")) {
        return Response.json({
          root_name: "workspace",
          path: "",
          parent: null,
          entries: [
            ...Array.from({length: 300}, (_, i) => ({name: String(i), path: String(i), is_dir: true})),
            { name: "交接信.md", path: "交接信.md", is_dir: false, size: 42 },
          ],
        });
      }
      if (url.startsWith("/api/workbench/file")) {
        return new Response("# 交接信\n\n右侧工作区直开内容。", {
          status: 200,
          headers: { "Content-Type": "text/markdown", ETag: '"revision-1"' },
        });
      }
      return conversationResponse(
        { space: "workbench", revision: 1, head: "m1", messages: { m1: msg } },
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

    // 桌面端最近话题展开后常驻悬浮，开关/调整工作面板和按 Esc 都不会误关最近话题，再次点入口才收起。
    const recent = screen.getByLabelText("最近话题");
    fireEvent.click(recent);
    fireEvent.pointerDown(toggle);
    fireEvent.click(toggle);
    let pane = await screen.findByRole("region", { name: "工作面板" });
    fireEvent.pointerDown(screen.getByRole("separator", { name: "调整预览区宽度" }));
    expect(recent).toHaveAttribute("aria-expanded", "true");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(recent).toHaveAttribute("aria-expanded", "true");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(recent);
    expect(recent).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    pane = await screen.findByRole("region", { name: "工作面板" });
    const leftPane = container.querySelector(".conversation-pane");
    const header = container.querySelector("header");
    expect(leftPane!.contains(header)).toBe(true);
    expect(leftPane!.parentElement).toBe(pane.parentElement);

    // 目录按需展开，但搜索要能直接找到尚未渲染的文件。
    await screen.findByText("显示更多（剩余 1 项）");
    expect(screen.queryByText("交接信.md")).toBeNull();
    const search = screen.getByLabelText("搜索工作区或对话文件");
    fireEvent.change(search, {target: {value: "交接"}});
    expect(screen.getByText("交接信.md")).toBeVisible();
    expect(screen.queryByText("显示更多（剩余 1 项）")).toBeNull();
    fireEvent.change(search, {target: {value: ""}});
    fireEvent.click(screen.getByText("显示更多（剩余 1 项）"));
    // 1) 从启动页点开工作区文件并添加带专属评论的文档批注 #1
    fireEvent.click(await screen.findByRole("button", { name: /交接信\.md/ }));
    const docPara = await screen.findByText("右侧工作区直开内容。");
    // Closing the pane keeps the same document node and scroll container alive.
    fireEvent.click(screen.getByRole("button",{name:"关闭预览"}));
    expect(docPara).not.toBeVisible();
    fireEvent.click(toggle);
    expect(screen.getByText("右侧工作区直开内容。")).toBe(docPara);
    expect(docPara).toBeVisible();
    selectText(docPara, "工作区直开");
    fireEvent.mouseUp(docPara, { button: 0, clientX: 260, clientY: 160 });
    expect(screen.queryByLabelText("添加可选评论")).toBeNull();
    expect(window.getSelection()?.toString()).toBe("工作区直开");
    fireEvent.click(screen.getByRole("button", {name: "添加到对话"}));
    expect(screen.getByLabelText("添加可选评论")).toHaveFocus();
    fireEvent.change(await screen.findByPlaceholderText("添加可选评论..."), { target: { value: "这里改文案" } });
    fireEvent.click(screen.getByRole("button", { name: "引用选中文字" }));
    expect(await screen.findByRole("button", {name: /文档 交接信.md/})).toHaveTextContent("这里改文案");
    expect(screen.getByLabelText("消息")).toHaveValue("");
    expect(screen.getByRole("button", {name: /文档 交接信.md/})).toHaveAttribute("title",
      expect.stringContaining("在工作区查看 交接信.md"));

    // 2) 直接拖拽一个本地 Markdown 文件到右侧面板即时渲染（无需上传到聊天待发区）
    const dropped = new File(["# 本地拖入\n\n直接渲染成功。"], "dropped.md", { type: "text/markdown" });
    Object.defineProperty(dropped, "text", { value: async () => "# 本地拖入\n\n直接渲染成功。" });
    fireEvent.drop(pane, { dataTransfer: { types: ["Files"], files: [dropped] } });
    expect(await screen.findByText("直接渲染成功。")).toBeInTheDocument();

    // 3) 点 "+" 回启动页，确认已聚焦纯文件浏览（无浏览器入口）
    fireEvent.click(screen.getByRole("button", { name: "新标签" }));
    expect(await screen.findByLabelText("搜索工作区或对话文件")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /启动 DevTools 批注/ })).not.toBeInTheDocument();
  });

  it("框选区域按钮在截图中和框选激活时不可重复点击，取消或切走后恢复正常", async () => {
    const firstShot = Promise.withResolvers<string>();
    const secondShot = Promise.withResolvers<string>();
    const capture = vi.fn<() => Promise<string>>()
      .mockReturnValueOnce(firstShot.promise)
      .mockReturnValueOnce(secondShot.promise);
    vi.stubGlobal("workBrowser", { capture });
    const a = workspaceFile("notes.md");
    const b = workspaceFile("other.md");
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      const body = url.includes("other.md") ? "# 另一篇\n\n其他文档。" : "# 标题\n\n正文内容。";
      return new Response(body, { headers: { "Content-Type": "text/markdown", ETag: '"v1"' } });
    });
    const renderPane = (activeKey: string) => (
      <DocumentPane
        tabs={[a, b]}
        activeKey={activeKey}
        width={48}
        onSelectTab={vi.fn()}
        onOpenDoc={vi.fn()}
        onLink={vi.fn()}
        onCloseTab={vi.fn()}
        onResize={vi.fn()}
        onClose={vi.fn()}
        onCite={vi.fn()}
        onClip={vi.fn().mockResolvedValue(undefined)}
      />
    );
    const { rerender } = render(renderPane(a.key));
    await screen.findByText("正文内容。");

    const selectBtn = screen.getByRole("button", { name: "框选区域" });
    expect(selectBtn).toBeEnabled();
    expect(selectBtn).toHaveAttribute("aria-pressed", "false");

    // 截图中禁止重入，连点只发起一次 capture
    fireEvent.click(selectBtn);
    expect(selectBtn).toBeDisabled();
    expect(selectBtn).toHaveAttribute("aria-busy", "true");
    fireEvent.click(selectBtn);
    expect(capture).toHaveBeenCalledTimes(1);

    // 截图返回进入框选浮层后，按钮保持禁用且处于激活态，避免套娃截图
    firstShot.resolve("data:image/png;base64,iVBORw0KGgo=");
    expect(await screen.findByRole("dialog", { name: "框选批注" })).toBeVisible();
    expect(selectBtn).toBeDisabled();
    expect(selectBtn).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "源码" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "编辑" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "引用文档" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "下载 notes.md" })).toBeDisabled();
    fireEvent.click(selectBtn);
    expect(capture).toHaveBeenCalledTimes(1);

    // 取消框选后按钮恢复可点
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("dialog", { name: "框选批注" })).toBeNull();
    expect(selectBtn).toBeEnabled();
    expect(selectBtn).toHaveAttribute("aria-pressed", "false");

    // 截图挂起期间切换标签页离开，迟到结果不得弹出旧浮层，切回后仍可再次框选
    fireEvent.click(selectBtn);
    expect(capture).toHaveBeenCalledTimes(2);
    rerender(renderPane(b.key));
    secondShot.resolve("data:image/png;base64,iVBORw0KGgo=");
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "框选批注" })).toBeNull());
    rerender(renderPane(a.key));
    expect(screen.queryByRole("dialog", { name: "框选批注" })).toBeNull();
    expect(screen.getByRole("button", { name: "框选区域" })).toBeEnabled();
  });

  it("工作区支持从顶栏和目录页在系统文件管理器中打开目录或当前文件，失败时明确提示", async () => {
    const requests: { url: string; method?: string }[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      requests.push({ url, method: init?.method });
      if (url === "/api/workbench/files") {
        return Response.json({
          root_name: "workspace",
          path: "",
          parent: null,
          entries: [{ name: "docs", path: "docs", is_dir: true, size: null }],
        });
      }
      if (url === "/api/workbench/files?path=docs") {
        return Response.json({
          root_name: "workspace",
          path: "docs",
          parent: "",
          entries: [{ name: "plan.md", path: "docs/plan.md", is_dir: false, size: 12 }],
        });
      }
      if (url.startsWith("/api/workbench/file")) {
        return new Response("# Plan", { headers: { "Content-Type": "text/markdown", ETag: '"v1"' } });
      }
      if (url.startsWith("/api/workbench/open-folder")) {
        return new Response(null, { status: 204 });
      }
      throw new Error("unexpected url: " + url);
    });

    const doc = workspaceFile("docs/plan.md");
    const renderPane = (tabs: WorkbenchDoc[], activeKey: string) => (
      <DocumentPane
        tabs={tabs}
        activeKey={activeKey}
        width={48}
        onSelectTab={vi.fn()}
        onOpenDoc={vi.fn()}
        onCloseTab={vi.fn()}
        onResize={vi.fn()}
        onClose={vi.fn()}
        onCite={vi.fn()}
      />
    );

    const { rerender } = render(renderPane([], "launcher"));
    fireEvent.click(await screen.findByRole("button", { name: "docs" }));
    await screen.findByRole("button", { name: /plan\.md/ });

    // Launcher 目录头入口打开当前浏览的子目录
    fireEvent.click(screen.getByRole("button", { name: "在文件管理器中打开当前目录" }));
    await waitFor(() => expect(requests).toContainEqual({ url: "/api/workbench/open-folder?path=docs", method: "POST" }));

    // 查看工作区文件时，顶栏入口定位当前文件
    rerender(renderPane([doc], doc.key));
    await screen.findByText("Plan");
    fireEvent.click(screen.getByRole("button", { name: "在文件管理器中打开工作区" }));
    await waitFor(() => expect(requests).toContainEqual({ url: "/api/workbench/open-folder?path=docs%2Fplan.md", method: "POST" }));

    // 后端报错时显示可关闭提示
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      Response.json({ detail: "找不到对应文件或目录。" }, { status: 404 }),
    );
    fireEvent.click(screen.getByRole("button", { name: "在文件管理器中打开工作区" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("找不到对应文件或目录。");
    fireEvent.click(alert);
    expect(screen.queryByRole("alert")).toBeNull();

    // 局域网等非本机页面不暴露打开本机文件管理器入口
    const originalLocation = window.location;
    vi.stubGlobal("location", { ...originalLocation, protocol: "http:", hostname: "192.168.1.20" });
    rerender(renderPane([], "launcher"));
    expect(screen.queryByRole("button", { name: "在文件管理器中打开工作区" })).toBeNull();
    expect(screen.queryByRole("button", { name: "在文件管理器中打开当前目录" })).toBeNull();
  });
});
