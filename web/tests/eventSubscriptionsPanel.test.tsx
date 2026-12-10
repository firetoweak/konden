import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { EventSubscription, EventSubscriptions } from "../src/api/contracts";
import { EventSubscriptionsPanel } from "../src/features/conversation/EventSubscriptionsPanel";

const state = vi.hoisted(() => {
  const data: EventSubscriptions = { subscriptions: [], recent_deliveries: [], sources: [] };
  return { data, create: vi.fn(), change: vi.fn(), refresh: vi.fn(), reset: vi.fn(), refetch: vi.fn() };
});
vi.mock("../src/api/kondenApi", () => ({
  useGetEventSubscriptionsQuery: () => ({ currentData: state.data, refetch: state.refetch }),
  useCreateEventSubscriptionMutation: () => [state.create, { isLoading: false, reset: state.reset }],
  useSetEventSubscriptionStateMutation: () => [state.change, { isLoading: false, reset: state.reset }],
  useRefreshEventSourcesMutation: () => [state.refresh, { isLoading: false, reset: state.reset }],
}));
const subscription: EventSubscription = {
  subscription_id: "sub-one", source: "mail", source_key: "mail:agently", owner: "main",
  owner_session_id: "bot", created_by: "user", filters: {}, note: "关注通知", status: "active",
  effective_after: "2026-12-10T00:00:00Z", created_at: "2026-12-10T00:00:00Z", updated_at: "2026-12-10T00:00:00Z",
};
beforeEach(() => {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  state.data = {
    subscriptions: [subscription], recent_deliveries: [], sources: [{
      source: "mail", label: "邮箱 · Agently", ready: true, address: "current@example.test", status: "ready", message: null,
    }],
  };
  state.create.mockReset(); state.change.mockReset(); state.refresh.mockReset(); state.refetch.mockReset();
  state.create.mockReturnValue({ unwrap: () => Promise.resolve(subscription) });
  state.change.mockReturnValue({ unwrap: () => Promise.resolve(subscription) });
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
function app() {
  return <MantineProvider env="test"><EventSubscriptionsPanel sessionId="bot" connectionId="connection" active /></MantineProvider>;
}

it("显示环境邮箱，创建订阅并暂停和恢复，人知道恢复不补旧信", async () => {
  const view = render(app());
  expect(screen.getByText("已授权邮箱：current@example.test")).toBeVisible();
  fireEvent.change(screen.getByRole("textbox", { name: "发件人筛选" }), { target: { value: "@example.test" } });
  fireEvent.change(screen.getByRole("textbox", { name: "关注说明" }), { target: { value: "关注报告" } });
  fireEvent.click(screen.getByRole("button", { name: "添加订阅" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("已添加订阅"));
  expect(state.create).toHaveBeenCalledWith({ sessionId: "bot", connectionId: "connection", source: "mail", sender: "@example.test", note: "关注报告" });
  fireEvent.click(screen.getByRole("button", { name: "暂停 关注通知" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("已暂停订阅"));
  expect(state.change).toHaveBeenLastCalledWith({ sessionId: "bot", connectionId: "connection", subscriptionId: "sub-one", action: "pause" });
  state.data = { ...state.data, subscriptions: [{ ...subscription, status: "paused_by_user" }] };
  view.rerender(app());
  expect(screen.getByText("你已暂停")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "恢复 关注通知" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("只接收恢复后的新变化"));
  expect(state.change).toHaveBeenLastCalledWith({ sessionId: "bot", connectionId: "connection", subscriptionId: "sub-one", action: "resume" });
  fireEvent.click(screen.getByRole("button", { name: "取消 关注通知" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("已取消订阅"));
  expect(state.change).toHaveBeenLastCalledWith({ sessionId: "bot", connectionId: "connection", subscriptionId: "sub-one", action: "cancel" });
});

it("邮箱未授权时说明本机操作并阻止添加，不影响已保存订阅的控制", () => {
  state.data = { ...state.data, sources: [{
    source: "mail", label: "邮箱 · Agently", ready: false, address: null, status: "unauthorized",
    message: "请在本机运行 agently-cli auth login 完成授权。",
  }] };
  render(app());
  expect(screen.getByRole("alert")).toHaveTextContent("agently-cli auth login");
  expect(screen.getByRole("button", { name: "添加订阅" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "暂停 关注通知" })).toBeEnabled();
});

it("GitHub 与邮箱独立就绪，只提交所选来源的字段并保留 GitHub 筛选", async () => {
  state.data = { ...state.data, sources: [
    { source: "mail", label: "邮箱 · Agently", ready: false, address: null, status: "unauthorized", message: "请运行 agently-cli auth login。" },
    { source: "github", label: "GitHub", ready: true, address: null, status: "ready", message: null },
  ] };
  render(app());
  fireEvent.change(screen.getByRole("combobox", { name: "来源" }), { target: { value: "github" } });
  expect(screen.getByText("GitHub 已就绪")).toBeVisible();
  expect(screen.queryByText(/agently-cli auth login/)).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "发件人筛选" })).not.toBeInTheDocument();
  fireEvent.change(screen.getByRole("textbox", { name: "仓库" }), { target: { value: "owner/repo" } });
  fireEvent.change(screen.getByRole("textbox", { name: "PR 编号" }), { target: { value: "12" } });
  fireEvent.click(screen.getByRole("combobox", { name: "事件类型" }));
  fireEvent.click(screen.getByRole("option", { name: "CI 完成" }));
  fireEvent.change(screen.getByRole("textbox", { name: "关注说明" }), { target: { value: "关注 CI" } });
  expect(screen.getByRole("button", { name: "添加订阅" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "添加订阅" }));
  await waitFor(() => expect(state.create).toHaveBeenCalledWith({
    sessionId: "bot", connectionId: "connection", source: "github", repo: "owner/repo", pr: 12,
    kinds: ["checks_finished"], note: "关注 CI",
  }));
});

it("GitHub 授权引导、仓库阻断和来源重新检查各自可见", () => {
  state.data = { ...state.data, sources: [
    ...state.data.sources,
    { source: "github", label: "GitHub", ready: false, address: null, status: "unauthorized", message: "请在本机运行 gh auth login。" },
    { source: "github", source_key: "github:owner/repo", label: "GitHub · owner/repo", ready: false, address: null,
      status: "error", message: "当前账号无法访问 owner/repo。" },
  ] };
  render(app());
  fireEvent.change(screen.getByRole("combobox", { name: "来源" }), { target: { value: "github" } });
  expect(screen.getByRole("alert")).toHaveTextContent("gh auth login");
  fireEvent.change(screen.getByRole("textbox", { name: "仓库" }), { target: { value: "owner/repo" } });
  expect(screen.getByRole("alert")).toHaveTextContent("当前账号无法访问 owner/repo。");
  expect(screen.getByRole("button", { name: "添加订阅" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "重新检查来源" }));
  expect(state.refresh).toHaveBeenCalledOnce();
  expect(state.refresh).toHaveBeenCalledWith("bot");
  expect(state.refetch).not.toHaveBeenCalled();
});

it("显示 GitHub 订阅自身筛选、创建者、错误及送达摘要", () => {
  state.data = { ...state.data, subscriptions: [{
    ...subscription, source: "github", source_key: "github:owner/repo", owner: "child-1", created_by: "bot",
    filters: { repo: "owner/repo", pr: 23, kinds: ["checks_finished", "merged"], author: "owner" },
    last_error: "仓库暂不可访问。",
  }], recent_deliveries: [{
    delivery_id: "delivery-one", source: "github", source_key: "github:owner/repo", event_kind: "checks_finished",
    summary: "owner/repo PR #23 的检查全部通过。", delivered_at: "2026-12-10T00:00:00Z",
  }] };
  render(app());
  expect(screen.getByText("owner/repo · PR #23 · CI 完成、PR 合并 · 作者 owner")).toBeVisible();
  expect(screen.getByText("创建者：子任务 child-1")).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("仓库暂不可访问。");
  fireEvent.click(screen.getByText("最近收到（1）"));
  expect(screen.getByText("owner/repo PR #23 的检查全部通过。")).toBeVisible();
  expect(screen.getByText(/· GitHub$/)).toBeVisible();
});
