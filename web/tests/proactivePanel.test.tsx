import { MantineProvider } from "@mantine/core";
import { configureStore } from "@reduxjs/toolkit";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Provider } from "react-redux";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ProactiveRecords } from "../src/api/contracts";
import { ProactivePanel } from "../src/features/conversation/ProactivePanel";
import runtimeReducer, { connected } from "../src/realtime/runtimeSlice";

const state = vi.hoisted(() => {
  const data: ProactiveRecords = {
    role: { path: "/role.md", version: "a", content: "原职责" },
    agenda: { path: "/agenda.md", version: "a", content: "原议程" }, notes_directory: "/notes",
  };
  return { data, save: vi.fn(), reset: vi.fn() };
});
vi.mock("../src/api/kondenApi", () => ({
  useGetProactiveRecordsQuery: () => ({ currentData: state.data }),
  useSaveProactiveRecordMutation: () => [state.save, { isLoading: false, reset: state.reset }],
}));
beforeEach(() => {
  Object.defineProperty(document, "fonts", { configurable: true, value: new EventTarget() });
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  state.data = {
    role: { path: "/role.md", version: "a", content: "原职责" },
    agenda: { path: "/agenda.md", version: "a", content: "原议程" }, notes_directory: "/notes",
  };
  state.save.mockReset();
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); Reflect.deleteProperty(document, "fonts"); });
function app() {
  const store = configureStore({ reducer: { runtime: runtimeReducer } });
  store.dispatch(connected("connection"));
  return <Provider store={store}><MantineProvider env="test"><ProactivePanel sessionId="bot" active /></MantineProvider></Provider>;
}

it("刷新不丢草稿，核对新职责后才能保存，保存不被旧查询正文回退", async () => {
  const view = render(app());
  fireEvent.change(screen.getByRole("textbox", { name: "职责正文" }), { target: { value: "人的纠正" } });
  state.data = { ...state.data, role: { ...state.data.role, version: "b", content: "子任务修改" } };
  view.rerender(app());
  expect(screen.getByRole("textbox", { name: "职责正文" })).toHaveValue("人的纠正");
  expect(screen.getByRole("button", { name: "保存职责" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "已核对，继续编辑" }));
  state.save.mockReturnValue({ unwrap: () => Promise.resolve({ path: "/role.md", version: "c", content: "人的纠正" }) });
  fireEvent.click(screen.getByRole("button", { name: "保存职责" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("已保存并通知"));
  expect(state.save).toHaveBeenCalledWith(expect.objectContaining({ sessionId: "bot", record: "role", version: "b", content: "人的纠正" }));
  expect(screen.getByRole("textbox", { name: "职责正文" })).toHaveValue("人的纠正");
  expect(screen.getByRole("button", { name: "保存职责" })).toBeDisabled();
});

it("职责与议程切换保留各自草稿", () => {
  render(app());
  fireEvent.change(screen.getByRole("textbox", { name: "职责正文" }), { target: { value: "职责草稿" } });
  fireEvent.click(screen.getByRole("tab", { name: "议程" }));
  fireEvent.change(screen.getByRole("textbox", { name: "议程正文" }), { target: { value: "议程草稿" } });
  fireEvent.click(screen.getByRole("tab", { name: "职责" }));
  expect(screen.getByRole("textbox", { name: "职责正文" })).toHaveValue("职责草稿");
  fireEvent.click(screen.getByRole("tab", { name: "议程" }));
  expect(screen.getByRole("textbox", { name: "议程正文" })).toHaveValue("议程草稿");
});
