import { useLayoutEffect, useState } from "react";
import { AddressBar } from "../../nim/AddressBar";
import { webAddress } from "../../nim/webQuote";
import { docFromWebAddress, type WorkbenchDoc } from "./preview";
import { fileVersion, isWorkspacePath, workspaceFile } from "./workspace";

export function HtmlAddress({ address, disabled, local, onOpenDoc, reload, notify }: {
  address: string;
  disabled: boolean;
  local: boolean;
  onOpenDoc: (doc: WorkbenchDoc) => void;
  reload: (signal: AbortSignal) => Promise<void>;
  notify: (error: string) => void;
}) {
  const [request, setRequest] = useState<AbortController>();
  useLayoutEffect(() => () => request?.abort(), [request]);

  async function visit(value: string) {
    const controller = new AbortController();
    const { signal } = controller;
    setRequest(controller);
    notify("");
    try {
      if (value === address) return await reload(signal);
      const url = webAddress(value);
      if (url) {
        if (!window.workBrowser) throw new Error("请在桌面端打开网址。");
        onOpenDoc(docFromWebAddress(url));
        return;
      }
      const path = value.replace(/\\/g, "/").replace(/^\.\//, "");
      if (!isWorkspacePath(path)) throw new Error("请填写工作区内的相对文件路径或有效的 HTTP(S) 网址。");
      if (path === address) return await reload(signal);
      const target = workspaceFile(path);
      await fileVersion(target, signal);
      if (!signal.aborted) onOpenDoc(target);
    } catch (error) {
      if (!signal.aborted) notify(error instanceof Error ? error.message : String(error));
    } finally {
      if (!signal.aborted) setRequest(undefined);
    }
  }

  return <AddressBar address={address} label="当前地址" disabled={disabled} loading={!!request}
    hint={window.workBrowser ? "工作区文件路径、网址或 localhost:端口" : "工作区文件路径"}
    refreshTitle={local ? "重新加载所选文件的预览" : "重新读取文件并刷新预览"}
    navigate={value => void visit(value)} reload={() => void visit(address)}/>;
}
