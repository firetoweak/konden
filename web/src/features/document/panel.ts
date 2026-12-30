import { flushSync } from "react-dom";
import type { RefObject } from "react";
import type { Attachment } from "../../Attachments";
import { request } from "../../request";
import { docFromAttachment, type WorkbenchDoc } from "./preview";
import type { WorkspaceListing } from "./DirectoryEntries";
import { isHtml, workspaceFile, type FileAction, type PanelCommand, type PanelState } from "./workspace";

export type PaneHandle = {
  drafts: Record<string, "dirty" | "pending">;
  launcher(path: string, query: string, chooseLocal?: boolean): void;
  file(key: string, action: FileAction): Promise<unknown>;
};

type Controls = {
  pane: RefObject<PaneHandle | null>;
  docs: WorkbenchDoc[];
  active: string;
  visible: boolean;
  width: number;
  attachments: Attachment[];
  show(key?: string): void;
  hide(): void;
  resize(width: number): void;
  update(docs: WorkbenchDoc[]): void;
  close(key: string): void;
  realtime(enabled?: boolean): { enabled: boolean; watch: boolean };
};

export async function operatePanel(command: PanelCommand, ui: Controls) {
  const { pane, docs, active, visible, width, attachments } = ui;
  const drafts = pane.current?.drafts ?? {};
  const byKey = (key?: string) => docs.find((doc) => doc.key === key);
  const state = (): PanelState => ({
    visible,
    width,
    launcher: visible && active === "launcher",
    active: visible ? byKey(active)?.key : undefined,
    tabs: docs.map((doc) => ({
      tab: doc.key,
      title: doc.name,
      draft: drafts[doc.key],
      ...(doc.source === "browser"
        ? { kind: "web" as const, opener: doc.opener }
        : {
            kind: isHtml(doc.name) ? ("html" as const) : ("document" as const),
            path: doc.source === "workspace" ? doc.path : undefined,
          }),
    })),
  });
  // Mutations return their receipts. The caller reads the committed tab list afterwards.
  switch (command.operation) {
    case "realtime": {
      let result;
      flushSync(() => {
        result = ui.realtime(command.enabled);
      });
      return { realtime: result };
    }
    case "close": {
      const closed: string[] = [];
      const skipped: { tab: string; reason: string }[] = [];
      for (const tab of new Set(Array.isArray(command.tab) ? command.tab : [command.tab])) {
        const reason = !byKey(tab)
          ? "标签已关闭或不存在"
          : drafts[tab] === "pending"
            ? "文件正在处理"
            : drafts[tab]
              ? "有未保存的修改"
              : undefined;
        if (reason) skipped.push({ tab, reason });
        else {
          flushSync(() => ui.close(tab));
          closed.push(tab);
        }
      }
      return { closed, skipped };
    }
    case "panel": {
      const { move, width, visible } = command;
      const reordered = docs.slice();
      if (move) {
        const source = reordered.findIndex((doc) => doc.key === move.tab);
        if (source < 0) throw Error("标签已关闭或不存在。");
        if (move.position > docs.length) throw Error("目标位置超过了标签总数。");
        reordered.splice(move.position - 1, 0, ...reordered.splice(source, 1));
      }
      flushSync(() => {
        if (move) ui.update(reordered);
        if (width !== undefined) ui.resize(width);
        if (visible) ui.show();
        if (visible === false) ui.hide();
      });
      return {};
    }
    case "files": {
      const directory = command.directory === "." ? "" : (command.directory ?? "");
      const query = command.query ?? "";
      if (command.foreground || command.chooseLocal) {
        flushSync(() => ui.show("launcher"));
        pane.current?.launcher(directory, query, command.chooseLocal);
        if (command.chooseLocal) return { requested: true };
      }
      const suffix = directory ? "?" + new URLSearchParams({ path: directory }) : "";
      const listing: WorkspaceListing = await (await request("workbench/files" + suffix)).json();
      const matches = (file: { name: string }) => file.name.toLowerCase().includes(query.trim().toLowerCase());
      return {
        directory: listing.path || ".",
        entries: listing.entries.filter(matches),
        attachments: attachments.filter(matches).map(({ id, name }) => ({ attachment: id, name })),
      };
    }
    case "view": {
      const { tab, operation, action, ...options } = command;
      const doc = byKey(tab);
      if (!doc || doc.source === "browser") throw Error("请指定已打开的文件标签。");
      flushSync(() => ui.show(tab));
      if (!pane.current) throw Error("文件尚未显示。");
      return { view: await pane.current.file(tab, options) };
    }
  }
  let target = byKey(command.tab);
  if (command.url && command.tab && !target) {
    target = { source: "browser", key: command.tab, name: new URL(command.url).host, url: command.url };
  } else if (command.path) {
    target = docs.find((doc) => doc.source === "workspace" && doc.path === command.path) ?? workspaceFile(command.path);
  } else if (command.attachment) {
    const file = attachments.find((item) => item.id === command.attachment);
    if (!file) throw Error("当前会话里找不到此附件。");
    target = docs.find((doc) => doc.source === "attachment" && doc.attachmentId === file.id) ?? docFromAttachment(file);
  } else if (command.tab && !target) throw Error("目标标签已关闭。");
  if (!target) return state();
  const doc = target;
  flushSync(() => {
    if (!docs.includes(doc)) ui.update([...docs, doc]);
    if (command.foreground !== false) ui.show(doc.key);
  });
  return { target: doc.key };
}
