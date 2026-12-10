import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { EventSubscription, EventSubscriptions } from "../src/api/contracts";
import { EventSubscriptionsPanel } from "../src/features/conversation/EventSubscriptionsPanel";

const state = vi.hoisted(() => {
  const data: EventSubscriptions = { subscriptions: [], recent_deliveries: [], sources: [] };
  return { data, create: vi.fn(), change: vi.fn(), reset: vi.fn(), refetch: vi.fn() };
});
vi.mock("../src/api/kondenApi", () => ({
  useGetEventSubscriptionsQuery: () => ({ currentData: state.data, refetch: state.refetch }),
  useCreateEventSubscriptionMutation: () => [state.create, { isLoading: false, reset: state.reset }],
  useSetEventSubscriptionStateMutation: () => [state.change, { isLoading: false, reset: state.reset }],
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
  state.create.mockReset(); state.change.mockReset();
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
  expect(state.create).toHaveBeenCalledWith({ sessionId: "bot", connectionId: "connection", sender: "@example.test", note: "关注报告" });
  fireEvent.click(screen.getByRole("button", { name: "暂停 关注通知" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("已暂停订阅"));
  expect(state.change).toHaveBeenLastCalledWith({ sessionId: "bot", connectionId: "connection", subscriptionId: "sub-one", action: "pause" });
  state.data = { ...state.data, subscriptions: [{ ...subscription, status: "paused_by_user" }] };
  view.rerender(app());
  expect(screen.getByText("你已暂停")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "恢复 关注通知" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("只接收恢复后的新邮件"));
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
