import type { PaneHandle } from "./panel";
import { useImperativeHandle, Component, lazy, type ReactNode, type Ref, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { IconWorld, IconCheck, IconDeviceFloppy, IconPencil, IconPlayerPlay, IconCode, IconDownload, IconEye, IconBlockquote, IconSelect, IconLoader2 } from "@tabler/icons-react";
import {
  AnnotationPins, selectionIn, SelectionCommentPopover, type HighlightPin, type SelectionTarget,
} from "../conversation/AnnotationOverlay";
import { MarkdownMessage } from "../conversation/MarkdownMessage";
import { usePreviewCitation } from "../conversation/usePreviewCitation";
import { docFromWebAddress, classifyAttachment, formatFileSize, type WorkbenchDoc } from "./preview";
import { useClip } from "../../nim/Clip";
import type { PreviewLocation, SourceRange } from "../../nim/location";
import { Artifact } from "../../nim/Artifact";
import { docEndpoint, type WorkspaceTarget } from "./workspace";
import { HtmlAddress } from "./HtmlAddress";
import {
  useFileView, type OpenFile, type FileHandle, type FileLink, type CitationSource,
} from "./useFileView";

const TextEditor = lazy(() => import("../../nim/TextEditor"));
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

function SourceLines({ text, language, range, outOfBounds }: {
  text: string; language: string; range?: SourceRange; outOfBounds(count: number): void;
}) {
  const lines = useMemo(() => text.split(/\r?\n/), [text]);
  const gutter = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!range) return;
    if (range.end > lines.length) return outOfBounds(lines.length);
    const first = gutter.current!.children[range.start - 1] as HTMLElement;
    const body = first.closest(".doc-body")!;
    body.scrollTop = first.offsetTop - body.clientHeight * .2;
  }, [range, lines]);
  return (
    <div className="doc-code-wrap">
      <div className="doc-line-numbers" aria-hidden="true" ref={gutter}>
        {lines.map((_, index) => (
          <span key={index} data-highlight={range && index + 1 >= range.start && index < range.end ? "" : undefined}>{index + 1}</span>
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
  control, doc: activeDoc, visible, nextBadgeNumber = 1, pinsByFile = {}, onCite: cite, onClip, onLink, onOpenDoc, view, onDraft, agent = false,
}: CitationProps & {
  control?: Ref<PaneHandle["file"]>;
  doc: OpenFile;
  visible: boolean;
  nextBadgeNumber?: number;
  pinsByFile?: Record<string, FilePin[]>;
  onLink?: FileLink;
  onDraft?: (key: string, status?: "pending" | "dirty") => void;
  onOpenDoc?: (doc: WorkbenchDoc) => void;
  view?: Ref<FileHandle>;
  agent?: boolean;
}) {
  const activeKey = activeDoc.key;
  const reference = activeDoc.source === "workspace" ? activeDoc.path : activeDoc.name;
  const spec = classifyAttachment(activeDoc.name, activeDoc.mime, activeDoc.image);
  const [onlineRun, setOnlineRun] = useState<{key?: string}>();
  const [viewMode, setViewMode] = useState<"rendered" | "source">("rendered");
  const [range, setRange] = useState<SourceRange>();
  const [selectionTarget, setSelectionTarget] = useState<(SelectionTarget & { location?: PreviewLocation; label?: string }) | null>(null);
  const wholeFile = usePreviewCitation();
  const framed = ["pdf", "pptx", "xlsx", "docx"].includes(spec.kind);
  const file = useFileView(activeDoc, spec.kind, framed || (spec.kind === "html" && viewMode === "rendered"),
    locateLines, view, onLink);
  const { body: bodyRef, content: state, controller, editor } = file;
  const { editing, dirty, pending } = editor;
  function locateLines(lines?: SourceRange) {
    // Repeated visits should reveal the range again after the reader scrolls away.
    setRange(lines && { ...lines });
    if (spec.kind !== "markdown" && spec.kind !== "html") return;
    if (lines) setViewMode("source");
    else if (range && !editing) setViewMode("rendered");
  }
  function outOfBounds(count: number) {
    setRange(undefined);
    file.setNotice(`引用的行号超出范围，当前文件共 ${count} 行。`);
  }
  const online = !!onlineRun && onlineRun.key === state.renderKey;
  const staleHtml = state.status === "text" && state.running !== undefined;
  const reviewing = viewMode === "rendered" && spec.kind !== "code";
  const canReference = !editing && !pending && !staleHtml;
  useLayoutEffect(() => {
    onDraft?.(activeKey, pending ? "pending" : dirty ? "dirty" : undefined);
  }, [activeKey, onDraft, pending, dirty]);
  useLayoutEffect(() => () => onDraft?.(activeKey), [activeKey, onDraft]);
  function startEditing() {
    setSelectionTarget(null);
    setViewMode("source");
    void editor.begin();
  }
  function runSaved() {
    file.runSaved();
    setViewMode("rendered");
  }
  const pins = canReference ? pinsByFile[reference]?.filter(pin => !pin.target || pin.target.version === state.version) : undefined;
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
      return true;
    } catch {
      file.setNotice("下载失败，请重试。");
    }
  }

  function handleSelection(event: React.MouseEvent<HTMLDivElement>) {
    const context = event.type === "contextmenu";
    if (!context && event.button !== 0) return;
    if ((event.target as Element).closest("button,a,iframe")) return;
    const target = selectionIn(event.currentTarget, event.clientX, event.clientY, context);
    if (!target.selected) {
      setSelectionTarget(null);
      return;
    }
    if (context) event.preventDefault();
    const bounds = event.currentTarget.getBoundingClientRect();
    const rect = window.getSelection()!.getRangeAt(0).getBoundingClientRect();
    const location = bounds.width && bounds.height ? file.locateRegion()({
      x: (rect.x - bounds.x) / bounds.width, y: (rect.y - bounds.y) / bounds.height,
      width: rect.width / bounds.width, height: rect.height / bounds.height,
    }) : undefined;
    setSelectionTarget({ ...target, location });
  }

  const canSwitchSource =
    (spec.kind === "markdown" || spec.kind === "html") && state.status === "text";
  useImperativeHandle(control, () => async (key, {mode,lines,text,...location}) => {
    if (key !== activeKey || !visible) throw Error("文件标签已切换。");
    if (pending || state.status === "loading") throw Error("文件正在处理，请稍后重试。");
    if (text !== undefined && mode !== "edit") throw Error("请用 edit 设置草稿内容。");
    if (mode && (lines || Object.keys(location).length)) throw Error("请将视图切换和定位分开操作。");
    if (lines) {
      if (state.status !== "text" || lines.end < lines.start || lines.end > state.text.split(/\r?\n/).length)
        throw Error("该文件没有指定行。");
      locateLines(lines);
      return {lines};
    }
    switch (mode) {
      case "reload":
        if (!await file.reload(new AbortController().signal)) throw Error("当前文件已变化，未能确认刷新。");
        setViewMode("rendered");
        break;
      case "run":
        if (spec.kind !== "html" || state.status !== "text" || dirty) throw Error("请先保存 HTML。");
        runSaved();
        break;
      case "select":
        if (!canReference || !bodyRef.current || !onClip || !window.workBrowser) throw Error("当前视图无法框选。");
        if (clip.active || clip.capturing) throw Error("当前正在框选区域。");
        setSelectionTarget(null);
        void clip.capture(bodyRef.current, spec.label, undefined, file.locateRegion());
        return {requested:true};
      case "edit":
        if (editing || selectionTarget || clip.layer) throw Error("文件正在编辑或批注。");
        if (!await editor.begin(text)) throw Error("无法编辑，请检查文件格式和版本。");
        setViewMode("source");
        return {mode,dirty:text !== undefined && state.status==="text" && text!==state.text};
      case "save":
      case "saveCopy": {
        if (mode==="save" && editing && !dirty) return {unchanged:true};
        const saved = await editor.save(mode==="saveCopy");
        if (!saved) throw Error("未能保存，请检查编辑状态、文件大小及版本冲突。");
        return saved;
      }
      case "finish":
        if (dirty) throw Error("有未保存的修改，请先保存。");
        editor.finish();
        break;
      case "download":
        if (dirty || !await downloadActiveDoc()) throw Error("未能发起下载，请检查文件及未保存的修改。");
        return {requested:true};
      case "source":
      case "preview":
        if (!canSwitchSource) throw Error("仅 HTML 和 Markdown 可切换源码和预览。");
        setSelectionTarget(null);
        setViewMode(mode==="source" ? "source" : "rendered");
        break;
      case "online":
      case "offline":
        if (spec.kind!=="html" || dirty || staleHtml || state.status!=="text") throw Error("请先保存并刷新 HTML。");
        setViewMode("rendered");
        setOnlineRun(mode==="online" ? {key:state.renderKey} : undefined);
        break;
      default:
        return file.seek(location);
    }
    return {mode};
  });
  const canCiteText = canReference &&
    state.status === "text" &&
    (spec.kind === "code" || spec.kind === "markdown" || (spec.kind === "html" && viewMode === "source"));
  const sizeLabel = formatFileSize(state.status === "blob" ? state.blob.size : activeDoc.size);

  const clipping = clip.active || clip.capturing;
  const addressBar = spec.kind === "html" && !!onOpenDoc;
  const origin = activeDoc.source !== "workspace" ? "仅预览，引用时创建工作副本，保留原件"
    : activeDoc.workingCopy ? "工作副本，原件保留" : reference;
  const citation = visible && !agent && canReference && <button type="button" aria-label="引用文档"
    aria-busy={wholeFile.busy} title={wholeFile.busy ? "正在引用…" : "引用文档 · " + origin}
    disabled={wholeFile.busy || state.status === "loading" || clipping}
    onClick={() => void wholeFile.submit(() => onCite(reference, "当前文档"))}>
    {wholeFile.busy ? <IconLoader2 size={17}/> : <IconBlockquote size={17}/>}
  </button>;
  return <>
    {visible && !agent && addressBar && <div className="doc-address-bar">
      <HtmlAddress address={reference} onOpenDoc={onOpenDoc} reload={async signal => { await file.reload(signal); }} notify={file.setNotice}
        local={activeDoc.source === "local"}
        disabled={editing || pending || wholeFile.busy || state.status === "loading" || !!selectionTarget || clipping}/>
      {citation}
    </div>}
    <div hidden={!visible} data-version={state.version} data-editing={editing || undefined} className="nim-document" data-commenting={selectionTarget ? "" : undefined}>
      {editor.receipt && !dirty && <div className="file-update doc-receipt" role="status">{editor.receipt}</div>}
      {(file.notice || wholeFile.error) && <button type="button" className="file-update"
        onClick={() => { file.setNotice(""); wholeFile.reset(); }}>
        <span role="alert">{file.notice || wholeFile.error}</span>
      </button>}
      {editor.conflict && <div className="doc-conflict" role="alert">
        <span>磁盘文件已变更，草稿已保留。</span>
        <button type="button" disabled={pending} onClick={() => void editor.save(true)}>另存为副本</button>
        <button type="button" disabled={pending} onClick={() => {
          void file.reload(new AbortController().signal, true).catch(error => file.setNotice(error.message));
        }}>放弃并打开新版</button>
      </div>}
      {clip.layer}
      <div className={framed ? "nim-file-actions" : "doc-subbar"}>
        {!framed && <>
          <span className="doc-badge">{spec.label}</span>
          {sizeLabel && <small>{sizeLabel}</small>}
        </>}
        <div className="doc-actions">
          {canReference && onClip && window.workBrowser && (spec.kind==="image" || spec.kind==="markdown" || spec.kind==="code" || viewMode==="source") && (
            <button
              type="button"
              aria-label="框选区域"
              aria-pressed={clip.active}
              aria-busy={clip.capturing || undefined}
              title={clip.active ? "正在框选区域（Esc 取消）" : clip.capturing ? "正在准备框选…" : "框选区域"}
              disabled={clipping || wholeFile.busy || state.status === "loading" || state.status === "error" || state.status === "binary"}
              onClick={() => {
                setSelectionTarget(null);
                void clip.capture(bodyRef.current!, spec.label, undefined, file.locateRegion());
              }}
            >
              <IconSelect size={17}/>
            </button>
          )}
          {canSwitchSource && (
            <div className="doc-mode" role="group" aria-label="视图切换">
              <button
                type="button"
                title="预览" aria-label="预览" aria-pressed={viewMode === "rendered"}
                disabled={clipping}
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
                disabled={clipping}
                onClick={() => {
                  setSelectionTarget(null);
                  setViewMode("source");
                }}
              >
                <IconCode size={16} />
              </button>
            </div>
          )}
          {state.status === "text" && !agent && onLink && <div className="doc-edit-actions">
            {activeDoc.source === "workspace" && activeDoc.result?.snapshot ?
              <button type="button" disabled={clipping} onClick={() => void file.reload(new AbortController().signal).catch(error => file.setNotice(error.message))}>打开当前文件</button>
            : editing ? <>
              <button type="button" disabled={!dirty || pending || editor.conflict} title="保存 (Ctrl+S)" onClick={() => void editor.save()}>
                <IconDeviceFloppy size={16}/>{pending ? "保存中" : "保存"}
              </button>
              <button type="button" disabled={pending} title="退出编辑" aria-label="退出编辑" onClick={editor.finish}><IconCheck size={17}/></button>
            </> :
              <button type="button" disabled={pending || wholeFile.busy || !!selectionTarget || clipping} onClick={startEditing}>
                <IconPencil size={15}/>{activeDoc.source === "workspace" ? "编辑" : "编辑副本"}
              </button>}
            {spec.kind === "html" && (editing || staleHtml) && <button type="button" title="重新运行已保存的 HTML"
              disabled={dirty || pending || clipping} className={staleHtml ? "doc-run" : undefined} onClick={runSaved}>
              <IconPlayerPlay size={15}/>{staleHtml ? "运行新版" : "运行"}
            </button>}
          </div>}
          {addressBar && reviewing && !agent && state.status === "text" && <button type="button"
            disabled={dirty || pending || staleHtml || clipping} aria-pressed={online} aria-label="联网运行"
            title={online ? "切换到离线运行，页面将重置" : "联网运行，允许加载 HTTPS 资源，页面将重置"}
            onClick={() => setOnlineRun(online ? undefined : {key: state.renderKey})}><IconWorld size={16}/></button>}
          {!addressBar && citation}
          <button
            type="button"
            title="下载文件"
            aria-label={`下载 ${activeDoc.name}`}
            disabled={dirty || pending || clipping} onClick={downloadActiveDoc}
          >
            <IconDownload size={16} />
          </button>
        </div>
      </div>

      <div className="doc-body" ref={bodyRef}
        onMouseUp={canCiteText ? handleSelection : undefined}
        onContextMenu={canCiteText ? handleSelection : undefined}>
        <PreviewBoundary key={activeKey}>
          {editing && state.status === "text" && (
            <div className="doc-editor-host" hidden={reviewing}>
              <Suspense fallback={<p className="doc-empty">正在打开编辑器…</p>}>
                <TextEditor initial={editor.draft!} language={spec.kind === "html" ? "html" : spec.language ?? "plaintext"}
                  range={range} outOfBounds={outOfBounds}
                  onChange={text => { setRange(undefined); editor.setDraft(text); }} onSave={text => void editor.save(false, text)}/>
              </Suspense>
            </div>
          )}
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
              <Paged onSelection={setSelectionTarget} controller={controller} key={state.renderKey} blob={state.blob} reference={reference} onCite={onCite} onRegion={clip.capture} />
            </Suspense>
          )}
          {state.status === "blob" && ["pptx","docx","xlsx"].includes(spec.kind) && (
            <Suspense fallback={<p className="doc-empty">正在打开文档…</p>}>
              <Office controller={controller} key={state.renderKey} kind={spec.kind} blob={state.blob} reference={reference} onCite={onCite} onRegion={clip.capture} />
            </Suspense>
          )}
          {state.status === "text" && spec.kind === "markdown" && viewMode === "rendered" && (
            <div className="doc-markdown">
              <MarkdownMessage text={editor.draft ?? state.text} />
            </div>
          )}
          {/* Like Nimbalyst HtmlPageEditor 534f67f, keep both views mounted. */}
          {state.status === "text" && spec.kind === "html" && (
            <div className="doc-running" hidden={!reviewing}>
              <Artifact key={state.renderKey} frameName={activeDoc.key} controller={controller} html={state.running ?? state.text} name={activeDoc.name}
                pins={htmlPins} nextBadgeNumber={nextBadgeNumber} annotatingDisabled={!canReference} online={online}
                onLink={url => {
                  if (window.workBrowser) onOpenDoc?.(docFromWebAddress(url));
                  else window.open(url.href, "_blank", "noopener,noreferrer");
                }}
                reference={reference} onRegion={clip.capture} onCite={onCite} />
            </div>
          )}
          {state.status === "text" && !editing && !reviewing && (
            <SourceLines text={state.text} language={spec.language ?? "plaintext"} range={range} outOfBounds={outOfBounds} />
          )}
        </PreviewBoundary>
      </div>

      {visible && selectionTarget && (
        <SelectionCommentPopover
          target={selectionTarget}
          badgeNumber={nextBadgeNumber}
          onClose={() => setSelectionTarget(null)}
          onSubmit={async (comment) => {
            const { label, selected, location } = selectionTarget;
            await onCite(reference, label ? `${label} · ${selected.trim()}` : selected.trim(), comment || undefined, location);
            const selection = window.getSelection();
            if (selection && bodyRef.current?.contains(selection.anchorNode)) selection.removeAllRanges();
            setSelectionTarget(current => current === selectionTarget ? null : current);
          }}
        />
      )}
    </div>
  </>;
}
