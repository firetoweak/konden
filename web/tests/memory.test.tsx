import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { MemoryPanel } from "../src/MemoryPanel";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("没有修订出处时仍可查看初始记忆", async () => {
  vi.stubGlobal("fetch", async () => Response.json({
    content: "我的初始记忆", ref: null, tokens: 6, limit: 3000, time: null, enabled: false, running: false,
  }));
  render(<MemoryPanel/>);
  expect(await screen.findByText("我的初始记忆")).toBeVisible();
  expect(screen.queryByTitle("查看本次修订出处")).toBeNull();
});
