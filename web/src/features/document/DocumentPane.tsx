import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useClickOutside } from "@mantine/hooks";
import { IconCode, IconDownload, IconEye, IconFile, IconQuote, IconX } from "@tabler/icons-react";
import type { Attachment } from "../../Attachments";
import { MarkdownMessage } from "../conversation/MarkdownMessage";
import {
  classifyAttachment,
  formatFileSize,
  MAX_TEXT_PREVIEW_BYTES,
} from "./preview";
import "./documentPane.css";

const HighlightedCode = lazy(() => import("../conversation/HighlightedCode"));

type LoadState =
  | { status: "loading" }
  | { status: "text"; text: string }
  | { status: "blob"; url: string }
  | { status: "binary"; reason?: string }
  | { status: "error"; message: string };

type SelectionPopup = { x: number; y: number; text: string };

function selectedTextIn(container: HTMLElement): string {
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed || !container.contains(selection.anchorNode) ||
      !container.contains(selection.focusNode)) {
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

export function DocumentPane({
  file,
  width,
  onResize,
  onClose,
  onCite,
}: {
  file: Attachment;
  width: number;
  onResize: (width: number) => void;
  onClose: () => void;
  onCite: (fileName: string, excerpt: string) => void;
}) {
  const spec = useMemo(
    () => classifyAttachment(file.name, file.mime, file.image),
    [file.name, file.mime, file.image],
  );
  const [state, setState] = useState<LoadState>({ status: "loading" });
  const [viewMode, setViewMode] = useState<"rendered" | "source">("rendered");
  const [selectionPopup, setSelectionPopup] = useState<SelectionPopup | null>(null);
  const [dragging, setDragging] = useState(false);
  const bodyRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setViewMode("rendered");
    setSelectionPopup(null);
  }, [file.id]);

  useEffect(() => {
    if (spec.kind === "binary") {
      setState({ status: "binary" });
      return;
    }
    if (
      (spec.kind === "markdown" || spec.kind === "html" || spec.kind === "code") &&
      file.size !== undefined &&
      file.size > MAX_TEXT_PREVIEW_BYTES
    ) {
      setState({ status: "binary", reason: "文件超过 2 MB，请下载后在本地编辑器中查看。" });
      return;
    }

    const controller = new AbortController();
    let objectUrl = "";
    setState({ status: "loading" });

    fetch("/api/attachments/" + encodeURIComponent(file.id), {
      headers: { "X-Konden": "1" },
      signal: controller.signal,
    })
      .then(async (response) => {
        if (!response.ok) throw new Error("附件读取失败，请稍后重试。");
        const blob = await response.blob();
        if (controller.signal.aborted) return;
        if (spec.kind === "pdf" || spec.kind === "image") {
          const typed = spec.kind === "pdf"
            ? blob.slice(0, blob.size, "application/pdf")
            : file.mime
              ? blob.slice(0, blob.size, file.mime)
              : blob;
          objectUrl = URL.createObjectURL(typed);
          setState({ status: "blob", url: objectUrl });
          return;
        }
        if (blob.size > MAX_TEXT_PREVIEW_BYTES) {
          setState({ status: "binary", reason: "文件超过 2 MB，请下载后在本地编辑器中查看。" });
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
          message: error instanceof Error ? error.message : "附件读取失败。",
        });
      });

    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [file.id, file.mime, file.size, spec.kind]);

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

  async function downloadFile() {
    try {
      const response = await fetch("/api/attachments/" + encodeURIComponent(file.id), {
        headers: { "X-Konden": "1" },
      });
      if (!response.ok) throw new Error("下载失败");
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = file.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setState({ status: "error", message: "下载失败，请重试。" });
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

  const canSwitchSource = (spec.kind === "markdown" || spec.kind === "html") && state.status === "text";
  const canCiteText =
    state.status === "text" &&
    (spec.kind === "code" || spec.kind === "markdown" || (spec.kind === "html" && viewMode === "source"));
  const sizeLabel = formatFileSize(file.size);

  return (
    <section
      className={"doc-pane" + (dragging ? " dragging" : "")}
      style={{ ["--doc-pane-width" as string]: `${width}%` }}
      aria-label={`文档预览：${file.name}`}
    >
      <div
        className="doc-resizer"
        role="separator"
        aria-orientation="vertical"
        aria-label="调整预览区宽度"
        onMouseDown={startResize}
      />
      <div className="doc-header">
        <div className="doc-title">
          <IconFile size={17} aria-hidden="true" />
          <strong title={file.name}>{file.name}</strong>
          <span className="doc-badge">{spec.label}</span>
          {sizeLabel && <small>{sizeLabel}</small>}
        </div>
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
                <IconEye size={15} />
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
                <IconCode size={15} />
                <span>源码</span>
              </button>
            </div>
          )}
          <button type="button" title="下载文件" aria-label={`下载 ${file.name}`} onClick={downloadFile}>
            <IconDownload size={17} />
          </button>
          <button type="button" title="关闭预览" aria-label="关闭预览" onClick={onClose}>
            <IconX size={17} />
          </button>
        </div>
      </div>

      {canCiteText && (
        <div className="doc-hint">选中文档中的任意文字，可一键「引用并批注」回左侧输入框</div>
      )}

      <div className="doc-body" ref={bodyRef} onMouseUp={canCiteText ? handleSelection : undefined}>
        {state.status === "loading" && <p className="doc-empty">正在读取文档…</p>}
        {state.status === "error" && <p className="doc-empty" role="alert">{state.message}</p>}
        {state.status === "binary" && (
          <div className="doc-empty">
            <p>{state.reason ?? `暂不支持在线展开 ${spec.label} 格式，可直接下载查看。`}</p>
            <button type="button" className="doc-download-cta" onClick={downloadFile}>
              <IconDownload size={16} />
              <span>下载 {file.name}</span>
            </button>
          </div>
        )}
        {state.status === "blob" && spec.kind === "image" && (
          <div className="doc-image-wrap">
            <img src={state.url} alt={file.name} />
          </div>
        )}
        {state.status === "blob" && spec.kind === "pdf" && (
          <iframe className="doc-frame" src={state.url} title={`预览 ${file.name}`} />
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
            title={`预览 ${file.name}`}
          />
        )}
        {state.status === "text" && spec.kind === "html" && viewMode === "source" && (
          <SourceLines text={state.text} language="xml" />
        )}
        {state.status === "text" && spec.kind === "code" && (
          <SourceLines text={state.text} language={spec.language ?? "plaintext"} />
        )}
      </div>

      {selectionPopup && (
        <CitationAction
          popup={selectionPopup}
          onClose={() => setSelectionPopup(null)}
          onCite={() => {
            onCite(file.name, selectionPopup.text);
            window.getSelection()?.removeAllRanges();
            setSelectionPopup(null);
          }}
        />
      )}
    </section>
  );
}
