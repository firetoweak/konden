import { useCallback, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState, type Ref } from "react";
import { flushSync } from "react-dom";
import { useTextDraft, type TextContent } from "./useTextDraft";
import { createClientId } from "../conversation/clientId";
import {
  checkLocation, highlight, regionLocator, reveal, waitPreview,
  type PreviewHandle, type PreviewLocation, type SourceRange,
} from "../../nim/location";
import { classifyAttachment, MAX_TEXT_PREVIEW_BYTES, type PreviewKind, type WorkbenchDoc } from "./preview";
import {
  docEndpoint, fileVersion, importCopy, isHtml, workspaceFile, type DocumentPosition, type WorkspaceFile, type WorkspaceTarget,
} from "./workspace";

export type OpenFile = Exclude<WorkbenchDoc, { source: "browser" }>;
type Display = { idle?: () => boolean; locate?: boolean };
export type FileHandle = {
  locateLines(lines?: SourceRange): void;
  read(): DocumentPosition;
  busy(): boolean;
  seek(target: PreviewLocation & { version?: string }): Promise<DocumentPosition>;
  show(target: WorkspaceTarget, options?: Display): Promise<boolean>;
};
export type CitationSource = () => Promise<WorkspaceTarget>;
export type FileLink = (original: OpenFile, file: WorkspaceFile) => void;

type Content =
  | { status: "loading" }
  | TextContent
  | { status: "blob"; blob: Blob }
  | { status: "binary"; reason?: string }
  | { status: "error"; message: string };
type Loaded = Content & { version?: string; renderKey?: string };

async function load(doc: OpenFile, kind: PreviewKind, signal: AbortSignal): Promise<Loaded> {
  if (kind === "binary") return { status: "binary" };
  const text = kind === "markdown" || kind === "html" || kind === "code";
  const large = { status: "binary", reason: "文件超过 2 MB，请下载或在本地编辑器中查看。" } as const;
  if (text && doc.source !== "workspace" && (doc.size ?? 0) > MAX_TEXT_PREVIEW_BYTES) return large;

  let blob: Blob;
  let version: string | undefined;
  if (doc.source === "local") {
    blob = doc.file;
  } else {
    const response = await fetch(docEndpoint(doc)!, { headers: { "X-Konden": "1" }, signal, cache: "no-store" });
    if (doc.source === "workspace" && doc.result?.snapshot && response.status === 404) {
      throw new Error("找不到此版结果，请核对文件、版本和原任务。");
    }
    if (!response.ok) throw new Error(response.status === 404 ? "找不到对应文件。" : "文档读取失败，请稍后重试。");
    if (doc.source === "workspace") {
      version = response.headers.get("ETag") ?? undefined;
      if (doc.result && version !== doc.result.version) throw new Error("文件已更新，请重新打开当前文件。");
    }
    if (text && Number(response.headers.get("Content-Length")) > MAX_TEXT_PREVIEW_BYTES) return large;
    blob = await response.blob();
  }
  if (text) {
    if (blob.size > MAX_TEXT_PREVIEW_BYTES) return large;
    const bytes = new Uint8Array(await blob.arrayBuffer());
    const bom = bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf;
    const decoder = new TextDecoder("utf-8", { fatal: true });
    try {
      if (!bytes.includes(0)) return { status: "text", text: decoder.decode(bytes), bom, version, renderKey: version };
    } catch (error) {
      if (!(error instanceof TypeError)) throw error;
    }
    return { status: "binary", reason: "仅支持打开 UTF-8 文本，请下载原件查看。" };
  }
  const type = kind === "pdf" ? "application/pdf" : doc.mime;
  return { status: "blob", blob: type ? blob.slice(0, blob.size, type) : blob, version, renderKey: version };
}

// Images and flowing text use a single surface, with the same page-relative
// coordinates as the PDF and Office viewers. Exclude the image's margins.
function surface(host: HTMLElement) {
  const bounds = host.getBoundingClientRect();
  const image = host.querySelector(".doc-image-wrap img")?.getBoundingClientRect();
  const sheet = image
    ? { page: 1, x: image.left - bounds.left, y: image.top - bounds.top, width: image.width, height: image.height }
    : { page: 1, x: -host.scrollLeft, y: -host.scrollTop, width: host.scrollWidth, height: host.scrollHeight };
  const offset = Math.min(1, Math.max(0, -sheet.y / (sheet.height || 1)));
  return { sheets: [sheet], location: { page: 1, pages: 1, offset } };
}

function plainPreview(host: HTMLElement): PreviewHandle {
  return {
    element: host,
    read: () => surface(host).location,
    async seek(target) {
      checkLocation(target, 1);
      const image = host.querySelector<HTMLImageElement>(".doc-image-wrap img");
      if (image) await image.decode();
      await document.fonts.ready;
      reveal(host, surface(host).sheets[0], target, 0);
      highlight(host, surface(host), { ...target, page: 1 });
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      return surface(host).location;
    },
  };
}

function message(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

export function useFileView(
  doc: OpenFile, kind: PreviewKind, framed: boolean,
  locateLines: FileHandle["locateLines"], ref?: Ref<FileHandle>, link?: FileLink,
) {
  const body = useRef<HTMLDivElement>(null);
  const frame = useRef<PreviewHandle | null>(null);
  const controller = useCallback((handle: PreviewHandle | null) => { frame.current = handle; }, []);
  const [content, setContent] = useState<Loaded>({ status: "loading" });
  const [notice, setNotice] = useState("");
  const current = useRef(content);
  useLayoutEffect(() => { current.current = content; }, [content]);

  // Read once. File saves during external work never advance the displayed version.
  useEffect(() => {
    const request = new AbortController();
    load(doc, kind, request.signal).then(
      result => { if (!request.signal.aborted) setContent(result); },
      error => { if (!request.signal.aborted) setContent({ status: "error", message: message(error) }); },
    );
    return () => request.abort();
  }, [doc.key]);

  const editor = useTextDraft(doc, content.status === "text" ? content : undefined, (file, next) => {
    link?.(doc, file);
    if (kind === "html" && content.status === "text") {
      const running = content.running ?? content.text;
      next.running = next.text !== running ? running : undefined;
    }
    setContent(next);
  }, setNotice);
  const stale = () => current.current.status === "text" && current.current.running !== undefined;
  const protectedView = () => editor.protectedView.current || stale();
  const usesFrame = useRef(framed);
  useLayoutEffect(() => { usesFrame.current = framed; }, [framed]);
  const preview = () => usesFrame.current ? frame.current : plainPreview(body.current!);
  function position(location: PreviewLocation): DocumentPosition {
    if (doc.source !== "workspace") throw new Error("该文件仅在本地预览。用户引用后才能查看工作副本。");
    const version = current.current.version;
    if (!version) throw new Error("文档尚未就绪，暂时无法定位。");
    const title = frame.current?.htmlTitle?.();
    return { path: doc.path, name: doc.name, version, ...doc.result, ...(title && { title }), ...location };
  }
  async function ready() {
    const element = body.current!;
    await waitPreview(element, () => {
      const state = current.current;
      if (state.status === "error") throw new Error(state.message);
      if (state.status === "binary") throw new Error(state.reason ?? "此格式暂不支持预览。");
      const failure = element.querySelector(".doc-empty[role=alert]");
      if (failure) throw new Error(failure.textContent!);
      return state.status !== "loading" && !!preview();
    });
    return preview()!;
  }

  function busy() {
    if (protectedView() || frame.current?.hasInput?.()) return false; // A draft needs a card, not a delayed replacement.
    const host = body.current?.closest(".nim-document");
    if (!host || host.closest("[hidden]")) return true;
    // Reading, scrolling and chat input do not block a revision.
    return host.hasAttribute("data-commenting") ||
      !!frame.current?.busy?.() || !!host.querySelector("input:focus, textarea:focus") ||
      !!host.querySelector("form, [role=dialog], .nim-pdf-box") ||
      !!host.parentElement?.querySelector(".nim-address input:focus, .nim-address[aria-busy=true]");
  }
  // A late result cannot displace a selection, a different tab or a newer result.
  async function show(target: WorkspaceTarget, { idle, locate }: Display = {}) {
    if (doc.source !== "workspace" || (!target.snapshot && !isHtml(target.path)) || !link) return false;
    if (protectedView()) {
      if (!idle) throw new Error("请先退出编辑并更新预览，再打开其他版本。");
      return false;
    }
    const replacing = doc.path !== target.path;
    if (replacing && !idle) return false;
    if (kind === "html" && current.current.status === "loading") await ready();
    const { version, snapshot, task } = target;
    const allowed = () => !protectedView() && !!body.current && !body.current.closest("[hidden]") &&
      (!idle || (idle() && !frame.current?.hasInput?.() && !busy()));
    if (!replacing && snapshot && doc.result?.snapshot === snapshot) {
      if (doc.result.version !== version || doc.result.task !== task) throw new Error("结果引用不匹配。");
      if (locate) {
        const handle = await ready();
        if (!allowed()) return false;
        await handle.seek(target);
      }
      return true;
    }
    if (!allowed()) return false;
    const before = current.current;
    const openCurrent = kind === "html" && locate && !idle;
    const latest = openCurrent ? await fileVersion(doc) : version;
    if (!latest || !allowed() || before !== current.current) return false;
    // The tab owns its key. An exported revision may have a new name and path.
    const file = replacing ? { ...workspaceFile(target.path, target), key: doc.key } : { ...doc, result: latest === version ? { version, snapshot, task }
      : doc.result?.version === latest ? doc.result : undefined };
    // A second location in the same revision should not restart scripts, reset
    // a PDF's current page or discard form state. Still validate the new link.
    let updated = before;
    const nextKind = replacing ? classifyAttachment(file.name).kind : kind;
    if (!replacing && before.version === latest) {
      if (!openCurrent && await fileVersion(file) !== latest) throw new Error("结果版本不匹配。");
    } else {
      updated = await load(file, nextKind, new AbortController().signal);
      if (updated.version !== latest) throw new Error("文件已更新，请刷新预览。");
    }
    if (before !== current.current || !allowed()) return false;
    const reading = !locate && nextKind === kind && updated !== before ? preview()?.read() : undefined;
    flushSync(() => {
      link(doc, file);
      locateLines();
      if (updated !== before) setContent(updated);
      setNotice("");
    });
    if (locate || reading || replacing) {
      const handle = await ready();
      if (!allowed() || current.current !== updated) return false;
      if (locate && latest !== version && target.rect && !target.anchor) {
        throw new Error("页面已更新，无法确认原选区。请在最新页面上重新框选。");
      }
      if (locate) await handle.seek(target);
      else if (reading) {
        const pages = handle.read().pages;
        await handle.seek({ ...reading, page: pages && reading.page ? Math.min(reading.page, pages) : reading.page });
      }
    }
    return true;
  }

  const seek: FileHandle["seek"] = async target => {
    if (protectedView()) throw new Error("请先退出编辑并更新预览，再定位到引用。");
    locateLines();
    const handle = await ready();
    if (kind === "html" && target.version && target.version !== current.current.version && target.rect && !target.anchor) {
      throw new Error("页面已更新，无法确认原选区。请在最新页面上重新框选。");
    }
    const location = await handle.seek(target);
    return position(location);
  };
  useImperativeHandle(ref, () => ({
    locateLines(lines) {
      setNotice("");
      locateLines(lines);
    },
    busy,
    read: () => {
      if (protectedView()) throw new Error("文档正在编辑或预览尚未更新，请按路径查看已保存的文件。");
      return position(preview()?.read() ?? {});
    },
    show,
    seek,
  }));

  async function reload(signal: AbortSignal, discardConflict = false) {
    const before = current.current;
    const source = doc.source === "workspace" ? { ...doc, result: undefined } : doc;
    const updated = await load(source, kind, signal);
    if (signal.aborted || before !== current.current) return false;
    if (!discardConflict && editor.protectedView.current) throw new Error("请先退出编辑，再刷新文件。");
    if (frame.current?.busy?.()) throw new Error("请先完成或取消当前选区，再刷新预览。");
    if (updated.status === "binary") throw new Error(updated.reason ?? "无法预览这个文件。");
    if (discardConflict && !editor.finish()) return;
    if (source.source === "workspace" && doc.source === "workspace" && doc.result && (doc.result.snapshot || updated.version !== doc.result.version)) {
      link?.(doc, source);
    }
    // Even unchanged HTML needs a fresh frame to restart scripts and form state.
    locateLines();
    setContent({ ...updated, renderKey: createClientId() });
    setNotice("");
    return true;
  }

  function runSaved() {
    if (content.status !== "text" || kind !== "html" || editor.dirty || editor.pending) return;
    setContent({ ...content, running: undefined, renderKey: createClientId() });
    setNotice("");
  }

  function citation(location?: PreviewLocation): CitationSource {
    const where = location ?? preview()?.read() ?? {};
    return async () => {
      let file: WorkspaceFile;
      let version: string | null;
      if (doc.source !== "workspace") {
        const imported = await importCopy(doc);
        file = imported.file;
        version = imported.version;
        setContent(old => ({ ...old, version: imported.version }));
      } else {
        file = doc;
        version = content.version ?? await fileVersion(doc);
      }
      if (!version) throw new Error("文件版本不可用，请重新打开文档。");
      if (file !== doc) link?.(doc, file);
      return { path: file.path, version, workingCopy: file.workingCopy, ...file.result, ...where };
    };
  }
  return {
    body, content, controller, citation, notice, setNotice, reload, runSaved, editor, seek,
    locateRegion: () => regionLocator(surface(body.current!), body.current!),
  };
}
