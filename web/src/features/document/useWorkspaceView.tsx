import { useCallback, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { IconX } from "@tabler/icons-react";
import { fileVersion, isHtml, workspaceFile, type DocumentCommand, type DocumentResult, type PanelCommand, type PanelState } from "./workspace";
import type { FileHandle } from "./useFileView";
import { request } from "../../request";
import { docFromLocalFile, docFromWebAddress, type WorkbenchDoc } from "./preview";
import type { Reference } from "./ReferenceLink";

async function absoluteFile(path: string, tabs: WorkbenchDoc[], current: () => boolean) {
  const existing = tabs.find(tab => tab.source === "local" && tab.originalPath === path);
  if (existing) return existing;
  const response = await request("workbench/relative?" + new URLSearchParams({ path }));
  const relative: string | null = await response.json();
  if (relative !== null) return workspaceFile(relative);
  if (!current()) return;
  if (!window.workBrowser) throw new Error("工作区外的文件请在桌面端确认打开。");
  const [selected] = await window.workBrowser.chooseFiles(path);
  if (!selected) return;
  const { bytes, name, type, lastModified } = selected;
  return docFromLocalFile(new File([bytes], name, { type, lastModified }), path);
}

export function useWorkspaceView(open: (doc: WorkbenchDoc) => void, canShow: boolean, active?: WorkbenchDoc, tabs: WorkbenchDoc[] = [], panel?: (command: PanelCommand)=>Promise<PanelState | Record<string,unknown>>) {
  const activePath = active?.source === "workspace" ? active.path : undefined;
  const view = useRef<FileHandle>(null);
  const [notice, setNotice] = useState("");
  const revision = useRef(0);
  const timer = useRef<number | undefined>(undefined);
  const cancel = useCallback(() => {
    revision.current++;
    window.clearTimeout(timer.current);
  }, []);
  // Leaving a file cancels even a refresh already reading it, including switching away and back.
  useLayoutEffect(() => cancel, [cancel, active?.key, canShow]);

  const dispatch = useEffectEvent((command: PanelCommand) => panel!(command));
  const receive = useEffectEvent(async (command: DocumentCommand): Promise<DocumentResult | PanelState> => {
    if (command.action === "panel") {
      if (!panel) return {error:"工作区未连接"};
      try {
        if (!command.operation && command.path &&
            !tabs.some(doc=>doc.source==="workspace" && doc.path===command.path)) {
          await fileVersion(workspaceFile(command.path));
        }
        const result = await dispatch(command);
        if ("tabs" in result) return result as PanelState;
        return {...result,...await dispatch({action:"panel"}) as PanelState};
      }
      catch (error) { return {error:error instanceof Error ? error.message : String(error)}; }
    }
    if (command.action === "present") {
      const { action, locate, replaces, ...position } = command;
      const card = { ...position, delivery: "card" } as const;
      if (!canShow || (activePath && activePath !== position.path && activePath !== replaces)) return card;
      if (!activePath) flushSync(() => open(workspaceFile(position.path, position)));
      cancel();
      const id = revision.current;
      const current = () => id === revision.current;
      async function refresh(): Promise<DocumentResult> {
        if (!current()) return card;
        try {
          const shown = await view.current?.show(position, { idle: current, locate });
          if (!current()) return card;
          if (shown) return { ...position, delivery: activePath ? "current" : "opened" };
          // Only retry while this exact view has an outstanding interaction.
          if (view.current?.busy()) {
            timer.current = window.setTimeout(() => void refresh(), 250);
            return { ...position, delivery: "deferred" };
          }
        } catch (error) {
          if (current()) setNotice(error instanceof Error ? error.message : String(error));
        }
        return card;
      }
      setNotice("");
      return refresh();
    }
    if (command.action !== "inspect") return { error: "请在独立预览中操作。" };
    if (!view.current) return { error: "用户当前没有正在查看的工作区文档，可按相对路径打开文件。" };
    try { return view.current.read(); }
    catch (error) { return { error: error instanceof Error ? error.message : String(error) }; }
  });
  useEffect(() => window.workBrowser?.onDocument?.(command => receive(command)), []);

  const visit = useCallback(async (target: Reference, external = false) => {
    setNotice("");
    cancel();
    let id = revision.current;
    const current = () => id === revision.current;
    try {
      if (target instanceof URL) {
        if (external) await window.workBrowser!.openExternal(target.href);
        else open(docFromWebAddress(target));
        return;
      }
      if ("absolute" in target) {
        const file = target.absolute ? await absoluteFile(target.path, tabs, current) : workspaceFile(target.path);
        if (!file || !current()) return;
        flushSync(() => open(file));
        view.current?.locateLines(target.lines);
        return;
      }
      flushSync(() => open({ ...workspaceFile(target.path, target.snapshot ? target : undefined), workingCopy: target.workingCopy }));
      id = revision.current;
      const handle = view.current;
      if (!handle) return;
      if (target.snapshot || isHtml(target.path)) {
        await handle.show(target, { locate: true });
        return;
      }
      const position = await handle.seek(target);
      if (current() && position.version !== target.version) setNotice("文件已更新，正在查看最新版本。");
    } catch (error) {
      if (current()) setNotice(error instanceof Error ? error.message : String(error));
    }
  }, [open, cancel, tabs]);

  const result = notice && <div className="workspace-result" role="status">
    <span>{notice}</span>
    <button type="button" aria-label="收起工作区提示" title="收起工作区提示" onClick={() => setNotice("")}>
      <IconX/>
    </button>
  </div>;
  return { view, visit, result };
}
