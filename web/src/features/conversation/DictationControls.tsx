import {useLayoutEffect, useRef, useState, type RefObject} from "react";
import {IconAdjustmentsHorizontal, IconMicrophone, IconPlayerStopFilled} from "@tabler/icons-react";
import {startDictation, type Phase} from "./dictation";

export function useDictation(draft: string, input: RefObject<HTMLTextAreaElement | null>,
                              change: (value: string) => void, disabled: boolean) {
  const session = useRef<ReturnType<typeof startDictation> | null>(null);
  const [status, setStatus] = useState<{phase: Phase; preview: string}>();
  const [background, setBackground] = useState("");
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState("");
  const previewBox = useRef<HTMLDivElement>(null);
  const caret = useRef<number | null>(null);

  useLayoutEffect(() => {
    const cancel = () => session.current?.cancel();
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
    if (previewBox.current) previewBox.current.scrollTop = previewBox.current.scrollHeight;
    if (caret.current === null || !input.current) return;
    input.current.focus({preventScroll: true});
    input.current.setSelectionRange(caret.current, caret.current);
    caret.current = null;
  }, [status, input]);

  function begin() {
    if (disabled || session.current || !input.current) return;
    if (!navigator.mediaDevices?.getUserMedia || !window.WebSocket || !window.AudioContext || !window.AudioWorkletNode) {
      setError("当前页面无法录音，请使用支持麦克风的浏览器打开本机页面。");
      return;
    }
    const {value, selectionEnd: at} = input.current;
    setEditing(false);
    setError("");
    setStatus({phase: "connecting", preview: ""});
    session.current = startDictation(background, (phase, preview) => setStatus({phase, preview}),
      (text, problem) => {
        session.current = null;
        setStatus(undefined);
        setError(problem);
        if (text) {
          caret.current = at + text.length;
          change(value.slice(0, at) + text + value.slice(at));
        }
      });
  }

  const recording = status?.phase === "recording";
  const label = recording ? "停止听写" : "开始听写";
  const hint = recording ? "正在听写" : status?.phase === "finishing" ? "正在收尾…" : "正在连接，请允许使用麦克风…";
  return {
    active: !!status,
    panel: <>
      {error && <div role="alert">{error}</div>}
      {editing && <div className="dictation-options">
        <label>听写背景（可选）
          <input maxLength={200} value={background} placeholder="例如，项目名是 Konden"
            onChange={e => setBackground(e.target.value)}/>
        </label>
        <span>豆包云端会处理音频和手填背景，可能产生费用。不会附带聊天记录或草稿。切换对话或话题后清空背景。</span>
      </div>}
      {status && <div className="dictation-status">
        <span role="status">{hint}</span>
        <button type="button" onClick={() => session.current?.cancel()}>取消听写</button>
        {status.preview && <div ref={previewBox} dir="auto">{status.preview}</div>}
      </div>}
    </>,
    controls: <div className="dictation">
      {!status && <button type="button" aria-expanded={editing} aria-label="听写设置"
        title="听写设置" onClick={() => setEditing(!editing)}>
        <IconAdjustmentsHorizontal size={18} aria-hidden="true"/>
      </button>}
      <button type="button" className="mic" aria-label={label} title={label}
        disabled={status ? !recording : disabled} onClick={recording ? () => session.current?.stop() : begin}>
        {recording ? <IconPlayerStopFilled/> : <IconMicrophone/>}
      </button>
    </div>,
  };
}
