import { configureStore } from "@reduxjs/toolkit";
import { afterEach, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import { eventSubscriptionSchema, type EventSubscriptions } from "../src/api/contracts";
import { kondenApi } from "../src/api/kondenApi";

afterEach(() => { vi.unstubAllGlobals(); });

it("常规读取不触发来源检查，显式检查携带 refresh 并更新同一订阅缓存", async () => {
  const NativeRequest = Request;
  vi.stubGlobal("Request", class extends NativeRequest {
    constructor(input: RequestInfo | URL, init?: RequestInit) {
      super(typeof input === "string" ? new URL(input, "http://localhost") : input, init);
    }
  });
  const initial: EventSubscriptions = { subscriptions: [], recent_deliveries: [], sources: [
    { source: "mail", label: "邮箱 · Agently", ready: false, address: null, status: "unauthorized", message: "请重新授权。" },
    { source: "github", label: "GitHub", ready: false, address: null, status: "unauthorized", message: "请运行 gh auth login。" },
  ] };
  const reconnected: EventSubscriptions = { ...initial, sources: [initial.sources[0],
    { source: "github", label: "GitHub", ready: true, address: null, status: "ready", message: null },
    { source: "github", source_key: "github:owner/repo", label: "GitHub · owner/repo", ready: true,
      address: null, status: "ready", message: null },
  ] };
  const urls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (request: Request) => {
    urls.push(request.url);
    return Response.json(new URL(request.url).searchParams.has("refresh") ? reconnected : initial);
  }));
  const store = configureStore({
    reducer: { [kondenApi.reducerPath]: kondenApi.reducer },
    middleware: (getDefaultMiddleware) => getDefaultMiddleware().concat(kondenApi.middleware),
  });
  const query = store.dispatch(kondenApi.endpoints.getEventSubscriptions.initiate("bot"));
  try {
    expect(await query.unwrap()).toEqual(initial);
    expect(urls).toEqual(["http://localhost/api/sessions/bot/events"]);
    await store.dispatch(kondenApi.endpoints.refreshEventSources.initiate("bot")).unwrap();
    expect(urls).toEqual(["http://localhost/api/sessions/bot/events", "http://localhost/api/sessions/bot/events?refresh=true"]);
    await waitFor(() => expect(kondenApi.endpoints.getEventSubscriptions.select("bot")(store.getState()).data).toEqual(reconnected));
  } finally {
    query.unsubscribe();
    store.dispatch(kondenApi.util.resetApiState());
  }
});

it("订阅来源约束筛选字段，GitHub PR 不接收空值、零或字符串", () => {
  const github = {
    subscription_id: "sub", source: "github", source_key: "github:owner/repo", owner: "main",
    owner_session_id: "bot", created_by: "user", note: "", status: "active",
    effective_after: "2026-12-10T00:00:00Z", created_at: "2026-12-10T00:00:00Z", updated_at: "2026-12-10T00:00:00Z",
    filters: { repo: "owner/repo", pr: 12 },
  };
  expect(eventSubscriptionSchema.safeParse(github).success).toBe(true);
  expect(eventSubscriptionSchema.safeParse({ ...github, filters: { repo: "owner/repo" } }).success).toBe(true);
  for (const pr of [null, 0, "12"]) {
    expect(eventSubscriptionSchema.safeParse({ ...github, filters: { repo: "owner/repo", pr } }).success).toBe(false);
  }
  expect(eventSubscriptionSchema.safeParse({ ...github, filters: { sender: "@example.test" } }).success).toBe(false);
  expect(eventSubscriptionSchema.safeParse({ ...github, source: "mail" }).success).toBe(false);
});
