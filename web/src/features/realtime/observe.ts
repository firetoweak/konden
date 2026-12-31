import type { WorkbenchDoc } from "../document/preview";
import { isHtml } from "../document/workspace";

export type Sample = {
  serial: number;
  busy: boolean;
  userActive?: boolean;
  gesture?: string;
  at?: number;
  pointer?: string;
  signature?: string;
  url?: string;
  title?: string;
};
export type Snapshot = {
  busy?: boolean;
  screenshot?: string;
  text?: string;
  viewport?: number[];
  elements?: { id: number; label: string; role: string; disabled?: boolean; outside?: boolean; center?: [number, number] }[];
};
export type Scene = {
  tab?: string;
  title: string;
  visible_text: string;
  pointer: string;
  observed_at: string;
  change: string;
};
export type Focus = { doc?: WorkbenchDoc; visible: boolean; keys: string };
export const empty = (): Scene => ({
  title: "",
  visible_text: "",
  pointer: "",
  observed_at: new Date().toISOString(),
  change: "",
});

function kindOf(doc?: WorkbenchDoc) {
  if (doc?.source === "browser") return "web";
  if (doc && isHtml(doc.name)) {
    const frame = document.querySelector<HTMLIFrameElement>(
      ".nim-document:not([hidden]) .doc-running:not([hidden]) iframe.doc-html-frame"
    );
    if (frame?.name === doc.key) return "html";
  }
  return "file";
}

// Read actionable targets only for a notification, using the same ids as workspace_act.
export async function captureScene(scene: Scene, focus: () => Focus) {
  const { doc } = focus();
  if (!scene.tab || doc?.key !== scene.tab) return scene;
  const kind = kindOf(doc);
  const bounds =
    kind === "file"
      ? document.querySelector(".nim-document:not([hidden]) .doc-body")?.getBoundingClientRect()
      : undefined;
  const frame = await window.workBrowser!.snapshot(scene.tab, kind, bounds?.toJSON());
  if (frame.busy || focus().doc?.key !== scene.tab || kindOf(doc) !== kind) return scene;
  const { elements, viewport, screenshot } = frame;
  return { ...scene, visible_text: frame.text?.slice(0, 1700) ?? scene.visible_text, elements, viewport, screenshot };
}

// Sampling and coalescing do not call the model. Only committed changes leave this window.
export function observe(
  focus: () => Focus,
  latest: (s: Scene) => void,
  deliver: (s: Scene, first: boolean) => void,
  fail: () => void
) {
  let previous:
    | {
        keys: string;
        tab?: string;
        url?: string;
        version?: string;
        signature: string;
        serial: number;
        visible: boolean;
      }
    | undefined;
  let seen = Date.now(),
    timer = 0,
    closed = false;
  let candidate = "",
    since = 0,
    cooldownUntil = 0;
  async function poll() {
    const { doc, visible, keys } = focus();
    const tab = doc?.key;
    const kind = kindOf(doc);
    const snap = await window.workBrowser!.scene(tab ?? "", kind);
    if (closed || snap.busy || tab !== focus().doc?.key || kindOf(doc) !== kind) return;
    const file = document.querySelector<HTMLElement>(".nim-document:not([hidden])");
    const version = file?.dataset.version;
    const title = (snap.title || doc?.name || (visible ? "工作区文件列表" : "工作面板已收起")).slice(0, 230);
    const text = (
      kind === "file" && file && !file.dataset.editing
        ? (file.querySelector<HTMLElement>(".doc-body")?.innerText ?? "")
        : ""
    ).slice(0, 1700);
    const scene: Scene = { ...empty(), tab, title, visible_text: text, pointer: (snap.pointer ?? "").slice(0, 180) };
    latest(scene);
    const signature = snap.signature ?? text;
    const next = { tab, keys, visible, version, signature, serial: snap.serial, url: snap.url };
    const gesture = (snap.at ?? 0) > seen;
    if (gesture) {
      seen = snap.at!;
      scene.observed_at = new Date(seen).toISOString();
    }
    if (!previous) {
      previous = next;
      deliver(scene, true);
      if (gesture) deliver({ ...scene, change: snap.gesture! }, false);
      return;
    }
    const old = previous;
    previous = next;
    if (old.serial !== snap.serial && !gesture) {
      candidate = "";
      cooldownUntil = 0;
      return;
    }
    const event = gesture
      ? snap.gesture
      : old.tab !== tab || old.visible !== visible
        ? "当前展示的标签变化"
        : old.keys !== keys
          ? "工作区标签增减"
          : old.url !== snap.url
            ? "页面跳转"
            : version && old.version && old.version !== version
              ? "文件版本更新"
              : "";
    if (event) {
      cooldownUntil = 0;
      candidate = "";
      if (!snap.userActive || !gesture) deliver({ ...scene, change: event.slice(0, 340) }, false);
    } else if (snap.userActive) {
      // Never capture or wake the model while the user is actively selecting text or typing in the page.
      candidate = "";
    } else if (signature && old.signature !== signature) {
      candidate = signature;
      since = Date.now();
    } else if (candidate && candidate === signature && Date.now() - since > 1100 && Date.now() >= cooldownUntil) {
      // Allow repeated settled content updates (e.g. streaming responses) with a cooldown
      // so timers do not spam while multi-stage async page updates are never dropped.
      cooldownUntil = Date.now() + 4000;
      candidate = "";
      deliver({ ...scene, change: "页面可见内容更新" }, false);
    }
  }
  let reading = false,
    urgent = false;
  async function loop() {
    if (closed) return;
    clearTimeout(timer);
    if (reading) {
      urgent = true;
      return;
    }
    reading = true;
    try {
      await poll();
    } catch {
      if (!closed) fail();
    }
    reading = false;
    if (!closed) timer = window.setTimeout(loop, urgent ? 0 : 120);
    urgent = false;
  }
  const unsubscribe = window.workBrowser!.onInput(() => void loop());
  void loop();
  return () => {
    closed = true;
    unsubscribe();
    clearTimeout(timer);
  };
}
