import type {SpeechTurn} from "./topics";

export type Phase = "connecting" | "recording" | "finishing";

type Hypothesis = {text:string; words:{text:string; start:number; end:number}[]};

// Doubao revises the entire transcript, including earlier punctuation. Keep
// one audio stream and expose only speech beyond the user's last edit.
function continuation(current: Hypothesis, accepted?: Hypothesis): string {
  if (!accepted) return current.text;
  if (current.text.startsWith(accepted.text)) {
    // Sentence punctuation added to the accepted words belongs to the old
    // insertion point. Do not carry it to the caret after a manual edit.
    return current.text.slice(accepted.text.length).replace(/^[，。？！、；：,.!?;:]+/u, "");
  }
  const boundary = accepted.words.at(-1)?.end;
  if (boundary === undefined) return "";
  // Locate new words from the right so repeated phrases stay distinct.
  let offset = current.text.length;
  for (let i = current.words.length - 1; i >= 0; i--) {
    const word = current.words[i];
    if (word.start < boundary) break;
    const index = current.text.lastIndexOf(word.text, offset - word.text.length);
    if (index < 0) return "";
    offset = index;
  }
  return current.text.slice(offset);
}

export function startDictation(recentDialog: () => SpeechTurn[] | Promise<SpeechTurn[]>,
                               update: (phase: Phase, preview: string) => void,
                               finish: (text: string | undefined, error: string) => void,
                               feed?: (write: (data: ArrayBuffer) => void) => void) {
  const url = new URL("/api/dictation", location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  let socket: WebSocket;
  try {
    socket = new WebSocket(url, "konden.dictation.v3");
  } catch (error) {
    if (!(error instanceof DOMException)) throw error;
    finish(undefined, "浏览器阻止了听写连接，请检查本站权限。");
    return null;
  }
  let context: AudioContext | undefined;
  let stream: MediaStream | undefined;
  let processor: AudioWorkletNode | undefined;
  let phase: Phase = "connecting";
  let latest: Hypothesis = {text:"", words:[]};
  let accepted: Hypothesis | undefined;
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
    finish(text, error);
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
    if (typeof message?.text !== "string" || !Array.isArray(message.words)) return close("听写响应异常，请重试。");
    latest = message;
    const next = continuation(latest, accepted);
    if (message.type === "partial") {
      update(phase, next);
      if (phase === "recording") timeout(20000);
    } else if (message.type === "final" && phase === "finishing") {
      if (message.text.trim() || accepted) close("", next);
      else close("未识别到语音，请重试。");
    } else close("听写响应异常，请重试。");
  };
  function stop() {
    if (closed || phase !== "recording") return;
    phase = "finishing";
    update(phase, continuation(latest, accepted));
    timeout(10000);
    if (feed) return close("单次讲话过长，请停顿后继续。");
    processor!.port.postMessage("flush");
    stream?.getTracks().forEach(track => track.stop());
    stream = undefined;
  }
  function accept() {
    accepted = latest;
    if (phase === "finishing") close();
  }
  return {cancel: () => close(), stop, accept};
}
