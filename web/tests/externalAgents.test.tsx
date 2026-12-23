import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Settings } from "../src/Settings";

window.matchMedia = media => Object.assign(new EventTarget(), {
  media, matches: false, onchange: null, addListener() {}, removeListener() {},
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const dummyModels = {
  data: null,
  refresh: vi.fn(),
  update: vi.fn(),
} as never;

test("外部助手页签支持切换默认助手、停用与连接测试", async () => {
  let state = {
    config_path: "E:/state/external_agents.json",
    managed_by_file: true,
    default: "codex" as string | null,
    agents: [
      { id: "codex", name: "Codex", command: ["node", "codex"], mode: "workspace-write", enabled: true, installed: true, is_default: true, missing_reason: null },
      { id: "antigravity", name: "Antigravity", command: ["agy", "acp", "--process-per-session"], mode: "accept-edits", enabled: true, installed: true, is_default: false, missing_reason: null },
    ],
    discovered: [],
    config_error: null,
  };
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/capabilities") {
      return Response.json({ toolsets: [], skills: [], clis: [] });
    }
    if (url === "/api/external/agents" && init?.method === "POST") {
      const body = JSON.parse(String(init.body));
      if (body.action === "default") {
        state = {
          ...state,
          default: body.identity,
          agents: state.agents.map(a => ({ ...a, is_default: a.id === body.identity })),
        };
      }
      return Response.json(state);
    }
    if (url === "/api/external/agents/antigravity/check" && init?.method === "POST") {
      return Response.json({ ok: true, message: "已连接 Antigravity ACP Server，权限预设（accept-edits）可用。" });
    }
    return Response.json(state);
  });
  vi.stubGlobal("fetch", fetchMock);

  render(
    <MantineProvider>
      <Settings
        speechContextKey="k"
        page="abilities"
        select={vi.fn()}
        close={vi.fn()}
        models={dummyModels}
        managed={false}
      >{null}</Settings>
    </MantineProvider>,
  );

  fireEvent.click(await screen.findByRole("button", { name: /外部助手/ }));
  const agyTitle = await screen.findByText("Antigravity");
  const agyRow = agyTitle.closest(".setting-row") as HTMLElement;
  expect(agyRow).toBeTruthy();

  fireEvent.click(within(agyRow).getByRole("button", { name: "设为默认" }));
  await waitFor(() => expect(within(agyRow).getByRole("button", { name: "取消默认" })).toBeVisible());

  fireEvent.click(within(agyRow).getByRole("button", { name: "测试连接" }));
  expect(await within(agyRow).findByText(/已连接 Antigravity ACP Server/)).toBeVisible();
});

test("本机未安装任何外部助手时清晰提示未检测到", async () => {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (url === "/api/capabilities") {
      return Response.json({ toolsets: [], skills: [], clis: [] });
    }
    return Response.json({
      config_path: "E:/state/external_agents.json",
      managed_by_file: false,
      default: null,
      agents: [],
      discovered: [],
      config_error: null,
    });
  }));
  render(
    <MantineProvider>
      <Settings
        speechContextKey="k"
        page="abilities"
        select={vi.fn()}
        close={vi.fn()}
        models={dummyModels}
        managed={false}
      >{null}</Settings>
    </MantineProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: /外部助手/ }));
  expect(await screen.findByText(/本机未检测到已安装的外部助手/)).toBeVisible();
});
