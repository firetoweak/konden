import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { MemoryPanel } from "../src/MemoryPanel";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("没有修订出处时仍可查看初始记忆，且支持直接编辑保存", async () => {
  let current = { version: 0, content: "我的初始记忆", ref: null as string | null, tokens: 6, limit: 3000, running: false };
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
  render(<MemoryPanel />);
  expect(await screen.findByText("我的初始记忆")).toBeVisible();
  expect(screen.queryByTitle("查看本次修订出处")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "编辑" }));
  fireEvent.change(screen.getByLabelText("长期记忆正文"), { target: { value: "用户修改后的记忆" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));

  const refButton = await screen.findByRole("button", { name: "D1" });
  expect(screen.getByText("用户修改后的记忆")).toBeVisible();
  fireEvent.click(refButton);
  expect(await screen.findByText("你 · 在设置中直接编辑")).toBeVisible();
});
