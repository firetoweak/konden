import { startDictation } from "../conversation/dictation";
import type { Dictation } from "../conversation/DictationControls";

// 20 ms PCM chunks for local detection. Doubao receives 200 ms packets only during speech.
export function detector(begin: () => void, write: (pcm: ArrayBuffer) => void) {
  const lead: ArrayBuffer[] = [];
  let floor = 0.002,
    hits = 0,
    speaking = false,
    quiet = 0;
  const packet = new Uint8Array(6400);
  let used = 0;
  function append(chunk: ArrayBuffer) {
    packet.set(new Uint8Array(chunk), used);
    used += chunk.byteLength;
    if (used === packet.length) {
      write(packet.slice().buffer);
      used = 0;
    }
  }
  return (pcm: ArrayBuffer) => {
    const samples = new Int16Array(pcm);
    let energy = 0;
    for (const sample of samples) energy += sample * sample;
    const rms = Math.sqrt(energy / samples.length) / 32768;
    const active = rms > Math.max(speaking ? 0.008 : 0.014, floor * (speaking ? 2 : 3.5));
    if (!speaking) {
      lead.push(pcm);
      if (lead.length > 15) lead.shift();
      if (!active) floor = floor * 0.96 + Math.min(0.018, rms) * 0.04;
      hits = active ? hits + 1 : Math.max(0, hits - 2);
      if (hits < 4) return;
      speaking = true;
      hits = 0;
      quiet = 0;
      begin();
      lead.splice(0).forEach(append);
      return;
    }
    append(pcm);
    quiet = active ? 0 : quiet + 1;
    if (quiet >= 39) {
      write(packet.slice(0, used).buffer);
      used = 0;
      speaking = false;
    }
  };
}

export function listen(
  context: Dictation["context"],
  start: () => void,
  status: (text: string) => void,
  final: (text: string, error: string) => void,
  failed: (error: string) => void,
  speech?: () => void
) {
  let stopped = false,
    stream: MediaStream | undefined,
    audio: AudioContext | undefined;
  const pending = new Set<() => void>();
  let write: (data: ArrayBuffer) => void = () => {};
  // Preserve utterance order even if the next recognition finishes sooner.
  const turns: { done?: { text: string; error: string } }[] = [];
  function begin() {
    start();
    status("正在听");
    const queued: ArrayBuffer[] = [];
    write = (chunk) => queued.push(chunk);
    const turn: (typeof turns)[number] = {};
    turns.push(turn);
    let cancel = () => {};
    let recognized = false;
    const session = startDictation(
      context,
      (_, text) => {
        if (text && !stopped) {
          if (!recognized && text.trim()) {
            recognized = true;
            speech?.();
          }
          status(text);
        }
      },
      (text, error) => {
        if (stopped) return;
        pending.delete(cancel);
        turn.done = { text: text ?? "", error };
        while (turns[0]?.done) {
          const result = turns.shift()!.done!;
          final(result.text, result.error);
        }
      },
      (send) => {
        if (turn === recording) write = send;
        queued.splice(0).forEach(send);
      }
    );
    recording = turn;
    if (session) {
      cancel = session.cancel;
      pending.add(cancel);
    }
  }
  let recording: (typeof turns)[number] | undefined;
  const receive = detector(begin, (data) => {
    write(data);
    if (data.byteLength < 6400) status("正在识别");
  });
  async function open() {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    if (stopped) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    stream.getAudioTracks()[0].onended = () => failed("麦克风已断开");
    audio = new AudioContext({ sampleRate: 16000 });
    await Promise.all([audio.resume(), audio.audioWorklet.addModule("/dictation-worklet.js")]);
    if (stopped) return;
    const node = new AudioWorkletNode(audio, "dictation-pcm", {
      processorOptions: { frameBytes: 640 },
      channelCount: 1,
      channelCountMode: "explicit",
      numberOfOutputs: 0,
    });
    node.port.onmessage = (e) => {
      if (!stopped) receive(e.data);
    };
    node.onprocessorerror = () => failed("音频处理失败");
    audio.createMediaStreamSource(stream).connect(node);
    status("正在聆听");
  }
  void open().catch(() => {
    if (!stopped) failed("麦克风不可用，请检查设备或权限");
  });
  return () => {
    stopped = true;
    stream?.getTracks().forEach((t) => t.stop());
    void audio?.close();
    pending.forEach((cancel) => cancel());
  };
}

export function speaker(update: (playing: boolean) => void, error: (message: string) => void) {
  let generation = 0;
  let audio: AudioContext | undefined, active: AudioBufferSourceNode | undefined;
  let queue = Promise.resolve();
  function stop() {
    generation++;
    active?.stop();
    active = undefined;
    update(false);
    queue = Promise.resolve();
  }
  return {
    stop,
    dispose() {
      stop();
      void audio?.close();
      audio = undefined;
    },
    say(raw: string) {
      const text = raw
        .replace(/```[\s\S]*?```/g, " 代码见对话。")
        .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
        .replace(/[*#`]/g, "")
        .trim();
      if (!text) return;
      const token = generation;
      queue = queue
        .then(async () => {
          if (generation !== token) return;
          update(true);
          const bytes = await window.workBrowser!.speak(text.slice(0, 3100));
          if (generation !== token) return;
          audio ??= new AudioContext();
          await audio.resume();
          const buffer = await audio.decodeAudioData(new Uint8Array(bytes).buffer);
          if (generation !== token) return;
          const source = audio.createBufferSource();
          active = source;
          source.buffer = buffer;
          source.connect(audio.destination);
          await new Promise<void>((resolve) => {
            source.onended = () => resolve();
            source.start();
          });
        })
        .catch(() => {
          if (generation === token) error("语音播放失败，请看文字回复");
        })
        .finally(() => {
          if (generation === token) {
            active = undefined;
            update(false);
          }
        });
    },
  };
}
