// @vitest-environment node
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";
import {expect, test} from "vitest";

test("AudioWorklet 跨渲染块保留 PCM16LE 样本，整包结束也发出空尾包", () => {
  const frames: Buffer[] = [];
  let processor: any;
  runInNewContext(readFileSync(new URL("../public/dictation-worklet.js", import.meta.url), "utf8"), {
    AudioWorkletProcessor: class {
      port = {postMessage(data: ArrayBuffer) { frames.push(Buffer.from(new Uint8Array(data))); }};
    },
    registerProcessor(_: string, Worklet: new () => unknown) { processor = new Worklet(); },
  });
  const block = new Float32Array(128);
  block.set([-1, 0, 0.5, 1]);
  for (let i = 0; i < 25; i++) processor.process([[block]]);
  processor.port.onmessage();
  expect(frames.map(f => f.length)).toEqual([6400, 0]);
  expect(frames[0].subarray(0, 8).toString("hex")).toEqual("008000000040ff7f");
  expect(processor.process([[block]])).toBe(false);
});
