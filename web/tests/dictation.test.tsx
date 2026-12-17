import {act, cleanup, fireEvent, render, screen, waitFor, within} from "@testing-library/react";
import {afterEach, expect, test, vi} from "vitest";
import {App} from "../src/App";

afterEach(() => {
  vi.useRealTimers();
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  Reflect.deleteProperty(navigator, "mediaDevices");
});

async function setup() {
  vi.stubGlobal("matchMedia", (media: string) => Object.assign(new EventTarget(), {
    media, matches: false, addListener() {}, removeListener() {},
  }));
  vi.stubGlobal("ResizeObserver", class {observe() {} unobserve() {} disconnect() {}});
  HTMLDialogElement.prototype.close = function () { this.open = false; };
  const writes: unknown[] = [];
  const base = {parent: null, user: true, updates: [], branch: false, at: "2026-12-16T06:00:00Z"};
  vi.stubGlobal("fetch", async (_: string, options: RequestInit) => {
    if (options.body) writes.push(options.body);
    return Response.json({space: "main", revision: 3, head: "c", marks: ["a", "c"], messages: {
      b: {...base, id: "b", topic: "b", sequence: 1, text: "其他话题"},
      a: {...base, id: "a", topic: "a", sequence: 2, text: "原话题"},
      c: {...base, id: "c", topic: "a", sequence: 3, text: "最新消息", parent: "a"},
    }});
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
  const emit = (type: string, text = "") => act(() => {
    socket.onmessage({data: JSON.stringify({type, text})});
  });
  const {unmount} = render(<App/>);
  const input = await screen.findByLabelText("消息") as HTMLTextAreaElement;
  fireEvent.change(input, {target: {value: "前后"}});
  input.setSelectionRange(1, 1);
  const start = () => {
    fireEvent.click(screen.getByLabelText("开始听写"));
    emit("configured");
  };
  return {input, start, socket, emit, track, stream, getUserMedia, closeAudio, writes, unmount};
}

test("中间结果整段替换，停止后仅插入一次原文，光标跟随且不发送", async () => {
  const {input, start, socket, emit, track, writes, closeAudio} = await setup();
  const settings = screen.getByRole("button", {name: "听写设置"});
  expect(settings.textContent).toBe("");
  expect(screen.queryByText(/豆包云端/)).toBeNull();
  fireEvent.click(settings);
  expect(screen.getByText(/豆包云端会处理/)).toBeVisible();
  fireEvent.change(screen.getByLabelText("听写背景（可选）"), {target: {value: "项目名"}});
  start();
  await waitFor(() => expect(socket.send).toHaveBeenCalledWith(JSON.stringify({background: "项目名"})));
  emit("ready");
  emit("partial", "肯定");
  emit("partial", "康登");
  expect(screen.queryByText("肯定")).toBeNull();
  expect(screen.getByText("康登")).toBeVisible();
  expect(input).toHaveValue("前后");
  fireEvent.keyDown(input, {key: "Enter"});
  fireEvent.click(screen.getByLabelText("停止听写"));
  expect(track.stop).toHaveBeenCalledOnce();
  expect(screen.getByLabelText("发送")).toBeDisabled();
  emit("final", " Konden！ ");
  emit("final", "重复");
  expect(input).toHaveValue("前 Konden！ 后");
  expect(screen.getByLabelText("听写设置").textContent).toBe("");
  expect(input.selectionStart).toBe("前 Konden！ ".length);
  expect(closeAudio).toHaveBeenCalledOnce();
  expect(socket.close).toHaveBeenCalledOnce();
  expect(writes).toEqual([]);
  fireEvent.click(screen.getByLabelText("新对话"));
  fireEvent.click(screen.getByText("返回最近对话"));
  expect(input).toHaveValue("前 Konden！ 后");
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
  expect(input).toHaveValue("前后");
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
  fireEvent.click(screen.getByLabelText("新对话"));
  expect(closeAudio).toHaveBeenCalledOnce();
  expect(socket.close).toHaveBeenCalledOnce();
  emit("final", "迟到");
  expect(input).toHaveValue("");
  fireEvent.click(screen.getByText("返回最近对话"));
  expect(input).toHaveValue("前后");
});

test.each(["其他话题", "旧书签"])("当前末条书签只定位，转到%s才释放设备并隔离草稿和背景", async target => {
  const {input, start, socket, emit, track, closeAudio} = await setup();
  fireEvent.click(screen.getByLabelText("听写设置"));
  fireEvent.change(screen.getByLabelText("听写背景（可选）"), {target: {value: "仅原话题"}});
  start();
  await waitFor(() => expect(socket.send).toHaveBeenCalled());
  emit("ready");
  emit("partial", "预览");
  function sidebar() {
    if (!screen.queryByLabelText("对话导航")) fireEvent.click(screen.getByTitle("话题、发言与书签"));
    return within(screen.getByLabelText("对话导航"));
  }
  fireEvent.click(sidebar().getByText("书签"));
  fireEvent.click(sidebar().getByRole("button", {name: /最新消息/}));
  expect(screen.getByText("预览")).toBeVisible();
  expect(track.stop).not.toHaveBeenCalled();
  fireEvent.click(sidebar().getByText(target === "旧书签" ? "书签" : "最近话题"));
  fireEvent.click(sidebar().getByRole("button", {name: target === "旧书签" ? /原话题/ : /其他话题/}));
  expect(track.stop).toHaveBeenCalledOnce();
  expect(closeAudio).toHaveBeenCalledOnce();
  expect(socket.close).toHaveBeenCalledOnce();
  emit("final", "迟到");
  expect(input).toHaveValue("");
  fireEvent.click(screen.getByLabelText("听写设置"));
  expect(screen.getByLabelText("听写背景（可选）")).toHaveValue("");
  fireEvent.click(sidebar().getByText("最近话题"));
  fireEvent.click(sidebar().getByRole("button", {name: /原话题/}));
  expect(input).toHaveValue("前后");
});

test("取消后才授权也会释放麦克风，不会启动云端识别", async () => {
  const {start, getUserMedia, stream, socket, track} = await setup();
  const pending = Promise.withResolvers<typeof stream>();
  getUserMedia.mockReturnValue(pending.promise);
  start();
  fireEvent.click(screen.getByText("取消听写"));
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
  expect(input).toHaveValue("前后");
});
