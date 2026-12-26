import { Component, lazy, type ReactNode, type Ref, Suspense, useEffect, useLayoutEffect, useMemo, useState } from "react";
import { IconCode, IconDownload, IconEye, IconBlockquote, IconSelect, IconLoader2 } from "@tabler/icons-react";
import {
  AnnotationPins, SelectionCommentPopover, type HighlightPin, type SelectionTarget,
} from "../conversation/AnnotationOverlay";
import { MarkdownMessage } from "../conversation/MarkdownMessage";
import { usePreviewCitation } from "../conversation/usePreviewCitation";
import { classifyAttachment, formatFileSize, type WorkbenchDoc } from "./preview";
import { useClip } from "../../nim/Clip";
import type { PreviewLocation } from "../../nim/location";
import { Artifact } from "../../nim/Artifact";
import { docEndpoint, type WorkspaceTarget } from "./workspace";
import { HtmlAddress } from "./HtmlAddress";
import {
  useFileView, type OpenFile, type FileHandle, type FileLink, type CitationSource,
} from "./useFileView";

const Paged = lazy(() => import("../../nim/Paged").then(m=>({default:m.Paged})));
const Office = lazy(() => import("../../nim/Office"));
const HighlightedCode = lazy(() => import("../conversation/HighlightedCode"));

class PreviewBoundary extends Component<{ children: ReactNode }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }

  render() {
    if (!this.state.failed) return this.props.children;
    return <div className="doc-empty" role="alert">
      <strong>文档预览加载失败</strong>
      <span>可以继续对话或下载文件。如果应用刚更新，请先保存批注，再刷新整个窗口。</span>
      <button type="button" onClick={() => window.location.reload()}>刷新窗口</button>
    </div>;
  }
}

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

function ImagePreview({ blob, name }: { blob: Blob; name: string }) {
  const [src, setSrc] = useState<string>();
  useLayoutEffect(() => {
    const url = URL.createObjectURL(blob);
    setSrc(url);
    return () => URL.revokeObjectURL(url);
  }, [blob]);
  return <div className="doc-image-wrap"><img src={src} alt={name} /></div>;
}

export type FilePin = HighlightPin & { target?: WorkspaceTarget };
export type CitationProps = {
  onCite: (name: string, excerpt: string, comment?: string, source?: CitationSource) => void | Promise<void>;
  onClip?: (name: string, excerpt: string, comment: string, file: File, source?: CitationSource) => Promise<void>;
};

export function FileView({
  doc: activeDoc, visible, nextBadgeNumber = 1, pinsByFile = {}, onCite: cite, onClip, onLink, onOpenDoc, view, agent = false,
}: CitationProps & {
  doc: OpenFile;
  visible: boolean;
  nextBadgeNumber?: number;
  pinsByFile?: Record<string, FilePin[]>;
  onLink?: FileLink;
  onOpenDoc?: (doc: WorkbenchDoc) => void;
  view?: Ref<FileHandle>;
  agent?: boolean;
}) {
  const activeKey = activeDoc.key;
  const reference = activeDoc.source === "workspace" ? activeDoc.path : activeDoc.name;
  const spec = classifyAttachment(activeDoc.name, activeDoc.mime, activeDoc.image);
  const [viewMode, setViewMode] = useState<"rendered" | "source">("rendered");
  const [selectionTarget, setSelectionTarget] = useState<(SelectionTarget & { location?: PreviewLocation }) | null>(null);
  const wholeFile = usePreviewCitation();
  const framed = ["pdf", "pptx", "xlsx", "docx"].includes(spec.kind);
  const file = useFileView(activeDoc, spec.kind, framed || (spec.kind === "html" && viewMode === "rendered"),
    view, onLink);
  const { body: bodyRef, content: state, controller } = file;
  const pins = pinsByFile[reference];
  const htmlPins = useMemo(() => pins?.flatMap(({ index, target }) =>
    target && target.version === state.version && (target.anchor || target.rect) ? [{ index, location: target }] : []
  ), [pins, state.version]);
  const clip = useClip(activeKey, reference, nextBadgeNumber, onClip && ((name, text, comment, image, location) =>
    onClip(name, text, comment, image, file.citation(location))));
  function onCite(name: string, text: string, comment?: string, location?: PreviewLocation) {
    return cite(name, text, comment, file.citation(location));
  }
  useEffect(() => {
    if (!visible) { clip.reset(); setSelectionTarget(null); }
  }, [visible]);

  async function downloadActiveDoc() {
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
      file.setNotice("下载失败，请重试。");
    }
  }

  function handleSelection(event: React.MouseEvent<HTMLDivElement>) {
    if (event.button !== 0 || !bodyRef.current) return;
    if ((event.target as Element).closest("button,a,iframe")) return;
    const text = selectedTextIn(bodyRef.current);
    if (!text) {
      setSelectionTarget(null);
      return;
    }
    const selection = window.getSelection();
    const bounds = bodyRef.current.getBoundingClientRect();
    const rect = selection?.rangeCount && selection.getRangeAt(0).getBoundingClientRect();
    const location = rect && bounds.width && bounds.height ? file.locateRegion()({
      x: (rect.x - bounds.x) / bounds.width, y: (rect.y - bounds.y) / bounds.height,
      width: rect.width / bounds.width, height: rect.height / bounds.height,
    }) : undefined;
    setSelectionTarget({ x: event.clientX, y: event.clientY, selected: text, location, context: false });
  }

  const canSwitchSource =
    (spec.kind === "markdown" || spec.kind === "html") && state.status === "text";
  const canCiteText =
    state.status === "text" &&
    (spec.kind === "code" || spec.kind === "markdown" || (spec.kind === "html" && viewMode === "source"));
  const sizeLabel = formatFileSize(state.status === "blob" ? state.blob.size : activeDoc.size);

  const addressBar = spec.kind === "html" && !!onOpenDoc;
  const origin = activeDoc.source !== "workspace" ? "仅预览，引用时创建工作副本，保留原件"
    : activeDoc.workingCopy ? "工作副本，原件保留" : reference;
  const citation = visible && !agent && <button type="button" aria-label="引用文档"
    aria-busy={wholeFile.busy} title={wholeFile.busy ? "正在引用…" : "引用文档 · " + origin}
    disabled={wholeFile.busy || state.status === "loading"}
    onClick={() => void wholeFile.submit(() => onCite(reference, "当前文档"))}>
    {wholeFile.busy ? <IconLoader2 size={17}/> : <IconBlockquote size={17}/>}
  </button>;
  return <>
    {visible && !agent && addressBar && <div className="doc-address-bar">
      <HtmlAddress address={reference} onOpenDoc={onOpenDoc} reload={file.reload} notify={file.setNotice}
        local={activeDoc.source === "local"}
        disabled={wholeFile.busy || state.status === "loading" || !!selectionTarget || !!clip.layer}/>
      {citation}
    </div>}
    <div hidden={!visible} className="nim-document" data-commenting={selectionTarget ? "" : undefined}>
      {(file.notice || wholeFile.error) && <button type="button" className="file-update"
        onClick={() => { file.setNotice(""); wholeFile.reset(); }}>
        <span role="alert">{file.notice || wholeFile.error}</span>
      </button>}
      {clip.layer}
      <div className={framed ? "nim-file-actions" : "doc-subbar"}>
        {!framed && <>
          <span className="doc-badge">{spec.label}</span>
          {sizeLabel && <small>{sizeLabel}</small>}
        </>}
        <div className="doc-actions">
          {window.workBrowser && (spec.kind==="image" || spec.kind==="markdown" || spec.kind==="code" || viewMode==="source") && (
            <button type="button" aria-label="框选区域" title="框选区域" onClick={()=>clip.capture(bodyRef.current!, spec.label, undefined, file.locateRegion())}><IconSelect size={17}/></button>
          )}
          {canSwitchSource && (
            <div className="doc-mode" role="group" aria-label="视图切换">
              <button
                type="button"
                title="预览" aria-label="预览" aria-pressed={viewMode === "rendered"}
                onClick={() => {
                  setSelectionTarget(null);
                  setViewMode("rendered");
                }}
              >
                <IconEye size={16} />
              </button>
              <button
                type="button"
                title="源码" aria-label="源码" aria-pressed={viewMode === "source"}
                onClick={() => {
                  setSelectionTarget(null);
                  setViewMode("source");
                }}
              >
                <IconCode size={16} />
              </button>
            </div>
          )}
          {!addressBar && citation}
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
        <PreviewBoundary key={spec.kind === "html" ? state.renderKey : activeKey}>
        {canCiteText && (
          <AnnotationPins containerRef={bodyRef} pins={pins ?? []} />
        )}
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
            <ImagePreview blob={state.blob} name={activeDoc.name} />
          )}
          {state.status === "blob" && spec.kind === "pdf" && (
            <Suspense fallback={<p className="doc-empty">正在打开 PDF…</p>}>
              <Paged controller={controller} key={state.renderKey} blob={state.blob} reference={reference} onCite={onCite} onRegion={clip.capture} />
            </Suspense>
          )}
          {state.status === "blob" && ["pptx","docx","xlsx"].includes(spec.kind) && (
            <Suspense fallback={<p className="doc-empty">正在打开文档…</p>}>
              <Office controller={controller} key={state.renderKey} kind={spec.kind} blob={state.blob} reference={reference} onCite={onCite} onRegion={clip.capture} />
            </Suspense>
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
            <Artifact controller={controller} html={state.text} name={activeDoc.name}
              pins={htmlPins} nextBadgeNumber={nextBadgeNumber}
              reference={reference} onRegion={clip.capture} onCite={onCite} />
          )}
          {state.status === "text" && spec.kind === "html" && viewMode === "source" && (
            <SourceLines text={state.text} language="xml" />
          )}
          {state.status === "text" && spec.kind === "code" && (
            <SourceLines text={state.text} language={spec.language ?? "plaintext"} />
          )}
        </PreviewBoundary>
      </div>

      {visible && selectionTarget && (
        <SelectionCommentPopover
          target={selectionTarget}
          badgeNumber={nextBadgeNumber}
          onClose={() => setSelectionTarget(null)}
          onSubmit={async (comment) => {
            await onCite(reference, selectionTarget.selected, comment || undefined, selectionTarget.location);
            const selection = window.getSelection();
            if (selection && bodyRef.current?.contains(selection.anchorNode)) selection.removeAllRanges();
            setSelectionTarget(current => current === selectionTarget ? null : current);
          }}
        />
      )}
    </div>
  </>;
}
