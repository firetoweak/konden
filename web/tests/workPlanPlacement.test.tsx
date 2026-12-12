import { MantineProvider } from "@mantine/core";
import { configureStore } from "@reduxjs/toolkit";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { Provider } from "react-redux";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import type { ConversationView, WorkPlan } from "../src/api/contracts";
import type { ExternalTask } from "../src/api/externalContracts";
import { kondenApi } from "../src/api/kondenApi";
import { Conversation } from "../src/features/conversation/Conversation";
import runtimeReducer, { connected } from "../src/realtime/runtimeSlice";
import type { ComponentProps } from "react";
import type { ConversationTimeline } from "../src/features/conversation/ConversationTimeline";

vi.mock("../src/features/conversation/MarkdownMessage", () => ({
  MarkdownMessage: ({ content }: { content: string }) => <span>{content}</span>,
}));
vi.mock("../src/features/conversation/Composer", () => ({ Composer: () => <textarea aria-label="主线消息" /> }));
vi.mock("../src/features/conversation/ConversationTimeline", () => ({
  ConversationTimeline: ({ turns, renderTurn }: ComponentProps<typeof ConversationTimeline>) => (
    <>{turns.map((turn) => <div key={turn.key}>{renderTurn(turn)}</div>)}</>
  ),
}));

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it("子任务入口与审批冒泡钻入外部独立页，各页仅一个输入框并可返回", async () => {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("visualViewport", { addEventListener() {}, removeEventListener() {} });
  Object.defineProperty(document, "fonts", { configurable: true, value: new EventTarget() });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  const NativeRequest = Request;
  vi.stubGlobal("Request", class extends NativeRequest {
    constructor(input: RequestInfo | URL, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  });
  const task: ExternalTask = { task: "coding", agent: "Codex", directory: "C:/work/demo", brief: "检查项目", round: 1,
    status: "running", reply: "正在读取文件", stop_reason: null, files: ["result.txt"], message: null,
    can_continue: true, instructions: [], session_id: "session/sub-start", session_revision: 4,
    requests: [{ request: "approval", operation: { title: "写入文件" }, reason: null, status: "user",
      options: [{ optionId: "yes", kind: "allow_once", name: "Yes" }] }],
  };
  const parent: ConversationView = {
    session_id: "session", workspace_id: null, external_tasks: [task], revision: 1, items: [],
    compact_count: 0, compact_phase: null, waiting_until: null, context_input_tokens: null,
    work_plan: null, work_plan_updates: [], agent_name: "测试 Bot", deleted: false,
    session: { status: "waiting", waiting_for: ["external_fact"], should_wake: false, has_open_subtasks: true,
      control_approvals: [], control_message: null, last_error: null },
  };
  const child = { ...parent, session_id: task.session_id!, external_tasks: [{ ...task, session_id: undefined, session_revision: undefined }],
    work_plan: { objective: "核对项目", steps: [{ text: "检查", status: "in_progress" as const }], note: null } };
  const requests: { path: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (request: Request) => {
    const path = new URL(request.url).pathname;
    if (path.endsWith("/subtasks")) return Response.json([{ command_id: "start", child_session_id: task.session_id, task: "核对项目", status: "running" }]);
    if (path.endsWith("/subtasks/start")) return Response.json({ session_id: task.session_id, task: "核对项目", activity: "idle", result: null, closing: false, conversation: child });
    if (/external-(tasks|requests)/.test(path)) {
      requests.push({ path, body: await request.json() });
      task.round += 1;
      task.session_revision += 1;
      task.reply = "新轮次已接纳";
      return Response.json({ ok: true, code: "OK", data: {} });
    }
    return Response.json(parent);
  }));
  const store = configureStore({ reducer: { runtime: runtimeReducer, [kondenApi.reducerPath]: kondenApi.reducer },
    middleware: (getDefaultMiddleware) => getDefaultMiddleware().concat(kondenApi.middleware) });
  store.dispatch(connected("browser"));
  render(<Provider store={store}><MantineProvider env="test"><MemoryRouter initialEntries={["/sessions/session"]}>
    <Routes><Route path="/sessions/:sessionId" element={<Conversation />} /></Routes>
  </MemoryRouter></MantineProvider></Provider>);
  fireEvent.click(await screen.findByRole("button", { name: /等待审批 · Codex.*打开右侧/ }));
  const subtask = await screen.findByRole("region", { name: "子任务", exact: true });
  expect(within(subtask).getAllByRole("textbox")).toHaveLength(1);
  expect(await within(subtask).findByText("等待审批 · Codex")).toBeInTheDocument();
  expect(within(subtask).getByRole("button", { name: "当前计划" })).toHaveAttribute("aria-expanded", "false");
  expect(screen.getAllByText("Codex · demo")).toHaveLength(1);
  fireEvent.click(within(subtask).getByRole("button", { name: "查看独立页 →" }));
  const external = await screen.findByRole("region", { name: "外部任务", exact: true });
  expect(within(external).getAllByRole("textbox")).toHaveLength(1);
  expect(within(external).queryByRole("button", { name: "当前计划" })).toBeNull();
  expect(within(external).getByText("result.txt")).toBeInTheDocument();
  fireEvent.change(within(external).getByRole("textbox"), { target: { value: "继续核对" } });
  await act(async () => { fireEvent.click(within(external).getByRole("button", { name: "补充指令", exact: true })); });
  expect(requests).toContainEqual({ path: "/api/sessions/session/subtasks/start/external-tasks/coding/instruct", body: { connection_id: "browser", text: "继续核对" } });
  expect(await within(external).findByText("新轮次已接纳")).toBeInTheDocument();
  fireEvent.click(within(external).getByRole("button", { name: "← 返回子任务" }));
  expect(await screen.findByRole("region", { name: "子任务", exact: true })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "去任务页看现场 →" }));
  expect(await screen.findByRole("region", { name: "外部任务", exact: true })).toBeInTheDocument();
  expect(screen.getAllByRole("textbox")).toHaveLength(2);
  cleanup(); store.dispatch(kondenApi.util.resetApiState());
});

it("主线不再呈现历史或当前工作计划", async () => {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  const NativeRequest = Request;
  vi.stubGlobal("Request", class extends NativeRequest {
    constructor(input: RequestInfo | URL, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  });
  const completed: WorkPlan = {
    objective: "第一项任务", steps: [{ text: "验证结果", status: "completed" }], note: null,
  };
  const active: WorkPlan = {
    objective: "第二项任务", steps: [{ text: "调查原因", status: "in_progress" }], note: null,
  };
  const view: ConversationView = {
    session_id: "session", workspace_id: "workspace", external_tasks: [], revision: 5,
    compact_count: 0, compact_phase: null, waiting_until: null, context_input_tokens: null, work_plan: completed,
    work_plan_updates: [{ step_id: "plan-step", plan: completed }],
    deleted: false, agent_name: null,
    session: {
      status: "waiting", waiting_for: ["external_fact"],
 should_wake: false, has_open_subtasks: false,
      control_approvals: [], control_message: null, last_error: null,
    },
    items: [
      { kind: "user", message_id: "first", text: "第一轮请求", occurred_at: "2026-10-03T00:00:00Z", images: [], files: [] },
      { kind: "step", step_id: "plan-step", output_id: "plan-output", text: "更新计划", thinking: null,
        occurred_at: "2026-10-03T00:00:01Z",
        tools: [{ command_id: "plan-command", name: "update_plan", status: "succeeded", error: null, arguments: {} }] },
      { kind: "step", step_id: "reply-step", output_id: "reply-output", text: "第一轮完成回复", thinking: null,
        occurred_at: "2026-10-03T00:00:02Z", tools: [] },
    ],
  };
  vi.stubGlobal("fetch", vi.fn(async (request: Request) => Response.json(new URL(request.url).pathname.endsWith("/subtasks") ? [] : view)));
  const store = configureStore({
    reducer: { runtime: runtimeReducer, [kondenApi.reducerPath]: kondenApi.reducer },
    middleware: (getDefaultMiddleware) => getDefaultMiddleware().concat(kondenApi.middleware),
  });
  render(<Provider store={store}><MantineProvider>
    <MemoryRouter initialEntries={["/sessions/session"]}>
      <Routes><Route path="/sessions/:sessionId" element={<Conversation />} /></Routes>
    </MemoryRouter>
  </MantineProvider></Provider>);
  await screen.findByText("第一轮完成回复");
  expect(screen.queryByRole("button", { name: "已完成计划" })).toBeNull();
  expect(document.querySelector(".work-plan")).toBeNull();

  const next: ConversationView = {
    ...view, work_plan: active,
    work_plan_updates: [...view.work_plan_updates, { step_id: "next-plan-step", plan: active }],
    items: [...view.items,
      { kind: "user", message_id: "second", text: "第二轮请求", occurred_at: "2026-10-03T00:01:00Z", images: [], files: [] },
      { kind: "step", step_id: "next-plan-step", output_id: "next-output", text: "调查中", thinking: null,
        occurred_at: "2026-10-03T00:01:01Z", tools: [] },
    ],
  };
  await act(async () => { await store.dispatch(kondenApi.util.upsertQueryData("getConversation", "session", next)); });
  expect(screen.queryByRole("button", { name: "当前计划" })).toBeNull();
  expect(document.querySelector(".work-plan")).toBeNull();
  cleanup();
  store.dispatch(kondenApi.util.resetApiState());
});
