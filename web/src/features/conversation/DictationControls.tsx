import {useLayoutEffect, useRef, useState, type TextareaHTMLAttributes, type RefObject} from "react";
import {IconLoader2, IconMicrophone, IconPlayerStopFilled, IconX} from "@tabler/icons-react";
import type {SpeechTurn} from "./topics";
import {startDictation, type Phase} from "./dictation";

export type Dictation = {
  busy: boolean;
  setBusy(active: boolean): void;
  context(): SpeechTurn[] | Promise<SpeechTurn[]>;
};

export function useDictation(draft: string, text: string, input: RefObject<HTMLTextAreaElement | null>,
                              change: (value: string) => void, disabled: boolean, mic: Dictation | null, target?: unknown) {
  const disabledMic = disabled || !mic || mic.busy;
  // A quote can change after recording starts. Commit into the current draft.
  const commit = useRef(change);
  useLayoutEffect(() => { commit.current = change; }, [change]);
  const session = useRef<ReturnType<typeof startDictation> | null>(null);
  const pendingSend = useRef<((body?: string) => void) | null>(null);
  const [phase, setPhase] = useState<Phase>();
  const [preview, setPreview] = useState("");
  const at = useRef(0);
  const [error, setError] = useState("");
  const caret = useRef<number | null>(null);

  useLayoutEffect(() => {
    const cancel = () => {
      session.current?.cancel();
      setPhase(undefined);
      setPreview("");
    };
    setError("");
    window.addEventListener("pagehide", cancel);
    return () => {
      window.removeEventListener("pagehide", cancel);
      cancel();
    };
  }, [draft, target]);
  useLayoutEffect(() => {
    const field = input.current;
    if (!field || caret.current === null) return;
    field.setSelectionRange(caret.current, caret.current);
    caret.current = null;
  });

  function insert(next: string) {
    return text.slice(0, at.current) + next + text.slice(at.current);
  }

  function begin() {
    if (!mic || disabledMic || session.current || !input.current) return;
    if (window.isSecureContext === false) {
      setError("当前连接不安全，浏览器无法录音。请通过受信任的 HTTPS 地址打开，或使用输入法语音输入。");
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia || !window.WebSocket || !window.AudioContext || !window.AudioWorkletNode) {
      setError("当前页面无法录音，请使用支持麦克风的浏览器打开本机页面。");
      return;
    }
    at.current = input.current.selectionEnd;
    input.current.focus({preventScroll:true});
    input.current.setSelectionRange(at.current, at.current);
    setError("");
    setPhase("connecting");
    mic.setBusy(true);
    session.current = startDictation(mic.context, (phase, next) => {
      setPhase(phase);
      caret.current = at.current + next.length;
      setPreview(next);
    }, (result, problem) => {
      session.current = null;
      mic.setBusy(false);
      setError(problem);
      setPhase(undefined);
      setPreview("");
      let body: string | undefined;
      if (result !== undefined) {
        body = insert(result);
        caret.current = at.current + result.length;
        commit.current(body);
      }
      pendingSend.current?.(problem ? undefined : body);
      pendingSend.current = null;
    });
  }

  const recording = phase === "recording";
  const hint = recording ? "正在听写" : phase === "finishing" ? "正在收尾…" : "正在连接，请允许使用麦克风…";
  const label = recording ? "停止听写" : phase ? hint : "开始听写";
  const field: TextareaHTMLAttributes<HTMLTextAreaElement> = {
    value: preview ? insert(preview) : text,
    ...(phase ? {readOnly: true} : {onChange: e => change(e.currentTarget.value)}),
  };
  return {
    active: !!phase,
    recording,
    finishForSend() {
      const current = session.current;
      if (!current || pendingSend.current) return;
      return new Promise<string | undefined>(resolve => {
        pendingSend.current = resolve;
        current.stop();
      });
    },
    field,
    panel: error && <div role="alert">{error}</div>,
    controls: <div className="dictation">
      {phase && <>
        <span role="status" className="visually-hidden">{hint}</span>
        <button type="button" title="取消听写" aria-label="取消听写" onClick={() => session.current?.cancel()}>
          <IconX aria-hidden="true"/>
        </button>
      </>}
      <button type="button" className="mic" data-recording={recording || undefined} aria-label={label} title={label}
        disabled={phase ? !recording : disabledMic} onClick={recording ? () => {input.current?.focus({preventScroll:true}); session.current?.stop();} : begin}>
        {recording ? <IconPlayerStopFilled/> : phase ? <IconLoader2 className="dictation-spinner"/> : <IconMicrophone/>}
      </button>
    </div>,
  };
}
