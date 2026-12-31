import type { PaneHandle } from "./panel";
import { useImperativeHandle, useCallback, useEffect, useMemo, useRef, useState, type Ref } from "react";
import {
  IconArrowLeft, IconFile, IconFolder, IconFolderOpen, IconSearch, IconUpload, IconX,
} from "@tabler/icons-react";
import type { Attachment } from "../../Attachments";
import {
  docFromAttachment, docFromLocalFile, docFromWebAddress, docFromWorkspaceFile, formatFileSize, type WorkbenchDoc,
} from "./preview";
import { DirectoryEntries, type WorkspaceListing } from "./DirectoryEntries";
import { FileView, type CitationProps, type FilePin } from "./FileView";
import type { FileHandle, FileLink } from "./useFileView";
import { isLocalWorkbench, openWorkspaceFolder } from "./workspace";
import { WorkTabs } from "../../nim/tabs";
import { webAddress } from "../../nim/webQuote";
import { Browser } from "../../nim/Browser";
import "./documentPane.css";

export function DocumentPane({
  pane, hidden = false,
  tabs,
  activeKey,
  conversationFiles = [],
  nextBadgeNumber = 1,
  pinsByFile = {},
  width,
  onSelectTab,
  onReorder,
  onOpenDoc,
  onCloseTab,
  onResize,
  onClose,
  onCite,
  onClip,
  view,
  onLink,
}: CitationProps & {
  pane?: Ref<PaneHandle>;
  hidden?: boolean;
  tabs: WorkbenchDoc[];
  activeKey: string;
  conversationFiles?: Attachment[];
  nextBadgeNumber?: number;
  pinsByFile?: Record<string, FilePin[]>;
  width: number;
  onReorder?: (keys:string[]) => void;
  onSelectTab: (key: string) => void;
  onOpenDoc: (doc: WorkbenchDoc) => void;
  onCloseTab: (key: string) => void;
  onResize: (width: number) => void;
  onClose: () => void;
  onLink?: FileLink;
  view?: Ref<FileHandle>;
}) {
  const activeDoc = useMemo(
    () => (activeKey === "launcher" ? null : tabs.find((item) => item.key === activeKey) ?? null),
    [tabs, activeKey],
  );
  const [unsaved, setUnsaved] = useState<Record<string, "dirty" | "pending">>({});
  const updateDraft = useCallback((key: string, status?: "dirty" | "pending") => {
    setUnsaved(previous => {
      if (previous[key] === status) return previous;
      const next = { ...previous };
      if (status) next[key] = status;
      else delete next[key];
      return next;
    });
  }, []);
  const hasDrafts = Object.keys(unsaved).length > 0;
  useEffect(() => {
    if (!hasDrafts) return;
    const prevent = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", prevent);
    return () => window.removeEventListener("beforeunload", prevent);
  }, [hasDrafts]);

  function closeTab(key: string) {
    if (unsaved[key] === "pending") return;
    if (unsaved[key] && !window.confirm("放弃未保存的修改并关闭文件？")) return;
    onCloseTab(key);
  }

  const [dragging, setDragging] = useState(false);
  const [fileDragging, setFileDragging] = useState(false);
  const dragDepth = useRef(0);
  const localPicker = useRef<HTMLInputElement>(null);
  const [opening, setOpening] = useState(false);
  const [openError, setOpenError] = useState("");
  const [openingFolder, setOpeningFolder] = useState(false);
  const [folderError, setFolderError] = useState("");
  const localWorkbench = isLocalWorkbench();

  const [query, setQuery] = useState("");
  const [wsPath, setWsPath] = useState("");
  const [wsListing, setWsListing] = useState<WorkspaceListing | null>(null);
  const [wsError, setWsError] = useState("");

  const fileControl = useRef<PaneHandle["file"]>(null);
  useImperativeHandle(pane, () => ({
    drafts:unsaved,
    launcher(path, filter, chooseLocal) {
      setWsPath(path); setQuery(filter);
      if (chooseLocal && localPicker.current) void chooseFiles(localPicker.current);
    },
    file(key, options) {
      if (!fileControl.current) throw Error("文件视图不可用。");
      return fileControl.current(key, options);
    },
  }));

  // Load workspace directory when Launcher is visible
  useEffect(() => {
    if (hidden || activeDoc !== null) return;
    const controller = new AbortController();
    setWsListing(null);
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
  }, [activeDoc, wsPath, hidden]);

  useEffect(() => {
    if (hidden) return;
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
      if (event.target instanceof HTMLElement && event.target.closest("input,textarea,[contenteditable=true]")) return;
      if (document.querySelector('[role="dialog"], dialog[open]')) return;
      onClose();
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [onClose, hidden]);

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
      window.removeEventListener("blur", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    window.addEventListener("blur", onUp);
    },
    [onResize],
  );

  function openLocalFiles(list: FileList | File[]) {
    const items = Array.from(list);
    for (const item of items) {
      onOpenDoc(docFromLocalFile(item));
    }
  }

  async function chooseFiles(button: HTMLElement) {
    if (!window.workBrowser?.chooseFiles) return localPicker.current?.click();
    setOpening(true);
    setOpenError("");
    try {
      const selected = await window.workBrowser.chooseFiles();
      if (button.isConnected && !button.closest("[hidden]")) {
        openLocalFiles(selected.map(({bytes,name,type,lastModified})=>new File([bytes],name,{type,lastModified})));
      }
    } catch (error) {
      setOpenError(error instanceof Error ? error.message : String(error));
    } finally {
      setOpening(false);
    }
  }

  async function openInFileManager(path: string) {
    if (openingFolder) return;
    setOpeningFolder(true);
    setFolderError("");
    try {
      await openWorkspaceFolder(path);
    } catch (error) {
      setFolderError(error instanceof Error ? error.message : "无法打开系统文件管理器。");
    } finally {
      setOpeningFolder(false);
    }
  }

  const activeWorkspaceFile = activeDoc?.source === "workspace" && !activeDoc.result?.snapshot ? activeDoc.path : null;
  const folderTarget = activeWorkspaceFile ?? (!activeDoc ? wsPath : "");
  const folderTitle = activeWorkspaceFile ? "在文件管理器中显示当前文件" : "在文件管理器中打开工作区目录";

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

  function handleSearchSubmit(event: React.FormEvent) {
    event.preventDefault();
    const url = window.workBrowser && webAddress(query.trim());
    if (url) {
      onOpenDoc(docFromWebAddress(url));
      setQuery("");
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

  return (
    <section
      hidden={hidden}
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
        className="doc-resizer" data-keep-recent
        role="separator"
        aria-orientation="vertical"
        aria-label="调整预览区宽度"
        tabIndex={0}
        aria-valuemin={30} aria-valuemax={68} aria-valuenow={Math.round(width)}
        title="拖动调整宽度，双击恢复默认"
        onDoubleClick={()=>onResize(48)}
        onKeyDown={event=>{
          if(event.key==="ArrowLeft" || event.key==="ArrowRight"){
            event.preventDefault();
            onResize(Math.min(68,Math.max(30,width+(event.key==="ArrowLeft"?2:-2))));
          }
        }}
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
          <strong>松开以打开文件</strong>
          <small>支持 PDF、PPTX、DOCX、XLSX、图片、HTML 和文本</small>
        </div>
      )}

      {/* Top Tab Bar: open file tabs + New Tab "+" + Open Workspace Folder + Close Pane */}
      <div className="doc-tabbar">
        <WorkTabs tabs={tabs} activeKey={activeKey} onSelect={onSelectTab}
          unsaved={unsaved} onClose={closeTab} onReorder={keys=>onReorder?.(keys)} onNew={()=>onSelectTab("launcher")} />
        {localWorkbench && (
          <button
            type="button"
            className="doc-pane-action" data-keep-recent
            title={folderTitle}
            aria-label="在文件管理器中打开工作区"
            disabled={openingFolder}
            onClick={() => void openInFileManager(folderTarget)}
          >
            <IconFolderOpen size={17} />
          </button>
        )}
        <button
          type="button"
          className="doc-pane-close" data-keep-recent
          title="收起工作面板"
          aria-label="关闭预览"
          onClick={onClose}
        >
          <IconX size={17} />
        </button>
      </div>
      {folderError && (
        <button type="button" className="file-update" onClick={() => setFolderError("")}>
          <span role="alert">{folderError}</span>
        </button>
      )}

      {/* Launcher View: Read-only Workspace, Conversation Attachments, Local Drag & Drop */}
      {!activeDoc && (
        <div className="doc-launcher">
          <div className="doc-launcher-inner">
            <form className="doc-omni" onSubmit={handleSearchSubmit}>
              <IconSearch size={16} aria-hidden="true" />
              <input
                type="text"
                aria-label="搜索工作区或对话文件"
                placeholder={window.workBrowser ? "输入网址或 localhost:端口，或搜索文件" : "搜索工作区或对话文件"}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </form>

            <button
              type="button"
              className="doc-drop-zone"
              disabled={opening}
              onClick={e => void chooseFiles(e.currentTarget)}
            >
              <IconUpload size={16} aria-hidden="true" />
              {opening ? <span role="status">正在打开文件，云端文件可能需要先同步…</span>
                : <span>拖入或选择本地文件</span>}
            </button>
            {openError && <p role="alert">{openError}</p>}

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
                  <IconFolder size={14} aria-label="工作区"/> {wsListing ? (wsListing.path ? `${wsListing.root_name}/${wsListing.path}` : wsListing.root_name) : "加载中"}
                </span>
                <div className="doc-group-actions">
                  {wsListing && wsListing.parent !== null && (
                    <button type="button" aria-label="上级目录" title="上级目录" onClick={() => setWsPath(wsListing.parent ?? "")}>
                      <IconArrowLeft size={14} />
                    </button>
                  )}
                  {localWorkbench && (
                    <button
                      type="button"
                      aria-label="在文件管理器中打开当前目录"
                      title="在系统文件管理器中打开当前目录"
                      disabled={openingFolder}
                      onClick={() => void openInFileManager(wsPath)}
                    >
                      <IconFolderOpen size={14} />
                      <span>打开目录</span>
                    </button>
                  )}
                </div>
              </div>
              {wsError && <p className="doc-muted">{wsError}</p>}
              {!wsError && wsListing && filteredWorkspaceEntries.length === 0 && (
                <p className="doc-muted">{normalizedQuery ? "没有匹配的文件。" : "当前目录暂无文件。"}</p>
              )}
              <DirectoryEntries key={JSON.stringify([wsPath, normalizedQuery])} entries={filteredWorkspaceEntries}>
                {entry => (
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
                )}
              </DirectoryEntries>
            </div>
          </div>
        </div>
      )}

      {/* Keep open document views mounted, with only the active view exposed. */}
      {!hidden && activeDoc?.source === "browser" && onClip && (
        <Browser key={activeKey} tabKey={activeKey} url={activeDoc.url} onClip={onClip}
          nextBadgeNumber={nextBadgeNumber} pinsByFile={pinsByFile} />
      )}
      {tabs.map(doc => doc.source !== "browser" && (
        <FileView key={doc.key} onDraft={updateDraft} doc={doc} visible={!hidden && doc.key === activeKey}
          control={!hidden && doc.key === activeKey ? fileControl : undefined}
          view={!hidden && doc.key === activeKey ? view : undefined} onLink={onLink} onOpenDoc={onOpenDoc}
          nextBadgeNumber={nextBadgeNumber} pinsByFile={pinsByFile} onCite={onCite} onClip={onClip}/>
      ))}
    </section>
  );
}
