import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { useState } from "react";
import { DocumentPane } from "../src/features/document/DocumentPane";
import { docFromLocalFile, type WorkbenchDoc } from "../src/features/document/preview";
import { useWorkspaceView } from "../src/features/document/useWorkspaceView";
import { type DocumentCommand, type DocumentResult, workspaceFile } from "../src/features/document/workspace";

// jsdom has no editor layout. Exercise file state and delivery with the same edit events.
vi.mock("../src/nim/TextEditor", () => ({
  default: ({ initial, onChange }: {initial: string; onChange(text: string): void}) =>
    <textarea aria-label="编辑器" defaultValue={initial} onChange={event => onChange(event.currentTarget.value)}/>,
}));

function Panel({ initial }: { initial: WorkbenchDoc }) {
  const [file, setFile] = useState(initial);
  const view = useWorkspaceView(setFile, true, file.source === "workspace" ? file : undefined);
  return <DocumentPane tabs={[file]} activeKey={file.key} width={50} view={view.view} onLink={(_, next) => setFile(next)}
    onOpenDoc={setFile} onSelectTab={vi.fn()} onCloseTab={vi.fn()} onResize={vi.fn()} onClose={vi.fn()} onCite={vi.fn()}/>;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test("提交期间继续编辑，旧回执只推进已保存版本，失焦的草稿也不能被展示结果替换", async () => {
  let deliver!: (command: DocumentCommand) => Promise<DocumentResult>;
  vi.stubGlobal("workBrowser", { onDocument(listener: typeof deliver) { deliver = listener; return () => {}; } });
  const pending = Promise.withResolvers<Response>();
  const writes: RequestInit[] = [];
  vi.stubGlobal("fetch", async (_url: string, init: RequestInit) => {
    if (init.method !== "PUT") return new Response("initial", {headers: {ETag: '"v1"'}});
    writes.push(init);
    return writes.length === 1 ? pending.promise : new Response(null, {status: 412});
  });
  render(<Panel initial={workspaceFile("test.md")}/>);
  fireEvent.click(await screen.findByText("编辑"));
  const input = await screen.findByLabelText("编辑器");
  fireEvent.change(input, {target: {value: "第一稿"}});
  fireEvent.click(screen.getByText("保存"));
  fireEvent.change(input, {target: {value: "继续修改"}});
  fireEvent.click(screen.getByRole("button", {name:"预览"}));
  await act(async () => pending.resolve(new Response(null, {status: 204, headers: {ETag: '"v2"'}})));
  expect(await screen.findByText("继续修改", {selector: "p"})).toBeVisible();
  expect(screen.getByLabelText("未保存")).toBeVisible();
  await act(async () => {
    expect(await deliver({action:"present", path:"test.md", name:"test.md", version:'"v3"', snapshot:"a".repeat(64)}))
      .toMatchObject({delivery:"card"});
  });
  fireEvent.click(screen.getByText("保存"));
  expect(await screen.findByText("另存为副本")).toBeVisible();
  expect(writes.map(write => new Headers(write.headers).get("If-Match"))).toEqual(['"v1"', '"v2"']);
  expect(writes.map(write => new TextDecoder().decode(write.body as Uint8Array))).toEqual(["第一稿", "继续修改"]);
  expect(screen.getByText("继续修改", {selector: "p"})).toBeVisible();
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  fireEvent.click(screen.getByLabelText("关闭标签 test.md"));
  expect(confirm).toHaveBeenCalledOnce();
  expect(fireEvent(window, new Event("beforeunload", {cancelable:true}))).toBe(false);
});

test("HTML 表单输入后不自动替换，编辑和保存不重建运行实例，显式运行才加载新内容", async () => {
  let deliver!: (command: DocumentCommand) => Promise<DocumentResult>;
  vi.stubGlobal("workBrowser", { onDocument(listener: typeof deliver) { deliver = listener; return () => {}; } });
  vi.stubGlobal("fetch", async (_url: string, init: RequestInit) => init.method === "PUT" ?
    new Response(null, {status:204, headers:{ETag:'"v2"'}}) : new Response("<input>", {headers:{ETag:'"v1"'}}));
  render(<Panel initial={workspaceFile("demo.html")}/>);
  const original = await screen.findByTitle<HTMLIFrameElement>("预览 demo.html");
  fireEvent(window, new MessageEvent("message", {source: original.contentWindow, data:{type:"nim-edited"}}));
  await act(async () => {
    expect(await deliver({action:"present", path:"demo.html", name:"demo.html", version:'"v2"'}))
      .toMatchObject({delivery:"card"});
  });
  fireEvent.click(screen.getByText("编辑"));
  fireEvent.change(await screen.findByLabelText("编辑器"), {target:{value:"<p>新版</p>"}});
  fireEvent.click(screen.getByText("保存"));
  await screen.findByText("运行新版");
  fireEvent.click(screen.getByRole("button",{name:"预览"}));
  expect(screen.getByTitle("预览 demo.html")).toBe(original);
  expect(original.getAttribute("srcdoc")).toContain("<input>");
  fireEvent.click(screen.getByText("运行新版"));
  const updated = screen.getByTitle("预览 demo.html");
  expect(updated).not.toBe(original);
  expect(updated.getAttribute("srcdoc")).toContain("<p>新版</p>");
});

test("外部文件只在编辑时创建工作副本，写入用副本路径和版本", async () => {
  const file = new File(["original"], "local.txt");
  const request = vi.fn(async (url: string, _options: RequestInit) => url === "/api/workbench/import" ?
    Response.json({name:"local.txt", path:"工作副本/id/local.txt", size:8}, {headers:{ETag:'"copy"'}}) :
    new Response(null, {status:204, headers:{ETag:'"saved"'}}));
  vi.stubGlobal("fetch", request);
  render(<Panel initial={docFromLocalFile(file)}/>);
  const start = await screen.findByText("编辑副本");
  expect(request).not.toHaveBeenCalled();
  fireEvent.click(start);
  fireEvent.change(await screen.findByLabelText("编辑器"), {target:{value:"changed"}});
  fireEvent.click(screen.getByText("保存"));
  await screen.findByText("已保存");
  expect((request.mock.calls[0][1].body as FormData).get("file")).toBe(file);
  expect(request.mock.calls[1][0]).toBe("/api/workbench/file?" + new URLSearchParams({path:"工作副本/id/local.txt"}));
  expect(new Headers(request.mock.calls[1][1].headers).get("If-Match")).toBe('"copy"');
  expect(await file.text()).toBe("original");
});

test("同一版本的历史快照不能编辑，打开当前文件后保存只写工作区", async () => {
  const snapshot = "a".repeat(64);
  const calls: string[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    calls.push((init.method || "GET") + " " + url.split("?")[0]);
    return new Response("版本一", {headers: {ETag: '"v1"'}});
  });
  render(<Panel initial={workspaceFile("task.md", {version: '"v1"', snapshot})}/>);
  await screen.findByText("版本一");
  expect(screen.queryByText("编辑")).toBeNull();
  fireEvent.click(screen.getByText("打开当前文件"));
  fireEvent.click(await screen.findByText("编辑"));
  fireEvent.change(await screen.findByLabelText("编辑器"), {target:{value:"版本二"}});
  fireEvent.click(screen.getByText("保存"));
  await screen.findByText("已保存");
  expect(calls).toEqual(["GET /api/workbench/result", "GET /api/workbench/file", "PUT /api/workbench/file"]);
});
