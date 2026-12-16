import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "../src/App";

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
});

test("浏览和草稿不分叉，发言后原草稿留在原来的位置", async () => {
  // jsdom does not implement the native dialog methods.
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  const message = (id: string, text: string, parent: string | null) => ({
    id, text, parent, at: "2026-12-16T06:00:00Z", user: true, updates: [], branch: false,
  });
  const c = message("c", "杭州", null);
  const f = message("f", "复测", "c");
  const g = message("g", "继续", "c");
  const before = { space: "main", revision: 2, messages: {c, f}, head: "f", marks: ["c"] };
  const after = { ...before, revision: 3, messages: {c, f, g}, head: "g", marks: ["f", "c"] };
  const posts: unknown[] = [];
  vi.stubGlobal("fetch", async (_url: string, options: RequestInit) => {
    if (options.body) posts.push(JSON.parse(String(options.body)));
    return Response.json(posts.length ? after : before);
  });
  const open = (name: string) => {
    fireEvent.click(screen.getByText(/^书签 \d/));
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
  open("复测");
  expect(screen.getByLabelText("消息")).toHaveValue("留给复测");
  fireEvent.click(screen.getByText("返回原处"));
  expect(screen.getByLabelText("消息")).toHaveValue("");
});
