// Adapted from Nimbalyst 2ce2db3 BrowserToolbar.tsx and BrowserSurface.tsx.
// Copyright (c) 2024-2026 Nimbalyst Inc. (MIT)
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { IconArrowLeft, IconArrowRight, IconMessagePlus, IconFolder, IconEye, IconEyeOff } from "@tabler/icons-react";
import { AddressBar } from "./AddressBar";
import { Region } from "./Region";
import { ProjectPicker } from "./ProjectPicker";
import { citationUrl, webAddress, webPins, webQuote, type Bounds, type Mark, type Project } from "./webQuote";
import type { DocumentCommand, DocumentResult } from "../features/document/workspace";
import "./browser.css";

interface Navigation {
  key: string;
  url: string;
  title: string;
  loading: boolean;
  error?: string;
  shared: boolean;
  picking: boolean;
  canGoBack: boolean;
  canGoForward: boolean;
  project?: Project | null;
  operation?: { model: string; preview: string | null } | null;
}
type Action = "takeover" | "back" | "forward" | "reload" | "pick" | "cancel" | "unshare" | "annotate";

declare global {
  interface Window {
    workBrowser?: {
      onDocument(handler: (command: DocumentCommand) => Promise<DocumentResult>): () => void;
      chooseFiles(path?: string): Promise<{name:string; type:string; lastModified:number; bytes:Uint8Array<ArrayBuffer>}[]>;
      openExternal(url: string): Promise<void>;
      capture(bounds: Bounds): Promise<string>;
      show(key: string, url: string, bounds: Bounds): Promise<void>;
      bindPage(key: string, delivery: string): Promise<void>;
      hide(key: string): Promise<void>;
      close(key: string): Promise<void>;
      navigate(key: string, url: string): Promise<void>;
      action(key: string, action: Action): Promise<void>;
      action(key: string, action: "share", confirmedUrl: string): Promise<void>;
      action(key: string, action: "associate", project: {origin: string; path: string | null}): Promise<void>;
      action(key: string, action: "choose-project", origin: string): Promise<boolean>;
      action(key: string, action: "pins", pins: ReturnType<typeof webPins>): Promise<void>;
      onOpened(listener: (tab: {key: string; url: string; opener: string; background: boolean}) => void): () => void;
      onClosed(listener: (key: string) => void): () => void;
      onMark(listener: (mark: Mark) => void): () => void;
      onState(listener: (state: Navigation) => void): () => void;
    };
  }
}

// A native WebContentsView floats above DOM layers, including dialogs.
function covered(rect: DOMRect) {
  const overlays = document.querySelectorAll(
    'dialog[open], [role="dialog"], [role="menu"], .doc-drop-overlay, .comment-popover, [data-portal] > *',
  );
  return Array.from(overlays).some(node => {
    const r = node.getBoundingClientRect();
    return r.width && r.height && rect.left < r.right && rect.right > r.left &&
      rect.top < r.bottom && rect.bottom > r.top;
  });
}

export function Browser({ tabKey, url, onClip, nextBadgeNumber = 1, pinsByFile }: {
  tabKey: string;
  url: string;
  nextBadgeNumber?: number;
  pinsByFile?: Record<string, { index: number; text: string }[]>;
  onClip(name: string, text: string, comment: string, file: File): Promise<void>;
}) {
  const api = window.workBrowser;
  const surface = useRef<HTMLDivElement>(null);
  const [state, setState] = useState<Navigation>();
  const [error, setError] = useState("");
  const [mark, setMark] = useState<Mark>();
  const [confirmShare, setConfirmShare] = useState(false);
  const [choosingProject, setChoosingProject] = useState(false);
  const resume = useRef(false);
  const annotate = useRef<HTMLButtonElement>(null);
  const address = state?.url || url;
  const page = URL.canParse(address) ? new URL(address) : undefined;
  const local = page && ["localhost", "127.0.0.1", "[::1]"].includes(page.hostname);
  const finish = () => {
    resume.current = true;
    setMark(undefined);
  };

  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if (state?.operation || event.isComposing || event.keyCode === 229 || event.repeat || event.defaultPrevented) return;
      if (mark || (event.target instanceof Element && event.target.closest(".nim-address"))) return;
      if (event.key === "Escape" && (confirmShare || choosingProject || state?.picking)) {
        event.preventDefault();
        event.stopPropagation();
        if (mark) finish();
        else if (choosingProject) setChoosingProject(false);
        else if (confirmShare) setConfirmShare(false);
        else annotate.current?.click();
      } else if (!mark && event.ctrlKey && event.shiftKey && !event.altKey && event.code === "KeyM") {
        event.preventDefault();
        annotate.current?.click();
      }
    };
    window.addEventListener("keydown", key, true);
    return () => window.removeEventListener("keydown", key, true);
  }, [confirmShare, choosingProject, mark, state?.picking, state?.operation]);

  useEffect(() => {
    setConfirmShare(false);
  }, [address, state?.loading]);
  useEffect(() => { setChoosingProject(false); }, [page?.origin]);

  useEffect(() => {
    if (!api || !state?.picking) return;
    const pins = webPins(pinsByFile?.[citationUrl(address)] ?? []);
    void api.action(tabKey, "pins", pins).catch(err => setError(err.message));
  }, [api, tabKey, address, pinsByFile, state?.picking]);

  // A tab switch revokes sharing. While editing a snapshot, live inspection
  // pauses until the original page becomes visible again.
  useEffect(() => {
    if (!api) return;
    const offState = api.onState(next => {
      if (next.key === tabKey) setState(next);
    });
    return () => {
      offState();
      void api.hide(tabKey);
    };
  }, [api, tabKey]);

  // Disconnect before the annotation dialog is painted. An old bounds
  // callback must not mistake our own snapshot for an unrelated overlay.
  useLayoutEffect(() => {
    const el = surface.current;
    if (!api || !el || mark) return;
    const offMark = api.onMark(next => {
      if (next.key !== tabKey) return;
      void api.action(tabKey, "annotate").catch(err => setError(err.message));
      setMark(next);
    });

    let last: Bounds | null = null;
    let frame = 0;
    const pushBounds = () => {
      frame = 0;
      const rect = el.getBoundingClientRect();
      const x = Math.round(rect.left), y = Math.round(rect.top);
      const width = Math.round(rect.width), height = Math.round(rect.height);
      if (!width || !height || covered(rect) || el.closest(".doc-pane.dragging")) {
        if (last) void api.hide(tabKey);
        last = null;
        return;
      }
      if (last && last.x === x && last.y === y && last.width === width && last.height === height) return;
      const bounds = { x, y, width, height };
      last = bounds;
      void api.show(tabKey, url, bounds).then(() => {
        if (last && resume.current) {
          resume.current = false;
          return api.action(tabKey, "pick");
        }
      }).catch(err => {
        if (last === bounds) setError(err.message);
      });
    };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(pushBounds); };
    const resize = new ResizeObserver(schedule);
    resize.observe(el);
    const overlays = new MutationObserver(schedule);
    overlays.observe(document.body, { childList: true, subtree: true, attributeFilter: ["open", "class", "hidden"] });
    window.addEventListener("resize", schedule);
    schedule();
    return () => {
      cancelAnimationFrame(frame);
      resize.disconnect();
      overlays.disconnect();
      window.removeEventListener("resize", schedule);
      offMark();
      last = null;
    };
  }, [api, tabKey, url, mark]);

  if (!api) return <p>请在桌面端打开网页。</p>;
  const run = (task: Promise<void>) => {
    setError("");
    void task.catch(err => setError(err.message));
  };
  const act = (action: Action) => run(api.action(tabKey, action));
  const project = state?.project;
  const operation = state?.operation;
  const folder = project?.local ? project.name : project?.path === "." ? "根目录" : project?.path.split("/").at(-1);

  return (
    <div className="nim-browser">
      <fieldset className="nim-browser-toolbar" disabled={!!operation}>
        <button type="button" title="后退" aria-label="后退" disabled={!!mark || !state?.canGoBack} onClick={() => act("back")}><IconArrowLeft /></button>
        <button type="button" title="前进" aria-label="前进" disabled={!!mark || !state?.canGoForward} onClick={() => act("forward")}><IconArrowRight /></button>
        <AddressBar address={address} label="网页地址" hint="输入网址或 localhost:端口" disabled={!!mark}
          reload={() => act("reload")}
          navigate={value => run(api.navigate(tabKey, webAddress(value)?.href ?? (/^[a-z]+:\/\//i.test(value) ? value : `https://${value}`)))}/>
        {local && <button type="button" aria-label="关联项目" title={folder ? "已关联 " + folder : "关联项目"}
          aria-pressed={!!state?.project} disabled={!!mark || !state || state.loading || state.picking || confirmShare || !!state.error}
          className="nim-associate" onClick={() => setChoosingProject(!choosingProject)}>
          <IconFolder size={17} />
        </button>}
        <button type="button" ref={annotate} className="nim-browser-annotate" aria-label="批注"
          aria-keyshortcuts="Control+Shift+M" aria-pressed={!!state?.picking || !!mark}
          title={state?.picking ? "退出批注（Esc）" : "单击元素或拖动框选（Ctrl+Shift+M）"}
          disabled={!!mark || !state || state.loading || !!state.error || confirmShare || choosingProject}
          onClick={() => act(state?.picking ? "cancel" : "pick")}><IconMessagePlus size={17} /></button>
        <button type="button" aria-label={state?.shared ? "撤销共享" : "共享"} aria-pressed={!!state?.shared} title={state?.shared ? "撤销当前网页的只读共享" : "只读共享当前网页"}
          disabled={!state || (!state.shared && (!!mark || state.loading || choosingProject || !!state.error))}
          onClick={() => {
            if (state?.shared) return act("unshare");
            if (state?.picking) act("cancel");
            setConfirmShare(!confirmShare);
          }}>
          {state?.shared ? <IconEyeOff size={17}/> : <IconEye size={17}/>}
        </button>
      </fieldset>
      {operation && <div className="nim-operating" role="status">
        <strong>正在操作网页</strong>
        <span title={operation.model}>{operation.model}</span>
        <button type="button" onClick={() => act("takeover")}>接管</button>
      </div>}
      {state?.loading && !mark && <progress aria-label="正在加载网页" />}
      {!operation && page && local && choosingProject && <ProjectPicker origin={page.origin} current={state?.project?.path}
        onCancel={() => setChoosingProject(false)}
        onChooseLocal={() => run(api.action(tabKey, "choose-project", page.origin).then(selected => {
          if (selected) setChoosingProject(false);
        }))}
        onSelect={path => {
          setChoosingProject(false);
          run(api.action(tabKey, "associate", {origin: page.origin, path}));
        }} />}
      {(error || state?.error) && <div role="alert">{error || state?.error}</div>}
      {!operation && confirmShare && (
        <div className="nim-browser-review">
          只读共享期间，Konden 可以查看当前网页的网址、标题和当前视口内的文字与截图。视口外的文字不在共享范围内。截图会遮挡常见输入框和嵌入页面，其他可见内容可能包含敏感信息。可随时撤销，切换标签、刷新或跳转后共享自动结束。
          <div>
            <button type="button" onClick={() => setConfirmShare(false)}>取消</button>
            <button type="button" disabled={!state || state.loading || state.picking}
              onClick={() => { setConfirmShare(false); run(api.action(tabKey, "share", address)); }}>确认共享</button>
          </div>
        </div>
      )}
      <div ref={surface} className="nim-browser-surface">
        {operation?.preview && <img className="nim-operation-preview" alt="最近一次网页画面" src={operation.preview} />}
        {mark && <Region src={mark.src} initialRect={mark.rect} onCancel={finish}
          badge={nextBadgeNumber} elementField={mark.target ? "网页批注" : undefined}
          onConfirm={async (file, note, ratio) => {
            const text = webQuote(mark, mark.target ? mark.rect : ratio, state?.shared && address === mark.url);
            await onClip(citationUrl(mark.url), text, note, file);
            finish();
          }} />}
      </div>
    </div>
  );
}
