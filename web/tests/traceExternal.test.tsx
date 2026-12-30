import { MantineProvider } from "@mantine/core";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { AgentIndicators } from "../src/AgentActivity";
import { ReferenceContext } from "../src/features/document/ReferenceLink";
import { TraceChart } from "../src/features/trace/TraceChart";
import { TraceDetail } from "../src/features/trace/TraceDetail";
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

test("轨迹保留原始记录和行号，点击引用才打开文件", async () => {
  const raw = '核对 [路径](file:///E:/project/paths.py#L22-L54) 和 https://example.org/page#L2';
  vi.stubGlobal("fetch", async () => Response.json({
    archive:true, response:{content:raw,calls:[]}, triggers:[], decision:null,
  }));
  const entry: TraceEntry = { id:"model:7", kind:"model", sequence:7, at:100, start:100, end:101, title:"第 1 步" };
  const visit = vi.fn();
  render(<ReferenceContext.Provider value={{visit, result:null}}>
    <TraceDetail entry={entry} scope={{trail:""}} jump={vi.fn()} close={vi.fn()} />
  </ReferenceContext.Provider>);
  const link = await screen.findByRole("button",{name:/paths\.py/});
  expect(link.closest("pre")!.textContent).toContain(raw);
  expect(screen.getByRole("link")).toHaveAttribute("href","https://example.org/page#L2");
  expect(visit).not.toHaveBeenCalled();
  fireEvent.click(link);
  expect(visit).toHaveBeenCalledWith({path:"E:/project/paths.py",absolute:true,lines:{start:22,end:54}});
});

test("点击模型节点直接展示 detail 返回的 response，不再拉取整份请求 archive", async () => {
  const urls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    urls.push(url);
    return new Response(JSON.stringify({
      archive: true,
      response: {
        content: "已核对完毕",
        calls: [{ id: "c1", name: "rest", arguments: {} }],
        message_extensions: { reasoning_content: "轻量思考摘要" },
      },
      triggers: [],
      decision: null,
    }), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  const entry: TraceEntry = {
    id: "model:7", kind: "model", sequence: 7, at: 100, start: 100, end: 101, title: "第 1 步",
  };
  render(<TraceDetail entry={entry} scope={{ trail: "" }} jump={vi.fn()} close={vi.fn()} />);
  await waitFor(() => expect(screen.getByText("轻量思考摘要")).toBeInTheDocument());
  expect(screen.getByText(/已核对完毕/)).toBeInTheDocument();
  expect(urls).toHaveLength(1);
  expect(urls[0]).toContain("trace/detail?");
  expect(urls.some((url) => url.includes("trace/archive"))).toBe(false);
});
