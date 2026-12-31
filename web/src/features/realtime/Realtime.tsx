import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  IconActivity,
  IconMicrophone,
  IconMicrophoneOff,
  IconVolume,
  IconVolumeOff,
  IconEye,
  IconEyeOff,
  IconPlayerStopFilled,
} from "@tabler/icons-react";
import { request } from "../../request";
import { createClientId } from "../conversation/clientId";
import type { Dictation } from "../conversation/DictationControls";
import { captureScene, empty, observe, type Focus, type Scene } from "./observe";
import { listen, speaker } from "./voice";
import "./realtime.css";

type Options = {
  focus: Focus;
  context: Dictation["context"];
  busy: boolean;
  micBusy: boolean;
  seq: number;
  path: { sequence: number; user: boolean; text: string }[];
  send: (text: string) => Promise<void>;
};
export function useRealtime(options: Options) {
  const [on, setOn] = useState(false),
    [watch, setWatch] = useState(true);
  const [mic, setMic] = useState(false),
    [talk, setTalk] = useState(true);
  const [status, setStatus] = useState(""),
    [last, setLast] = useState(""),
    [error, setError] = useState("");
  const [playing, setPlaying] = useState(false);
  const current = useRef(options);
  useLayoutEffect(() => {
    current.current = options;
  });
  const scene = useRef(empty()),
    read = useRef(0),
    speaking = useRef(0),
    locked = useRef(0);
  const player = useRef<ReturnType<typeof speaker> | null>(null);
  const outbox = useRef(Promise.resolve());
  const watchSession = useRef(0);
  function enqueue(job: () => Promise<unknown>) {
    outbox.current = outbox.current.then(job).then(
      () => {},
      (e) => setError(e.message || "未能送达主线")
    );
  }
  function capture(frame: Scene) {
    return captureScene(frame, () => current.current.focus).catch(() => {
      setError("本次未能截取画面，已保留页面文字");
      return frame;
    });
  }
  function post(kind: "start" | "pause" | "stop" | "change" | "voice", frame: Scene) {
    return request("realtime", { kind, ...frame, delivery_id: createClientId() });
  }
  useEffect(() => {
    if (!on) return;
    player.current = speaker(setPlaying, setError);
    return () => {
      player.current?.dispose();
      player.current = null;
    };
  }, [on]);
  useEffect(() => {
    if (!window.workBrowser?.scene) return;
    // Also reconcile a renderer reload, which cannot await React cleanup.
    if (!on || !watch) {
      enqueue(() => post(on ? "pause" : "stop", empty()));
      return;
    }
    let pending: Scene | undefined,
      timer = 0,
      closed = false;
    // A slow or navigating page must not delay a pause or the next session.
    let cancelCapture: (() => void) | undefined;
    function notify(kind: "start" | "change", value: Scene) {
      enqueue(async () => {
        if (closed) return;
        const cancelled = new Promise<void>((resolve) => {
          cancelCapture = resolve;
        });
        const frame = await Promise.race([capture(value), cancelled]);
        cancelCapture = undefined;
        if (!closed && frame) await post(kind, frame);
      });
    }
    const cancel = observe(
      () => current.current.focus,
      (s) => {
        if (scene.current.tab !== s.tab || scene.current.title !== s.title) setLast(s.title);
        scene.current = s;
      },
      (s, first) => {
        if (first) {
          notify("start", s);
          return;
        }
        pending = s;
        clearTimeout(timer);
        const send = () => {
          if (!pending || closed) return;
          if (locked.current) {
            timer = window.setTimeout(send, 200);
            return;
          }
          const value = pending;
          pending = undefined;
          setLast(value.change + " · " + value.title);
          notify("change", value);
        };
        if (s.change.startsWith("滚动")) timer = window.setTimeout(send, 600);
        else send();
      },
      () => setError("暂时无法读取当前页面")
    );
    return () => {
      closed = true;
      cancelCapture?.();
      cancel();
      clearTimeout(timer);
      scene.current = empty();
      watchSession.current++;
      void window.workBrowser!.interrupt().catch(() => setError("工作区连接已中断"));
    };
  }, [on, watch]);
  useEffect(() => {
    if (!on || !mic) return;
    setStatus("连接麦克风");
    let closed = false;
    const frames: { snapshot: Promise<Scene>; session: number; held: boolean }[] = [];
    const hold = (value: boolean, reason?: string) =>
      void window.workBrowser!.hold(value, reason).catch(() => setError("工作区连接已中断"));
    const stop = listen(
      () => current.current.context(),
      () => {
        // Stop TTS immediately on sound, but defer locking page actions until real speech text arrives.
        player.current?.stop();
        frames.push({ snapshot: capture(scene.current), session: watchSession.current, held: false });
        speaking.current++;
        setError("");
      },
      setStatus,
      (text, problem) => {
        const entry = frames.shift()!;
        const { snapshot, session } = entry;
        enqueue(async () => {
          if (closed) return;
          let sent = false;
          try {
            if (problem || !text.trim()) {
              setError(problem || "没听清，请再说一次");
              return;
            }
            const frame = await snapshot;
            if (!closed && session === watchSession.current && frame.tab) await post("voice", frame);
            if (!closed) {
              await current.current.send(text);
              sent = true;
            }
          } catch (e) {
            setError("语音未确认送达 · " + text + " · " + (e as Error).message);
          } finally {
            if (!closed) {
              if (entry.held && --locked.current === 0) hold(false, sent ? "speech" : "noise");
              if (--speaking.current === 0) setStatus("正在聆听");
            }
          }
        });
      },
      (reason) => {
        setError(reason);
        setMic(false);
      },
      () => {
        const active = frames.at(-1);
        if (!active || active.held || closed) return;
        active.held = true;
        if (++locked.current === 1) hold(true);
      }
    );
    return () => {
      closed = true;
      stop();
      speaking.current = 0;
      locked.current = 0;
      hold(false, "reset");
      setStatus("");
    };
  }, [on, mic]);
  useEffect(() => {
    if (!on || !talk) {
      player.current?.stop();
      read.current = options.seq;
      return;
    }
    for (const msg of options.path) {
      if (msg.sequence <= read.current) continue;
      read.current = msg.sequence;
      if (!msg.user && !speaking.current) player.current?.say(msg.text);
      if (msg.user) player.current?.stop();
    }
  }, [options.path, options.seq, on, talk]);
  function end() {
    setOn(false);
    setMic(false);
    setLast("");
    setError("");
  }
  function control(enabled?: boolean) {
    if (enabled === undefined) return { enabled: on, watch: on && watch };
    if (enabled) {
      if (!on) read.current = options.seq;
      setOn(true);
      setWatch(true);
    } else end();
    return { enabled, watch: enabled };
  }
  if (!window.workBrowser?.scene) return { mic: false, control };
  return {
    mic: on && mic,
    control,
    trigger: (
      <button
        className="rt-start"
        title={on ? "结束实时协作" : "开启实时协作，观察当前工作区，麦克风可单独开启"}
        aria-label="实时协作"
        aria-pressed={on}
        onClick={() => control(!on)}
      >
        <IconActivity />
        <span>实时协作</span>
      </button>
    ),
    panel: on && (
      <section className="rt-bar" aria-label="实时协作控制">
        <div className="rt-controls">
          <strong>
            <i />
            {playing ? "正在播报" : speaking.current ? "正在听" : options.busy ? "处理中" : "协作中"}
          </strong>
          <button
            aria-pressed={watch}
            title="感知当前工作区"
            onClick={() => {
              setLast("");
              setWatch(!watch);
            }}
          >
            {watch ? <IconEye /> : <IconEyeOff />}工作区
          </button>
          <button
            aria-pressed={mic}
            disabled={!mic && options.micBusy}
            title={mic ? "关闭连续语音" : "开启麦克风，说完自动发送"}
            onClick={() => {
              setError("");
              setMic(!mic);
            }}
          >
            {mic ? <IconMicrophone /> : <IconMicrophoneOff />}麦克风
          </button>
          <button
            aria-pressed={talk}
            title="语音回复"
            onClick={() => {
              read.current = options.seq;
              setTalk(!talk);
            }}
          >
            {talk ? <IconVolume /> : <IconVolumeOff />}播报
          </button>
          {playing && <button onClick={() => player.current?.stop()}>停播</button>}
          <button className="rt-end" onClick={end}>
            <IconPlayerStopFilled />
            结束
          </button>
        </div>
        <div className="rt-status" role="status">
          {error ? (
            <span onClick={() => setError("")}>{error}</span>
          ) : (
            [mic ? status : "开启麦克风可连续说话，说完自动发送", watch && last].filter(Boolean).join("　·　")
          )}
        </div>
      </section>
    ),
  };
}
