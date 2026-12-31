// The AudioContext resamples to 16 kHz and the node mixes down to mono.
class DictationPCM extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.frame = new DataView(new ArrayBuffer(options?.processorOptions?.frameBytes ?? 6400));
    this.used = 0;
    this.finished = false;
    this.port.onmessage = () => {
      this.finished = true;
      this.port.postMessage(this.frame.buffer.slice(0, this.used));
    };
  }

  process([input]) {
    if (this.finished) return false;
    if (!input[0]) return true;
    for (const sample of input[0]) {
      this.frame.setInt16(this.used, Math.max(-32768, Math.min(32767, Math.round(sample * 32768))), true);
      this.used += 2;
      if (this.used === this.frame.byteLength) {
        this.port.postMessage(this.frame.buffer);
        this.used = 0;
      }
    }
    return true;
  }
}
registerProcessor("dictation-pcm", DictationPCM);
