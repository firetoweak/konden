import { MantineProvider } from "@mantine/core";
import { configureStore } from "@reduxjs/toolkit";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { Provider } from "react-redux";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { SubtaskObservation } from "../src/api/contracts";
import { SubtaskPanel } from "../src/features/conversation/SubtaskPanel";
import { ContentPage } from "../src/features/conversation/ContentPage";
import { SubtaskCallCard } from "../src/features/conversation/SubtaskCallCard";
import runtimeReducer, { bindOwner, outputFinal, connected, previewDelta, previewStarted, sessionActivity, thinkingDelta, thinkingStarted, toolProgress, viewing } from "../src/realtime/runtimeSlice";

const query = vi.hoisted(() => ({
  data: undefined as SubtaskObservation | undefined,
  read: vi.fn(),
  send: vi.fn(() => ({ unwrap: () => Promise.resolve() })),
  summaryStatus: undefined as "running" | "closed" | undefined,
}));
vi.mock("../src/api/kondenApi", () => ({
  useSendSubtaskInputMutation: () => [query.send, { isLoading: false }],
  useObserveSubtaskQuery: (args: unknown) => { query.read(args); return { currentData: query.data, isError: false }; },
  useGetSubtasksQuery: () => ({ currentData: query.summaryStatus === undefined ? [] : [{
    command_id: "start_subtask", child_session_id: "child", task: "调查工具", status: query.summaryStatus,
  }] }),
}));
vi.mock("../src/features/conversation/MarkdownMessage", () => ({
  MarkdownMessage: ({ content }: { content: string }) => <div>{content}</div>,
}));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
beforeEach(() => {
  query.summaryStatus = undefined;
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("visualViewport", { addEventListener() {}, removeEventListener() {} });
  Object.defineProperty(document, "fonts", { configurable: true, value: { addEventListener() {}, removeEventListener() {} } });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
});

it("子窗口可以直接发送消息，结束后保留历史且禁止输入，不改变父 owner", async () => {
  const store = configureStore({ reducer: { runtime: runtimeReducer } });
  store.dispatch(connected("connection"));
  store.dispatch(bindOwner("parent"));
  store.dispatch(viewing("parent"));
  query.data = {
    session_id: "child", task: "调查工具", activity: "running", result: null, closing: false,
    conversation: {
      session_id: "child", workspace_id: "workspace", external_tasks: [], revision: 1, items: [{
        kind: "step", step_id: "step", output_id: "old", text: "已提交过程", thinking: "历史思考",
        tools: [{ command_id: "cmd", name: "read_file", status: "queued", error: null, arguments: { path: "a.py" } }],
        occurred_at: "2026-10-03T00:00:00Z",
      }, {
        kind: "step", step_id: "message-user", output_id: "message-user", text: "用户窗口答复", thinking: null,
        recipient: "user", tools: [], files: [], occurred_at: "2026-10-03T00:00:01Z",
      }, {
        kind: "private_message", message_id: "message-main", text: "主线进度汇报",
        direction: "sent", peer: "主线", peer_session_id: "parent", thread_id: "subtask-main:child", reply_to: null, occurred_at: "2026-10-03T00:00:02Z",
      }],
      deleted: false, agent_name: null,
      session: { status: "waiting", waiting_for: ["external_fact"],
 should_wake: false, has_open_subtasks: false,
        control_approvals: [], control_message: null, last_error: null },
      compact_count: 0, compact_phase: null, context_input_tokens: null, waiting_until: null,
      work_plan: null, work_plan_updates: [],
    },
  };
  store.dispatch(sessionActivity({ sessionId: "child", activity: "running" }));
  store.dispatch(toolProgress({ sessionId: "child", commandId: "cmd", name: "read_file", status: "running" }));
  store.dispatch(previewStarted({ sessionId: "child", outputId: "live" }));
  store.dispatch(previewDelta({ sessionId: "child", outputId: "live", text: "正在输出" }));
  store.dispatch(thinkingStarted({ sessionId: "child", outputId: "live" }));
  store.dispatch(thinkingDelta({ sessionId: "child", outputId: "live", text: "实时思考" }));
  store.dispatch(outputFinal({ sessionId: "child", outputId: "message-user", text: "用户窗口答复" }));
  const onClose = vi.fn();
  const show = (commandId: string) => <Provider store={store}><MantineProvider env="test">
    <ContentPage title="子任务" onClose={onClose}>
      <SubtaskPanel parentSessionId="parent" commandId={commandId} onOpenExternal={() => {}} />
    </ContentPage>
  </MantineProvider></Provider>;
  const view = render(show("start_subtask"));
  expect(query.read).toHaveBeenLastCalledWith({ parentSessionId: "parent", commandId: "start_subtask" });
  expect(screen.getByRole("button", { name: /1.*已提交过程/ })).toBeInTheDocument();
  expect(screen.getByRole("article", { name: "子任务的回复" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "已发消息给 主线，查看私聊" })).toBeInTheDocument();
  expect(screen.getAllByText("用户窗口答复")).toHaveLength(1);
  expect(screen.queryByRole("button", { name: /用户窗口答复|主线进度汇报/ })).toBeNull();
  expect(screen.getAllByText(/执行过程/)).toHaveLength(2);
  fireEvent.click(screen.getAllByText(/执行过程/).at(-1)!);
  expect(screen.getByRole("button", { name: /1.*正在输出/ })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /1.*正在输出/ }));
  expect(screen.queryByText("实时思考")).not.toBeInTheDocument();
  fireEvent.click((await screen.findAllByRole("button", { name: "思考" })).at(-1)!);
  expect(screen.getByText("实时思考")).toBeInTheDocument();
  expect(screen.queryByLabelText("从这一步之后重开")).toBeNull();
  fireEvent.change(screen.getByRole("textbox", { name: "给子任务发送消息" }), { target: { value: "先核对边界" } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "发送消息" })); });
  expect(query.send).toHaveBeenCalledWith(expect.objectContaining({
    parentSessionId: "parent", commandId: "start_subtask", connectionId: "connection", text: "先核对边界",
  }));
  expect(screen.queryByRole("button", { name: "允许" })).toBeNull();
  act(() => {
    store.dispatch(sessionActivity({ sessionId: "child", activity: "idle" }));
    query.data = { ...query.data!, activity: "idle" };
    query.summaryStatus = "running";
  });
  view.rerender(show("start_subtask"));
  const header = within(screen.getByRole("button", { name: "展开任务" }).parentElement!);
  expect(header.getByText("运行中")).toBeInTheDocument();
  expect(header.queryByText("等待中")).not.toBeInTheDocument();
  act(() => {
    store.dispatch(sessionActivity({ sessionId: "child", activity: "idle" }));
    query.data = { ...query.data!, activity: "idle", result: {
      failure: null, reason: "已验收",
    }};
    query.summaryStatus = "closed";
  });
  view.rerender(show("start_subtask"));
  expect(screen.getByText("协作已结束")).toBeInTheDocument();
  expect(screen.getByText("结束原因：已验收")).toBeInTheDocument();
  expect(screen.queryByRole("textbox")).toBeNull();
  query.data = { ...query.data!, session_id: "other-child", task: "另一个任务", conversation: null, result: null };
  view.rerender(show("other-start_subtask"));
  expect(screen.getByText("另一个任务")).toBeInTheDocument();
  expect(screen.queryByText("正在输出")).toBeNull();
  fireEvent.click(screen.getByLabelText("关闭内容页"));
  expect(onClose).toHaveBeenCalledOnce();
  expect(store.getState().runtime.ownerSessionId).toBe("parent");
  expect(store.getState().runtime.viewingSessionId).toBe("parent");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("派出回执提供观察入口，使用已提交的 Command 身份", () => {
  const onObserve = vi.fn();
  render(<MantineProvider env="test"><SubtaskCallCard tool={{
    commandId: "start_subtask", name: "start_subtask", status: "succeeded", error: null, arguments: { task: "调查工具" },
  }} onObserve={onObserve} /></MantineProvider>);
  expect(screen.getByText("已派出")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "查看过程" }));
  expect(onObserve).toHaveBeenCalledWith("start_subtask");
});

it("子任务输入默认折叠可展开，长任务不挤掉过程区", () => {
  const store = configureStore({ reducer: { runtime: runtimeReducer } });
  store.dispatch(connected("connection"));
  query.data = {
    session_id: "child", task: "第一行\n第二行\n第三行\n第四行\n第五行", activity: "running", result: null, closing: false,
    conversation: {
      session_id: "child", workspace_id: "workspace", external_tasks: [], revision: 1, items: [{
        kind: "step", step_id: "step", output_id: "old", text: "已提交过程", thinking: "历史思考",
        tools: [{ command_id: "cmd", name: "read_file", status: "queued", error: null, arguments: { path: "a.py" } }],
        occurred_at: "2026-10-03T00:00:00Z",
      }],
      deleted: false, agent_name: null,
      session: { status: "waiting", waiting_for: ["external_fact"],
 should_wake: false, has_open_subtasks: false,
        control_approvals: [], control_message: null, last_error: null },
      compact_count: 0, compact_phase: null, context_input_tokens: null, waiting_until: null,
      work_plan: null, work_plan_updates: [],
    },
  };
  render(<Provider store={store}><MantineProvider env="test">
    <ContentPage title="子任务" onClose={() => {}}>
      <SubtaskPanel parentSessionId="parent" commandId="start_subtask" onOpenExternal={() => {}} />
    </ContentPage>
  </MantineProvider></Provider>);
  expect(screen.getByRole("button", { name: /1.*已提交过程/ })).toBeInTheDocument();
  const expand = screen.getByRole("button", { name: "展开任务" });
  expect(expand).toHaveAttribute("aria-expanded", "false");
  expect(document.querySelector(".subtask-task-scroll")).toBeNull();
  fireEvent.click(expand);
  expect(screen.getByRole("button", { name: "收起任务" })).toHaveAttribute("aria-expanded", "true");
  expect(document.querySelector(".subtask-task-scroll")?.textContent).toContain("第五行");
  fireEvent.click(screen.getByRole("button", { name: "收起任务" }));
  expect(screen.getByRole("button", { name: "展开任务" })).toHaveAttribute("aria-expanded", "false");
});
