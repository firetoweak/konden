import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useClickOutside } from "@mantine/hooks";
import {
  IconArrowLeft,
  IconCode,
  IconDownload,
  IconEye,
  IconFile,
  IconFolder,
  IconPlus,
  IconQuote,
  IconSearch,
  IconUpload,
  IconWorld,
  IconX,
} from "@tabler/icons-react";
import type { Attachment } from "../../Attachments";
import { MarkdownMessage } from "../conversation/MarkdownMessage";
import {
  classifyAttachment,
  docFromAttachment,
  docFromLocalFile,
  docFromWorkspaceFile,
  formatFileSize,
  MAX_TEXT_PREVIEW_BYTES,
  parseQuickUrl,
  type WorkbenchDoc,
} from "./preview";
import "./documentPane.css";

const HighlightedCode = lazy(() => import("../conversation/HighlightedCode"));

type LoadState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "text"; text: string }
  | { status: "blob"; url: string }
  | { status: "binary"; reason?: string }
  | { status: "error"; message: string };

type WorkspaceEntry = {
  name: string;
  path: string;
  is_dir: boolean;
  size: number | null;
};

type WorkspaceListing = {
  root_name: string;
  path: string;
  parent: string | null;
  entries: WorkspaceEntry[];
  truncated?: boolean;
};

type SelectionPopup = { x: number; y: number; text: string };

function selectedTextIn(container: HTMLElement): string {
  const selection = window.getSelection();
  if (
    !selection ||
    selection.isCollapsed ||
    !container.contains(selection.anchorNode) ||
    !container.contains(selection.focusNode)
  ) {
    return "";
  }
  return selection.toString().trim();
}

function CitationAction({
  popup,
  onCite,
  onClose,
}: {
  popup: SelectionPopup;
  onCite: () => void;
  onClose: () => void;
}) {
  const ref = useClickOutside<HTMLDivElement>(onClose, ["pointerdown"]);
  useEffect(() => {
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      onClose();
    };
    window.addEventListener("scroll", onClose, true);
    window.addEventListener("resize", onClose);
    window.addEventListener("keydown", escape, true);
    return () => {
      window.removeEventListener("scroll", onClose, true);
      window.removeEventListener("resize", onClose);
      window.removeEventListener("keydown", escape, true);
    };
  }, [onClose]);

  return createPortal(
    <div
      ref={ref}
      role="group"
      aria-label="文档选区操作"
      className="doc-cite-actions"
      style={{
        left: Math.max(72, Math.min(window.innerWidth - 72, popup.x)),
        top: popup.y < 56 ? popup.y + 20 : popup.y - 46,
      }}
      onMouseDown={(event) => event.preventDefault()}
    >
      <button type="button" onClick={onCite}>
        <IconQuote size={16} />
        <span>引用并批注</span>
      </button>
    </div>,
    document.body,
  );
}

function SourceLines({ text, language }: { text: string; language: string }) {
  const lines = useMemo(() => text.split(/\r?\n/), [text]);
  return (
    <div className="doc-code-wrap">
      <div className="doc-line-numbers" aria-hidden="true">
        {lines.map((_, index) => (
          <span key={index}>{index + 1}</span>
        ))}
      </div>
      <pre className="doc-code-content">
        <Suspense fallback={<code>{text}</code>}>
          <HighlightedCode text={text} language={language} />
        </Suspense>
      </pre>
    </div>
  );
}

function docEndpoint(doc: WorkbenchDoc): string | null {
  if (doc.source === "attachment") {
    return "/api/attachments/" + encodeURIComponent(doc.attachmentId);
  }
  if (doc.source === "workspace") {
    return "/api/workbench/file?" + new URLSearchParams({ path: doc.path });
  }
  return null;
}

export function DocumentPane({
  tabs,
  activeKey,
  conversationFiles = [],
  width,
  onSelectTab,
  onOpenDoc,
  onCloseTab,
  onResize,
  onClose,
  onCite,
}: {
  tabs: WorkbenchDoc[];
  activeKey: string;
  conversationFiles?: Attachment[];
  width: number;
  onSelectTab: (key: string) => void;
  onOpenDoc: (doc: WorkbenchDoc) => void;
  onCloseTab: (key: string) => void;
  onResize: (width: number) => void;
  onClose: () => void;
  onCite: (fileName: string, excerpt: string) => void;
}) {
  const activeDoc = useMemo(
    () => (activeKey === "launcher" ? null : tabs.find((item) => item.key === activeKey) ?? null),
    [tabs, activeKey],
  );
  const spec = useMemo(
    () => (activeDoc ? classifyAttachment(activeDoc.name, activeDoc.mime, activeDoc.image) : null),
    [activeDoc],
  );

  const [state, setState] = useState<LoadState>({ status: activeDoc ? "loading" : "idle" });
  const [viewMode, setViewMode] = useState<"rendered" | "source">("rendered");
  const [selectionPopup, setSelectionPopup] = useState<SelectionPopup | null>(null);
  const [dragging, setDragging] = useState(false);
  const [fileDragging, setFileDragging] = useState(false);
  const dragDepth = useRef(0);
  const bodyRef = useRef<HTMLDivElement>(null);
  const localPicker = useRef<HTMLInputElement>(null);

  // Launcher state (only Files & Browser)
  const [launcherMode, setLauncherMode] = useState<"files" | "browser">("files");
  const [query, setQuery] = useState("");
  const [wsPath, setWsPath] = useState("");
  const [wsListing, setWsListing] = useState<WorkspaceListing | null>(null);
  const [wsError, setWsError] = useState("");
  const [browserUrl, setBrowserUrl] = useState("");
  const [browserBusy, setBrowserBusy] = useState(false);
  const [browserNotice, setBrowserNotice] = useState("");
  const [browserError, setBrowserError] = useState("");

  useEffect(() => {
    setViewMode("rendered");
    setSelectionPopup(null);
  }, [activeDoc?.key]);

  // Load workspace directory when Launcher is open in Files mode
  useEffect(() => {
    if (activeDoc !== null || launcherMode !== "files") return;
    const controller = new AbortController();
    setWsError("");
    const suffix = wsPath ? "?" + new URLSearchParams({ path: wsPath }) : "";
    fetch("/api/workbench/files" + suffix, {
      headers: { "X-Konden": "1" },
      signal: controller.signal,
    })
      .then(async (response) => {
        if (!response.ok) {
          const data = await response.json().catch(() => null);
          throw new Error(data?.detail || "无法读取工作区文件列表");
        }
        return response.json() as Promise<WorkspaceListing>;
      })
      .then((listing) => {
        if (!controller.signal.aborted) setWsListing(listing);
      })
      .catch((error) => {
        if (!controller.signal.aborted) {
          setWsListing(null);
          setWsError(error instanceof Error ? error.message : "无法读取工作区文件列表");
        }
      });
    return () => controller.abort();
  }, [activeDoc, launcherMode, wsPath]);

  // Load active document content (attachment / workspace / local dragged File)
  useEffect(() => {
    if (!activeDoc || !spec) {
      setState({ status: "idle" });
      return;
    }
    if (spec.kind === "binary") {
      setState({ status: "binary" });
      return;
    }
    if (
      (spec.kind === "markdown" || spec.kind === "html" || spec.kind === "code") &&
      activeDoc.size !== undefined &&
      activeDoc.size > MAX_TEXT_PREVIEW_BYTES
    ) {
      setState({ status: "binary", reason: "文件超过 2 MB，请下载或在本地编辑器中查看。" });
      return;
    }

    const controller = new AbortController();
    let objectUrl = "";
    setState({ status: "loading" });

    const loadBlob = async (): Promise<Blob> => {
      if (activeDoc.source === "local") return activeDoc.file;
      const endpoint = docEndpoint(activeDoc);
      if (!endpoint) throw new Error("无效的文档地址");
      const response = await fetch(endpoint, {
        headers: { "X-Konden": "1" },
        signal: controller.signal,
      });
      if (!response.ok) throw new Error("文档读取失败，请稍后重试。");
      return response.blob();
    };

    loadBlob()
      .then(async (blob) => {
        if (controller.signal.aborted) return;
        if (spec.kind === "pdf" || spec.kind === "image") {
          const typed =
            spec.kind === "pdf"
              ? blob.slice(0, blob.size, "application/pdf")
              : activeDoc.mime
                ? blob.slice(0, blob.size, activeDoc.mime)
                : blob;
          objectUrl = URL.createObjectURL(typed);
          setState({ status: "blob", url: objectUrl });
          return;
        }
        if (blob.size > MAX_TEXT_PREVIEW_BYTES) {
          setState({ status: "binary", reason: "文件超过 2 MB，请下载或在本地编辑器中查看。" });
          return;
        }
        const text = await blob.text();
        if (controller.signal.aborted) return;
        setState({ status: "text", text });
      })
      .catch((error) => {
        if (controller.signal.aborted) return;
        setState({
          status: "error",
          message: error instanceof Error ? error.message : "文档读取失败。",
        });
      });

    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [activeDoc, spec]);

  useEffect(() => {
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (document.querySelector('[role="dialog"]')) return;
      onClose();
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [onClose]);

  const startResize = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      event.preventDefault();
      setDragging(true);
      const onMove = (moveEvent: MouseEvent) => {
        const nextPercent = ((window.innerWidth - moveEvent.clientX) / window.innerWidth) * 100;
        onResize(Math.max(30, Math.min(68, Math.round(nextPercent))));
      };
      const onUp = () => {
        setDragging(false);
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    },
    [onResize],
  );

  function openLocalFiles(list: FileList | File[]) {
    const items = Array.from(list);
    for (const item of items) {
      onOpenDoc(docFromLocalFile(item));
    }
  }

  async function downloadActiveDoc() {
    if (!activeDoc) return;
    try {
      let blob: Blob;
      if (activeDoc.source === "local") {
        blob = activeDoc.file;
      } else {
        const endpoint = docEndpoint(activeDoc);
        if (!endpoint) return;
        const response = await fetch(endpoint, { headers: { "X-Konden": "1" } });
        if (!response.ok) throw new Error("下载失败");
        blob = await response.blob();
      }
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = activeDoc.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setState({ status: "error", message: "下载失败，请重试。" });
    }
  }

  async function launchBrowser(targetUrl?: string) {
    const raw = (targetUrl ?? browserUrl).trim();
    const resolved = raw ? parseQuickUrl(raw) : "";
    if (raw && resolved === null) {
      setBrowserError("请输入有效的 http:// 或 https:// 地址。");
      setBrowserNotice("");
      return;
    }
    setBrowserBusy(true);
    setBrowserError("");
    setBrowserNotice("");
    try {
      const response = await fetch("/api/workbench/browser/open", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Konden": "1" },
        body: JSON.stringify({ url: resolved ?? "" }),
      });
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        throw new Error(data?.detail || "无法启动内置工作浏览器。");
      }
      setBrowserNotice(
        resolved ? `已在 Chrome 159 工作浏览器中打开 ${resolved}` : "已打开 Chrome 159 工作浏览器窗口",
      );
    } catch (error) {
      setBrowserError(error instanceof Error ? error.message : "无法启动内置工作浏览器。");
    } finally {
      setBrowserBusy(false);
    }
  }

  function handleSelection(event: React.MouseEvent<HTMLDivElement>) {
    if (event.button !== 0 || !bodyRef.current) return;
    if ((event.target as Element).closest("button,a,iframe")) return;
    const text = selectedTextIn(bodyRef.current);
    if (!text) {
      setSelectionPopup(null);
      return;
    }
    setSelectionPopup({ x: event.clientX, y: event.clientY, text });
  }

  const normalizedQuery = query.trim().toLowerCase();
  const filteredWorkspaceEntries = useMemo(() => {
    const entries = wsListing?.entries ?? [];
    if (!normalizedQuery) return entries;
    return entries.filter((entry) => entry.name.toLowerCase().includes(normalizedQuery));
  }, [wsListing, normalizedQuery]);

  const filteredConversationFiles = useMemo(() => {
    if (!normalizedQuery) return conversationFiles;
    return conversationFiles.filter((item) => item.name.toLowerCase().includes(normalizedQuery));
  }, [conversationFiles, normalizedQuery]);

  function handleOmniSubmit(event: React.FormEvent) {
    event.preventDefault();
    const url = parseQuickUrl(query);
    if (url) {
      setLauncherMode("browser");
      setBrowserUrl(url);
      void launchBrowser(url);
      return;
    }
    const firstFile = filteredWorkspaceEntries.find((entry) => !entry.is_dir);
    if (firstFile) {
      onOpenDoc(docFromWorkspaceFile(firstFile));
      return;
    }
    if (filteredConversationFiles.length > 0) {
      onOpenDoc(docFromAttachment(filteredConversationFiles[0]));
    }
  }

  const canSwitchSource =
    spec !== null && (spec.kind === "markdown" || spec.kind === "html") && state.status === "text";
  const canCiteText =
    spec !== null &&
    state.status === "text" &&
    (spec.kind === "code" || spec.kind === "markdown" || (spec.kind === "html" && viewMode === "source"));
  const sizeLabel = activeDoc ? formatFileSize(activeDoc.size) : "";

  return (
    <section
      className={"doc-pane" + (dragging ? " dragging" : "") + (fileDragging ? " file-dragging" : "")}
      style={{ ["--doc-pane-width" as string]: `${width}%` }}
      aria-label={activeDoc ? `文档预览：${activeDoc.name}` : "工作面板"}
      onDragEnter={(event) => {
        if (!event.dataTransfer.types.includes("Files")) return;
        event.preventDefault();
        dragDepth.current += 1;
        setFileDragging(true);
      }}
      onDragOver={(event) => {
        if (!event.dataTransfer.types.includes("Files")) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
      }}
      onDragLeave={() => {
        dragDepth.current = Math.max(0, dragDepth.current - 1);
        if (dragDepth.current === 0) setFileDragging(false);
      }}
      onDrop={(event) => {
        event.preventDefault();
        dragDepth.current = 0;
        setFileDragging(false);
        if (event.dataTransfer.files.length) {
          openLocalFiles(event.dataTransfer.files);
        }
      }}
    >
      <div
        className="doc-resizer"
        role="separator"
        aria-orientation="vertical"
        aria-label="调整预览区宽度"
        onMouseDown={startResize}
      />
      <input
        ref={localPicker}
        type="file"
        multiple
        hidden
        onChange={(event) => {
          if (event.target.files?.length) openLocalFiles(event.target.files);
          event.target.value = "";
        }}
      />

      {fileDragging && (
        <div className="doc-drop-overlay" aria-hidden="true">
          <IconUpload size={26} />
          <strong>松开以在新标签页中直接渲染</strong>
          <small>支持 Markdown、HTML、代码/文本、PDF 与图片</small>
        </div>
      )}

      {/* Top Tab Bar (Antigravity-style: open file tabs + New Tab "+" + Close Pane) */}
      <div className="doc-tabbar">
        <div className="doc-tabs" role="tablist" aria-label="已打开的文档">
          {tabs.map((item) => {
            const isActive = activeKey === item.key;
            return (
              <div key={item.key} className={"doc-tab" + (isActive ? " active" : "")}>
                <button
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  title={item.name}
                  onClick={() => onSelectTab(item.key)}
                >
                  <IconFile size={14} aria-hidden="true" />
                  <span>{item.name}</span>
                </button>
                <button
                  type="button"
                  className="doc-tab-close"
                  aria-label={`关闭标签 ${item.name}`}
                  title="关闭标签"
                  onClick={() => onCloseTab(item.key)}
                >
                  <IconX size={13} />
                </button>
              </div>
            );
          })}
        </div>
        <button
          type="button"
          className={"doc-new-tab" + (activeKey === "launcher" ? " active" : "")}
          title="新标签（打开文件 / 浏览器）"
          aria-label="新标签"
          onClick={() => onSelectTab("launcher")}
        >
          <IconPlus size={16} />
        </button>
        <button
          type="button"
          className="doc-pane-close"
          title="收起工作面板"
          aria-label="关闭预览"
          onClick={onClose}
        >
          <IconX size={17} />
        </button>
      </div>

      {/* Launcher View (Files + Browser) */}
      {!activeDoc && (
        <div className="doc-launcher">
          <div className="doc-launcher-inner">
            <form className="doc-omni" onSubmit={handleOmniSubmit}>
              <IconSearch size={16} aria-hidden="true" />
              <input
                type="text"
                aria-label="搜索文件或输入 URL"
                placeholder="搜索文件或输入 URL"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </form>

            <div className="doc-launcher-menu" role="group" aria-label="工作面板入口">
              <button
                type="button"
                className={launcherMode === "files" ? "active" : ""}
                onClick={() => setLauncherMode("files")}
              >
                <IconFile size={17} aria-hidden="true" />
                <span>打开文件</span>
                <small>工作区 & 本地拖拽</small>
              </button>
              <button
                type="button"
                className={launcherMode === "browser" ? "active" : ""}
                onClick={() => setLauncherMode("browser")}
              >
                <IconWorld size={17} aria-hidden="true" />
                <span>浏览器</span>
                <small>Chrome 159 持久登录态</small>
              </button>
            </div>

            {launcherMode === "files" && (
              <div className="doc-launcher-section">
                <button
                  type="button"
                  className="doc-drop-zone"
                  onClick={() => localPicker.current?.click()}
                >
                  <IconUpload size={16} aria-hidden="true" />
                  <span>直接拖拽本地文件到右侧渲染，或点此选择文件</span>
                </button>

                {filteredConversationFiles.length > 0 && (
                  <div className="doc-file-group">
                    <div className="doc-group-head">
                      <span>本对话附件</span>
                    </div>
                    {filteredConversationFiles.map((item) => (
                      <button
                        key={item.id}
                        type="button"
                        className="doc-file-row"
                        onClick={() => onOpenDoc(docFromAttachment(item))}
                      >
                        <IconFile size={15} aria-hidden="true" />
                        <span>{item.name}</span>
                        {item.size !== undefined && <small>{formatFileSize(item.size)}</small>}
                      </button>
                    ))}
                  </div>
                )}

                <div className="doc-file-group">
                  <div className="doc-group-head">
                    <span>
                      工作区：{wsListing ? (wsListing.path ? `${wsListing.root_name}/${wsListing.path}` : wsListing.root_name) : "加载中"}
                    </span>
                    {wsListing && wsListing.parent !== null && (
                      <button type="button" onClick={() => setWsPath(wsListing.parent ?? "")}>
                        <IconArrowLeft size={14} />
                        <span>上级目录</span>
                      </button>
                    )}
                  </div>
                  {wsError && <p className="doc-muted">{wsError}</p>}
                  {!wsError && wsListing && filteredWorkspaceEntries.length === 0 && (
                    <p className="doc-muted">{normalizedQuery ? "没有匹配的文件。" : "当前目录暂无文件。"}</p>
                  )}
                  {filteredWorkspaceEntries.map((entry) => (
                    <button
                      key={entry.path}
                      type="button"
                      className="doc-file-row"
                      onClick={() => {
                        if (entry.is_dir) {
                          setQuery("");
                          setWsPath(entry.path);
                        } else {
                          onOpenDoc(docFromWorkspaceFile(entry));
                        }
                      }}
                    >
                      {entry.is_dir ? <IconFolder size={15} aria-hidden="true" /> : <IconFile size={15} aria-hidden="true" />}
                      <span>{entry.name}</span>
                      {!entry.is_dir && entry.size !== null && <small>{formatFileSize(entry.size)}</small>}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {launcherMode === "browser" && (
              <div className="doc-launcher-section">
                <div className="doc-browser-card">
                  <strong>Chrome 159 可见工作浏览器</strong>
                  <p>
                    与 konden 共用专属持久化登录态，适合人工扫码登录、二次确认，以及直接在 Chrome DevTools 中对页面元素、样式或网络请求留批注。
                  </p>
                  <form
                    className="doc-browser-form"
                    onSubmit={(event) => {
                      event.preventDefault();
                      void launchBrowser();
                    }}
                  >
                    <input
                      type="text"
                      aria-label="浏览器网址"
                      placeholder="https://example.com 或留空直接打开窗口"
                      value={browserUrl}
                      onChange={(event) => setBrowserUrl(event.target.value)}
                    />
                    <button type="submit" className="doc-browser-go" disabled={browserBusy}>
                      {browserBusy ? "启动中…" : "打开浏览器"}
                    </button>
                  </form>
                  {browserNotice && <p className="doc-status" role="status">{browserNotice}</p>}
                  {browserError && <p className="doc-error" role="alert">{browserError}</p>}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Active Document Content View */}
      {activeDoc && spec && (
        <>
          <div className="doc-subbar">
            <span className="doc-badge">{spec.label}</span>
            {sizeLabel && <small>{sizeLabel}</small>}
            {canCiteText && <span className="doc-sub-hint">划选文字可「引用并批注」回左侧输入框</span>}
            <div className="doc-actions">
              {canSwitchSource && (
                <div className="doc-mode" role="group" aria-label="视图切换">
                  <button
                    type="button"
                    aria-pressed={viewMode === "rendered"}
                    onClick={() => {
                      setSelectionPopup(null);
                      setViewMode("rendered");
                    }}
                  >
                    <IconEye size={14} />
                    <span>预览</span>
                  </button>
                  <button
                    type="button"
                    aria-pressed={viewMode === "source"}
                    onClick={() => {
                      setSelectionPopup(null);
                      setViewMode("source");
                    }}
                  >
                    <IconCode size={14} />
                    <span>源码</span>
                  </button>
                </div>
              )}
              <button
                type="button"
                title="下载文件"
                aria-label={`下载 ${activeDoc.name}`}
                onClick={downloadActiveDoc}
              >
                <IconDownload size={16} />
              </button>
            </div>
          </div>

          <div className="doc-body" ref={bodyRef} onMouseUp={canCiteText ? handleSelection : undefined}>
            {state.status === "loading" && <p className="doc-empty">正在读取文档…</p>}
            {state.status === "error" && <p className="doc-empty" role="alert">{state.message}</p>}
            {state.status === "binary" && (
              <div className="doc-empty">
                <p>{state.reason ?? `暂不支持在线展开 ${spec.label} 格式，可直接下载查看。`}</p>
                <button type="button" className="doc-download-cta" onClick={downloadActiveDoc}>
                  <IconDownload size={16} />
                  <span>下载 {activeDoc.name}</span>
                </button>
              </div>
            )}
            {state.status === "blob" && spec.kind === "image" && (
              <div className="doc-image-wrap">
                <img src={state.url} alt={activeDoc.name} />
              </div>
            )}
            {state.status === "blob" && spec.kind === "pdf" && (
              <iframe className="doc-frame" src={state.url} title={`预览 ${activeDoc.name}`} />
            )}
            {state.status === "text" && spec.kind === "markdown" && viewMode === "rendered" && (
              <div className="doc-markdown">
                <MarkdownMessage text={state.text} />
              </div>
            )}
            {state.status === "text" && spec.kind === "markdown" && viewMode === "source" && (
              <SourceLines text={state.text} language="markdown" />
            )}
            {state.status === "text" && spec.kind === "html" && viewMode === "rendered" && (
              <iframe
                className="doc-frame doc-html-frame"
                sandbox="allow-scripts"
                srcDoc={state.text}
                title={`预览 ${activeDoc.name}`}
              />
            )}
            {state.status === "text" && spec.kind === "html" && viewMode === "source" && (
              <SourceLines text={state.text} language="xml" />
            )}
            {state.status === "text" && spec.kind === "code" && (
              <SourceLines text={state.text} language={spec.language ?? "plaintext"} />
            )}
          </div>
        </>
      )}

      {selectionPopup && activeDoc && (
        <CitationAction
          popup={selectionPopup}
          onClose={() => setSelectionPopup(null)}
          onCite={() => {
            onCite(activeDoc.name, selectionPopup.text);
            window.getSelection()?.removeAllRanges();
            setSelectionPopup(null);
          }}
        />
      )}
    </section>
  );
}
