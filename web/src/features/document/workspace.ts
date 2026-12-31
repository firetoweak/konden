import { checkLocation, parseAnchor, type PreviewLocation } from "../../nim/location";
import { docFromWorkspaceFile, type WorkbenchDoc, type WorkspaceResult } from "./preview";

export type WorkspaceTarget = PreviewLocation & { path: string; version: string; workingCopy?: true; snapshot?: string; task?: string };
export type DocumentPosition = WorkspaceTarget & { name: string; title?: string };
type Delivery = { delivery?: "opened" | "current" | "deferred" | "card" };
export type FileAction = PreviewLocation & {
  text?: string;
  mode?: "reload" | "run" | "select" | "preview" | "source" | "online" | "offline" | "edit" | "save" | "saveCopy" | "finish" | "download";
  lines?: { start: number; end: number };
};
export type PanelCommand = { action: "panel" } & (
  | { operation?: undefined; tab?: string; url?: string; path?: string; attachment?: string; foreground?: boolean }
  | { operation: "realtime"; enabled?: boolean }
  | { operation: "close"; tab: string | string[] }
  | { operation: "panel"; visible?: boolean; width?: number; move?: {tab: string; position: number} }
  | { operation: "files"; chooseLocal?: boolean; directory?: string; query?: string; foreground?: boolean }
  | ({ operation: "view"; tab: string } & FileAction)
);
export type PanelState = {
  active?: string; target?: string; visible?: boolean; width?: number; launcher?: boolean;
  tabs: {tab: string; kind: "html" | "web" | "document"; title: string; draft?: string; opener?: string; path?: string}[];
};
export type DocumentCommand =
  | PanelCommand
  | { action: "inspect" }
  | ({ action: "open" | "prepare"; path: string; version?: string; task?: string; snapshot?: string } & PreviewLocation)
  | ({ action: "present"; replaces?: string; locate?: boolean } & DocumentPosition & WorkspaceResult);
export type DocumentResult = (DocumentPosition & Delivery) | { error: string };
export type WorkspaceFile = Extract<WorkbenchDoc, { source: "workspace" }>;

export function workspaceFile(path: string, target?: Pick<WorkspaceTarget, "snapshot" | "version" | "task">): WorkspaceFile {
  const file = docFromWorkspaceFile({ path, name: path.split("/").at(-1)!, size: null });
  if (target && (target.snapshot || isHtml(path))) {
    file.result = { version: target.version, task: target.task, snapshot: isHtml(path) ? undefined : target.snapshot };
  }
  return file;
}

export function isWorkspacePath(value: unknown): value is string {
  return typeof value === "string" && value === value.trim() && !/[:\\\x00-\x1f]/.test(value) &&
    value.split("/").every(part => !!part && part !== "." && part !== "..");
}

// A saved quote and a result link are user-provided text. They can only open a
// location on click, never execute a command or supply an arbitrary fetch URL.
export function parseTarget(value: unknown): WorkspaceTarget | undefined {
  if (!value || typeof value !== "object") return;
  const { path, version, snapshot, task, page, pages, zoom, offset, rect, anchor } = value as WorkspaceTarget;
  if (!isWorkspacePath(path) || typeof version !== "string" || !version) return;
  if (snapshot !== undefined && (typeof snapshot !== "string" || !/^[0-9a-f]{64}$/.test(snapshot))) return;
  if (task !== undefined && ((!snapshot && !isHtml(path)) || typeof task !== "string" || !/^command_[0-9a-f]{32}$/.test(task))) return;
  if (pages !== undefined && (!Number.isSafeInteger(pages) || pages < 1)) return;
  const element = parseAnchor(anchor);
  if (anchor !== undefined && (!element || !isHtml(path))) return;
  try {
    checkLocation({ page, zoom, offset, rect }, pages ?? Number.MAX_SAFE_INTEGER);
  } catch {
    return;
  }
  return {
    path, version, page, pages, zoom, offset,
    ...(snapshot && !isHtml(path) && { snapshot }), ...(task && { task }),
    ...(element && { anchor: element }),
    ...(rect && { rect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height } }),
  };
}

export function targetFromLink(href: string): WorkspaceTarget | undefined {
  if (!href.startsWith("#workspace?")) return;
  const params = new URLSearchParams(href.slice("#workspace?".length));
  const number = (key: string) => params.has(key) ? Number(params.get(key)) : undefined;
  const box = params.get("rect")?.split(",").map(Number);
  if (box && box.length !== 4) return;
  let anchor: unknown;
  if (params.has("anchor")) {
    try { anchor = JSON.parse(params.get("anchor")!); }
    catch { return; }
  }
  return parseTarget({
    snapshot: params.get("snapshot") ?? undefined, task: params.get("task") ?? undefined,
    path: params.get("path"), version: params.get("version"), page: number("page"), anchor,
    zoom: params.get("zoom") === "fit" ? null : number("zoom"), offset: number("offset"),
    rect: box && { x: box[0], y: box[1], width: box[2], height: box[3] },
  });
}

export function isHtml(path: string) {
  return /\.html?$/i.test(path);
}

export function isHtmlCard(target: WorkspaceTarget) {
  return isHtml(target.path) && !target.page && !target.anchor && !target.rect;
}

// History excerpts can end in the middle of a percent-encoded path. Only use
// the label for display. Opening a result still requires a complete target.
export function workspaceLabel(text: string) {
  return /^\[([^\]\r\n]+)\]\(#workspace\?path=[^)\s]*\)?$/.exec(text.trim())?.[1];
}

export async function saveResult(path: string, version: string, task?: string): Promise<WorkspaceResult> {
  const query = new URLSearchParams({ path, ...(task && { task }) });
  const response = await fetch("/api/workbench/result?" + query, {
    method: "POST", headers: { "X-Konden": "1", "If-Match": version },
  });
  if (!response.ok) {
    const detail = response.headers.get("content-type")?.includes("application/json") && (await response.json()).detail;
    throw new Error(typeof detail === "string" ? detail : "未能保存此版结果，请重新核对文件。");
  }
  return response.json();
}

export function isLocalWorkbench(): boolean {
  return window.location.protocol === "http:" &&
    ["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname);
}

export async function openWorkspaceFolder(path = ""): Promise<void> {
  const suffix = path ? "?" + new URLSearchParams({ path }) : "";
  const response = await fetch("/api/workbench/open-folder" + suffix, {
    method: "POST",
    headers: { "X-Konden": "1" },
  });
  if (!response.ok) {
    const detail = response.headers.get("content-type")?.includes("application/json")
      && (await response.json().catch(() => null))?.detail;
    throw new Error(typeof detail === "string" ? detail : "无法打开系统文件管理器。");
  }
}

export function docEndpoint(doc: WorkbenchDoc): string | null {
  if (doc.source === "attachment") return "/api/attachments/" + encodeURIComponent(doc.attachmentId);
  if (doc.source === "workspace" && doc.result?.snapshot) {
    const { snapshot, version, task } = doc.result;
    return "/api/workbench/result?" + new URLSearchParams({ path: doc.path, snapshot, version, ...(task && { task }) });
  }
  if (doc.source === "workspace") return "/api/workbench/file?" + new URLSearchParams({ path: doc.path });
  return null;
}

export async function fileVersion(doc: WorkspaceFile, signal?: AbortSignal) {
  const response = await fetch(docEndpoint(doc)!, {
    method: "HEAD", headers: { "X-Konden": "1" }, cache: "no-store", signal,
  });
  if (!response.ok) throw new Error(response.status === 404 ? "工作区已找不到这个文件。" : "无法检查文件更新。");
  return response.headers.get("ETag");
}

// Called only when the reader confirms a citation. Opening or inspecting a
// local tab never copies it into the assistant's working directory.
export async function importCopy(doc: Extract<WorkbenchDoc, { source: "attachment" | "local" }>) {
  const body = new FormData();
  if (doc.source === "local") body.append("file", doc.file);
  else body.append("attachment_id", doc.attachmentId);
  const response = await fetch("/api/workbench/import", { method: "POST", headers: { "X-Konden": "1" }, body });
  if (!response.ok) {
    const detail = response.headers.get("content-type")?.includes("application/json") && (await response.json()).detail;
    throw new Error(typeof detail === "string" ? detail : "创建工作副本失败，请重试。");
  }
  const file = docFromWorkspaceFile(await response.json());
  return { file: { ...file, key: doc.key, workingCopy: true as const }, version: response.headers.get("ETag")! };
}
