import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { MemoryPanel } from "../src/MemoryPanel";

beforeEach(() => {
  vi.stubGlobal("matchMedia", (media: string) => Object.assign(new EventTarget(), {
    media, matches: false, addListener() {}, removeListener() {},
  }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("没有修订出处时仍可查看初始记忆，且支持直接编辑保存", async () => {
  let current = { version: 0, content: "我的初始记忆", soul: "我喜欢探索未知。", ref: null as string | null, tokens: 6, limit: 3000, running: false, postponements: [] };
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/memory" && init?.method === "POST") {
      const body = JSON.parse(String(init.body));
      current = { ...current, version: body.version + 1, content: body.content, ref: "D1", tokens: 8 };
      return Response.json(current);
    }
    if (url === "/api/memory/D1") {
      return Response.json({ session: "user", sequence: null, at: null, request: null, excerpts: [] });
    }
    return Response.json(current);
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<MantineProvider><MemoryPanel openTrace={vi.fn()} /></MantineProvider>);
  expect(await screen.findByText("我的初始记忆")).toBeVisible();
  expect(screen.getByRole("tab", { name: "长期记忆", selected: true })).toBeVisible();
  expect(screen.getByRole("tabpanel")).not.toHaveTextContent("我喜欢探索未知。");
  expect(screen.queryByTitle("查看本次修订出处")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "编辑" }));
  expect(screen.getByRole("textbox")).toHaveValue("我的初始记忆");
  fireEvent.change(screen.getByLabelText("长期记忆正文"), { target: { value: "用户修改后的记忆" } });
  fireEvent.click(screen.getByRole("tab", { name: "SOUL" }));
  expect(screen.getByRole("tabpanel", { name: "SOUL" })).toHaveTextContent("我喜欢探索未知。");
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button", { name: "立即回顾" })).toBeNull();
  fireEvent.click(screen.getByRole("tab", { name: "长期记忆" }));
  expect(screen.getByRole("textbox")).toHaveValue("用户修改后的记忆");
  fireEvent.click(screen.getByRole("button", { name: "保存" }));

  const refButton = await screen.findByRole("button", { name: "D1" });
  expect(screen.getByText("用户修改后的记忆")).toBeVisible();
  fireEvent.click(refButton);
  expect(await screen.findByText("你 · 在设置中直接编辑")).toBeVisible();
});

test("空档检查不显示为唤醒，能从休眠状态进入内我轨迹", async () => {
  const openTrace = vi.fn();
  const checked_at = "2026-12-23T09:00:00Z";
  const next_due = "2026-12-23T10:00:00Z";
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({
    version: 0, content: "", soul: "", ref: null, tokens: 0, limit: 3000, running: false,
    last_wake: {at: "2026-12-23T08:00:00Z", reason: "启动回顾"},
    next_check: {at: next_due, purpose: "核实项目进度"},
    postponements: [{id: 1, checked_at, next_due, purpose: "核实项目进度"}],
  })));
  render(<MantineProvider><MemoryPanel openTrace={openTrace}/></MantineProvider>);
  expect(await screen.findByText("内我 · 休眠中")).toBeVisible();
  expect(screen.getByText(/启动回顾/)).toBeVisible();
  fireEvent.click(screen.getByText(/顺延记录/));
  expect(screen.getByText(/未唤醒内我/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", {name: /查看内我轨迹/}));
  expect(openTrace).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("tab", { name: "SOUL" }));
  expect(screen.getByText("暂无人格内容")).toBeVisible();
});
