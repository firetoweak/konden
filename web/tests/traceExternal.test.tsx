import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { AgentIndicators } from "../src/AgentActivity";
import { TraceChart } from "../src/features/trace/TraceChart";
import type { TraceEntry } from "../src/features/trace/data";
import { buildAxis } from "../src/features/trace/traceAxis";

window.matchMedia = media => Object.assign(new EventTarget(), {
  media, matches: false, onchange: null, addListener() {}, removeListener() {},
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("点击子任务泳道上的外部助手节点高亮对应调用且显示专属标记", () => {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  const entries: TraceEntry[] = [
    { id: "tool:5:0", kind: "tool", sequence: 5, at: 10, start: 10, end: 12, title: "delegate_external", command: 0, status: "passed", preview: "跑一遍测试" },
    { id: "subtask:5:0", kind: "subtask", sequence: 5, at: 10, start: 10, title: "Antigravity", target: "tool:5:0", preview: "跑一遍测试" },
    { id: "subtask:6:0", kind: "subtask", sequence: 6, at: 15, start: 15, title: "分身", branch: "7", preview: "独立研究" },
  ];
  const axis = buildAxis(entries, null);
  const onSelect = vi.fn();
  render(
    <TraceChart
      axis={axis}
      window={null}
      setWindow={vi.fn()}
      range={null}
      setRange={vi.fn()}
      selected="tool:5:0"
      onSelect={onSelect}
      tool=""
      status="all"
    />,
  );
  const externalNode = screen.getByRole("button", { name: /Antigravity · 跑一遍测试/ });
  expect(externalNode).toHaveTextContent("↗");
  expect(externalNode).toHaveAttribute("aria-pressed", "true");
  const forkNode = screen.getByRole("button", { name: /分身 · 独立研究/ });
  expect(forkNode).toHaveTextContent("↳");
  fireEvent.click(externalNode);
  expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({ id: "subtask:5:0", target: "tool:5:0" }));
});

test("顶部活动指示器为 Antigravity 渲染专属图标", () => {
  const { container } = render(
    <MantineProvider>
      <AgentIndicators
        offline={false}
        items={[{
          id: "main:task1:1",
          agent: "antigravity",
          name: "Antigravity",
          task: "执行任务",
          progress: "正在回复",
          state: "running",
          started: "2026-12-24T02:00:00Z",
          updated: "2026-12-24T02:00:05Z",
        }]}
      />
    </MantineProvider>,
  );
  expect(container.querySelector("svg.antigravity-icon")).not.toBeNull();
});
