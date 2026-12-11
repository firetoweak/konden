import { MantineProvider } from "@mantine/core";
import { configureStore } from "@reduxjs/toolkit";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Provider } from "react-redux";
import { afterEach, expect, it, vi } from "vitest";
import type { ExternalTask } from "../src/api/externalContracts";
import { ExternalTaskPage } from "../src/features/conversation/ExternalTaskPage";
import runtimeReducer from "../src/realtime/runtimeSlice";

const { act } = vi.hoisted(() => ({ act: vi.fn(() => ({ unwrap: () => Promise.resolve({ ok: true }) })) }));
vi.mock("../src/api/kondenApi", () => ({ useActExternalMutation: () => [act, { isLoading: false }] }));
vi.mock("../src/features/conversation/MarkdownMessage", () => ({ MarkdownMessage: ({ content }: { content: string }) => <span>{content}</span> }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); act.mockClear(); });

function show(status: "bot" | "user") {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("visualViewport", { addEventListener() {}, removeEventListener() {} });
  Object.defineProperty(document, "fonts", { configurable: true, value: { addEventListener() {}, removeEventListener() {} } });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  const task: ExternalTask = { task: "delegation", agent: "Codex", directory: "C:\\work\\demo", brief: "核对文件", round: 1,
    status: "running", reply: "", stop_reason: null, files: [], message: null, can_continue: true, instructions: [],
    requests: [{ request: "bound-request", operation: { title: "写入 result.txt" }, status, reason: "请确认此文件",
      options: [{ optionId: "native-always", name: "Remember", kind: "allow_always" }, { optionId: "native-no", name: "No", kind: "reject_once" }] }],
  };
  const store = configureStore({ reducer: { runtime: runtimeReducer } });
  render(<Provider store={store}><MantineProvider><ExternalTaskPage task={task} sessionId="bot" connectionId="browser" disabled={false} /></MantineProvider></Provider>);
}

it("只有交给用户的请求显示记住授权选项，点击绑定原请求", async () => {
  show("user");
  expect(screen.getByText("Codex · demo")).toHaveAttribute("title", "C:\\work\\demo");
  fireEvent.click(screen.getByText("派单要求与目录"));
  expect(screen.getByText("C:\\work\\demo")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "总是允许", exact: true }));
  await waitFor(() => expect(act).toHaveBeenCalledWith({ connectionId: "browser", sessionId: "bot",
    action: "decide", request: "bound-request", option: "native-always" }));
});

it("Bot 判断期间不显示用户代批按钮", () => {
  show("bot");
  expect(screen.getByText("Bot 正在判断这项请求。")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "总是允许", exact: true })).toBeNull();
});
