import { useCallback, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { IconX } from "@tabler/icons-react";
import { isHtml, workspaceFile, type DocumentCommand, type DocumentResult, type WorkspaceFile, type WorkspaceTarget } from "./workspace";
import type { FileHandle } from "./useFileView";

export function useWorkspaceView(open: (doc: WorkspaceFile) => void, canShow: boolean, active?: WorkspaceFile) {
  const activePath = active?.path;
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

  const receive = useEffectEvent(async (command: DocumentCommand): Promise<DocumentResult> => {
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

  const visit = useCallback(async (target: WorkspaceTarget) => {
    setNotice("");
    cancel();
    flushSync(() => open({ ...workspaceFile(target.path, target.snapshot ? target : undefined), workingCopy: target.workingCopy }));
    const current = view.current;
    if (!current) return;
    try {
      if (target.snapshot || isHtml(target.path)) {
        await current.show(target, { locate: true });
        return;
      }
      const position = await current.seek(target);
      if (position.version !== target.version) setNotice("文件已更新，正在查看最新版本。");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : String(error));
    }
  }, [open, cancel]);

  const result = notice && <div className="workspace-result" role="status">
    <span>{notice}</span>
    <button type="button" aria-label="收起工作区提示" title="收起工作区提示" onClick={() => setNotice("")}>
      <IconX/>
    </button>
  </div>;
  return { view, visit, result };
}
