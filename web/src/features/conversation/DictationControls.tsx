import {useLayoutEffect, useRef, useState, type RefObject} from "react";
import {IconAdjustmentsHorizontal, IconLoader2, IconMicrophone, IconPlayerStopFilled, IconX} from "@tabler/icons-react";
import {startDictation, type Phase} from "./dictation";

export function useDictation(draft: string, text: string, input: RefObject<HTMLTextAreaElement | null>,
                              change: (value: string) => void, disabled: boolean) {
  const session = useRef<ReturnType<typeof startDictation> | null>(null);
  const [phase, setPhase] = useState<Phase>();
  const [preview, setPreview] = useState("");
  const at = useRef(0);
  const base = useRef("");
  const composing = useRef(false);
  const deferred = useRef<(() => void) | null>(null);
  const [background, setBackground] = useState("");
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState("");
  const caret = useRef<number | null>(null);

  useLayoutEffect(() => {
    const cancel = () => {
      composing.current = false;
      deferred.current = null;
      session.current?.cancel();
      setPhase(undefined);
      setPreview("");
    };
    setBackground("");
    setEditing(false);
    setError("");
    window.addEventListener("pagehide", cancel);
    return () => {
      window.removeEventListener("pagehide", cancel);
      cancel();
    };
  }, [draft]);
  useLayoutEffect(() => {
    const field = input.current;
    if (!field || caret.current === null) return;
    field.setSelectionRange(caret.current, caret.current);
    caret.current = null;
  });

  // Only the visible hypothesis is replaceable. Keyboard input and cursor
  // moves commit the current value before later hypotheses arrive.
  function edit(field: HTMLTextAreaElement) {
    at.current = field.selectionEnd;
    caret.current = null;
    base.current = field.value;
    if (field.value !== text) change(field.value);
    if (preview) {
      setPreview("");
      session.current?.accept();
    } else if (field.selectionStart === field.selectionEnd && !composing.current) {
      deferred.current?.();
    }
  }

  function select(field: HTMLTextAreaElement) {
    if (!phase || composing.current) return;
    const moved = field.selectionEnd !== at.current + preview.length;
    if (moved || deferred.current || field.selectionStart !== field.selectionEnd) edit(field);
  }

  function insert(value: string, next: string) {
    return value.slice(0, at.current) + next + value.slice(at.current);
  }

  function display(next: string, final: boolean) {
    const field = input.current;
    const selecting = field && field.selectionStart !== field.selectionEnd;
    if (next && (composing.current || (selecting && !final))) {
      deferred.current = () => display(next, final);
      return;
    }
    deferred.current = null;
    if (next) {
      caret.current = at.current + next.length;
      if (final) change(insert(base.current, next));
    }
    setPreview(final ? "" : next);
    if (final) setPhase(undefined);
  }

  function begin() {
    if (disabled || session.current || !input.current) return;
    if (!navigator.mediaDevices?.getUserMedia || !window.WebSocket || !window.AudioContext || !window.AudioWorkletNode) {
      setError("当前页面无法录音，请使用支持麦克风的浏览器打开本机页面。");
      return;
    }
    base.current = text;
    at.current = input.current.selectionEnd;
    input.current.focus({preventScroll:true});
    input.current.setSelectionRange(at.current, at.current);
    setEditing(false);
    setError("");
    setPhase("connecting");
    session.current = startDictation(background, (phase, next) => {
      setPhase(phase);
      display(next, false);
    }, (result, problem) => {
      session.current = null;
      setError(problem);
      display(result, true);
    });
  }

  const recording = phase === "recording";
  const hint = recording ? "正在听写" : phase === "finishing" ? "正在收尾…" : "正在连接，请允许使用麦克风…";
  const label = recording ? "停止听写" : phase ? hint : "开始听写";
  return {
    active: !!phase,
    value: preview ? insert(text, preview) : text,
    edit, select,
    compositionStart(field: HTMLTextAreaElement) {
      composing.current = true;
      if (preview) edit(field);
    },
    compositionEnd(field: HTMLTextAreaElement) {
      composing.current = false;
      at.current = field.selectionEnd;
      base.current = field.value;
      deferred.current?.();
    },
    panel: <>
      {error && <div role="alert">{error}</div>}
      {editing && <div className="dictation-options">
        <label>听写背景（可选）
          <input maxLength={200} value={background} placeholder="例如，项目名是 Konden"
            onChange={e => setBackground(e.target.value)}/>
        </label>
        <span>豆包云端会处理音频和手填背景，可能产生费用。不会附带聊天记录或草稿。切换对话或话题后清空背景。</span>
      </div>}
    </>,
    controls: <div className="dictation">
      {phase ? <>
        <span role="status" className="visually-hidden">{hint}</span>
        <button type="button" title="取消听写" aria-label="取消听写" onClick={() => session.current?.cancel()}>
          <IconX aria-hidden="true"/>
        </button>
      </> : <button type="button" aria-expanded={editing} aria-label="听写设置"
        title="听写设置" onClick={() => setEditing(!editing)}>
        <IconAdjustmentsHorizontal size={18} aria-hidden="true"/>
      </button>}
      <button type="button" className="mic" data-recording={recording || undefined} aria-label={label} title={label}
        disabled={phase ? !recording : disabled} onClick={recording ? () => {input.current?.focus({preventScroll:true}); session.current?.stop();} : begin}>
        {recording ? <IconPlayerStopFilled/> : phase ? <IconLoader2 className="dictation-spinner"/> : <IconMicrophone/>}
      </button>
    </div>,
  };
}
