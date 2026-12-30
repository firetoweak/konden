import { selectText } from "./selectText";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { VirtuosoMockContext } from "react-virtuoso";
import { App } from "../src/App";
import { excerpt } from "../src/ConversationRail";
import { MarkdownMessage } from "../src/features/conversation/MarkdownMessage";
import { quoteImages, splitQuotes, withQuotes, type DocumentQuote } from "../src/features/conversation/quote";
import { targetFromLink, type DocumentCommand, type DocumentResult, type PanelCommand } from "../src/features/document/workspace";
import { citationUrl, webAddress, webPins, webQuote, type Mark } from "../src/nim/webQuote";
import { conversationResponse } from "./conversationFixture";
import { mockViewport } from "./mockViewport";

window.matchMedia = media => Object.assign(new EventTarget(), {
  media, matches: false, onchange: null, addListener() {}, removeListener() {},
});
afterEach(() => {
  cleanup();
  Reflect.deleteProperty(document, "fonts");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

function mockDesktop(subscribe: (handler: (command: DocumentCommand) => Promise<DocumentResult>) => void) {
  vi.stubGlobal("workBrowser", {
    onOpened: () => vi.fn(), onClosed: () => vi.fn(), onState: () => vi.fn(),
    onDocument(listener: (command: DocumentCommand) => Promise<DocumentResult>) {
      subscribe(listener);
      return () => {};
    },
  });
}

const target = {
  path: "工作副本/af3d/行程[2] #1.pdf", version: '"v1"', page: 2, zoom: null, offset: 0.15,
  rect: { x: 0.1, y: 0.15, width: 0.4, height: 0.05 },
};

function renderLinks(text: string, workbench: (url: string) => Promise<Response>) {
  mockViewport();
  const a = {topic:"a",sequence:1,id:"a",parent:null,text:"核对源码",user:true,at:"2026-12-17T08:00:00Z",keepTail:false,branch:false};
  const b = {...a,id:"b",parent:"a",sequence:2,user:false,text};
  vi.stubGlobal("fetch", async (url: string) => url.startsWith("/api/workbench/") ? workbench(url)
    : conversationResponse({space:"links",revision:2,head:"b",messages:{a,b}}, url));
  render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:80}}><App/></VirtuosoMockContext.Provider>);
}

test("代码链接只在点击后读取，同一工作区文件的绝对与相对链接复用标签，越界不误标", async () => {
  const read = vi.fn(async (url: string) => url.startsWith("/api/workbench/relative?")
    ? Response.json("src/示例 1.md") : new Response("第一行\r\n第二行\r\n第三行", {headers:{ETag:'"1"'}}));
  const path = "src/示例%201.md";
  renderLinks("[范围](file:///D:/project/" + path + "#L2-L3) [单行](./" + path + "#L1) [失效](" + path + "#L4)", read);
  const range = await screen.findByRole("button", {name:"范围"}, {timeout:3000});
  const highlighted = () => Array.from(document.querySelectorAll(".doc-line-numbers [data-highlight]"), el => el.textContent);
  expect(read).not.toHaveBeenCalled();
  fireEvent.click(range);
  await waitFor(() => expect(highlighted()).toEqual(["2","3"]));
  expect(screen.getByText("编辑")).toBeVisible();
  expect(read.mock.calls.map(([url]) => new URL(url,location.href).searchParams.get("path")))
    .toEqual(["D:/project/src/示例 1.md", "src/示例 1.md"]);
  fireEvent.click(screen.getByLabelText("关闭预览"));
  fireEvent.click(screen.getByRole("button",{name:"单行"}));
  expect(highlighted()).toEqual(["1"]);
  expect(screen.getAllByRole("tab")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button",{name:"失效"}));
  expect(screen.getByText(/行号超出范围/)).toBeVisible();
  expect(highlighted()).toEqual([]);
  fireEvent.click(screen.getByRole("button",{name:"单行"}));
  expect(screen.queryByText(/行号超出范围/)).toBeNull();
  expect(highlighted()).toEqual(["1"]);
  expect(read).toHaveBeenCalledTimes(2);
});

test("从只读快照点击同路径的源码引用，原标签显示当前文件并允许编辑", async () => {
  Object.defineProperty(document,"fonts",{configurable:true,value:{ready:Promise.resolve()}});
  const snapshot = "a".repeat(64);
  renderLinks("[旧版](#workspace?path=note.txt&version=v1&snapshot=" + snapshot + ") [源码](note.txt#L1)", async url =>
    url.startsWith("/api/workbench/result?") ? new Response("旧内容", {headers:{ETag:"v1"}})
      : new Response("新内容", {headers:{ETag:"v2"}}));
  fireEvent.click(await screen.findByRole("button",{name:"旧版"}));
  await screen.findByText("旧内容");
  expect(screen.queryByText("编辑")).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"源码"}));
  await screen.findByText("新内容");
  expect(screen.getByText("编辑")).toBeVisible();
  expect(screen.getAllByRole("tab")).toHaveLength(1);
});

test("旧的绝对路径解析迟到时，不弹出文件框打断后来打开的文档", async () => {
  mockDesktop(() => {});
  const chooseFiles = vi.fn();
  Object.assign(window.workBrowser!, {chooseFiles});
  const pending = Promise.withResolvers<Response>();
  renderLinks("[旧链接](file:///D:/older.py) [当前](current.txt)", async url =>
    url.includes("/relative?") ? pending.promise : new Response("正文"));
  fireEvent.click(await screen.findByRole("button",{name:"旧链接"}));
  fireEvent.click(screen.getByRole("button",{name:"当前"}));
  await screen.findByText("正文");
  await act(async () => { pending.resolve(Response.json(null)); });
  expect(chooseFiles).not.toHaveBeenCalled();
  expect(screen.getByRole("tab")).toHaveTextContent("current.txt");
});

test("外部源码先确认，取消不打开，重复点击已打开的原件不重复读取或导入", async () => {
  mockDesktop(() => {});
  const chooseFiles = vi.fn().mockResolvedValueOnce([]).mockResolvedValue([{
    name:"demo.py",type:"text/plain",lastModified:1,bytes:new TextEncoder().encode("one\ntwo"),
  }]);
  Object.assign(window.workBrowser!, {chooseFiles});
  const read = vi.fn(async (_url: string) => Response.json(null));
  renderLinks("[原件](file:///E:/demo.py#L2)",read);
  const button = await screen.findByRole("button",{name:"原件"});
  await act(async () => { fireEvent.click(button); });
  expect(chooseFiles).toHaveBeenCalledWith("E:/demo.py");
  expect(screen.queryByRole("tab")).toBeNull();
  fireEvent.click(button);
  await screen.findByText("编辑副本");
  fireEvent.click(screen.getByLabelText("关闭预览"));
  fireEvent.click(screen.getByRole("button",{name:"原件"}));
  await screen.findByRole("button",{name:"编辑副本"});
  expect(chooseFiles).toHaveBeenCalledTimes(2);
  expect(screen.getAllByRole("tab")).toHaveLength(1);
  expect(read.mock.calls.every(([url]) => url.startsWith("/api/workbench/relative?"))).toBe(true);
});

test("不安全的路径和协议只保留文字，网页版网页链接仍在新标签打开", () => {
  const paths = ["../secret", "%2e%2e/secret", "file://host/share", "//host/share", "file:///C:/a%5Cb",
    "javascript:alert(1)", "bad%FF", "a.py#L0", "a.py#L3-L1", "a.py#L2-extra"];
  render(<MarkdownMessage openDocument={vi.fn()}
    text={paths.map(path => "[无效](" + path + ")").join(" ") + " [网页](https://example.org/a#L1)"}/>);
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.getByRole("link")).toHaveAttribute("target","_blank");
  expect(screen.getByRole("link")).toHaveAttribute("href","https://example.org/a#L1");
});

test("桌面端用当前网址复用标签，保留源码锚点，修饰键交给系统浏览器", async () => {
  mockDesktop(() => {});
  const openExternal = vi.fn();
  const states = new Set<(state: object) => void>();
  Object.assign(window.workBrowser!, {openExternal, onMark: () => vi.fn(), hide:vi.fn(),
    onState(listener: (state: object) => void) { states.add(listener); return () => states.delete(listener); }});
  const url = "https://example.org/source#L3-L6";
  renderLinks("[代码](" + url + ")",vi.fn());
  fireEvent.click(await screen.findByRole("link",{name:"代码"}),{ctrlKey:true});
  expect(openExternal).toHaveBeenCalledWith(url);
  expect(screen.queryByRole("tab")).toBeNull();
  const click = () => fireEvent.click(screen.getByRole("link",{name:"代码"}));
  click();
  click();
  expect(screen.getByLabelText("网页地址")).toHaveValue(url);
  expect(screen.getAllByRole("tab")).toHaveLength(1);
  const key = screen.getByLabelText<HTMLSelectElement>("所有标签").value;
  act(() => { for (const listener of states) listener({key, title:"已跳转", url:"https://example.org/next"}); });
  expect(screen.getByLabelText("网页地址")).toHaveValue("https://example.org/next");
  click();
  expect(screen.getAllByRole("tab")).toHaveLength(2);
  expect(screen.getByLabelText("网页地址")).toHaveValue(url);
});

test("历史框选按附件身份配对，同名图片、重复选区和已移除的截图都不会串图", () => {
  const quote: DocumentQuote = {
    kind: "document", fileName: "行程[2] #1.pdf", target, text: "第 2 页 · 框选",
    screenshot: "sha256:crop", comment: "改成路线\n其余保留",
  };
  const restored = splitQuotes(withQuotes("一并处理", [quote, quote]));
  expect(restored).toEqual({ body: "一并处理", quotes: [quote, quote] });
  // A workspace file selected by path alone does not prove a separate original exists.
  expect(withQuotes("", [quote])).not.toContain("原件已保留");
  expect(splitQuotes(withQuotes("", [quote]).replace(/工作区文件，[^\]]+/, "工作区文件，路径相对工作目录")).quotes).toEqual([quote]);
  const other = { id: "sha256:other", image: true, name: "图片" };
  const crop = { ...other, id: quote.screenshot! };
  expect(quoteImages(restored.quotes, [other, crop])).toEqual({ separate: [other], inline: [crop, undefined] });
  expect(splitQuotes(withQuotes("", [quote]).replace(target.path, "../outside")).quotes).toEqual([]);
});

test("HTML 框选沿用任务，卡片指向正在查看的文件", () => {
  const result = { path: "demo.html", version: '"first"', task: "command_" + "d".repeat(32) };
  const quote: DocumentQuote = { kind: "document", fileName: result.path, target: { ...result, rect: target.rect },
    text: "预算", screenshot: "sha256:second", comment: "换一条进度条" };
  const sent = withQuotes("继续改", [quote]);
  expect(splitQuotes(sent).quotes).toEqual([quote]);
  expect(sent).not.toMatch(/instruct_external|attachments|工作面板展示/);
  const href = "#workspace?" + new URLSearchParams(result);
  expect(targetFromLink(href)).toEqual(result);
  expect(targetFromLink(href + "&snapshot=" + "a".repeat(64))).toEqual(result);
  expect(targetFromLink(href.replace(result.task, "wrong"))).toBeUndefined();
  const link = "[手账](" + href + ")";
  const openDocument = vi.fn();
  const {rerender} = render(<MarkdownMessage text={link} openDocument={openDocument} activePath={result.path}/>);
  expect(screen.getByRole("button")).toHaveAttribute("aria-current", "true");
  rerender(<MarkdownMessage text={link} openDocument={openDocument} activePath="other.html"/>);
  expect(screen.getByRole("button")).not.toHaveAttribute("aria-current");
  fireEvent.click(screen.getByRole("button"));
  expect(openDocument).toHaveBeenCalledWith(result);
});

test("手动附图内容相同也保留其文件名，取消前一条后图片位置仍按本次发送顺序标注", () => {
  const manual = {id:"same", image:true, name:"原图.png"};
  const doc = {id:"file", image:false, name:"说明.txt"};
  const clip = {id:"same", image:true, name:"截图.png", citation:true as const};
  const q: DocumentQuote = {kind:"document", fileName:"https://example.test/", text:"按钮", screenshot:clip.id};
  const file: DocumentQuote = {...q, fileName:"行程[2] #1.pdf", target, screenshot:"second"};
  const next = {...clip, id:"second"};
  const {inline, separate} = quoteImages([q, file], [manual, doc, clip, next]);
  expect(inline).toEqual([clip, next]);
  expect(separate).toEqual([manual, doc]);
  const message = withQuotes("核对", [q, file], [manual, doc, clip, next]);
  expect(message).toContain("批注 1，见本条消息第 2 张图");
  expect(message).toContain("批注 2，见本条消息第 3 张图");
  expect(splitQuotes(message)).toEqual({body:"核对", quotes:[q, file]});
  expect(withQuotes("", [file], [manual, doc, next])).toContain("批注 1，见本条消息第 2 张图");
  expect(withQuotes("", [file], [manual])).not.toContain("张图");
});

test("结果链接只在点击后定位，文件路径与矩形超界时不能跳转", () => {
  const params = new URLSearchParams({ path: target.path, page: "2", version: target.version,
    zoom: "fit", offset: "0.15", rect: "0.1,0.15,0.4,0.05" });
  const link = "#workspace?" + params;
  const openDocument = vi.fn();
  const text = "[查看结果](" + link + ")";
  const {rerender} = render(<MarkdownMessage text={text}/>);
  expect(screen.queryByRole("button")).toBeNull();
  rerender(<MarkdownMessage text={text} openDocument={openDocument}/>);
  expect(openDocument).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", {name:"查看结果"}));
  expect(openDocument).toHaveBeenCalledWith(target);
  params.set("rect", "0.9,0,0.5,1");
  expect(targetFromLink("#workspace?" + params)).toBeUndefined();
  params.delete("rect");
  for (const path of ["../secret", "C:/file", "a/../b", "/outside", "https://example.org"]) {
    params.set("path", path);
    expect(targetFromLink("#workspace?" + params)).toBeUndefined();
  }
});

test("话题摘要截断交付链接时只展示文件名，不泄露定位参数", () => {
  const params = new URLSearchParams({path:"个人材料/旅行计划/行程手册.pdf",version:"v1",snapshot:"a".repeat(64),page:"2"});
  const link = "[行程手册.pdf](#workspace?" + params + ")";
  expect(excerpt({text:link.slice(0, 160)})).toBe("行程手册.pdf");
  expect(excerpt({text:link})).toBe("行程手册.pdf");
});

test("HTML 卡片展示回复标题，带定位的链接仍保留定位动作，预览里的链接不能操作工作区", () => {
  const path = "读书/清单 01.html";
  const params = new URLSearchParams({path,version:"a"});
  const link = "[我的阅读清单](#workspace?" + params + ")";
  expect(excerpt({text:link})).toBe("我的阅读清单");
  const openDocument = vi.fn();
  const {rerender} = render(<MarkdownMessage text={link}/>);
  expect(screen.queryByRole("button")).toBeNull();
  rerender(<MarkdownMessage text={link} openDocument={openDocument}/>);
  const card = screen.getByRole("button",{name:"打开 HTML 清单 01.html"});
  expect(card).toHaveTextContent("我的阅读清单");
  expect(openDocument).not.toHaveBeenCalled();
  fireEvent.click(card);
  expect(openDocument).toHaveBeenCalledWith(expect.objectContaining({path,version:"a"}));
  const anchor = {selector:"#book",text:"小王子"};
  params.set("anchor",JSON.stringify(anchor));
  rerender(<MarkdownMessage text={"[查看选区](#workspace?" + params + ")"} openDocument={openDocument}/>);
  fireEvent.click(screen.getByRole("button",{name:"查看选区"}));
  expect(openDocument).toHaveBeenLastCalledWith(expect.objectContaining({path,anchor}));
});

test("本地开发网址、裁切后的范围和项目线索在多条批注里对应，不再包含共享状态", () => {
  expect(webAddress("localhost:5173/a")?.href).toBe("http://localhost:5173/a");
  expect(webAddress("127.0.0.1:3000")?.href).toBe("http://127.0.0.1:3000/");
  expect(webAddress("localhost:80@other.test")).toBeUndefined();
  expect(webAddress("note.txt")).toBeUndefined();
  const raw = webAddress("[::1]:5173/view?q=a&token=private#session=b")!;
  const fileName = citationUrl(raw.href);
  expect(fileName).toBe("http://[::1]:5173/view?q=a");
  const rect = {x:.1,y:.1,width:.25,height:.25};
  const item = {dom:"<li>",selector:".book",text:"海底两万里",rect,source:"src/Books.tsx:3"};
  const mark:Mark = {key:"tab",url:raw.href,src:"",rect,viewport:{x:0,y:400,width:800,height:500},
    project:{path:"books",origin:raw.origin},nodes:[item,{...item,text:"框外内容",rect:{...rect,y:.7}}]};
  const first = webQuote(mark);
  expect(first).toContain("src/Books.tsx:3");
  expect(first).toContain("books");
  expect(first).not.toMatch(/框外内容|private|workspace_inspect/);
  const second = webQuote(mark,{...rect,y:.7});
  expect(second).toContain("框外内容");
  expect(second).not.toContain("海底两万里");
  expect(second).not.toContain("共享");
  expect(second).not.toContain("workspace_inspect");
  const quotes:DocumentQuote[] = [first,second].map((text,i) => ({kind:"document",fileName,text,screenshot:"img"+i}));
  const restored = splitQuotes(withQuotes("改这两处",quotes));
  expect(restored.quotes).toEqual(quotes);
  expect(webPins(restored.quotes.map(({text},i)=>({index:i+2,text})))).toEqual([
    {index:2,x:80,y:450},{index:3,x:80,y:750},
  ]);
});

test("生成 HTML 不打断草稿，空闲时直接展示，编辑地址时延后刷新，切换和关闭后只留对话卡片", async () => {
  mockViewport();
  const a = {topic:"a",sequence:1,id:"a",parent:null,text:"做张清单",user:true,at:"2026-12-17T08:00:00Z",keepTail:false,branch:false};
  const b = {...a,id:"b",parent:"a",sequence:2,user:false,text:"[阅读清单](#workspace?path=books.html&version=first)"};
  const first = {space:"cards",revision:1,head:"a",messages:{a}};
  let replied = false;
  let handle!: (command: DocumentCommand) => Promise<DocumentResult>;
  mockDesktop(listener => { handle = listener; });
  vi.stubGlobal("fetch", async (url:string) => {
    if (url.startsWith("/api/workbench/file?")) return new Response("<p>清单</p>", {headers:{ETag:"first"}});
    return conversationResponse(replied ? {...first, revision:2, head:"b", messages:{a,b}} : first, url);
  });
  render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:80}}><App/></VirtuosoMockContext.Provider>);
  const input = await screen.findByLabelText("消息");
  input.focus();
  fireEvent.change(input,{target:{value:"我还想看"}});
  const offer = {action:"present", path:"books.html", name:"books.html", title:"阅读清单", version:"first"} as const;
  await act(async () => { expect(await handle(offer)).toMatchObject({delivery:"card"}); });
  expect(input).toHaveFocus();
  expect(input).toHaveValue("我还想看");
  expect(screen.queryByRole("tab")).toBeNull();
  expect(screen.queryByLabelText("收起工作区提示")).toBeNull();
  replied = true;
  await screen.findByRole("button",{name:"打开 HTML books.html"});
  fireEvent.change(input,{target:{value:""}});
  expect(screen.queryByRole("tab")).toBeNull();
  let delivery!: Promise<DocumentResult>;
  await act(async () => { delivery = handle(offer); });
  await screen.findByTitle("预览 books.html");
  await act(async () => { expect(await delivery).toMatchObject({delivery:"opened"}); });
  expect(screen.getByRole("tab",{name:"books.html"})).toHaveAttribute("aria-selected","true");
  const address = screen.getByLabelText("当前地址");
  address.focus();
  fireEvent.change(address, { target: { value: "还在输地址" } });
  await act(async () => {
    expect(await handle({ ...offer, version: "next" })).toMatchObject({delivery:"deferred"});
  });
  expect(address).toHaveFocus();
  expect(address).toHaveValue("还在输地址");
  fireEvent.keyDown(address, { key: "Escape" });
  await act(async () => {
    expect(await handle({...offer, path:"another.html",name:"another.html"})).toMatchObject({delivery:"card"});
  });
  expect(screen.queryByRole("tab",{name:"another.html"})).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"关闭预览"}));
  await act(async () => { expect(await handle(offer)).toMatchObject({delivery:"card"}); });
  expect(screen.queryByRole("region",{name:"工作面板"})).toBeNull();
});

test("同一文档批注期间只保留最新交付，批注结束后在原阅读位置刷新", async () => {
  mockViewport();
  const a = {topic:"a",sequence:1,id:"a",parent:null,text:"看文档",user:true,at:"2026-12-17T08:00:00Z",keepTail:false,branch:false};
  const first = {space:"review",revision:1,head:"a",messages:{a}};
  let handle!: (command: DocumentCommand) => Promise<DocumentResult>;
  mockDesktop(listener => { handle = listener; });
  Object.defineProperty(document,"fonts",{configurable:true,value:{ready:Promise.resolve()}});
  const reads: string[] = [];
  const pending = Promise.withResolvers<Response>();
  vi.stubGlobal("fetch", async (url:string) => {
    if (!url.startsWith("/api/workbench/result?")) return conversationResponse(first, url);
    const version = new URL(url, location.origin).searchParams.get("version")!;
    reads.push(version);
    if (version === "4") return pending.promise;
    return new Response("正文" + version, {headers:{ETag:version}});
  });
  render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:80}}><App/></VirtuosoMockContext.Provider>);
  await screen.findByLabelText("消息");
  const show = (version:string) => handle({action:"present", path:"note.md", name:"note.md", version, snapshot:version.repeat(64)});
  await act(async () => { expect(await show("1")).toMatchObject({delivery:"opened"}); });
  const paragraph = await screen.findByText("正文1");
  const host = paragraph.closest(".doc-body")!;
  Object.defineProperty(host, "scrollHeight", {value:1000});
  host.scrollTop = 400;
  selectText(paragraph, "正文");
  fireEvent.mouseUp(paragraph, {button:0, clientX:90, clientY:150});
  fireEvent.click(screen.getByRole("button", {name:"添加到对话"}));
  const comment = await screen.findByLabelText("添加可选评论");
  fireEvent.change(comment,{target:{value:"还在写"}});
  for (const version of ["2","3"]) {
    await act(async () => { expect(await show(version)).toMatchObject({delivery:"deferred"}); });
  }
  expect(comment).toHaveValue("还在写");
  expect(paragraph).toBeVisible();
  fireEvent.keyDown(comment, {key:"Escape"});
  expect(await screen.findByText("正文3")).toBeVisible();
  expect(reads).toEqual(["1","3"]);
  expect(host.scrollTop).toBe(400);

  // A late fetch still targets the same path after hiding and restoring the pane.
  // It must not change what the reader chose to resume.
  let delivery!: Promise<DocumentResult>;
  await act(async () => { delivery = show("4"); });
  expect(reads.at(-1)).toBe("4");
  const toggle = screen.getByRole("button",{name:"工作面板"});
  fireEvent.click(toggle);
  fireEvent.click(toggle);
  await act(async () => {
    pending.resolve(new Response("正文4", {headers:{ETag:"4"}}));
    expect(await delivery).toMatchObject({delivery:"card"});
  });
  expect(screen.getByText("正文3")).toBeVisible();

  const revised = {action:"present", path:"另存.md", name:"另存.md", replaces:"note.md", version:"5", snapshot:"5".repeat(64)} as const;
  const input = screen.getByLabelText("消息");
  input.focus();
  fireEvent.change(input,{target:{value:"还在聊天"}});
  fireEvent.wheel(host,{deltaY:120});
  let got!: DocumentResult;
  await act(async () => { got = await handle(revised); });
  expect(got).toMatchObject({delivery:"current"});
  expect(screen.getByText("正文5")).toBeVisible();
  expect(screen.getAllByRole("tab")).toHaveLength(1);
  expect(screen.getByRole("tab",{name:"另存.md"})).toHaveAttribute("aria-selected","true");
  expect(input).toHaveFocus();
  expect(input).toHaveValue("还在聊天");
  expect(host.scrollTop).toBe(400);
  expect(await handle({action:"inspect"})).toMatchObject({path:"另存.md", version:"5"});
  await act(async () => {
    expect(await handle({...revised,path:"其他.md",name:"其他.md"})).toMatchObject({delivery:"card"});
  });
  expect(screen.getByText("正文5")).toBeVisible();
});

test("本地文件只有确认引用才导入，导入中切话题不串稿，重复引用沿用同一工作副本", async () => {
  mockViewport();
  const a = {topic:"a",sequence:1,id:"a",parent:null,text:"Earlier",user:true,at:"2026-12-17T08:00:00Z",keepTail:false,branch:false};
  const b = {...a,topic:"b",sequence:2,id:"b",text:"Current"};
  const snapshot = {space:"main",revision:2,messages:{a,b},head:"b"};
  let finish!: () => void;
  const upload = new Promise<void>(resolve => { finish = resolve; });
  const file = new File(["正文"], "笔记.md", { type:"text/markdown" });
  Object.defineProperty(file, "text", {value:async () => "正文"});
  const path = "工作副本/first/笔记.md";
  const imports: FormData[] = [];
  const sent: {text:string}[] = [];
  let handle!: (command: DocumentCommand) => Promise<DocumentResult>;
  mockDesktop(listener => { handle = listener; });
  vi.stubGlobal("fetch", async (url:string, init:RequestInit) => {
    if (url === "/api/workbench/import") {
      imports.push(init.body as FormData);
      await upload;
      return Response.json({path, name:file.name, size:file.size}, {status:201,headers:{ETag:'"rev1"'}});
    }
    if (url.startsWith("/api/workbench/files")) return Response.json({entries:[], path:"",root_name:"workspace",parent:null});
    if (url.startsWith("/api/workbench/file?")) return new Response("正文", {headers:{ETag:'"rev1"'}});
    if (url === "/api/send") { sent.push(JSON.parse(String(init.body))); return new Response(null,{status:204}); }
    return conversationResponse(snapshot, url);
  });
  render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:80}}><App/></VirtuosoMockContext.Provider>);
  const input = await screen.findByLabelText("消息");
  fireEvent.click(screen.getByRole("button", {name:"工作面板"}));
  const panel = await screen.findByRole("region", {name:"工作面板"});
  fireEvent.drop(panel, { dataTransfer: { types:["Files"], files:[file] } });
  await screen.findByText("正文");
  expect(await handle({action:"inspect"})).toHaveProperty("error");
  expect(imports).toHaveLength(0);
  fireEvent.click(screen.getByRole("button", {name:"引用文档"}));
  expect(imports[0].get("file")).toBe(file);
  fireEvent.change(input, {target:{value:"B 的补充"}});
  expect(screen.getByRole("button", {name:"发送"})).toBeDisabled();
  fireEvent.keyDown(window,{ctrlKey:true,key:"k"});
  fireEvent.click(await screen.findByRole("button", {name:/Earlier/}));
  await waitFor(() => expect(input).toHaveValue(""));
  fireEvent.change(input, {target:{value:"A 的草稿"}});
  await act(async () => { finish(); await upload; });
  expect(screen.queryByRole("button", {name:/文档 笔记.md/})).toBeNull();
  expect(input).toHaveValue("A 的草稿");
  expect(await handle({action:"inspect"})).toMatchObject({path, version:'"rev1"'});
  fireEvent.click(screen.getByRole("button",{name:"最新会话"}));
  expect(input).toHaveValue("B 的补充");
  await screen.findByRole("button",{name:/文档 笔记.md/});
  fireEvent.click(screen.getByRole("button", {name:"引用文档"}));
  await waitFor(() => expect(screen.getAllByRole("button",{name:/文档 笔记.md/})).toHaveLength(2));
  expect(imports).toHaveLength(1);
  input.focus();
  await act(async () => { await handle({action:"present", ...target, name:"另一份.pdf"}); });
  expect(input).toHaveFocus();
  expect(screen.getByRole("tab", {name:"笔记.md"})).toHaveAttribute("aria-selected","true");
  expect(screen.queryByRole("tab", {name:"另一份.pdf"})).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"发送"}));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0].text).toContain("工作副本，原件已保留");
  expect(sent[0].text).toContain("批注 2");
  expect(sent[0].text).not.toContain("修改完成后");
  expect(sent[0].text).not.toContain("自动更新");
  expect(splitQuotes(sent[0].text)).toMatchObject({body:"B 的补充", quotes:[
    {target:{path,version:'"rev1"',workingCopy:true}}, {target:{path,version:'"rev1"',workingCopy:true}},
  ]});
});

test("按标签关闭时保留同网址的其他标签，批量结果反映最终界面", async () => {
  let command!: (value: DocumentCommand) => Promise<DocumentResult>;
  mockDesktop(listener => {command=listener;});
  const close = vi.fn();
  Object.assign(window.workBrowser!, {onMark:()=>vi.fn(),hide:vi.fn(),close});
  renderLinks("测试面板", async()=>Response.json({entries:[],parent:null,path:""}));
  await waitFor(()=>expect(command).toBeDefined());
  const send = async (args: Omit<Extract<PanelCommand,{operation:"close"}>,"action"> | Omit<Extract<PanelCommand,{operation?:undefined}>,"action">) => {
    let response: unknown;
    await act(async()=>{response=await command({action:"panel",...args});});
    return response;
  };
  const url="https://example.org/page";
  await send({tab:"browser:a",url});
  await send({tab:"browser:b",url,foreground:false});
  expect(await send({operation:"close",tab:["browser:b","browser:b","missing"]})).toMatchObject({
    active:"browser:a",closed:["browser:b"],skipped:[{tab:"missing"}],tabs:[{tab:"browser:a"}],
  });
  expect(close.mock.calls).toEqual([["browser:b"]]);
  expect(screen.getAllByRole("tab")).toHaveLength(1);
  expect(await send({operation:"close",tab:"browser:a"})).toMatchObject({launcher:true,tabs:[]});
  expect(screen.queryByRole("tab")).toBeNull();
});

test("打开不存在的文件不留空标签，批量关闭不能丢弃编辑中的草稿", async () => {
  let command!: (value: DocumentCommand) => Promise<DocumentResult>;
  mockDesktop(listener => {command=listener;});
  renderLinks("查看文件", async url => url.includes("missing.md") ? new Response(null,{status:404})
    : new Response("尚未修改", {headers:{ETag:'"1"'}}));
  await waitFor(()=>expect(command).toBeDefined());
  async function send(op:PanelCommand) {
    let result:unknown;
    await act(async()=>{result=await command(op);});
    return result;
  }
  expect(await send({action:"panel",path:"missing.md"})).toMatchObject({error:expect.stringContaining("找不到")});
  expect(screen.queryByRole("tab")).toBeNull();
  const {target} = await send({action:"panel",path:"one.md"}) as {target:string};
  expect(await screen.findByText("尚未修改")).toBeVisible();
  await send({action:"panel",operation:"view",tab:target,mode:"edit",text:"留住草稿"});
  const other = await send({action:"panel",path:"two.md",foreground:false}) as {target:string};
  expect(await send({action:"panel",operation:"close",tab:[target,other.target]})).toMatchObject({
    active:target,closed:[other.target],skipped:[{tab:target,reason:"有未保存的修改"}],
    tabs:[{tab:target,draft:"dirty"}],
  });
});
