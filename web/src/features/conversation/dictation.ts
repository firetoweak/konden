import type {SpeechTurn} from "./topics";

export type Phase = "connecting" | "recording" | "finishing";

export function startDictation(recentDialog: () => SpeechTurn[] | Promise<SpeechTurn[]>,
                               update: (phase: Phase, preview: string) => void,
                               finish: (text: string | undefined, error: string) => void,
                               feed?: (write: (data: ArrayBuffer) => void) => void) {
  const url = new URL("/api/dictation", location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  let socket: WebSocket;
  try {
    socket = new WebSocket(url, "konden.dictation.v4");
  } catch (error) {
    if (!(error instanceof DOMException)) throw error;
    finish(undefined, "浏览器阻止了听写连接，请检查本站权限。");
    return null;
  }
  let context: AudioContext | undefined;
  let stream: MediaStream | undefined;
  let processor: AudioWorkletNode | undefined;
  let phase: Phase = "connecting";
  let latest = "";
  let closed = false;
  let timer: number;

  function release() {
    stream?.getTracks().forEach(track => track.stop());
    stream = undefined;
    processor?.disconnect();
    processor?.port.close();
    processor = undefined;
    void context?.close();
    context = undefined;
  }
  function close(error = "", text?: string) {
    if (closed) return;
    closed = true;
    clearTimeout(timer);
    clearTimeout(limit);
    release();
    socket.close();
    finish(error && !feed && latest.trim() ? latest : text, error);
  }
  function timeout(ms: number) {
    clearTimeout(timer);
    timer = window.setTimeout(() => close("听写超时，请重试。"), ms);
  }
  async function prepare(recent: boolean) {
    const background = Promise.resolve(recent ? recentDialog() : []).catch(()=>{
      close("读取近期对话失败，请重试。");
      return [];
    });
    try {
      if (feed) {
        const dialog = await background;
        if (!closed) socket.send(JSON.stringify({dialog}));
        return;
      }
      const media = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1}});
      if (closed) {
        media.getTracks().forEach(track => track.stop());
        return;
      }
      stream = media;
      media.getAudioTracks()[0].onended = () => close("麦克风已断开，请重新连接。");
      context = new AudioContext({sampleRate: 16000});
      await Promise.all([context.resume(), context.audioWorklet.addModule("/dictation-worklet.js")]);
      const dialog = await background;
      if (!closed) socket.send(JSON.stringify({dialog}));
    } catch (error) {
      close(error instanceof DOMException && error.name === "NotAllowedError"
        ? "麦克风权限被拒绝，请在浏览器中允许本站使用麦克风。"
        : "无法启用麦克风，请检查音频设备和浏览器支持。");
    }
  }
  function record() {
    if (feed) {
      phase = "recording";
      timeout(20000);
      feed(data => {
        if (closed) return;
        if (socket.readyState !== WebSocket.OPEN) return close("听写连接已断开。");
        if (data.byteLength < 6400) { phase = "finishing"; timeout(10000); }
        socket.send(data);
      });
      return;
    }
    if (!context || !stream || context.sampleRate !== 16000) return close("无法使用 16 kHz 音频。");
    try {
      processor = new AudioWorkletNode(context, "dictation-pcm", {
        channelCount: 1, channelCountMode: "explicit", numberOfOutputs: 0,
      });
      processor.onprocessorerror = () => close("音频处理失败，请重试。");
      processor.port.onmessage = ({data}: MessageEvent<ArrayBuffer>) => {
        if (closed) return;
        if (socket.readyState !== WebSocket.OPEN || socket.bufferedAmount > 64000)
          return close("听写连接不畅，请重试。");
        socket.send(data);
        if (data.byteLength < 6400) release();
      };
      context.createMediaStreamSource(stream).connect(processor);
      phase = "recording";
      update(phase, "");
      timeout(20000);
    } catch {
      close("无法开始录音，请检查麦克风和浏览器。");
    }
  }

  // Reserve the final response window before the server's five-minute deadline.
  const limit = window.setTimeout(stop, 280000);
  timeout(30000);
  socket.onclose = socket.onerror = () => close("听写连接中断，请检查本地服务。");
  socket.onmessage = event => {
    if (closed) return;
    let message;
    try { message = JSON.parse(event.data); }
    catch { return close("听写响应异常，请重试。"); }
    if (message?.type === "error") return close(message.message);
    if (message?.type === "configured") return void prepare(message.recent === true);
    if (message?.type === "ready") return record();
    if (typeof message?.text !== "string") return close("听写响应异常，请重试。");
    if (message.type === "partial") {
      latest = message.text;
      update(phase, latest);
      if (phase === "recording") timeout(20000);
    } else if (message.type === "final" && phase === "finishing") {
      if (message.text.trim()) close("", message.text);
      else close("未识别到语音，请重试。");
    } else close("听写响应异常，请重试。");
  };
  function stop() {
    if (closed || phase !== "recording") return;
    phase = "finishing";
    update(phase, latest);
    timeout(10000);
    if (feed) return close("单次讲话过长，请停顿后继续。");
    processor!.port.postMessage("flush");
    stream?.getTracks().forEach(track => track.stop());
    stream = undefined;
  }
  return {cancel: () => close(), stop};
}
