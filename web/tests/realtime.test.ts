import { act, cleanup, renderHook } from "@testing-library/react";
import { useRealtime } from "../src/features/realtime/Realtime";
import { afterEach, expect, test, vi } from "vitest";
import { detector } from "../src/features/realtime/voice";
import { captureScene, observe, type Sample } from "../src/features/realtime/observe";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("连续说两句，静音不上传，起音前的片段保留，每句只有一个结束包", () => {
  const frames: number[] = [];
  const begin = vi.fn();
  const send = detector(begin, (b) => frames.push(b.byteLength));
  const feed = (n: number, value: number) => {
    for (let i = 0; i < n; i++) send(new Int16Array(320).fill(value).buffer);
  };
  feed(100, 0);
  expect(frames).toEqual([]);
  for (let turn = 0; turn < 2; turn++) {
    feed(20, 3000);
    feed(50, 0);
  }
  expect(begin).toHaveBeenCalledTimes(2);
  expect(frames.filter((n) => n < 6400)).toEqual([0, 0]);
  expect(frames.filter((n) => n === 6400)).toHaveLength(14);
});

test("工具刚完成时的人手操作仍送达，工具自己的结果不唤醒，退出后停止", async () => {
  vi.useFakeTimers();
  const sample: Sample = { busy: false, serial: 0, signature: "A" };
  let release = () => {};
  vi.stubGlobal("workBrowser", {
    scene: async () => ({ ...sample }),
    onInput: (cb: () => void) => {
      release = cb;
      return vi.fn();
    },
  });
  const changes: string[] = [];
  const stop = observe(
    () => ({ visible: true, keys: "x" }),
    () => {},
    (s, first) => {
      if (!first) changes.push(s.change);
    },
    () => {
      throw Error();
    }
  );
  await vi.advanceTimersByTimeAsync(320);
  Object.assign(sample, { serial: 1, signature: "B" });
  await vi.advanceTimersByTimeAsync(1800);
  expect(changes).toEqual([]);
  Object.assign(sample, { serial: 2, signature: "C", gesture: "点击", at: Date.now() });
  release();
  await vi.advanceTimersByTimeAsync(1);
  expect(changes).toEqual(["点击"]);
  sample.signature = "D";
  await vi.advanceTimersByTimeAsync(2000);
  expect(changes).toEqual(["点击", "页面可见内容更新"]);
  // Multi-stage async updates (e.g. "thinking..." -> final answer) must trigger again after cooldown.
  await vi.advanceTimersByTimeAsync(4100);
  sample.signature = "E";
  await vi.advanceTimersByTimeAsync(1500);
  expect(changes).toEqual(["点击", "页面可见内容更新", "页面可见内容更新"]);
  // While the user is actively selecting text or typing, never push automatic content updates or flash inputs.
  await vi.advanceTimersByTimeAsync(4100);
  sample.userActive = true;
  sample.signature = "TYPING_1";
  await vi.advanceTimersByTimeAsync(2000);
  expect(changes).toHaveLength(3);
  sample.userActive = false;
  // Rapid ticks (< 1100ms) never spam updates.
  for (const sig of ["F1", "F2", "F3"]) {
    sample.signature = sig;
    await vi.advanceTimersByTimeAsync(600);
  }
  expect(changes).toHaveLength(3);
  stop();
  sample.at = Date.now();
  await vi.advanceTimersByTimeAsync(2000);
  expect(changes).toHaveLength(3);
});

test("只发送当前标签的截图、可操作编号和对应文字，异步切换不串页", async () => {
  const doc = { key: "a", source: "browser" as const, name: "A", url: "https://example.com" };
  const focus = () => ({ visible: true, keys: doc.key, doc });
  const frame = { tab: "a", title: "A", visible_text: "旧", pointer: "", observed_at: "now", change: "点击" };
  const elements = [{ id: 7, label: "选中", role: "button" }];
  const snapshot = vi.fn(async () => ({ screenshot: "pixels", text: "新", elements }));
  vi.stubGlobal("workBrowser", { snapshot });
  expect(await captureScene(frame, focus)).toMatchObject({ screenshot: "pixels", visible_text: "新", elements });
  const pending = captureScene(frame, focus);
  doc.key = "b";
  expect(await pending).toBe(frame);
});

test("结束协作立即送达，未完成的截图晚到也不能重启或串入下一次协作", async () => {
  const doc = { key: "a", source: "browser" as const, name: "A", url: "https://example.com" };
  const sent: { kind: string; screenshot?: string }[] = [];
  let finish!: (frame: object) => void;
  const snapshot = vi
    .fn()
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        })
    )
    .mockResolvedValue({ screenshot: "new" });
  const interrupt = vi.fn(async () => {});
  vi.stubGlobal("workBrowser", {
    scene: async () => ({ busy: false, serial: 0 }),
    snapshot,
    interrupt,
    onInput: () => vi.fn(),
  });
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    expect(url).toBe("/api/realtime");
    sent.push(JSON.parse(String(init.body)));
    return Response.json({});
  });
  const { result } = renderHook(() =>
    useRealtime({
      focus: { doc, keys: "a", visible: true },
      context: () => [],
      busy: false,
      micBusy: false,
      seq: 0,
      path: [],
      send: async () => {},
    })
  );
  const control = async (on: boolean) =>
    act(async () => {
      result.current.control(on);
    });
  await control(true);
  expect(snapshot).toHaveBeenCalledOnce();
  await control(false);
  expect(interrupt).toHaveBeenCalledOnce();
  expect(sent.map((s) => s.kind)).toEqual(["stop", "stop"]);
  await control(true);
  await act(async () => finish({ screenshot: "old" }));
  expect(sent.map((s) => s.kind)).toEqual(["stop", "stop", "start"]);
  expect(sent.at(-1)?.screenshot).toBe("new");
});

test("HTML 切到源码后只截取实际展示的文件区域", async () => {
  const doc = { key: "h", source: "workspace" as const, name: "test.html", path: "test.html", size: 30 };
  const focus = () => ({ visible: true, keys: doc.key, doc });
  const scene = { tab: "h", title: "test.html", visible_text: "", pointer: "", observed_at: "now", change: "" };
  const node = document.createElement("div");
  node.className = "nim-document";
  node.innerHTML = '<div class="doc-running"><iframe name="h" class="doc-html-frame"></iframe></div>';
  document.body.append(node);
  const snapshot = vi.fn(async () => ({}));
  vi.stubGlobal("workBrowser", { snapshot });
  try {
    await captureScene(scene, focus);
    node.querySelector<HTMLElement>(".doc-running")!.hidden = true;
    await captureScene(scene, focus);
    expect(snapshot.mock.calls.map((args: unknown[]) => args[1])).toEqual(["html", "file"]);
  } finally {
    node.remove();
  }
});
