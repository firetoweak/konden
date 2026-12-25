import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  IconAlertTriangle,
  IconArrowLeft,
  IconArrowRight,
  IconCrosshair,
  IconRefresh,
  IconWorld,
} from "@tabler/icons-react";
import {
  SelectionCommentPopover,
  type SelectionTarget,
} from "../conversation/AnnotationOverlay";
import type { ElementQuote } from "../conversation/quote";
import { parseQuickUrl } from "./preview";

export type ElementRect = {
  x: number;
  y: number;
  width: number;
  height: number;
};

export type ElementViewport = {
  width: number;
  height: number;
};

export type ElementPin = {
  index: number;
  url: string;
  selector: string;
  rect: ElementRect;
  viewport: ElementViewport;
};

type HoveredElement = {
  selector: string;
  tag: string;
  rect: ElementRect;
  viewport: ElementViewport;
};

type PickedElement = HoveredElement & {
  url: string;
  title: string;
  xpath: string;
  text: string;
  html_snippet: string;
  computed_styles: Record<string, string>;
  console_errors: string[];
  network_failures: string[];
};

type FrameState = {
  data: string;
  width: number;
  height: number;
};

type PendingPick = {
  element: PickedElement;
  popover: SelectionTarget;
};

const SPECIAL_KEYS = new Set([
  "Enter",
  "Backspace",
  "Tab",
  "Escape",
  "Delete",
  "ArrowUp",
  "ArrowDown",
  "ArrowLeft",
  "ArrowRight",
  "Home",
  "End",
  "PageUp",
  "PageDown",
]);

function cdpModifiers(event: React.KeyboardEvent): number {
  return (
    (event.altKey ? 1 : 0) |
    (event.ctrlKey ? 2 : 0) |
    (event.metaKey ? 4 : 0) |
    (event.shiftKey ? 8 : 0)
  );
}

function mouseButtonName(button: number): "left" | "middle" | "right" {
  if (button === 1) return "middle";
  if (button === 2) return "right";
  return "left";
}

function normalizeUrlForMatch(url: string): string {
  return url.replace(/\/$/, "");
}

function rectStyle(rect: ElementRect, viewport: ElementViewport) {
  const vw = Math.max(1, viewport.width);
  const vh = Math.max(1, viewport.height);
  return {
    left: `${(rect.x / vw) * 100}%`,
    top: `${(rect.y / vh) * 100}%`,
    width: `${(rect.width / vw) * 100}%`,
    height: `${(rect.height / vh) * 100}%`,
  };
}

export function LiveBrowserView({
  navUrl,
  navSeq,
  nextBadgeNumber,
  elementPins,
  onUrlChange,
  onCiteElement,
}: {
  navUrl: string;
  navSeq: number;
  nextBadgeNumber: number;
  elementPins: ElementPin[];
  onUrlChange?: (url: string, title?: string) => void;
  onCiteElement: (
    quote: ElementQuote,
    geometry: { rect: ElementRect; viewport: ElementViewport },
  ) => void;
}) {
  const wsRef = useRef<WebSocket | null>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const imeRef = useRef<HTMLInputElement>(null);
  const composingRef = useRef(false);
  const lastHoverSentRef = useRef(0);
  const pickSeqRef = useRef(0);
  const pendingPickCoordsRef = useRef<Map<number, { clientX: number; clientY: number }>>(new Map());
  const urlFocusedRef = useRef(false);
  const lastHandledNavSeqRef = useRef(0);
  const initialNavRef = useRef({ url: navUrl, seq: navSeq });
  const onUrlChangeRef = useRef(onUrlChange);
  onUrlChangeRef.current = onUrlChange;

  const [status, setStatus] = useState<"connecting" | "ready" | "error">("connecting");
  const [errorMsg, setErrorMsg] = useState("");
  const [currentUrl, setCurrentUrl] = useState(navUrl || "about:blank");
  const [urlInput, setUrlInput] = useState(navUrl === "about:blank" ? "" : navUrl);
  const [frame, setFrame] = useState<FrameState | null>(null);
  const [annotating, setAnnotating] = useState(false);
  const [hovered, setHovered] = useState<HoveredElement | null>(null);
  const [pendingPick, setPendingPick] = useState<PendingPick | null>(null);
  const [consoleErrors, setConsoleErrors] = useState<string[]>([]);
  const [networkFailures, setNetworkFailures] = useState<string[]>([]);

  const sendWs = useCallback((payload: Record<string, unknown>) => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
    }
  }, []);

  const navigateTo = useCallback(
    (raw: string) => {
      const cleaned = raw.trim();
      if (!cleaned) return;
      const resolved = parseQuickUrl(cleaned);
      if (!resolved) {
        setErrorMsg("请输入有效的网址（如 example.com 或 127.0.0.1:8089）。");
        return;
      }
      setErrorMsg("");
      setHovered(null);
      setPendingPick(null);
      setUrlInput(resolved);
      sendWs({ type: "navigate", url: resolved });
    },
    [sendWs],
  );

  // Connect to local Chrome CDP WebSocket bridge
  useEffect(() => {
    let disposed = false;
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${protocol}//${window.location.host}/api/workbench/browser/ws`);
    wsRef.current = ws;
    setStatus("connecting");
    setErrorMsg("");

    ws.onopen = () => {
      if (disposed) return;
      setStatus("ready");
      const stage = stageRef.current;
      if (stage) {
        const rect = stage.getBoundingClientRect();
        if (rect.width >= 320 && rect.height >= 200) {
          ws.send(
            JSON.stringify({
              type: "resize",
              width: Math.round(rect.width),
              height: Math.round(rect.height),
            }),
          );
        }
      }
      const init = initialNavRef.current;
      if (init.seq > lastHandledNavSeqRef.current && init.url && init.url !== "about:blank") {
        lastHandledNavSeqRef.current = init.seq;
        ws.send(JSON.stringify({ type: "navigate", url: init.url }));
      }
    };

    ws.onmessage = (event) => {
      if (disposed) return;
      let msg: Record<string, unknown>;
      try {
        msg = JSON.parse(String(event.data));
      } catch {
        return;
      }
      const type = String(msg.type || "");
      if (type === "frame") {
        const data = String(msg.data || "");
        const width = Number(msg.width || 1024);
        const height = Number(msg.height || 720);
        if (data) setFrame({ data, width, height });
        const url = String(msg.url || "");
        if (url) {
          setCurrentUrl(url);
          if (!urlFocusedRef.current) setUrlInput(url === "about:blank" ? "" : url);
        }
      } else if (type === "meta") {
        const url = String(msg.url || "");
        const title = String(msg.title || "");
        if (url) {
          setCurrentUrl(url);
          if (!urlFocusedRef.current) setUrlInput(url === "about:blank" ? "" : url);
          onUrlChangeRef.current?.(url, title || undefined);
        }
      } else if (type === "diagnostics") {
        setConsoleErrors(Array.isArray(msg.console_errors) ? (msg.console_errors as string[]) : []);
        setNetworkFailures(
          Array.isArray(msg.network_failures) ? (msg.network_failures as string[]) : [],
        );
      } else if (type === "hover") {
        setHovered((msg.element as HoveredElement | null) ?? null);
      } else if (type === "picked") {
        const reqId = Number(msg.requestId || 0);
        const coords = pendingPickCoordsRef.current.get(reqId);
        pendingPickCoordsRef.current.delete(reqId);
        const element = msg.element as PickedElement | null;
        if (element) {
          const x = coords?.clientX ?? window.innerWidth * 0.72;
          const y = coords?.clientY ?? window.innerHeight * 0.4;
          setPendingPick({
            element,
            popover: {
              x,
              y,
              selected: element.text || element.selector,
              context: false,
            },
          });
        }
      } else if (type === "error") {
        setErrorMsg(String(msg.message || "浏览器执行失败。"));
      }
    };

    ws.onerror = () => {
      if (disposed) return;
      setStatus("error");
      setErrorMsg("无法连接内置浏览器通道，请确认本地服务正常运行。");
    };

    ws.onclose = () => {
      if (disposed) return;
      setStatus((prev) => (prev === "error" ? prev : "error"));
    };

    return () => {
      disposed = true;
      wsRef.current = null;
      ws.close();
    };
  }, []);

  // React ONLY to explicit new URL requests from Launcher omni-box (monotonically increasing navSeq)
  useEffect(() => {
    initialNavRef.current = { url: navUrl, seq: navSeq };
    if (navSeq <= lastHandledNavSeqRef.current || !navUrl || navUrl === "about:blank") {
      return;
    }
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      lastHandledNavSeqRef.current = navSeq;
      navigateTo(navUrl);
    }
  }, [navUrl, navSeq, navigateTo]);

  // Sync Chrome viewport size with stage container
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage || typeof ResizeObserver === "undefined") return;
    let timer: number | undefined;
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (!entry) return;
      const width = Math.max(320, Math.round(entry.contentRect.width));
      const height = Math.max(240, Math.round(entry.contentRect.height));
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        sendWs({ type: "resize", width, height });
      }, 140);
    });
    observer.observe(stage);
    return () => {
      window.clearTimeout(timer);
      observer.disconnect();
    };
  }, [sendWs]);

  // Escape exits annotate mode first
  useEffect(() => {
    if (!annotating) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !pendingPick) {
        event.stopPropagation();
        setAnnotating(false);
        setHovered(null);
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [annotating, pendingPick]);

  const toViewportPoint = useCallback(
    (clientX: number, clientY: number): { x: number; y: number } | null => {
      const img = imgRef.current;
      if (!img || !frame) return null;
      const rect = img.getBoundingClientRect();
      if (!rect.width || !rect.height) return null;
      const x = ((clientX - rect.left) / rect.width) * frame.width;
      const y = ((clientY - rect.top) / rect.height) * frame.height;
      return {
        x: Math.max(0, Math.min(frame.width, x)),
        y: Math.max(0, Math.min(frame.height, y)),
      };
    },
    [frame],
  );

  const handleMouseMove = (event: React.MouseEvent<HTMLDivElement>) => {
    const pt = toViewportPoint(event.clientX, event.clientY);
    if (!pt) return;
    if (annotating) {
      if (pendingPick) return;
      const now = performance.now();
      if (now - lastHoverSentRef.current < 55) return;
      lastHoverSentRef.current = now;
      sendWs({ type: "hover", x: pt.x, y: pt.y });
      return;
    }
    sendWs({ type: "mouse", event: "mouseMoved", x: pt.x, y: pt.y, button: "none", clickCount: 0 });
  };

  const handleMouseDown = (event: React.MouseEvent<HTMLDivElement>) => {
    const pt = toViewportPoint(event.clientX, event.clientY);
    if (!pt) return;
    if (annotating) {
      event.preventDefault();
      const requestId = ++pickSeqRef.current;
      pendingPickCoordsRef.current.set(requestId, {
        clientX: event.clientX,
        clientY: event.clientY,
      });
      sendWs({ type: "pick", requestId, x: pt.x, y: pt.y });
      return;
    }
    imeRef.current?.focus({ preventScroll: true });
    sendWs({
      type: "mouse",
      event: "mousePressed",
      x: pt.x,
      y: pt.y,
      button: mouseButtonName(event.button),
      clickCount: event.detail || 1,
    });
  };

  const handleMouseUp = (event: React.MouseEvent<HTMLDivElement>) => {
    if (annotating) return;
    const pt = toViewportPoint(event.clientX, event.clientY);
    if (!pt) return;
    sendWs({
      type: "mouse",
      event: "mouseReleased",
      x: pt.x,
      y: pt.y,
      button: mouseButtonName(event.button),
      clickCount: event.detail || 1,
    });
  };

  const handleWheel = (event: React.WheelEvent<HTMLDivElement>) => {
    if (annotating) return;
    const pt = toViewportPoint(event.clientX, event.clientY);
    if (!pt) return;
    sendWs({
      type: "mouse",
      event: "mouseWheel",
      x: pt.x,
      y: pt.y,
      button: "none",
      clickCount: 0,
      deltaX: event.deltaX,
      deltaY: event.deltaY,
    });
  };

  const handleImeKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (annotating || event.nativeEvent.isComposing || composingRef.current) return;
    const modifiers = cdpModifiers(event);
    if (SPECIAL_KEYS.has(event.key) || event.ctrlKey || event.metaKey) {
      if (event.key === "v" && (event.ctrlKey || event.metaKey)) {
        return; // Let onPaste deliver clipboard text cleanly
      }
      event.preventDefault();
      sendWs({ type: "key", event: "keyDown", key: event.key, code: event.code, modifiers });
      sendWs({ type: "key", event: "keyUp", key: event.key, code: event.code, modifiers });
    }
  };

  const visiblePins = useMemo(() => {
    const normalized = normalizeUrlForMatch(currentUrl);
    return elementPins.filter((pin) => normalizeUrlForMatch(pin.url) === normalized);
  }, [elementPins, currentUrl]);

  const diagCount = consoleErrors.length + networkFailures.length;
  const isBlank = !currentUrl || currentUrl === "about:blank";

  return (
    <div className="live-browser">
      <div className="live-browser-bar">
        <div className="live-browser-nav">
          <button
            type="button"
            title="后退"
            aria-label="后退"
            onClick={() => sendWs({ type: "back" })}
          >
            <IconArrowLeft size={15} />
          </button>
          <button
            type="button"
            title="前进"
            aria-label="前进"
            onClick={() => sendWs({ type: "forward" })}
          >
            <IconArrowRight size={15} />
          </button>
          <button
            type="button"
            title="刷新"
            aria-label="刷新"
            onClick={() => sendWs({ type: "reload" })}
          >
            <IconRefresh size={15} />
          </button>
        </div>

        <form
          className="live-browser-url-form"
          onSubmit={(event) => {
            event.preventDefault();
            navigateTo(urlInput);
          }}
        >
          <IconWorld size={14} aria-hidden="true" />
          <input
            type="text"
            aria-label="内嵌浏览器地址栏"
            placeholder="输入网址（如 example.com 或 127.0.0.1:8089）"
            value={urlInput}
            onFocus={() => {
              urlFocusedRef.current = true;
            }}
            onBlur={() => {
              urlFocusedRef.current = false;
            }}
            onChange={(event) => setUrlInput(event.target.value)}
          />
        </form>

        {diagCount > 0 && (
          <span
            className="live-browser-diag"
            title={[...consoleErrors, ...networkFailures].join("\n")}
          >
            <IconAlertTriangle size={13} />
            <span>{diagCount}</span>
          </span>
        )}

        <button
          type="button"
          className={"live-browser-annotate-btn" + (annotating ? " active" : "")}
          aria-pressed={annotating}
          disabled={isBlank}
          title={annotating ? "退出元素批注模式（Esc）" : "开启精准元素批注"}
          onClick={() => {
            setAnnotating((prev) => {
              const next = !prev;
              if (!next) {
                setHovered(null);
                setPendingPick(null);
              }
              return next;
            });
          }}
        >
          <IconCrosshair size={15} />
          <span>{annotating ? "批注中" : "批注元素"}</span>
        </button>
      </div>

      {annotating && (
        <div className="live-browser-hint" role="status">
          <span>悬停瞄准页面任意元素，点击即可留批注并自动附带选择器、HTML、样式与报错上下文</span>
          <button
            type="button"
            onClick={() => {
              setAnnotating(false);
              setHovered(null);
              setPendingPick(null);
            }}
          >
            返回浏览
          </button>
        </div>
      )}

      {errorMsg && (
        <div className="live-browser-error" role="alert">
          {errorMsg}
        </div>
      )}

      <div
        ref={stageRef}
        className={"live-browser-stage" + (annotating ? " annotating" : "")}
        onMouseMove={handleMouseMove}
        onMouseLeave={() => {
          if (annotating && !pendingPick) setHovered(null);
        }}
        onMouseDown={handleMouseDown}
        onMouseUp={handleMouseUp}
        onWheel={handleWheel}
        onContextMenu={(event) => event.preventDefault()}
      >
        <input
          ref={imeRef}
          type="text"
          className="live-browser-ime"
          aria-label="内嵌浏览器键盘输入"
          autoComplete="off"
          onCompositionStart={() => {
            composingRef.current = true;
          }}
          onCompositionEnd={(event) => {
            composingRef.current = false;
            const text = event.currentTarget.value;
            event.currentTarget.value = "";
            if (text) sendWs({ type: "text", text });
          }}
          onInput={(event) => {
            if (composingRef.current) return;
            const text = event.currentTarget.value;
            event.currentTarget.value = "";
            if (text) sendWs({ type: "text", text });
          }}
          onPaste={(event) => {
            const text = event.clipboardData.getData("text");
            if (text) {
              event.preventDefault();
              sendWs({ type: "text", text });
            }
          }}
          onKeyDown={handleImeKeyDown}
        />

        {isBlank && (
          <div className="live-browser-welcome">
            <IconWorld size={28} />
            <strong>内嵌实时浏览器</strong>
            <p>
              在上方输入任意本地或外网网址即可直接浏览、登录操作；随时点击右上角「批注元素」对页面任意位置精准留评。
            </p>
            <div className="live-browser-quick">
              <button type="button" onClick={() => navigateTo("http://127.0.0.1:8089")}>
                127.0.0.1:8089
              </button>
              <button type="button" onClick={() => navigateTo("https://example.com")}>
                example.com
              </button>
            </div>
          </div>
        )}

        {!isBlank && !frame && status === "connecting" && (
          <div className="live-browser-welcome">
            <strong>正在启动内嵌 Chrome 159…</strong>
          </div>
        )}

        {!isBlank && frame && (
          <div className="live-browser-frame-box">
            <img
              ref={imgRef}
              className="live-browser-img"
              src={`data:image/jpeg;base64,${frame.data}`}
              alt="内嵌网页画面"
              draggable={false}
            />

            {/* Pinned element annotations for the current URL */}
            {visiblePins.map((pin) => (
              <div
                key={`pin-${pin.index}-${pin.selector}`}
                className="live-el-pin"
                style={rectStyle(pin.rect, pin.viewport)}
                aria-hidden="true"
              >
                <span className="live-el-pin-badge">{pin.index}</span>
              </div>
            ))}

            {/* Active hover highlight box in Annotate mode */}
            {annotating && hovered && !pendingPick && (
              <div
                className="live-el-hover"
                style={rectStyle(hovered.rect, hovered.viewport)}
                aria-hidden="true"
              >
                <span
                  className="live-el-tag"
                  style={hovered.rect.y < 28 ? { top: 4, left: 4 } : undefined}
                >
                  {hovered.selector}
                </span>
              </div>
            )}

            {/* Locked highlight box while comment popover is open */}
            {pendingPick && (
              <div
                className="live-el-picked"
                style={rectStyle(pendingPick.element.rect, pendingPick.element.viewport)}
                aria-hidden="true"
              >
                <span
                  className="live-el-tag"
                  style={pendingPick.element.rect.y < 28 ? { top: 4, left: 4 } : undefined}
                >
                  {pendingPick.element.selector}
                </span>
              </div>
            )}
          </div>
        )}
      </div>

      {pendingPick && (
        <SelectionCommentPopover
          target={pendingPick.popover}
          badgeNumber={nextBadgeNumber}
          onClose={() => setPendingPick(null)}
          onSubmit={(comment) => {
            const el = pendingPick.element;
            onCiteElement(
              {
                kind: "element",
                url: el.url || currentUrl,
                selector: el.selector,
                text: el.text || el.selector,
                xpath: el.xpath || undefined,
                htmlSnippet: el.html_snippet || undefined,
                styles: el.computed_styles,
                consoleErrors: el.console_errors?.length ? el.console_errors : undefined,
                networkFailures: el.network_failures?.length ? el.network_failures : undefined,
                ...(comment ? { comment } : {}),
              },
              { rect: el.rect, viewport: el.viewport },
            );
            setPendingPick(null);
          }}
        />
      )}
    </div>
  );
}
