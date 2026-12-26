import { MantineProvider } from "@mantine/core";
import { useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { FileView } from "./FileView";
import type { FileHandle } from "./useFileView";
import { saveResult, workspaceFile, type WorkspaceFile } from "./workspace";

// This renderer only owns one independent preview. There is no conversation
// subscription, composer, native file picker or connection to the user's DOM.
export function AgentView() {
  const [doc, setDoc] = useState<WorkspaceFile>();
  const view = useRef<FileHandle>(null);
  useLayoutEffect(() => window.workBrowser?.onDocument(async command => {
    if (command.action !== "open" && command.action !== "prepare") return { error: "请指定要查看的工作区文件。" };
    try {
      const { path, version, snapshot, task, page, rect, zoom, offset, anchor } = command;
      const opened = workspaceFile(path, command.action === "open" && version ? { snapshot, version, task } : undefined);
      flushSync(() => setDoc({ ...opened, key: crypto.randomUUID() }));
      const result = await view.current!.seek({ page, rect, zoom, offset, anchor, version });
      if (version && version !== result.version) return { error: "文件已更新，请用 workspace_inspect 指定 path 核对最新版。" };
      const position = rect && !anchor ? { ...result, page: page ?? result.page, rect } : result;
      if (command.action === "open") return position;
      const receipt = await saveResult(path, result.version, task);
      return { ...position, ...receipt };
    } catch (error) {
      return { error: error instanceof Error ? error.message : String(error) };
    }
  }), []);
  return <MantineProvider forceColorScheme="light">
    <div className="agent-preview">
      {doc && <FileView key={doc.key} doc={doc} visible view={view} agent onCite={() => {}} />}
    </div>
  </MantineProvider>;
}
