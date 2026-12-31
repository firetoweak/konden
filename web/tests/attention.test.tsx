import {MantineProvider} from "@mantine/core";
import {conversationResponse} from "./conversationFixture";
import {mockViewport} from "./mockViewport";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { VirtuosoMockContext } from "react-virtuoso";
import { App } from "../src/App";
import { Approvals } from "../src/Interactions";

// jsdom has no media queries. Render with the ordinary desktop input and motion defaults.
window.matchMedia = media => Object.assign(new EventTarget(), {
  media, matches:false, onchange:null, addListener() {}, removeListener() {},
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  Reflect.deleteProperty(HTMLElement.prototype, "scrollTo");
});

test("默认模型缺少连接时直接展开对应供应商，其他已配置连接不能替代它", async () => {
  mockViewport();
  const providers = [{provider:"deepseek",configured:true}, {provider:"openai",configured:false}];
  vi.stubGlobal("fetch", async (url:string) => {
    if (url.includes("model-settings")) return Response.json({config:{model:{default:"openai/test"}},providers});
    if (url.includes("connections")) return Response.json({providers:Object.fromEntries(providers.map(p=>[p.provider,p]))});
    return conversationResponse({space:"setup",revision:1,head:null,messages:{},modelSettings:true},url);
  });
  Object.defineProperty(HTMLElement.prototype,"scrollIntoView",{configurable:true,value:vi.fn()});
  try {
    render(<MantineProvider><App/></MantineProvider>);
    const provider = await screen.findByRole("region",{name:/openai/i});
    expect(within(provider).getByPlaceholderText("粘贴 API Key")).toBeVisible();
  } finally {
    Reflect.deleteProperty(HTMLElement.prototype,"scrollIntoView");
  }
});

test.each([true, false])("空草稿隐藏发送键，输入文字后可发送（手机布局：%s）", async mobile => {
  mockViewport();
  const media = window.matchMedia;
  vi.stubGlobal("matchMedia", (query:string) => Object.assign(media(query), {matches:mobile && query === "(max-width: 600px)"}));
  const greet = vi.fn();
  vi.stubGlobal("fetch", async (url:string) => {
    if (url.includes("model-settings")) return Response.json({
      config:{model:{default:"openai/test",candidates:[{model:"openai/test",compact_threshold_tokens:50000}]}},
      providers:[{provider:"openai",configured:true,missing:null}],
    });
    if (url.includes("greet?")) {greet(); return Response.json({});}
    return conversationResponse({space:"mobile", revision:1, head:null, messages:{}, modelSettings:true, firstVisit:true});
  });
  render(<App/>);
  const field = await screen.findByLabelText("消息");
  await waitFor(() => expect(greet).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole("button", {name:/模型设置|选择模型/})).toBeNull();
  if (mobile) await waitFor(() => expect(screen.queryByRole("navigation", {name:"对话刻度"})).toBeNull());
  expect(screen.queryByRole("button", {name:"发送"})).toBeNull();
  fireEvent.change(field, {target:{value:"继续"}});
  expect(screen.getByRole("button", {name:"发送"})).toBeEnabled();
});

test("浏览和草稿不分叉，发言后原草稿留在原来的位置", async () => {
  // jsdom does not implement the native dialog methods.
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  const message = (id: string, text: string, parent: string | null) => ({
    id, text, parent, topic:parent ?? id, sequence:id.charCodeAt(0), at: "2026-12-16T06:00:00Z", user: true, keepTail: false, branch: false,
  });
  const c = message("c", "杭州", null);
  const f = message("f", "复测", null);
  const g = message("g", "继续", "c");
  const before = { space: "main", revision: 2, messages: {c, f}, head: "f" };
  const after = { ...before, revision: 3, messages: {c, f, g}, head: "g" };
  const posts: unknown[] = [];
  vi.stubGlobal("fetch", async (_url: string, options: RequestInit) => {
    if (options.body) {
      posts.push(JSON.parse(String(options.body)));
      return new Response(null, {status: 204});
    }
    return conversationResponse(posts.length ? after : before,_url);
  });
  const open = (name: string) => {
    if (!screen.queryByRole("region", {name: "对话导航"})) fireEvent.click(screen.getByLabelText("最近话题"));
    fireEvent.click(screen.getByText(name, {selector: "strong"}));
  };
  render(<App/>);
  const input = await screen.findByLabelText("消息");
  fireEvent.change(input, {target: {value: "留给复测"}});
  open("杭州");
  fireEvent.change(input, {target: {value: "继续"}});
  cleanup();
  render(<App/>);
  expect(await screen.findByLabelText("消息")).toHaveValue("继续");
  expect(posts).toHaveLength(0);
  fireEvent.click(screen.getByLabelText("发送"));
  await waitFor(() => expect(screen.getByLabelText("消息")).toHaveValue(""));
  expect(posts).toEqual([{text: "继续", reply_to: "c", delivery_id: expect.any(String)}]);
  await waitFor(()=>expect(screen.getByLabelText("消息")).toHaveAccessibleDescription("继续"));
  open("复测");
  expect(screen.getByLabelText("消息")).toHaveValue("留给复测");
  open("继续");
  expect(screen.getByLabelText("消息")).toHaveValue("");
});

test("话题迟到回复不抢窗口，发言始终指向所选入口", async () => {
  mockViewport();
  const base = {at:"2026-12-17T15:16:00Z", user:true, branch:false, keepTail:false};
  const a = {...base,id:"a",parent:null,topic:"a",sequence:1,text:"测试识别",topicAnchor:"b"};
  const b = {...base,id:"b",parent:"a",topic:"a",sequence:2,text:"第一版",user:false};
  const c = {...base,id:"c",parent:"b",topic:"a",sequence:3,text:"怎么样了？"};
  const d = {...base,id:"d",parent:"b",topic:"a",sequence:4,text:"再问进度",branch:true};
  const f = {...base,id:"f",parent:null,topic:"f",sequence:5,text:"飞书"};
  const posts: unknown[]=[];
  let view = {space:"topics",revision:5,messages:{a,b,c,d,f},head:"f"};
  vi.stubGlobal("fetch", async (_url:string, init:RequestInit)=>{
    if (init.body) posts.push(JSON.parse(String(init.body)));
    return conversationResponse(view, _url);
  });
  render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:100}}><App/></VirtuosoMockContext.Provider>);
  fireEvent.click(await screen.findByLabelText("最近话题"));
  const cards=()=>screen.getByRole("region",{name:"对话导航"}).querySelectorAll(".quick-link");
  expect(cards()[0]).toHaveTextContent("飞书");
  const late = {...b,id:"late",parent:"b",keepTail:true,text:"验证已通过",sequence:6,at:"2026-12-17T15:17:00Z"};
  view = {...view,revision:6,messages:{...view.messages,late}};
  await waitFor(()=>expect(cards()[0]).toHaveClass("has-update"));
  expect(cards()).toHaveLength(2);
  expect(cards()[1]).toHaveAttribute("aria-current","true");
  expect(cards()[0]).toHaveTextContent("再问进度");
  fireEvent.focus(cards()[0]);
  expect(await screen.findByRole("tooltip")).toHaveTextContent("验证已通过");
  expect(screen.getByLabelText("消息")).toHaveAccessibleDescription("飞书");
  fireEvent.click(cards()[0]);
  await waitFor(()=>expect(screen.getByText("怎么样了？",{selector:".message p"})).toBeVisible());
  expect(screen.getByLabelText("最近话题")).toHaveClass("has-update");
  expect(screen.queryByLabelText("查看新回复")).toBeNull();
  const later = screen.getByText("再问进度",{selector:".message p"});
  const update = screen.getByText("验证已通过",{selector:".message p"});
  expect(later.compareDocumentPosition(update) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  const actions = within(update.closest(".thread") as HTMLElement);
  expect(actions.getByRole("button",{name:"查看执行轨迹"})).toBeVisible();
  fireEvent.click(actions.getByRole("button",{name:"从这里另开话题"}));
  expect(posts).toEqual([]);
  fireEvent.change(screen.getByLabelText("消息"),{target:{value:"继续"}});
  fireEvent.click(screen.getByLabelText("发送"));
  await waitFor(()=>expect(posts[0]).toEqual({text:"继续",reply_to:"late",new_conversation:true,delivery_id:expect.any(String)}));
});

test("早于最近五个话题的未读回复可直接定位，已读后仍可从历史找回",async()=>{
  mockViewport();
  const rows=Array.from({length:9},(_,i)=>({
    id:String(i+1),topic:String(i+1),sequence:i+1,parent:null,user:true,
    text:"交流"+(i+1),at:"2026-12-18T10:00:00Z",keepTail:false,
  }));
  const reply={...rows[1],topic:"1",user:false,parent:"1",text:"图纸在这里"};
  const messages=Object.fromEntries(rows.map(m=>[m.id,m.id==="2"?reply:m]));
  localStorage.setItem("konden.readThrough.late","1");
  vi.stubGlobal("fetch",async(url:string)=>conversationResponse({space:"late",revision:9,head:"9",messages},url));
  render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:100}}><App/></VirtuosoMockContext.Provider>);
  fireEvent.click(await screen.findByLabelText("最近话题"));
  const panel=within(screen.getByLabelText("对话导航"));
  expect(panel.getAllByRole("button",{name:/交流/})).toHaveLength(5);
  expect(panel.queryByText("交流1")).toBeNull();
  fireEvent.click(await panel.findByText("1 条未读回复"));
  fireEvent.click(await screen.findByRole("button",{name:/图纸在这里/}));
  expect(await screen.findByText("图纸在这里",{selector:".message p"})).toBeInTheDocument();
  localStorage.setItem("konden.read.late.2","1");
  fireEvent(window,new StorageEvent("storage",{key:"konden.read.late.2"}));
  expect(screen.getByLabelText("最近话题")).not.toHaveClass("has-update");
  fireEvent.click(screen.getByText("返回历史"));
  expect(await screen.findByText("没有未读回复")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button",{name:"全部"}));
  fireEvent.change(screen.getByLabelText("搜索历史"),{target:{value:"图纸"}});
  expect(await screen.findByRole("button",{name:/图纸/})).toBeInTheDocument();
});

test("刻度按问答分组，预览和定位不改变现场", async () => {
  mockViewport();
  const scroll = vi.fn();
  const base = {topic:"a", sequence:1, at:"2026-12-16T06:00:00Z", branch:false, keepTail:false};
  const messages = {
    a: {...base, id:"a", user:true, text:"去哪散步", parent:null},
    b: {...base, id:"b", sequence:2, user:false, text:"西湖", parent:"a"},
    c: {...base, id:"c", sequence:3, user:true, text:"聊相册", parent:"b"},
  };
  vi.stubGlobal("fetch", async (url:string) => conversationResponse({
    space:"rail", revision:3, messages, head:"c",
  },url));
  render(<VirtuosoMockContext.Provider value={{viewportHeight:600, itemHeight:100}}><App/></VirtuosoMockContext.Provider>);
  const tick = await screen.findByRole("button", {name:/第 1 轮，去哪散步/});
  expect(screen.getAllByRole("button", {name:/^第 .*轮/})).toHaveLength(2);
  const answer = (await screen.findByText("西湖")).closest("#msg-b")!;
  document.querySelector("#msg-a")!.scrollIntoView = scroll;
  document.querySelector("#msg-a")!.animate = vi.fn();
  answer.animate = vi.fn();
  fireEvent.mouseEnter(tick);
  expect(screen.getByText("西湖", {selector:".rail-card p"})).toBeVisible();
  fireEvent.click(screen.getByText("定位"));
  await waitFor(()=>expect(scroll).toHaveBeenCalledOnce());
  expect(screen.queryByRole("button",{name:"返回原处"})).toBeNull();
  expect(screen.getByLabelText("消息")).toHaveAccessibleDescription("聊相册");
});

test("便签收起和重看保留原草稿，不发送任何授权或消息", async () => {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  const fetch = vi.fn(async () => conversationResponse({
    space:"note", head:null, messages:{}, revision:1,
    note:{id:"n", at:"2026-12-16T06:00:00Z", text:"要走短线吗？"},
  }));
  vi.stubGlobal("fetch", fetch);
  render(<App/>);
  expect(await screen.findByText("要走短线吗？")).toBeVisible();
  const input = screen.getByLabelText("消息");
  fireEvent.focus(input);
  fireEvent.change(input, {target:{value:"还在想"}});
  expect(screen.queryByText("要走短线吗？")).toBeNull();
  fireEvent.click(screen.getByRole("button", {name:"便签"}));
  fireEvent.click(screen.getByRole("button",{name:"收起便签"}));
  expect(input).toHaveValue("还在想");
  expect(fetch.mock.calls.every((args: unknown[]) => (args[1] as RequestInit).method === "GET")).toBe(true);
});

test("同名附件按身份移除，失败重试沿用投递编号，单独发送后清空草稿", async () => {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  const snapshot = {space: "materials", head: null, messages: {}, revision: 1};
  const sent: {artifact_refs: string[]; text: string; delivery_id: string}[] = [];
  let uploads = 0;
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (url === "/api/attachments") {
      return conversationResponse({id: "file:" + ++uploads, name: "same.txt", image: false});
    }
    if (url === "/api/send") {
      sent.push(JSON.parse(String(options.body)));
      if (sent.length === 1) return new Response("", {status: 503});
      return new Response(null, {status: 204});
    }
    return conversationResponse(snapshot,url);
  });
  const {container} = render(<App/>);
  await screen.findByLabelText("消息");
  fireEvent.change(container.querySelector("input[type=file]")!, {target: {
    files: [new File(["a"], "same.txt"), new File(["b"], "same.txt")],
  }});
  await waitFor(() => expect(screen.getAllByLabelText("移除 same.txt")).toHaveLength(2));
  fireEvent.click(screen.getAllByLabelText("移除 same.txt")[0]);
  fireEvent.click(screen.getByLabelText("发送"));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByLabelText("发送"));
  await waitFor(() => expect(screen.queryByText("same.txt")).toBeNull());
  expect(sent).toHaveLength(2);
  expect(sent[0]).toMatchObject({text: "", artifact_refs: ["file:2"]});
  expect(sent[1]).toEqual(sent[0]);
  expect(uploads).toBe(2);
});

test("长对话只挂载末尾附近的消息，同一版本的状态更新保留正文", async () => {
  mockViewport(500 * 100);
  const messages = Object.fromEntries(Array.from({length: 500}, (_, i) => [String(i), {
    topic:"0", sequence:i, id: String(i), parent: i ? String(i-1) : null, user: true, text: "对话 " + i,
    at: "2026-12-16T06:00:00Z", keepTail: false, branch: false,
  }]));
  const cursor = {space:"long", revision:500};
  const fetch = vi.fn(async (url:string) => conversationResponse(url.includes("?")
    ? {...cursor, busy:true}
    : {...cursor, messages, head:"499", busy:false}));
  vi.stubGlobal("fetch", fetch);
  const {container} = render(
    <VirtuosoMockContext.Provider value={{viewportHeight:600, itemHeight:100}}><App/></VirtuosoMockContext.Provider>
  );
  expect(await screen.findByRole("status",{name:"正在执行"})).toHaveTextContent(/^$/);
  const input = screen.getByRole("textbox",{name:"消息"});
  expect(input).not.toHaveAttribute("readonly");
  expect(input.closest("form")).toContainElement(screen.getByRole("status",{name:"正在执行"}));
  expect(screen.queryByRole("button",{name:"请求停止"})).toBeNull();
  expect(await screen.findByText("对话 499")).toBeInTheDocument();
  expect(screen.queryByText("对话 0")).toBeNull();
  expect(container.querySelectorAll(".tick").length).toBeLessThan(500);
  expect(fetch.mock.calls[1][0]).toBe("/api/conversation?space=long&after=500");
});

test("提问原地补答保留聊天草稿，重试不重复提交聊天", async () => {
  mockViewport();
  const ref = {owner: "main/worker", id: "q"};
  const asked = {topic:"m", sequence:1, id: "m", parent: null, user: false, text: "图表放哪？", at: "2026-12-16T06:00:00Z",
    keepTail: false, branch: false, question: ref};
  const question = {...ref, question: asked.text, options: ["摘要", "附录"],
    deadline: {at: asked.at, reached: true, plan: "先放附录"}};
  let view: object = {space: "one", revision: 4, head: "m", messages: {m: asked},
    busy: false, failure: "连接中断", questions: [question]};
  const posts: unknown[] = [];
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (!options.body) return conversationResponse(view,url);
    posts.push([url, JSON.parse(String(options.body))]);
    return new Response(null, {status: 204});
  });
  render(<VirtuosoMockContext.Provider value={{viewportHeight:600, itemHeight:100}}><App/></VirtuosoMockContext.Provider>);
  const composer = await screen.findByLabelText("消息");
  fireEvent.change(composer, {target: {value: "新话题草稿"}});
  expect(screen.getByLabelText("发送")).toBeEnabled();
  expect(screen.getByRole("status",{name:"主线执行失败"})).toHaveAttribute("data-failed");
  fireEvent.click(screen.getByRole("button", {name: "重试"}));
  expect(await screen.findByText(/仍可补答/)).toHaveTextContent("先放附录");
  fireEvent.click(await screen.findByRole("button", {name: "摘要"}));
  expect(posts).toEqual([["/api/retry", {}], ["/api/answer", {owner: ref.owner, question: "q", text: "摘要"}]]);
  view = {space: "one", revision: 5, head: "m", busy: false, questions: [],
    messages: {m: {...asked, question: {...ref, answer: "摘要"}}}};
  expect(await screen.findByText("你的回答")).toBeVisible();
  expect(composer).toHaveValue("新话题草稿");
  expect(screen.queryByLabelText("自定义回答")).toBeNull();
});

test("MCP 凭据只随所属提案的批准发送，拒绝不发送输入值", async () => {
  const writes: unknown[] = [];
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    writes.push([url, JSON.parse(String(options.body))]);
    return new Response(null, {status:204});
  });
  const base = {owner:"main", risk:"核对服务", summary:"安装服务"};
  render(<Approvals controls={[
    {...base, request:"one", credential_transport:"streamable_http"},
    {...base, request:"two", credential_transport:"stdio"},
  ]}/>);
  for (const title of screen.getAllByText("扩展操作 · 安装服务")) fireEvent.click(title);
  fireEvent.click(screen.getByText("填写环境变量"));
  const token = screen.getByLabelText("Bearer 令牌");
  expect(token).toHaveAttribute("type", "password");
  fireEvent.change(token, {target:{value:"fake-bearer"}});
  fireEvent.change(screen.getByLabelText("环境变量名称 1"), {target:{value:"EXAMPLE"}});
  fireEvent.change(screen.getByLabelText("环境变量值 1"), {target:{value:"fake-env"}});
  fireEvent.click(screen.getAllByRole("button", {name:"批准并执行"})[0]);
  fireEvent.click(screen.getAllByRole("button", {name:"拒绝"})[1]);
  await waitFor(() => expect(token).toHaveValue(""));
  expect(writes).toEqual([
    ["/api/control/decision", {owner:"main", request:"one", approved:true, credentials:{bearer:"fake-bearer"}}],
    ["/api/control/decision", {owner:"main", request:"two", approved:false}],
  ]);
});

test("OAuth 重连只需批准，无需填写令牌", async () => {
  const writes: unknown[] = [];
  vi.stubGlobal("fetch", async (_: string, options: RequestInit) => {
    writes.push(JSON.parse(String(options.body)));
    return new Response(null, {status:204});
  });
  render(<Approvals controls={[{owner:"main", request:"login", summary:"授权重连", risk:"上次返回 HTTP 401。",
    credential_transport:"streamable_http", credential_requirement:"oauth"}]}/>);
  expect(screen.getByText(/浏览器授权/)).toBeVisible();
  expect(screen.queryByLabelText("Bearer 令牌")).toBeNull();
  fireEvent.click(screen.getByRole("button", {name:"批准并连接"}));
  await waitFor(() => expect(writes).toEqual([{owner:"main", request:"login", approved:true}]));
});

test("需要 Bearer 的重连直接展示目标和输入框，空白、带前缀或其他凭据均不能代替令牌", async () => {
  const writes: unknown[] = [];
  vi.stubGlobal("fetch", async (_: string, options: RequestInit) => {
    writes.push(JSON.parse(String(options.body)));
    return new Response(null, {status:204});
  });
  const item = {owner:"main", request:"retry", summary:"补填凭据并重连\nhttps://example.invalid/mcp",
    risk:"上次返回 HTTP 401。", credential_transport:"streamable_http" as const, credential_requirement:"bearer" as const};
  render(<Approvals controls={[item]}/>);
  expect(screen.getByText("https://example.invalid/mcp")).toBeVisible();
  const token = screen.getByLabelText("Bearer 令牌");
  expect(token).toBeVisible();
  expect(token).toBeRequired();
  const approve = screen.getByRole("button", {name:"批准并连接"});
  expect(approve).toBeDisabled();
  expect(screen.getByRole("button", {name:"拒绝"})).toBeEnabled();
  fireEvent.click(screen.getByText("附加请求头或查询参数"));
  const query = screen.getByLabelText("查询参数");
  fireEvent.change(query, {target:{value:"sample=value"}});
  expect(approve).toBeDisabled();
  fireEvent.change(query, {target:{value:""}});
  fireEvent.change(token, {target:{value:"Bearer sample-token"}});
  expect(screen.getByRole("alert")).toHaveTextContent("去掉 Bearer 前缀");
  fireEvent.click(approve);
  expect(writes).toEqual([]);
  fireEvent.change(token, {target:{value:"sample-token"}});
  fireEvent.click(approve);
  await waitFor(() => expect(token).toHaveValue(""));
  expect(writes).toEqual([{owner:"main", request:"retry", approved:true, credentials:{bearer:"sample-token"}}]);
});

test("HTTP 401 未指定认证方式时允许填写其他请求头，普通公开服务可匿名连接", () => {
  const base = {owner:"main", summary:"安装服务", risk:"核对服务地址", credential_transport:"streamable_http" as const};
  render(<Approvals controls={[
    {...base, request:"auth", credential_requirement:"credentials", summary:"补填凭据"},
    {...base, request:"public"},
  ]}/>);
  const approve = screen.getByRole("button", {name:"批准并连接"});
  expect(approve).toBeDisabled();
  fireEvent.click(screen.getAllByText("附加请求头或查询参数")[0]);
  fireEvent.change(screen.getAllByLabelText("查询参数")[0], {target:{value:"  "}});
  expect(approve).toBeDisabled();
  fireEvent.change(screen.getAllByLabelText("查询参数")[0], {target:{value:""}});
  fireEvent.change(screen.getAllByLabelText("请求头名称 1")[0], {target:{value:"X-Test"}});
  fireEvent.change(screen.getAllByLabelText("请求头值 1")[0], {target:{value:"demo"}});
  expect(approve).toBeEnabled();
  fireEvent.click(screen.getByText("扩展操作 · 安装服务"));
  expect(screen.getByRole("button", {name:"批准并执行"})).toBeEnabled();
});

test("主线对话没变化时分身审批也能刷新，扩展和外部操作按各自身份独立处理", async () => {
  mockViewport();
  const base = {space:"one", revision:8, busy:false};
  const approval = {owner:"main", request:"same", agent:"执行器", directory:"/project",
    operation:{title:"查看内容"}, options:[{optionId:"once", kind:"allow_once", name:"一次"}]};
  const proposal = {owner:"main/worker", request:"same", summary:"登记 CLI", risk:"可运行本机命令"};
  const writes: unknown[] = [];
  let read = false;
  let release: () => void = () => {};
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (!options.body) {
      if (read) return conversationResponse({...base, approvals:[approval], controls:[proposal]});
      read = true;
      return conversationResponse({...base, head:null, messages:{}, approvals:[], controls:[]});
    }
    writes.push([url, JSON.parse(String(options.body))]);
    if (url === "/api/control/decision") await new Promise<void>(resolve => {release = resolve;});
    return new Response(null, {status:204});
  });
  render(<App/>);
  fireEvent.click(await screen.findByText("扩展操作 · 登记 CLI"));
  expect(screen.getByText(proposal.risk)).toBeVisible();
  fireEvent.click(screen.getByRole("button", {name:"拒绝"}));
  fireEvent.click(screen.getByText(/执行器 请求确认/));
  fireEvent.click(screen.getByRole("button", {name:"允许一次"}));
  release();
  expect(writes).toEqual([
    ["/api/control/decision", {owner:"main/worker", request:"same", approved:false}],
    ["/api/external/decision", {owner:"main", request:"same", option:"once"}],
  ]);
  await waitFor(() => expect(screen.getByRole("button", {name:"拒绝"})).toBeEnabled());
});

test("定位旧话题时迟到的附件只属于原草稿，最新会话能直达原话题",async()=>{
  mockViewport();
  const a={topic:"a",sequence:1,id:"a",parent:null,text:"Earlier",user:true,at:"2026-12-17T08:00:00Z",keepTail:false,branch:false};
  const b={...a,topic:"b",sequence:2,id:"b",text:"Current"};
  const snapshot={space:"main",revision:2,messages:{a,b},head:"b"};
  const sent:unknown[]=[];
  let finish!:()=>void;
  const upload=new Promise<void>(resolve=>{finish=resolve});
  vi.stubGlobal("fetch",async(url:string,init:RequestInit)=>{
    if(url==="/api/attachments"){await upload;return Response.json({id:"file:1",name:"topic-b.txt",image:false})}
    if(url==="/api/send"){sent.push(JSON.parse(String(init.body)));return new Response(null,{status:204})}
    return conversationResponse(snapshot,url);
  });
  const {container}=render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:80}}><App/></VirtuosoMockContext.Provider>);
  const input=await screen.findByLabelText("消息");
  fireEvent.change(input,{target:{value:"draft-b"}});
  fireEvent.change(container.querySelector("input[type=file]")!,{target:{files:[new File(["b"],"topic-b.txt")]}});
  await screen.findByText("正在上传…");
  fireEvent.keyDown(window,{ctrlKey:true,key:"k"});
  fireEvent.click(await screen.findByRole("button",{name:/Earlier/}));
  await waitFor(()=>expect(input).toHaveValue(""));
  expect(screen.queryByText("正在上传…")).toBeNull();
  await act(async()=>{ finish(); await upload; });
  expect(screen.queryByLabelText("移除 topic-b.txt")).toBeNull();
  fireEvent.change(input,{target:{value:"draft-a"}});
  fireEvent.click(screen.getByRole("button",{name:"最新会话"}));
  expect(input).toHaveValue("draft-b");
  expect(screen.queryByRole("button",{name:"最新会话"})).toBeNull();
  expect(screen.getByLabelText("移除 topic-b.txt")).toBeVisible();
  expect(sent).toHaveLength(0);
  fireEvent.keyDown(window,{ctrlKey:true,key:"k"});
  fireEvent.click(await screen.findByRole("button",{name:/Earlier/}));
  await waitFor(()=>expect(input).toHaveValue("draft-a"));
  fireEvent.click(screen.getByLabelText("发送"));
  await waitFor(()=>expect(sent).toHaveLength(1));
  expect(sent[0]).toMatchObject({text:"draft-a",reply_to:"a"});
  expect(sent[0]).not.toHaveProperty("artifact_refs");
  await waitFor(()=>expect(input).toHaveValue(""));
  expect(sent).toHaveLength(1);
});

test("从历史搜索对应回复，回看旧消息后返回保留当前草稿", async () => {
  mockViewport();
  const at = "2026-12-17T08:00:00Z";
  const question = {topic:"a", sequence:1, id:"a", parent:null, text:"周六去哪", user:true, at, keepTail:false, branch:false};
  const reply = {...question, id:"b", sequence:2, parent:"a", user:false, text:"西湖"};
  const later = {...question, id:"c", sequence:3, topic:"c",parent:null, text:"改到周日"};
  const snapshot = {space:"main", revision:3, messages:{a:question,b:reply,c:later}, head:"c"};
  const writes:string[]=[];
  vi.stubGlobal("fetch", async (url:string, init:RequestInit) => {
    if (init.body) writes.push(url);
    return conversationResponse(snapshot,url);
  });
  render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:80}}><App/></VirtuosoMockContext.Provider>);
  const input=await screen.findByLabelText("消息");
  fireEvent.change(input,{target:{value:"当前草稿"}});
  fireEvent.keyDown(window,{ctrlKey:true,key:"k"});
  const search=await screen.findByLabelText("搜索历史");
  fireEvent.change(search,{target:{value:"西湖"}});
  fireEvent.click(await screen.findByRole("button",{name:/西湖/}));
  await waitFor(()=>expect(screen.getByLabelText("消息")).toHaveValue(""));
  fireEvent.click(screen.getByRole("button",{name:"返回历史"}));
  expect(await screen.findByLabelText("搜索历史")).toHaveValue("西湖");
  fireEvent.click(screen.getByLabelText("关闭历史"));
  fireEvent.change(screen.getByLabelText("消息"),{target:{value:"旧话题草稿"}});
  fireEvent.click(screen.getByLabelText("最近话题"));
  fireEvent.click(screen.getByText("改到周日",{selector:"strong"}));
  expect(screen.getByLabelText("消息")).toHaveValue("当前草稿");
  expect(writes).toEqual([]);
});

test("首次问候到达时保留正在输入的草稿，新话题不再请求问候", async () => {
  mockViewport();
  const empty = {space:"hello", revision:1, head:null, messages:{}, firstVisit:true};
  const writes: unknown[] = [];
  let greeted = false;
  vi.stubGlobal("fetch", async (url:string, init:RequestInit) => {
    if (init.body) {
      writes.push([url, JSON.parse(String(init.body))]);
      return new Response(null, {status:204});
    }
    if (!greeted) return conversationResponse(empty);
    const first = {topic:"a", sequence:1, id:"a", parent:null, user:false, text:"今天想聊什么？",
      at:"2026-12-17T08:00:00Z", keepTail:false, branch:false};
    return conversationResponse({...empty, firstVisit:false, revision:2, head:"a", messages:{a:first}});
  });
  render(<App/>);
  const input = await screen.findByLabelText("消息");
  expect(input).not.toHaveAttribute("placeholder");
  expect(screen.queryByRole("heading",{name:"konden"})).toBeNull();
  expect(screen.getByRole("status",{name:"正在执行"})).toBeVisible();
  fireEvent.change(input,{target:{value:"我自己写的开场"}});
  expect(writes).toEqual([["/api/greet?space=hello", {}]]);
  greeted = true;
  await screen.findByRole("button",{name:"新建话题"});
  expect(screen.queryByRole("status",{name:"正在执行"})).toBeNull();
  expect(input).toHaveValue("我自己写的开场");
  expect(screen.queryByRole("button",{name:"最新会话"})).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"新建话题"}));
  expect(screen.getByRole("heading",{name:"konden"})).toBeVisible();
  fireEvent.click(screen.getByRole("button",{name:"最新会话"}));
  fireEvent.change(input,{target:{value:"原草稿"}});
  fireEvent.click(screen.getByRole("button",{name:"新建话题"}));
  expect(input).toHaveValue("");
  fireEvent.change(input,{target:{value:"另一个话题"}});
  fireEvent.click(screen.getByRole("button",{name:"最新会话"}));
  expect(input).toHaveValue("原草稿");
  expect(writes).toHaveLength(1);
  fireEvent.click(screen.getByRole("button",{name:"新建话题"}));
  expect(input).toHaveValue("另一个话题");
  fireEvent.click(screen.getByLabelText("发送"));
  await waitFor(()=>expect(writes[1]).toEqual(["/api/send",{text:"另一个话题",reply_to:null,new_conversation:true,delivery_id:expect.any(String)}]));
});

test.each([false,true])("发言创建话题时，下一份草稿等到投递后的话题可见才开始，迟到的旧轮询不能清空它（新建话题 %s）", async start => {
  mockViewport();
  const a = {id:"a", topic:"a", sequence:1, parent:null, text:"原来的话题", user:start,
    at:"2026-12-17T08:00:00Z", keepTail:false, branch:false};
  const b = {...a, id:"b", topic:"b", sequence:2, text:"更改列表", user:true};
  const before = {space:"send", revision:1, head:"a", messages:{a}};
  const after = {...before, revision:2, head:"b", messages:{a,b}};
  let release!: () => void;
  const poll = new Promise<void>(resolve => { release = resolve; });
  let oldRead!: AbortSignal;
  let accepted = false;
  let offline = start;
  const sent: unknown[] = [];
  vi.stubGlobal("fetch", async (url:string, init:RequestInit) => {
    if (url === "/api/send") {
      sent.push(JSON.parse(String(init.body)));
      accepted = true;
      return new Response(null, {status:204});
    }
    if (accepted) {
      if (offline) { offline = false; throw new Error("切换话题时断线"); }
      return conversationResponse(after);
    }
    if (url.includes("after=")) { oldRead = init.signal!; await poll; }
    return conversationResponse(before);
  });
  render(<App/>);
  const input = await screen.findByLabelText("消息");
  await waitFor(() => expect(oldRead).toBeDefined());
  if (start) {
    fireEvent.change(input,{target:{value:"保留原话题的草稿"}});
    fireEvent.click(screen.getByLabelText("新建话题"));
  }
  fireEvent.change(input,{target:{value:"更改列表"}});
  fireEvent.click(screen.getByLabelText("发送"));
  if (start) {
    await screen.findByText(/本地服务未连接/);
    expect(input).toHaveValue("");
    expect(input).toHaveAttribute("readonly");
  }
  await waitFor(() => expect(input).not.toHaveAttribute("readonly"), {timeout:3500});
  expect(oldRead.aborted).toBe(true);
  fireEvent.change(input,{target:{value:"还要改颜色"}});
  await act(async () => { release(); await poll; });
  expect(input).toHaveValue("还要改颜色");
  if (start) expect(localStorage.getItem("konden.composerDraft.send.topic.a")).toContain("保留原话题的草稿");
  fireEvent.click(screen.getByLabelText("发送"));
  await waitFor(() => expect(sent[1]).toMatchObject({reply_to:"b",text:"还要改颜色"}));
});

test("设置不预读轨迹，离开时取消尚未返回的查询", async () => {
  mockViewport();
  const calls:AbortSignal[]=[];
  const trails:string[]=[];
  vi.stubGlobal("fetch", async (url:string, init:RequestInit) => {
    if (url==="/api/dictation/settings") return Response.json({recent:false,hotwords:["Konden"]});
    if(url.startsWith("/api/trace")){
      trails.push(new URL(url,location.href).searchParams.get("trail")!);
      calls.push(init.signal!);
      return new Promise<Response>((_,reject)=>init.signal!.addEventListener("abort",()=>reject(init.signal!.reason)));
    }
    return conversationResponse({space:"main",revision:1,messages:{},head:null});
  });
  render(<App/>);
  fireEvent.click(await screen.findByRole("button",{name:"设置"}));
  const trace=await screen.findByRole("button",{name:"主线执行轨迹"});
  const self=screen.getByRole("button",{name:"内我执行轨迹"});
  expect(calls).toHaveLength(0);
  fireEvent.click(trace);
  await waitFor(()=>expect(calls).toHaveLength(1));
  expect(calls[0].aborted).toBe(false);
  fireEvent.click(self);
  await waitFor(()=>expect(trails).toEqual(["","self"]));
  expect(calls[0].aborted).toBe(true);
  fireEvent.click(screen.getByRole("button",{name:"模型配置"}));
  expect(calls[1].aborted).toBe(true);
});

test("待你过目仅展示后台待看项，表态通过 answer 回流且回复以引用形式展示", async () => {
  mockViewport();
  let questions = [
    {
      owner:"main", id:"q-inline", question:"当前聊的选哪项？", options:["A"],
      in_inbox:false, title:null, at:"2026-12-18T07:59:00Z", deadline:null,
    },
    {
      owner:"main", id:"q-1", title:"发现一处重复超时",
      question:"最近两次 CI 都在同一个慢用例超时，要不要顺手排查？",
      options:["有意思，展开聊聊", "不用，先不管"],
      in_inbox:true, at:"2026-12-18T08:00:00Z",
      deadline:{at:"2026-12-19T08:00:00Z", plan:"保持现状", reached:false},
    },
    {
      owner:"main", id:"q-2", title:"整理脚本提议",
      question:"要不要加个自动诊断？", options:[],
      in_inbox:true, at:"2026-12-18T08:05:00Z", deadline:null,
    },
  ];
  let messages: Record<string, unknown> = {};
  let head: string | null = null;
  let revision = 1;
  const actions: [string, unknown][] = [];
  vi.stubGlobal("fetch", async (url:string, init?:RequestInit) => {
    if (init?.method === "POST") {
      const body = JSON.parse(String(init.body));
      actions.push([url, body]);
      if (url === "/api/answer") {
        const target = questions.find(q => q.id === body.question)!;
        questions = questions.filter(q => q.id !== body.question);
        revision += 1;
        head = "ans-1";
        messages = {
          "ans-1": {
            id:"ans-1", topic:"ans-1", sequence:revision, parent:null, user:true,
            text:body.text, at:"2026-12-18T08:10:00Z", keepTail:false,
            inboxQuote:{id:target.id, title:target.title, text:target.question},
          },
        };
        return new Response(null, {status:204});
      }
    }
    return conversationResponse({space:"main", revision, busy:false, messages, head, questions});
  });
  render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:120}}><App/></VirtuosoMockContext.Provider>);
  // 只计入 in_inbox=true 的 2 条，不计入 inline 的 q-inline。
  const tab = await screen.findByRole("button", {name:"待你过目（2）"});
  fireEvent.click(tab);
  expect(screen.getByText("发现一处重复超时")).toBeVisible();
  expect(screen.queryByRole("button", {name:"忽略"})).toBeNull();
  fireEvent.click(screen.getByRole("button", {name:"有意思，展开聊聊"}));
  await waitFor(() => expect(actions[0]).toEqual(["/api/answer", {
    owner:"main", question:"q-1", text:"有意思，展开聊聊",
  }]));
  await screen.findByRole("button", {name:"待你过目（1）"});
  // 回复落入聊天后以引用待你过目的形式呈现。
  expect(await screen.findByText("待你过目 · 发现一处重复超时")).toBeInTheDocument();
  expect(screen.getByText("最近两次 CI 都在同一个慢用例超时，要不要顺手排查？")).toBeInTheDocument();
});

test("引用只发送选中的原文，换话题和重试都不把引用变成接续", async () => {
  mockViewport();
  HTMLDialogElement.prototype.close = function () { this.open = false; };
  const base = {at:"2026-12-18T05:00:00Z", topic:"a", branch:false, keepTail:false};
  const a = {...base, id:"a", user:false, sequence:1, parent:null, text:"沿北山街向西慢骑"};
  const b = {...base, id:"b", user:true, sequence:2, parent:"a", text:"几点出发？"};
  const posts: unknown[] = [];
  vi.stubGlobal("fetch", async (url:string, init:RequestInit) => {
    if (url !== "/api/send") return conversationResponse({space:"ride", head:"b", revision:2, messages:{a,b}});
    posts.push(JSON.parse(String(init.body)));
    return new Response(null, {status:posts.length === 1 ? 503 : 204});
  });
  const view = <VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:100}}><App/></VirtuosoMockContext.Provider>;
  render(view);
  const input = await screen.findByLabelText("消息");
  fireEvent.change(input, {target:{value:"这里呢？"}});
  const original = await screen.findByText(a.text, {selector:".message p"});
  const selection = window.getSelection()!;
  selection.setBaseAndExtent(original.firstChild!, 1, original.firstChild!, 4);
  const viewport = original.closest(".viewport")!;
  vi.spyOn(viewport, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 60, 600, 500));
  const lines = [new DOMRect(80, -120, 300, 18), new DOMRect(80, 310, 160, 18)];
  selection.getRangeAt(0).getClientRects = () => Object.assign(lines, {item: (i: number) => lines[i]});
  fireEvent.mouseUp(original);
  const add = screen.getByRole("button", {name:"添加到对话"});
  const popup = add.closest(".comment-popover")!;
  expect(popup).toHaveStyle({left:"240px", top:"268px"});
  lines[1] = new DOMRect(80, 240, 110, 18);
  fireEvent.scroll(viewport);
  expect(popup).toHaveStyle({left:"190px", top:"198px"});
  lines[1] = new DOMRect(80, 65, 40, 18);
  fireEvent.scroll(viewport);
  expect(parseFloat((popup as HTMLElement).style.top)).toBeGreaterThan(lines[1].bottom);
  fireEvent.resize(window);
  expect(add).toBeVisible();
  expect(screen.queryByLabelText("批注操作")).toBeNull();
  expect(selection.toString()).toBe("北山街");
  fireEvent.contextMenu(original);
  expect(screen.getByRole("button", {name:"复制"})).toBeVisible();
  expect(screen.queryByLabelText("添加可选评论")).toBeNull();
  fireEvent.click(screen.getByRole("button", {name:"添加到对话"}));
  expect(screen.getByLabelText("添加可选评论")).toHaveFocus();
  expect(screen.queryByLabelText("取消引用")).toBeNull();
  selection.removeAllRanges();
  fireEvent.click(screen.getByLabelText("引用选中文字"));
  expect(input).toHaveValue("这里呢？");
  fireEvent.click(screen.getByLabelText("新建话题"));
  expect(screen.queryByLabelText("取消引用")).toBeNull();
  fireEvent.click(screen.getByLabelText("最新会话"));
  cleanup();
  render(view);
  expect(await screen.findByLabelText("消息")).toHaveValue("这里呢？");
  expect(screen.getByLabelText(/查看 Konden 的原消息/)).toHaveTextContent("北山街");
  fireEvent.click(screen.getByLabelText("发送"));
  await screen.findByRole("alert");
  expect(screen.getByLabelText("取消引用")).toBeVisible();
  fireEvent.click(screen.getByLabelText("发送"));
  await waitFor(() => expect(screen.queryByLabelText("取消引用")).toBeNull());
  expect(posts[0]).toMatchObject({text:"> [Konden](#message-1)\n> 北山街\n\n这里呢？",reply_to:null});
  expect(posts[1]).toEqual(posts[0]);
});

test("正文按需预览远程图片，代码中的标签保留原样，复制不混入按钮或其他段落", async () => {
  mockViewport();
  const clipboard = {writeText:vi.fn().mockResolvedValue(undefined)};
  vi.stubGlobal("navigator", Object.create(navigator, {clipboard:{value:clipboard}}));
  const code = 'const html = "<img src=x>";\n  console.log(html);';
  const text = [
    "| 路程 | 时速 |", "| --- | --- |", "| 3 km | 12 km/h |", "",
    "~~~js", code, "~~~", "", "![配图](https://example.org/photo.png)", "", "[不可执行](javascript:alert)"
  ].join("\n");
  const m = {id:"a", topic:"a", user:true, text, parent:null, sequence:1,
    at:"2026-12-18T05:00:00Z", branch:false, keepTail:false};
  vi.stubGlobal("fetch", async () => conversationResponse({space:"code", head:"a", revision:1, messages:{a:m}}));
  render(<VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:100}}><App/></VirtuosoMockContext.Provider>);
  expect(await screen.findByRole("table")).toHaveTextContent("12 km/h");
  expect(screen.getByRole("button", {name:"预览 配图"})).toBeVisible();
  expect(screen.queryByRole("link", {name:"不可执行"})).toBeNull();
  const block = await screen.findByRole("code");
  await waitFor(() => expect(block.querySelector(".hljs-keyword")).toHaveTextContent("const"));
  expect(document.querySelector("img")).toBeNull();
  fireEvent.click(screen.getByLabelText("复制代码"));
  await screen.findByLabelText("已复制");
  expect(clipboard.writeText).toHaveBeenCalledWith(code);
});

test("主线空闲且对话版本未变时仍显示后台任务的变化，结束后移除", async () => {
  mockViewport();
  const at = new Date().toISOString();
  const agent = {id:"one", agent:"codex", name:"Codex", state:"running", task:"分页加载", started:at, updated:at};
  let agents = [agent];
  vi.stubGlobal("fetch", async (url:string) => {
    const status = {space:"activity",revision:1,busy:false,agents};
    return url.includes("after=") ? Response.json(status)
      : conversationResponse({...status,head:null,messages:{}});
  });
  render(<App/>);
  const button = await screen.findByRole("button", {name:"Codex 执行中"});
  const icon = button.querySelector(".agent-icon");
  expect(icon).toHaveAttribute("data-signal", "active");
  fireEvent.click(button);
  expect(await screen.findByText("分页加载")).toBeInTheDocument();
  agents = [{...agent, state:"waiting"}];
  expect(await screen.findByRole("button", {name:"Codex 等你确认"})).toBeVisible();
  expect(icon).toHaveAttribute("data-signal", "waiting");
  expect(screen.queryByRole("status",{name:"正在执行"})).toBeNull();
  agents = [agent, {...agent, id:"two", state:"failed"}];
  await waitFor(() => expect(icon).toHaveAttribute("data-signal", "active"));
  expect(screen.getByRole("status",{name:"正在执行"})).not.toHaveAttribute("data-failed");
  agents = [agent, {...agent, id:"two", updated:new Date(Date.now()-91000).toISOString()}];
  await waitFor(() => expect(icon).toHaveAttribute("data-signal", "quiet"));
  agents = [{...agent,id:"child",agent:null,name:"分身",state:"running"}];
  expect(await screen.findByRole("button",{name:"分身 执行中"})).toBeVisible();
  expect(screen.getByRole("status",{name:"正在执行"})).toHaveAttribute("data-running");
  agents = [{...agents[0],state:"failed"}];
  const failed = await screen.findByRole("button",{name:"分身 执行失败"});
  expect(failed.querySelector(".agent-icon")).not.toHaveAttribute("data-signal");
  expect(screen.getByText(/分身 · 执行失败/)).toBeInTheDocument();
  expect(screen.queryByRole("status",{name:/正在执行|失败/})).toBeNull();
  agents = [];
  await waitFor(()=>expect(failed).not.toBeInTheDocument());
  await waitFor(() => expect(screen.queryByText("分页加载")).toBeNull());
});
test("常用入口按顺序排列在顶栏，主题只在设置里切换并随重开保留", async () => {
  mockViewport();
  const a = {topic:"a", sequence:1, id:"a", parent:null, text:"早上好", user:true,
    at:"2026-12-17T08:00:00Z", keepTail:false, branch:false};
  vi.stubGlobal("fetch", async (url:string) =>
    url==="/api/dictation/settings" ? Response.json({recent:false,hotwords:["Konden"]}) :
    conversationResponse({space:"theme", revision:1, messages:{a}, head:"a"}, url));
  render(<App/>);
  const header = within(await screen.findByRole("banner"));
  expect(header.getAllByRole("button").map(b => b.getAttribute("aria-label")))
    .toEqual(["新建话题", "最近话题", "工作面板", "设置"]);
  fireEvent.click(header.getByLabelText("设置"));
  fireEvent.click(await screen.findByLabelText("切换主题"));
  expect(localStorage.getItem("konden.theme")).toBe("dark");
  cleanup();
  render(<App/>);
  await screen.findByRole("banner");
  expect(document.documentElement.dataset.mantineColorScheme).toBe("dark");
});

test("桌面端最近话题点开后常驻悬浮不挡已读，并支持行内编辑、清空与失败重试", async () => {
  mockViewport();
  // Verify unread observation continues while recent topics is pinned open on desktop.
  let observedUnread = 0;
  vi.stubGlobal("IntersectionObserver", class {
    private cb: IntersectionObserverCallback;
    constructor(cb: IntersectionObserverCallback) { this.cb = cb; }
    observe(target: Element) {
      observedUnread += 1;
      this.cb([{isIntersecting: true, intersectionRatio: 1, target} as IntersectionObserverEntry], this as unknown as IntersectionObserver);
    }
    disconnect() {}
    unobserve() {}
  });
  const base = {at: "2026-12-29T10:00:00Z", branch: false, keepTail: false};
  const a = {...base, id: "a", topic: "a", sequence: 1, parent: null, user: true, text: "只读排查一下"};
  const b = {...base, id: "b", topic: "a", sequence: 2, parent: "a", user: false, text: "未发现重复执行"};
  const c = {...base, id: "c", topic: "c", sequence: 3, parent: null, user: true, text: "暂时不用"};
  const titles: Record<string, string> = {};
  let failRename = false;
  const renamePosts: Array<[string, {title: string}]> = [];
  let view = {space: "pin", revision: 3, head: "c", messages: {a, b, c} as Record<string, typeof a>, titles};
  localStorage.setItem("konden.readThrough.pin", "1");
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url.startsWith("/api/topics/") && url.endsWith("/title")) {
      const payload = JSON.parse(String(init?.body)) as {title: string};
      renamePosts.push([url, payload]);
      if (failRename) return Response.json({detail: "保存失败"}, {status: 500});
      const id = decodeURIComponent(url.slice("/api/topics/".length, -"/title".length));
      const clean = payload.title.trim().replace(/\s+/g, " ");
      if (clean) titles[id] = clean;
      else delete titles[id];
      return Response.json({id, title: clean || null});
    }
    return conversationResponse(view, url);
  });
  render(<VirtuosoMockContext.Provider value={{viewportHeight: 600, itemHeight: 100}}><App/></VirtuosoMockContext.Provider>);
  const toggle = await screen.findByLabelText("最近话题");
  fireEvent.click(toggle);
  const nav = () => screen.getByRole("region", {name: "对话导航"});
  expect(nav()).toBeVisible();

  // Outside pointerdown, Escape, switching topics, and opening/closing history keep it pinned on desktop.
  fireEvent.pointerDown(screen.getByLabelText("消息"));
  fireEvent.keyDown(document, {key: "Escape"});
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(within(nav()).getByText("只读排查一下", {selector: "strong"}));
  await waitFor(() => expect(screen.getByText("未发现重复执行", {selector: ".message p"})).toBeVisible());
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  await waitFor(() => expect(observedUnread).toBeGreaterThan(0));
  expect(localStorage.getItem("konden.read.pin.b")).toBe("1");

  // Open history modal via 搜索消息 and close it: desktop recent topics stays open underneath.
  fireEvent.click(within(nav()).getByRole("button", {name: /搜索消息/}));
  fireEvent.click(await screen.findByLabelText("关闭历史"));
  expect(toggle).toHaveAttribute("aria-expanded", "true");

  const editButton = (label: string) =>
    within(within(nav()).getByText(label, {selector: "strong"}).closest(".quick-row") as HTMLElement)
      .getByRole("button", {name: "编辑话题名称"});

  // Rename topic via edit button + Enter; Esc cancels without sending.
  fireEvent.click(editButton("只读排查一下"));
  const field = within(nav()).getByLabelText("话题名称");
  fireEvent.change(field, {target: {value: "临时取消"}});
  fireEvent.keyDown(field, {key: "Escape"});
  expect(within(nav()).queryByLabelText("话题名称")).toBeNull();
  expect(renamePosts).toHaveLength(0);

  // Failed rename keeps the draft input open and shows an alert so the user can retry.
  failRename = true;
  fireEvent.click(editButton("只读排查一下"));
  const retryField = within(nav()).getByLabelText("话题名称");
  fireEvent.change(retryField, {target: {value: "补送排查"}});
  fireEvent.submit(retryField.closest("form")!);
  expect(await within(nav()).findByRole("alert")).toHaveTextContent("保存失败");
  expect(within(nav()).getByLabelText("话题名称")).toHaveValue("补送排查");

  failRename = false;
  fireEvent.submit(within(nav()).getByLabelText("话题名称").closest("form")!);
  await waitFor(() => expect(within(nav()).queryByLabelText("话题名称")).toBeNull());
  expect(within(nav()).getByText("补送排查", {selector: "strong"})).toBeVisible();

  // Follow-up message in the same topic keeps the custom title; tooltip still shows latest prompt & reply.
  const d = {...base, id: "d", topic: "a", sequence: 4, parent: "b", user: true, text: "好的知道了"};
  view = {...view, revision: 4, head: "d", messages: {...view.messages, d}};
  await waitFor(() => expect(screen.getByText("好的知道了", {selector: ".message p"})).toBeVisible());
  const renamedButton = within(nav()).getByText("补送排查", {selector: "strong"}).closest("button")!;
  fireEvent.focus(renamedButton);
  const tip = await screen.findByRole("tooltip");
  expect(tip).toHaveTextContent("补送排查");
  expect(tip).toHaveTextContent("好的知道了");
  expect(tip).toHaveTextContent("未发现重复执行");

  // Clearing the custom title restores the default message excerpt.
  fireEvent.click(editButton("补送排查"));
  const clearField = within(nav()).getByLabelText("话题名称");
  fireEvent.change(clearField, {target: {value: "   "}});
  fireEvent.submit(clearField.closest("form")!);
  await waitFor(() => expect(within(nav()).getByText("好的知道了", {selector: "strong"})).toBeVisible());

  // Only clicking 最近话题 again collapses the pinned floating panel on desktop.
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("region", {name: "对话导航"})).toBeNull();
});

test("窄屏端最近话题按页面切换收起，编辑名称时按 Esc 仅取消编辑", async () => {
  mockViewport();
  const originalMatchMedia = window.matchMedia;
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query === "(max-width: 600px)",
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
  try {
    const base = {at: "2026-12-29T10:00:00Z", branch: false, keepTail: false};
    const a = {...base, id: "a", topic: "a", sequence: 1, parent: null, user: true, text: "话题甲"};
    const b = {...base, id: "b", topic: "b", sequence: 2, parent: null, user: true, text: "话题乙"};
    vi.stubGlobal("fetch", async (url: string) => conversationResponse({space: "mob", revision: 2, head: "b", messages: {a, b}}, url));
    render(<VirtuosoMockContext.Provider value={{viewportHeight: 600, itemHeight: 100}}><App/></VirtuosoMockContext.Provider>);
    const toggle = await screen.findByLabelText("最近话题");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");

    // Pressing Escape while renaming cancels edit without closing the mobile overlay.
    const rowA = screen.getByText("话题甲", {selector: "strong"}).closest(".quick-row") as HTMLElement;
    fireEvent.click(within(rowA).getByRole("button", {name: "编辑话题名称"}));
    const input = screen.getByLabelText("话题名称");
    fireEvent.keyDown(input, {key: "Escape"});
    expect(screen.queryByLabelText("话题名称")).toBeNull();
    expect(toggle).toHaveAttribute("aria-expanded", "true");

    // Selecting a topic collapses the mobile overlay like page switching.
    fireEvent.click(screen.getByText("话题甲", {selector: "strong"}));
    expect(toggle).toHaveAttribute("aria-expanded", "false");

    // Reopen and tap outside: collapses on mobile.
    fireEvent.click(toggle);
    fireEvent.pointerDown(screen.getByLabelText("消息"));
    expect(toggle).toHaveAttribute("aria-expanded", "false");
  } finally {
    window.matchMedia = originalMatchMedia;
  }
});

test("支持在浮层内下拉展开全部历史话题，并可置顶、取消置顶与行内改名", async () => {
  mockViewport();
  const messages = Object.fromEntries(Array.from({length: 8}, (_, i) => {
    const id = `t${i + 1}`;
    return [id, {
      id, topic: id, sequence: i + 1, parent: null, user: true,
      text: `主题${i + 1}`, at: "2026-12-30T10:00:00Z", keepTail: false, branch: false,
    }];
  }));
  const titles: Record<string, string> = {};
  let pins: string[] = [];
  let directoryVersion = 0;
  let failPin = false;
  const currentView = () => ({space: "pins", revision: 8, directoryVersion, head: "t8", messages, titles, pins});
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url.startsWith("/api/topics/") && url.endsWith("/pin")) {
      if (failPin) return Response.json({detail: "最多置顶 20 个话题。"}, {status: 409});
      const id = decodeURIComponent(url.slice("/api/topics/".length, -"/pin".length));
      const {pinned} = JSON.parse(String(init?.body)) as {pinned: boolean};
      pins = pinned ? [id, ...pins.filter(p => p !== id)] : pins.filter(p => p !== id);
      directoryVersion += 1;
      const snap = await conversationResponse(currentView(), "/api/conversation").json();
      return Response.json({id, pinned, directoryVersion, topics: snap.topics, moreTopics: snap.moreTopics});
    }
    if (url.startsWith("/api/topics/") && url.endsWith("/title")) {
      const id = decodeURIComponent(url.slice("/api/topics/".length, -"/title".length));
      const {title} = JSON.parse(String(init?.body)) as {title: string};
      const clean = title.trim().replace(/\s+/g, " ");
      if (clean) titles[id] = clean;
      else delete titles[id];
      directoryVersion += 1;
      return Response.json({id, title: clean || null});
    }
    return conversationResponse(currentView(), url);
  });

  render(<VirtuosoMockContext.Provider value={{viewportHeight: 600, itemHeight: 100}}><App/></VirtuosoMockContext.Provider>);
  fireEvent.click(await screen.findByLabelText("最近话题"));
  const nav = () => within(screen.getByRole("region", {name: "对话导航"}));
  const rowOf = (label: string) => nav().getByText(label, {selector: "strong"}).closest(".quick-row") as HTMLElement;
  const order = () => Array.from(screen.getByRole("region", {name: "对话导航"}).querySelectorAll(".quick-link strong"))
    .map(el => el.textContent);

  // Initially shows latest 5 unpinned topics + 全部历史 dropdown button.
  expect(order()).toEqual(["主题8", "主题7", "主题6", "主题5", "主题4"]);
  const expandBtn = nav().getByRole("button", {name: "全部历史"});
  expect(expandBtn).toHaveAttribute("aria-expanded", "false");

  // Expand inline history dropdown to reveal older topics t3, t2, t1.
  fireEvent.click(expandBtn);
  expect(await nav().findByText("主题1", {selector: "strong"})).toBeVisible();
  expect(order()).toEqual(["主题8", "主题7", "主题6", "主题5", "主题4", "主题3", "主题2", "主题1"]);

  // Rename an older topic inline inside the expanded dropdown.
  fireEvent.click(within(rowOf("主题2")).getByRole("button", {name: "编辑话题名称"}));
  const renameInput = nav().getByLabelText("话题名称");
  fireEvent.change(renameInput, {target: {value: "老项目预算"}});
  fireEvent.submit(renameInput.closest("form")!);
  expect(await nav().findByText("老项目预算", {selector: "strong"})).toBeVisible();

  // Failed pin surfaces server error alert cleanly.
  failPin = true;
  fireEvent.click(within(rowOf("主题1")).getByRole("button", {name: "置顶话题"}));
  expect(await nav().findByRole("alert")).toHaveTextContent("最多置顶 20 个话题。");

  // Pin older topic 主题1 then 主题6: newest pinned stays on top, separated from unpinned topics, no duplicates.
  failPin = false;
  fireEvent.click(within(rowOf("主题1")).getByRole("button", {name: "置顶话题"}));
  await waitFor(() => expect(order()[0]).toBe("主题1"));
  fireEvent.click(within(rowOf("主题6")).getByRole("button", {name: "置顶话题"}));
  await waitFor(() => expect(order().slice(0, 2)).toEqual(["主题6", "主题1"]));
  expect(nav().getByRole("separator")).toBeVisible();
  expect(order()).toEqual(["主题6", "主题1", "主题8", "主题7", "主题5", "主题4", "主题3", "老项目预算"]);

  // Collapse history dropdown: pinned topics stay visible alongside latest 5 unpinned topics.
  fireEvent.click(nav().getByRole("button", {name: "收起历史"}));
  expect(order()).toEqual(["主题6", "主题1", "主题8", "主题7", "主题5", "主题4", "主题3"]);
  expect(nav().queryByText("老项目预算")).toBeNull();

  // Unpin 主题1: leaves pinned section cleanly.
  fireEvent.click(within(rowOf("主题1")).getByRole("button", {name: "取消置顶"}));
  await waitFor(() => expect(order()).toEqual(["主题6", "主题8", "主题7", "主题5", "主题4", "主题3"]));
});

