import {conversationResponse} from "./conversationFixture";
import {mockViewport} from "./mockViewport";
import {act, cleanup, fireEvent, render, screen, waitFor, within} from "@testing-library/react";
import {afterEach, expect, test, vi} from "vitest";
import {recentTranscript} from "../src/features/conversation/topics";
import {VirtuosoMockContext} from "react-virtuoso";
import {MantineProvider} from "@mantine/core";
import {SpeechSettingsPanel} from "../src/features/models/SpeechSettingsPanel";
import {App} from "../src/App";

afterEach(() => {
  vi.useRealTimers();
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  Reflect.deleteProperty(navigator, "mediaDevices");
  Reflect.deleteProperty(HTMLElement.prototype, "scrollTo");
  Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
});

async function setup(mode?: "inline" | "inbox" | "history" | "models", preferences = {recent:false, hotwords:["Konden"]}) {
  const inbox = mode === "inbox";
  const withQuestion = mode === "inline" || inbox;
  vi.stubGlobal("matchMedia", (media: string) => Object.assign(new EventTarget(), {
    media, matches: false, addListener() {}, removeListener() {},
  }));
  vi.stubGlobal("ResizeObserver", class {observe() {} unobserve() {} disconnect() {}});
  HTMLDialogElement.prototype.close = function () { this.open = false; };
  const writes: unknown[] = [];
  const question = {owner:"main", id:"q"};
  const base = {parent: null, user: true, keepTail:false, branch: false, at: "2026-12-16T06:00:00Z"};
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (url === "/api/dictation/settings") {
      if (options.body) Object.assign(preferences, JSON.parse(String(options.body)));
      return Response.json(preferences);
    }
    if (options.body) writes.push(options.body);
    if (url === "/api/connections") return Response.json({readonly:false,providers:{"doubao-asr":{configured:true}}});
    if (url === "/api/model-settings") return Response.json({
      config:options.body ? JSON.parse(String(options.body)) : {model:{default:"openai/test", candidates:[{model:"openai/test",compact_threshold_tokens:50000}]}},
      providers:[{provider:"openai",configured:true,missing:null}],
    });
    if (url === "/api/model-settings/catalog/openai") return Response.json([
      {model:"openai/second",name:"Second",reasoning_levels:[],default_reasoning_effort:null,context_window:null},
    ]);
    if (url === "/api/model-settings/search") return Response.json({enabled:false, provider:"deepseek", openai_model:""});
    if (url.includes("index=speech")) {
      expect(new URL(url,location.href).searchParams.get("topic")).toBe("a");
      return Response.json({space:"main",turns:[{speaker:"bot",text:"话题最新进展"}]});
    }
    const response = conversationResponse({space: "main", revision: 3, head: "c", modelSettings:mode==="models",
      questions: withQuestion ? [{...question, in_inbox:inbox, question:"选哪个？", options:["第一个"], deadline:null}] : [],
      messages: {
      b: {...base, id: "b", topic: "b", sequence: 1, text: "其他话题"},
      a: {...base, id: "a", topic: "a", sequence: 2, text: "原话题"},
      c: {...base, id: "c", topic: "a", sequence: 3, text: "最新消息", parent: "a", user: mode !== "inline", question: mode === "inline" ? question : undefined},
    }},url);
    if (mode !== "history") return response;
    const page = await response.json();
    page.window.newer = true;
    return Response.json(page);
  });
  const track = {stop: vi.fn()};
  const stream = {getTracks: () => [track], getAudioTracks: () => [track]};
  const getUserMedia = vi.fn().mockResolvedValue(stream);
  Object.defineProperty(navigator, "mediaDevices", {configurable: true, value: {getUserMedia}});
  const closeAudio = vi.fn();
  vi.stubGlobal("AudioContext", class {
    sampleRate = 16000;
    close = closeAudio;
    resume() {}
    audioWorklet = {addModule() {}};
    createMediaStreamSource() {return {connect() {}};}
  });
  vi.stubGlobal("AudioWorkletNode", class {
    disconnect() {}
    port = {close() {}, postMessage() {}};
  });
  const socket = {close: vi.fn(), send: vi.fn(), onmessage: (_: unknown) => {}};
  vi.stubGlobal("WebSocket", class {constructor() {return socket;}});
  const emit = (type: string, text = "", words:object[] = []) => act(() => {
    socket.onmessage({data: JSON.stringify({type, text, words, recent:preferences.recent})});
  });
  if (withQuestion) mockViewport();
  const {unmount} = render(withQuestion ? <VirtuosoMockContext.Provider value={{viewportHeight:600,itemHeight:100}}><App/></VirtuosoMockContext.Provider> : <App/>);
  const input = await screen.findByLabelText("消息") as HTMLTextAreaElement;
  fireEvent.change(input, {target: {value: "前后"}});
  input.setSelectionRange(1, 1);
  const start = () => {
    fireEvent.click(screen.getByLabelText("开始听写"));
    emit("configured");
  };
  return {preferences, input, start, socket, emit, track, stream, getUserMedia, closeAudio, writes, unmount};
}

test("定位旧消息仍取话题末尾，即使旧开关打开也不发送草稿",async()=>{
  const {start,socket} = await setup("history", {recent:true, hotwords:["Konden"]});
  localStorage.setItem("konden.dictation.context.main.draft","1");
  start();
  await waitFor(()=>expect(socket.send).toHaveBeenCalledWith(JSON.stringify({dialog:[
    {speaker:"bot",text:"话题最新进展"},
  ]})));
});

test("语音识别与模型目录来回切换保留两边的编辑，跳转连接不重复展示，模型保存不写入热词", async () => {
  const {start, socket, writes, preferences, getUserMedia} = await setup("models", {recent:true, hotwords:["保留词"]});
  HTMLElement.prototype.scrollIntoView = vi.fn();
  fireEvent.click(screen.getByRole("button", {name:"设置"}));
  fireEvent.click(await screen.findByRole("button", {name:"模型配置"}));
  const catalog = await screen.findByRole("tab", {name:"模型目录"});
  const speech = screen.getByRole("tab", {name:"语音识别"});
  expect(screen.getByRole("tab", {name:"图片生成"}).nextElementSibling).toBe(speech);
  fireEvent.click(catalog);
  fireEvent.click(await screen.findByLabelText("选择模型 OpenAI Second"));
  fireEvent.click(speech);
  expect(screen.queryByRole("button", {name:"保存并返回"})).toBeNull();
  const recent = await screen.findByLabelText(/使用近期对话辅助识别/);
  expect(recent).toBeChecked();
  fireEvent.click(recent);
  await waitFor(()=>expect(recent).not.toBeChecked());
  expect(preferences).toEqual({recent:false,hotwords:["保留词"]});
  fireEvent.click(screen.getByRole("button", {name:/固定热词/}));
  const word = screen.getByLabelText("固定热词 1");
  expect(word).toHaveValue("保留词");
  fireEvent.change(word, {target:{value:"未保存词"}});
  fireEvent.click(catalog);
  expect(await screen.findByLabelText("选择模型 OpenAI Second")).toBeChecked();
  fireEvent.click(speech);
  expect(screen.getByText("未保存")).toBeVisible();
  expect(screen.getByLabelText("固定热词 1")).toHaveValue("未保存词");
  fireEvent.change(screen.getByLabelText("语音识别模型 ID"), {target:{value:"unsaved-model"}});
  fireEvent.click(screen.getByRole("button", {name:"前往供应商连接"}));
  const provider = within(await screen.findByRole("region", {name:"豆包语音识别"}));
  expect(provider.getByLabelText("API Key")).toBeVisible();
  const probe = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(Response.json({}));
  fireEvent.click(provider.getByRole("button", {name:"测试连接"}));
  await provider.findByText("豆包连接成功。");
  expect(probe).toHaveBeenCalledWith("/api/dictation/test", expect.objectContaining({method:"POST", body:"{}"}));
  expect(getUserMedia).not.toHaveBeenCalled();
  expect(preferences).toEqual({recent:false,hotwords:["保留词"]});
  expect(provider.getByRole("button", {name:"移除连接"})).toBeEnabled();
  expect(provider.queryByText("使用近期对话辅助识别")).toBeNull();
  expect(provider.queryByText("固定热词")).toBeNull();
  fireEvent.click(screen.getByRole("button", {name:"返回模型配置"}));
  expect(speech).toHaveAttribute("aria-selected", "true");
  expect(screen.getByLabelText("语音识别模型 ID")).toHaveValue("unsaved-model");
  expect(screen.getByLabelText("固定热词 1")).toHaveValue("未保存词");
  fireEvent.click(catalog);
  fireEvent.click(screen.getByRole("button", {name:"保存并返回"}));
  await waitFor(()=>expect(screen.queryByRole("tab", {name:"语音识别"})).toBeNull());
  expect(writes).toHaveLength(1);
  expect(JSON.parse(String(writes[0])).model.candidates.map((c:{model:string})=>c.model)).toEqual(["openai/test", "openai/second"]);
  start();
  await waitFor(()=>expect(socket.send).toHaveBeenCalledWith(JSON.stringify({dialog:[]})));
});

test("启动时指定模型只开放语音偏好，独立保存到后端", async () => {
  const {writes, preferences} = await setup();
  fireEvent.click(screen.getByRole("button", {name:"设置"}));
  fireEvent.click(await screen.findByRole("button", {name:"模型配置"}));
  expect(screen.getByRole("tab", {name:"语音识别"})).toHaveAttribute("aria-selected", "true");
  expect(screen.queryByRole("tab", {name:"模型目录"})).toBeNull();
  const recent = await screen.findByLabelText(/使用近期对话辅助识别/);
  fireEvent.click(recent);
  await waitFor(()=>expect(recent).toBeChecked());
  fireEvent.click(screen.getByRole("button", {name:/固定热词/}));
  fireEvent.change(screen.getByLabelText("固定热词 1"), {target:{value:"启用词"}});
  fireEvent.click(screen.getByRole("button", {name:"保存热词"}));
  await screen.findByText("热词已保存");
  expect(preferences).toEqual({recent:true, hotwords:["启用词"]});
  expect(writes).toEqual([]);
});

function renderSpeech() {
  return render(<MantineProvider>
    <SpeechSettingsPanel configure={vi.fn()}/>
  </MantineProvider>);
}

async function setupHotwords(hotwords = ["Konden"]) {
  const session = await setup(undefined, {recent:false, hotwords});
  const panel = renderSpeech();
  const toggle = await screen.findByRole("button", {name:/固定热词/});
  return {...session, toggle, panel};
}

test("旧语音配置留空；模型校验、失败重试和清空均不覆盖其他听写偏好", async () => {
  const {preferences, panel} = await setupHotwords();
  const input = screen.getByLabelText("语音识别模型 ID");
  const save = screen.getByRole("button", {name:"保存模型"});
  expect(input).toHaveValue("");
  expect(save).toBeDisabled();
  for (const value of ["bad model", "bad\u007fmodel", "a".repeat(257)]) {
    fireEvent.change(input, {target:{value}});
    expect(save).toBeDisabled();
  }
  const model = "new-asr-model";
  fireEvent.change(input, {target:{value:` ${model} `}});
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(Response.json({detail:"拒绝保存"}, {status:400}));
  fireEvent.click(save);
  await screen.findByText(/拒绝保存/);
  expect(input).toHaveValue(` ${model} `);
  fireEvent.click(save);
  await screen.findByText(/模型已保存/);
  expect(fetch).toHaveBeenCalledWith("/api/dictation/settings", expect.objectContaining({method:"POST", body:JSON.stringify({model})}));
  expect(preferences).toEqual({recent:false, hotwords:["Konden"], model});
  panel.unmount();
  renderSpeech();
  const restored = await screen.findByLabelText("语音识别模型 ID");
  expect(restored).toHaveValue(model);
  fireEvent.change(restored, {target:{value:""}});
  fireEvent.click(screen.getByRole("button", {name:"保存模型"}));
  await screen.findByText("已恢复默认识别服务");
  expect(preferences).toEqual({recent:false, hotwords:["Konden"], model:""});
});

test("保存被拒绝时保留热词编辑，不把未提交的修改显示为已保存", async () => {
  const {toggle, preferences} = await setupHotwords();
  fireEvent.click(toggle);
  const field = screen.getByLabelText("固定热词 1");
  fireEvent.change(field, {target:{value:"修改词"}});
  vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(Response.json({detail:"写入失败"}, {status:500}));
  const save = screen.getByRole("button", {name:"保存热词"});
  fireEvent.click(save);
  expect(await screen.findByText(/写入失败/)).toBeVisible();
  expect(field).toHaveValue("修改词");
  expect(toggle).toHaveTextContent("未保存");
  expect(preferences.hotwords).toEqual(["Konden"]);
  fireEvent.click(save);
  await screen.findByText("热词已保存");
  expect(preferences.hotwords).toEqual(["修改词"]);
});

test("长热词列表默认折叠，新增聚焦，收起保留未保存编辑且不改变本次听写", async () => {
  const words = Array.from("甲乙丙丁戊己庚辛壬癸");
  const {toggle, start, socket, preferences} = await setupHotwords(words);
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(toggle).toHaveTextContent("10 个词");
  expect(toggle).toHaveTextContent("10/60 字");
  expect(screen.queryByRole("textbox", {name:/固定热词/})).toBeNull();
  fireEvent.click(toggle);
  fireEvent.click(screen.getByRole("button", {name:"添加热词"}));
  const last = screen.getByLabelText("固定热词 11");
  expect(last).toHaveFocus();
  fireEvent.change(last, {target:{value:"新词"}});
  fireEvent.click(toggle);
  expect(toggle).toHaveTextContent("未保存");
  expect(toggle).toHaveTextContent("12/60 字");
  expect(last).not.toBeVisible();
  start();
  await waitFor(()=>expect(socket.send).toHaveBeenCalledWith(JSON.stringify({dialog:[]})));
  fireEvent.click(toggle);
  expect(screen.getByRole("textbox", {name:"固定热词 11"})).toHaveValue("新词");
  fireEvent.click(screen.getByRole("button", {name:"保存热词"}));
  await screen.findByText("热词已保存");
  expect(preferences.hotwords).toEqual([...words,"新词"]);
  expect(toggle).not.toHaveTextContent("未保存");
});

test("固定热词逐框增删，保留带空格的专名，去重后最多 60 字，清空后不恢复默认值", async () => {
  const {start, socket, writes, toggle, panel} = await setupHotwords();
  fireEvent.click(toggle);
  const field = screen.getByLabelText("固定热词 1");
  expect(field.tagName).toBe("INPUT");
  expect(field).toHaveValue("Konden");
  expect(screen.queryByText("使用光标前的草稿")).toBeNull();
  const save = screen.getByRole("button", {name:"保存热词"});
  const words = ["Visual Studio", "🌿".repeat(47)];
  fireEvent.change(field, {target:{value:" Visual Studio "}});
  const add = screen.getByRole("button", {name:"添加热词"});
  for (const value of [words[1], "VISUAL STUDIO", ""]) {
    fireEvent.click(add);
    const next = screen.getAllByLabelText(/^固定热词 \d+$/).at(-1)!;
    expect(next).toHaveFocus();
    expect(next).toHaveValue("");
    fireEvent.change(next, {target:{value}});
  }
  fireEvent.click(save);
  await screen.findByText("热词已保存");
  expect(screen.getAllByLabelText(/^固定热词 \d+$/)).toHaveLength(2);
  expect(field).toHaveValue(words[0]);
  fireEvent.change(field, {target:{value:words[0]+"字"}});
  expect(screen.getByText(/共 61 字/)).toBeVisible();
  expect(save).toBeDisabled();
  start();
  await waitFor(()=>expect(socket.send).toHaveBeenCalledWith(JSON.stringify({dialog:[]})));
  fireEvent.click(screen.getByLabelText("取消听写"));
  let current = panel;
  const reopen = async () => {
    current.unmount();
    current = renderSpeech();
    fireEvent.click(await screen.findByRole("button", {name:/固定热词/}));
    return within(screen.getByRole("group", {name:"固定热词"}));
  };
  const restored = await reopen();
  expect(restored.getByLabelText("固定热词 1")).toHaveValue(words[0]);
  expect(restored.getByLabelText("固定热词 2")).toHaveValue(words[1]);
  fireEvent.click(restored.getByLabelText("删除热词 1"));
  expect(restored.getByLabelText("固定热词 1")).toHaveValue(words[1]);
  fireEvent.click(restored.getByLabelText("删除热词 1"));
  fireEvent.click(restored.getByRole("button", {name:"保存热词"}));
  await screen.findByText("热词已清除");
  expect((await reopen()).queryByRole("textbox")).toBeNull();
  start();
  await waitFor(()=>expect(socket.send).toHaveBeenCalledWith(JSON.stringify({dialog:[]})));
  expect(writes).toEqual([]);
});

test("非安全页面提示使用 HTTPS，不请求录音", async () => {
  const {getUserMedia} = await setup();
  vi.stubGlobal("isSecureContext", false);
  fireEvent.click(screen.getByLabelText("开始听写"));
  expect(screen.getByRole("alert")).toHaveTextContent("HTTPS");
  expect(getUserMedia).not.toHaveBeenCalled();
});

test("中间结果整段替换，停止后仅插入一次原文，光标跟随且不发送", async () => {
  const {input, start, socket, emit, track, writes, closeAudio} = await setup();
  expect(screen.queryByRole("button", {name: "听写设置"})).toBeNull();
  start();
  await waitFor(() => expect(socket.send).toHaveBeenCalledWith(JSON.stringify({dialog: []})));
  emit("ready");
  const cancel = screen.getByRole("button",{name:"取消听写"});
  expect(cancel).toHaveAttribute("title","取消听写");
  expect(cancel.closest("form")).toBe(input.closest("form"));
  expect(screen.getByRole("status")).toHaveTextContent("正在听写");
  emit("partial", "肯定");
  emit("partial", "康登");
  expect(input).toHaveValue("前康登后");
  expect(input.selectionStart).toBe(3);
  expect(input.readOnly).toBe(false);
  fireEvent.keyDown(input, {key: "Enter", isComposing:true});
  fireEvent.keyDown(input, {key: "Enter", keyCode:229});
  fireEvent.keyDown(input, {key: "Enter", shiftKey:true});
  expect(track.stop).not.toHaveBeenCalled();
  fireEvent.click(screen.getByLabelText("停止听写"));
  expect(track.stop).toHaveBeenCalledOnce();
  expect(screen.getByLabelText("发送")).toBeDisabled();
  emit("final", " Konden！ ");
  emit("final", "重复");
  expect(input).toHaveValue("前 Konden！ 后");
  expect(input.selectionStart).toBe("前 Konden！ ".length);
  expect(closeAudio).toHaveBeenCalledOnce();
  expect(socket.close).toHaveBeenCalledOnce();
  expect(writes).toEqual([]);
  fireEvent.click(screen.getByLabelText("新建话题"));
  fireEvent.click(screen.getByRole("button",{name:"最新会话"}));
  expect(input).toHaveValue("前 Konden！ 后");
});

test("麦克风将焦点交回消息框，连续回车只收尾一次，保留插入点两边的草稿", async () => {
  const {input, start, emit, track, writes} = await setup();
  screen.getByLabelText("开始听写").focus();
  await act(async () => start());
  emit("ready");
  expect(input).toHaveFocus();
  emit("partial", "预览");
  fireEvent.keyDown(input, {key:"Enter"});
  expect(track.stop).toHaveBeenCalledOnce();
  fireEvent.keyDown(input, {key:"Enter"});
  expect(writes).toEqual([]);
  await act(async () => emit("final", "终稿"));
  expect(writes.map(body => JSON.parse(String(body)).text)).toEqual(["前终稿后"]);
});

test("空白终稿不误发已有文字，按住回车不重试", async () => {
  const {input, start, emit, writes} = await setup();
  await act(async () => start());
  emit("ready");
  fireEvent.keyDown(input, {key:"Enter"});
  await act(async () => emit("final", "  "));
  fireEvent.keyDown(input, {key:"Enter", repeat:true});
  expect(input).toHaveValue("前后");
  expect(writes).toEqual([]);
});

test("纯语音点击发送先停录，只发一次修订后的终稿", async () => {
  const {input, start, emit, track, writes} = await setup();
  fireEvent.change(input, {target:{value:""}});
  await act(async () => start());
  emit("ready");
  emit("partial", "明天");
  const send = screen.getByLabelText("发送");
  fireEvent.click(send);
  expect(track.stop).toHaveBeenCalledOnce();
  expect(send).toBeDisabled();
  expect(input.readOnly).toBe(true);
  emit("partial", "明天见");
  expect(writes).toEqual([]);
  await act(async () => emit("final", "明天见！"));
  expect(writes.map(body => JSON.parse(String(body)))).toEqual([expect.objectContaining({text:"明天见！"})]);
  expect(input).toHaveValue("");
});

test.each(["取消", "断线"])("发送等待终稿时%s不发送已有草稿，迟到终稿无效", async reason => {
  const {input, start, emit, socket, writes} = await setup();
  await act(async () => start());
  emit("ready");
  emit("partial", "预览");
  fireEvent.click(screen.getByLabelText("发送"));
  await act(async () => {
    if (reason === "取消") fireEvent.click(screen.getByLabelText("取消听写"));
    else socket.onmessage({data:JSON.stringify({type:"error",message:"连接中断"})});
  });
  emit("final", "迟到");
  expect(input).toHaveValue("前后");
  expect(input.readOnly).toBe(false);
  expect(writes).toEqual([]);
});

test("持续收到修订也要在服务端断开前收尾，只插入终稿", async () => {
  const {input, start, emit, track, writes} = await setup();
  vi.useFakeTimers();
  await act(async () => start());
  emit("ready");
  for (let seconds = 0; seconds < 280; seconds += 10) {
    emit("partial", "正在修订");
    act(() => { vi.advanceTimersByTime(10000); });
  }
  expect(track.stop).toHaveBeenCalledOnce();
  expect(input).toHaveValue("前正在修订后");
  emit("final", "最终文本");
  expect(input).toHaveValue("前最终文本后");
  expect(writes).toEqual([]);
});

test("切换对话时取消收尾，迟到结果不能写入任一草稿", async () => {
  const {input, start, socket, emit, closeAudio} = await setup();
  start();
  await waitFor(() => expect(socket.send).toHaveBeenCalled());
  emit("ready");
  fireEvent.click(screen.getByLabelText("停止听写"));
  fireEvent.click(screen.getByLabelText("新建话题"));
  expect(closeAudio).toHaveBeenCalledOnce();
  expect(socket.close).toHaveBeenCalledOnce();
  emit("final", "迟到");
  expect(input).toHaveValue("");
  fireEvent.click(screen.getByRole("button",{name:"最新会话"}));
  expect(input).toHaveValue("前后");
});

test("当前话题只定位，转到其他话题才释放设备并隔离草稿和背景", async () => {
  const {input, start, socket, emit, track, closeAudio} = await setup(undefined, {recent:true,hotwords:["Konden"]});
  start();
  await waitFor(() => expect(socket.send).toHaveBeenCalledWith(JSON.stringify({dialog:[{speaker:"user",text:"原话题"},{speaker:"user",text:"最新消息"}]})));
  emit("ready");
  emit("partial", "预览");
  function sidebar() {
    if (!screen.queryByLabelText("对话导航")) fireEvent.click(screen.getByLabelText("最近话题"));
    return within(screen.getByLabelText("对话导航"));
  }
  fireEvent.click(sidebar().getByRole("button", {name: /最新消息/}));
  expect(input).toHaveValue("前预览后");
  expect(track.stop).not.toHaveBeenCalled();
  fireEvent.click(sidebar().getByRole("button", {name: /其他话题/}));
  expect(track.stop).toHaveBeenCalledOnce();
  expect(closeAudio).toHaveBeenCalledOnce();
  expect(socket.close).toHaveBeenCalledOnce();
  emit("final", "迟到");
  expect(input).toHaveValue("");
  socket.send.mockClear();
  await waitFor(()=>expect(screen.getByLabelText("开始听写")).toBeEnabled());
  start();
  const expected = ["其他话题"];
  await waitFor(() => expect(socket.send).toHaveBeenCalledWith(JSON.stringify({dialog:expected.map(text=>({speaker:"user",text}))})));
  fireEvent.click(screen.getByRole("button",{name:"取消听写"}));
  fireEvent.click(sidebar().getByRole("button", {name: /最新消息/}));
  expect(input).toHaveValue("前后");
});

test("取消后才授权也会释放麦克风，不会启动云端识别", async () => {
  const {start, getUserMedia, stream, socket, track} = await setup();
  const pending = Promise.withResolvers<typeof stream>();
  getUserMedia.mockReturnValue(pending.promise);
  start();
  fireEvent.click(screen.getByRole("button",{name:"取消听写"}));
  await act(async () => pending.resolve(stream));
  expect(track.stop).toHaveBeenCalledOnce();
  expect(socket.send).not.toHaveBeenCalled();
  expect(socket.close).toHaveBeenCalledOnce();
});

test("拒绝权限时提示恢复方式并保留草稿", async () => {
  const {start, getUserMedia, socket, input} = await setup();
  getUserMedia.mockRejectedValue(new DOMException("", "NotAllowedError"));
  start();
  expect(await screen.findByRole("alert")).toHaveTextContent("麦克风权限被拒绝");
  expect(socket.close).toHaveBeenCalledOnce();
  expect(input).toHaveValue("前后");
});

test.each(["关闭页面", "识别失败", "卸载"])("%s 释放录音和连接，丢弃预览", async reason => {
  const {start, emit, socket, track, closeAudio, unmount, input} = await setup();
  start();
  await waitFor(() => expect(socket.send).toHaveBeenCalled());
  emit("ready");
  emit("partial", "不应写入");
  if (reason === "关闭页面") fireEvent(window, new Event("pagehide"));
  else if (reason === "卸载") unmount();
  else emit("error");
  expect(track.stop).toHaveBeenCalledOnce();
  expect(closeAudio).toHaveBeenCalledOnce();
  expect(socket.close).toHaveBeenCalledOnce();
  if (reason !== "卸载") expect(input).toHaveValue("前后");
  expect(JSON.stringify(localStorage)).not.toContain("不应写入");
});

test("修改识别文字后整段修订不能回写已编辑的词，取消只撤销当前片段", async () => {
  const {input, start, socket, emit, track, getUserMedia} = await setup();
  start();
  await waitFor(()=>expect(socket.send).toHaveBeenCalled());
  emit("ready");
  emit("partial", "旧字", [{text:"旧字", start:100, end:320}]);
  fireEvent.change(input, {target:{value:"前改后", selectionStart:2, selectionEnd:2}});
  emit("partial", "旧字。", [{text:"旧字", start:100, end:320}]);
  expect(input).toHaveValue("前改后");
  expect(track.stop).not.toHaveBeenCalled();
  expect(socket.close).not.toHaveBeenCalled();
  expect(getUserMedia).toHaveBeenCalledOnce();
  emit("partial", "纠正，下一句", [
    {text:"纠正", start:120, end:350}, {text:"下一句", start:400, end:720},
  ]);
  expect(input).toHaveValue("前改下一句后");
  fireEvent.click(screen.getByRole("button",{name:"取消听写"}));
  expect(input).toHaveValue("前改后");
});

test("移动光标后从新位置听写，收尾时键盘修改优先于迟到终稿", async () => {
  const {input, start, socket, emit, writes} = await setup();
  start();
  await waitFor(()=>expect(socket.send).toHaveBeenCalled());
  emit("ready");
  emit("partial", "一");
  input.setSelectionRange(0,0);
  fireEvent.select(input);
  emit("partial", "一，二");
  expect(input).toHaveValue("二前一后");
  fireEvent.click(screen.getByLabelText("停止听写"));
  fireEvent.change(input,{target:{value:"修改前一后"}});
  emit("final", "一，二。");
  expect(input).toHaveValue("修改前一后");
  expect(writes).toEqual([]);
});

test("中文输入法选词时暂缓显示语音，选词结束后继续插入", async () => {
  const {input,start,socket,emit} = await setup();
  start();
  await waitFor(()=>expect(socket.send).toHaveBeenCalled());
  emit("ready");
  fireEvent.compositionStart(input);
  fireEvent.change(input,{target:{value:"前ni后",selectionStart:3,selectionEnd:3}});
  emit("partial","好");
  expect(input).toHaveValue("前ni后");
  fireEvent.change(input,{target:{value:"前你后",selectionStart:2,selectionEnd:2}});
  fireEvent.compositionEnd(input);
  expect(input).toHaveValue("前你好后");
  fireEvent.click(screen.getByLabelText("停止听写"));
  emit("final","好！");
  expect(input).toHaveValue("前你好！后");
});

test("改字后同一条流继续返回前文和尾音，修订与终稿不能重复插入", async () => {
  const {input,start,socket,emit} = await setup();
  start();
  await waitFor(()=>expect(socket.send).toHaveBeenCalled());
  emit("ready");
  emit("partial","今天天气");
  fireEvent.change(input,{target:{value:"前明天天气后",selectionStart:5,selectionEnd:5}});
  emit("partial","今天天气很好");
  emit("partial","今天天气很好，去公园");
  expect(input).toHaveValue("前明天天气很好，去公园后");
  fireEvent.click(screen.getByLabelText("停止听写"));
  emit("final","今天天气很好。去公园。");
  expect(input).toHaveValue("前明天天气很好。去公园。后");
});

test("选中识别文字等待替换时，新的整段结果不能抢走选区", async () => {
  const {input,start,socket,emit} = await setup();
  start();
  await waitFor(()=>expect(socket.send).toHaveBeenCalled());
  emit("ready");
  emit("partial","今天");
  input.setSelectionRange(1,3);
  fireEvent.select(input);
  emit("partial","今天天气");
  emit("partial","今天天气很好");
  expect(input).toHaveValue("前今天后");
  expect([input.selectionStart,input.selectionEnd]).toEqual([1,3]);
  fireEvent.change(input,{target:{value:"前明天后",selectionStart:3,selectionEnd:3}});
  expect(input).toHaveValue("前明天天气很好后");
});


test("终稿后可改字并继续听写，更新后的草稿也只用于插入", async () => {
  const {input, start, socket, emit} = await setup();
  localStorage.setItem("konden.dictation.context.main.draft", "1");
  start();
  await waitFor(() => expect(socket.send).toHaveBeenCalledWith(JSON.stringify({dialog:[]})));
  emit("ready");
  emit("partial", "口误");
  fireEvent.click(screen.getByLabelText("停止听写"));
  emit("final", "今天");
  expect(input).toHaveValue("前今天后");
  fireEvent.change(input, {target:{value:"明天"}});
  socket.send.mockClear();
  start();
  await waitFor(() => expect(socket.send).toHaveBeenCalledWith(JSON.stringify({dialog:[]})));
  emit("ready");
  fireEvent.click(screen.getByLabelText("停止听写"));
  emit("final", "去散步。");
  expect(input).toHaveValue("明天去散步。");
});

test("听写上下文按时间截取 500 字，保留完整字符并排除引用", () => {
  const base = {topic:"a", branch:false, at:"", keepTail:false};
  const rows = [
    {...base, id:"a", parent:null, sequence:1, user:true, text:"早期" + "🌿".repeat(498)},
    {...base, id:"b", parent:"a", sequence:2, user:false, text:"好"},
    {...base, id:"c", parent:"a", sequence:3, user:false, keepTail:true, text:"新"},
  ];
  const followup = {...rows[0], text:"> [Konden](#message-2)\n> 好\n\n那就走吧"};
  expect(recentTranscript([followup])).toEqual([{speaker:"user",text:"那就走吧"}]);
  expect(recentTranscript(rows)).toEqual([
    {speaker:"user",text:"🌿".repeat(498)}, {speaker:"bot",text:"好"}, {speaker:"bot",text:"新"},
  ]);
});

test.each([
  {inbox:false, label:"回答问题", field:"自定义回答", submit:"回答"},
  {inbox:true, label:"待你过目", field:"回复待你过目", submit:"回复"},
])("$label 听写只改本卡草稿，收尾前禁交，确认后才提交", async ({inbox, label, field, submit}) => {
  const {input, emit, socket, writes} = await setup(inbox ? "inbox" : "inline");
  localStorage.setItem("konden.dictation.context.main.draft","1");
  if (inbox) fireEvent.click(await screen.findByRole("button", {name:"待你过目（1）"}));
  const card = within(await screen.findByLabelText(label));
  const answer = card.getByLabelText(field) as HTMLTextAreaElement;
  fireEvent.change(answer, {target:{value:"我想。"}});
  answer.setSelectionRange(2,2);
  fireEvent.click(card.getByLabelText("开始听写"));
  expect(screen.getByLabelText("开始听写")).toBeDisabled();
  emit("configured");
  await waitFor(() => expect(socket.send).toHaveBeenCalledWith(JSON.stringify({dialog:[]})));
  emit("ready");
  emit("partial","选");
  expect(answer).toHaveValue("我想选。");
  expect(card.getByText("第一个")).toBeDisabled();
  fireEvent.click(card.getByLabelText("停止听写"));
  expect(card.getByText(submit)).toBeDisabled();
  fireEvent.keyDown(answer, {key:"Enter"});
  emit("final","选第二个");
  expect(answer).toHaveValue("我想选第二个。");
  expect(input).toHaveValue("前后");
  expect(writes).toEqual([]);
  fireEvent.click(card.getByText(submit));
  await waitFor(() => inbox ? expect(answer).not.toBeInTheDocument() : expect(answer).toHaveValue(""));
  expect(writes.map(v => JSON.parse(String(v)))).toEqual([{owner:"main",question:"q",text:"我想选第二个。"}]);
});

test("录音中加入引用，晚到的终稿只改正文，不能覆盖引用", async () => {
  const {input, emit, socket, writes} = await setup("inline");
  fireEvent.click(within(input.closest("form")!).getByLabelText("开始听写"));
  emit("configured");
  await waitFor(() => expect(socket.send).toHaveBeenCalled());
  emit("ready");
  emit("partial", "路");
  fireEvent.contextMenu(await screen.findByText("原话题", {selector:".message p"}));
  fireEvent.click(screen.getByLabelText("引用消息"));
  expect(input).toHaveValue("前路后");
  fireEvent.click(screen.getByLabelText("停止听写"));
  emit("final", "路线");
  expect(input).toHaveValue("前路线后");
  expect(screen.getByLabelText(/查看 我 的原消息/)).toHaveTextContent("原话题");
  expect(writes).toEqual([]);
});

test("批注听写只写入当前批注，收尾前不能引用，确认后才加入草稿", async () => {
  const {input, emit, socket, writes} = await setup("inline");
  fireEvent.contextMenu(await screen.findByText("原话题", {selector:".message p"}));
  const popup = within(screen.getByRole("group", {name:"批注操作"}));
  const field = popup.getByLabelText("添加可选评论") as HTMLTextAreaElement;
  fireEvent.change(field, {target:{value:"这里。"}});
  field.setSelectionRange(2,2);
  fireEvent.click(popup.getByLabelText("开始听写"));
  expect(within(input.closest("form")!).getByLabelText("开始听写")).toBeDisabled();
  emit("configured");
  await waitFor(() => expect(socket.send).toHaveBeenCalled());
  emit("ready");
  emit("partial","放");
  expect(field).toHaveValue("这里放。");
  fireEvent.keyDown(field, {key:"Enter"});
  fireEvent.click(popup.getByLabelText("停止听写"));
  expect(popup.getByLabelText("引用消息")).toBeDisabled();
  emit("final","放大");
  expect(field).toHaveValue("这里放大。");
  expect(input).toHaveValue("前后");
  fireEvent.keyDown(field, {key:"Enter"});
  expect(screen.queryByLabelText("添加可选评论")).toBeNull();
  expect(writes).toEqual([]);
});

test("听写收尾时关闭批注会释放麦克风，迟到的结果不能写进下一条", async () => {
  const {input, emit, socket} = await setup("inline");
  const message = await screen.findByText("原话题", {selector:".message p"});
  fireEvent.contextMenu(message);
  const popup = within(screen.getByRole("group", {name:"批注操作"}));
  fireEvent.click(popup.getByLabelText("开始听写"));
  emit("configured");
  await waitFor(() => expect(socket.send).toHaveBeenCalled());
  emit("ready");
  emit("partial","旧批注");
  fireEvent.click(popup.getByLabelText("停止听写"));
  fireEvent.keyDown(window, {key:"Escape"});
  expect(within(input.closest("form")!).getByLabelText("开始听写")).toBeEnabled();
  fireEvent.contextMenu(message);
  emit("final","旧批注内容");
  expect(screen.getByLabelText("添加可选评论")).toHaveValue("");
  expect(input).toHaveValue("前后");
});
