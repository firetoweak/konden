import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { AuthorizationsPanel } from "../src/AuthorizationsPanel";
import { Approvals } from "../src/Interactions";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("授权申请卡片支持编辑长期规则并分别提交仅本次、长期记住与拒绝", async () => {
  const posted: Array<{ url: string; body: Record<string, unknown> }> = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    posted.push({ url, body: JSON.parse(String(init?.body ?? "{}")) });
    return new Response(null, { status: 204 });
  }));

  render(<Approvals authorizations={[{
    owner: "main",
    request: "cmd-auth-1",
    scope: "GitHub · firetoweak/konden",
    action: "使用 --admin squash 合并 PR #461",
    standing_rule: "仅因 runner 容量不足失败时允许 --admin 合并。",
    reason: "main 分支保护拦住了普通合并。",
    update_id: "auth-old",
    previous_scope: "GitHub · firetoweak/konden",
    previous_rule: "旧规则正文",
  }]} />);

  expect(screen.getByText(/修订长期授权 · GitHub · firetoweak\/konden/)).toBeVisible();
  expect(screen.getByText(/旧规则正文/)).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: "仅本次允许" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "允许并记住长期授权" })).toBeEnabled());
  expect(posted.at(-1)).toEqual({
    url: "/api/authorizations/decision",
    body: { owner: "main", request: "cmd-auth-1", decision: "once" },
  });

  fireEvent.change(screen.getByLabelText(/记住为长期授权时的规则/), {
    target: { value: "用户改宽后的长期规则" },
  });
  fireEvent.click(screen.getByRole("button", { name: "允许并记住长期授权" }));
  await waitFor(() => expect(posted).toHaveLength(2));
  await waitFor(() => expect(screen.getByRole("button", { name: "拒绝" })).toBeEnabled());
  expect(posted.at(-1)).toEqual({
    url: "/api/authorizations/decision",
    body: {
      owner: "main",
      request: "cmd-auth-1",
      decision: "standing",
      scope: "GitHub · firetoweak/konden",
      rule: "用户改宽后的长期规则",
    },
  });

  fireEvent.click(screen.getByRole("button", { name: "拒绝" }));
  await waitFor(() => expect(posted).toHaveLength(3));
  expect(posted.at(-1)).toEqual({
    url: "/api/authorizations/decision",
    body: { owner: "main", request: "cmd-auth-1", decision: "denied" },
  });
});

test("长期授权设置页支持查看、编辑与一键撤销", async () => {
  let state = {
    active: [{
      id: "auth-123",
      scope: "GitHub · firetoweak/konden",
      rule: "仅因 runner 不足失败时允许 --admin 合并。",
      status: "active" as const,
      created_at: "2026-12-25T08:00:00Z",
      updated_at: "2026-12-25T08:00:00Z",
      revoked_at: null as string | null,
    }],
    revoked: [] as Array<{
      id: string; scope: string; rule: string; status: "revoked";
      created_at: string; updated_at: string; revoked_at: string;
    }>,
  };
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/authorizations/update") {
      const body = JSON.parse(String(init?.body));
      state = {
        ...state,
        active: state.active.map(item => item.id === body.id
          ? { ...item, scope: body.scope, rule: body.rule, updated_at: "2026-12-25T08:10:00Z" }
          : item),
      };
      return Response.json(state);
    }
    if (url === "/api/authorizations/revoke") {
      const body = JSON.parse(String(init?.body));
      const target = state.active.find(item => item.id === body.id)!;
      state = {
        active: state.active.filter(item => item.id !== body.id),
        revoked: [{ ...target, status: "revoked", revoked_at: "2026-12-25T08:20:00Z" }],
      };
      return Response.json(state);
    }
    return Response.json(state);
  }));

  render(<AuthorizationsPanel />);
  expect(await screen.findByText("GitHub · firetoweak/konden")).toBeVisible();
  expect(screen.getByText(/不拦截本机命令或文件操作/)).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: "编辑" }));
  fireEvent.change(screen.getByLabelText("长期授权规则"), { target: { value: "修订后的长期授权规则" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "保存" })).toBeNull());
  expect(screen.getByText("修订后的长期授权规则")).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: "撤销" }));
  expect(await screen.findByText(/暂无生效中的长期授权/)).toBeVisible();
  expect(screen.getByText(/已撤销（1）/)).toBeVisible();
});
