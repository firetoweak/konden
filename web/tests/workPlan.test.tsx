import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import type { WorkPlan } from "../src/api/contracts";
import { WorkPlanPanel } from "../src/features/conversation/WorkPlanPanel";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const plan: WorkPlan = {
  objective: "修复附件上传",
  steps: [
    { text: "定位原因", status: "completed" },
    { text: "修改逻辑", status: "in_progress" },
    { text: "验证重试", status: "pending" },
  ],
  note: "还需要验证重试",
};

it("子任务计划默认仅显示目标与计数，展开查看步骤与停止提示", async () => {
  vi.stubGlobal("matchMedia", () => ({
    matches: false, addEventListener() {}, removeEventListener() {},
  }));
  const { rerender } = render(<MantineProvider env="test"><WorkPlanPanel plan={null} /></MantineProvider>);
  expect(screen.queryByRole("button", { name: "当前计划" })).not.toBeInTheDocument();
  rerender(<MantineProvider env="test"><WorkPlanPanel plan={plan} /></MantineProvider>);
  const toggle = screen.getByRole("button", { name: "当前计划" });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(screen.getByLabelText("已完成 1/3 项")).toHaveTextContent("1/3");
  expect(screen.queryByText("还需要验证重试")).not.toBeInTheDocument();
  expect(screen.queryByText("定位原因")).not.toBeInTheDocument();
  fireEvent.click(toggle);
  expect(screen.getByText("定位原因")).toBeInTheDocument();
  expect(screen.getByText("验证重试")).toBeInTheDocument();
  rerender(<MantineProvider env="test"><WorkPlanPanel plan={plan} stopped /></MantineProvider>);
  expect(screen.getByText("执行已停止")).toBeInTheDocument();
  expect(await screen.findByRole("img", { name: "进行中" })).toBeInTheDocument();
  rerender(<MantineProvider env="test"><WorkPlanPanel plan={null} /></MantineProvider>);
  expect(screen.queryByRole("button", { name: "当前计划" })).not.toBeInTheDocument();
});
