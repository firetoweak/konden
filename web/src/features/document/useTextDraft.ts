import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { docFromLocalFile, MAX_TEXT_PREVIEW_BYTES } from "./preview";
import { docEndpoint, importCopy, type WorkspaceFile } from "./workspace";
import type { OpenFile } from "./useFileView";

export type TextContent = { status: "text"; text: string; bom: boolean; running?: string; version?: string };

// The editor owns undo and selection. Only a successful write moves the file's baseline.
export function useTextDraft(doc: OpenFile, content: TextContent | undefined,
  commit: (file: WorkspaceFile, text: TextContent) => void, notify: (message: string) => void) {
  const [draft, setDraft] = useState<string>();
  const [receipt, setReceipt] = useState("");
  const [pending, setPending] = useState(false);
  const [conflict, setConflict] = useState(false);
  const editing = draft !== undefined;
  const dirty = editing && draft !== content?.text;
  const protectedView = useRef(false);
  useLayoutEffect(() => { protectedView.current = editing || pending; }, [editing, pending]);

  useEffect(() => {
    if (!receipt) return;
    const timer = window.setTimeout(() => setReceipt(""), 2500);
    return () => window.clearTimeout(timer);
  }, [receipt]);

  function finish() {
    if (pending || (dirty && !window.confirm("放弃未保存的修改？"))) return false;
    setDraft(undefined);
    setConflict(false);
    notify("");
    setReceipt("");
    return true;
  }

  async function begin(initial?: string) {
    if (!content || pending || editing || (doc.source === "workspace" && doc.result?.snapshot)) return;
    notify("");
    setPending(true);
    try {
      if (doc.source !== "workspace") {
        const { file, version } = await importCopy(doc);
        commit(file, { ...content, version });
      }
      setDraft(initial ?? content.text);
      return true;
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error));
    } finally {
      setPending(false);
    }
  }

  async function save(copy = false, text = draft) {
    if (!content || text === undefined || !editing || pending || doc.source !== "workspace" || doc.result?.snapshot) return;
    if (!copy && (text === content.text || conflict)) return;
    const bytes = new TextEncoder().encode((content.bom ? "\uFEFF" : "") + text);
    if (bytes.length > MAX_TEXT_PREVIEW_BYTES) return notify("文件超过 2 MB，未保存。");
    notify("");
    setReceipt("");
    setPending(true);
    try {
      let file: WorkspaceFile;
      let version: string;
      if (copy) {
        const local = docFromLocalFile(new File([bytes], doc.name));
        const imported = await importCopy(local);
        file = { ...imported.file, key: doc.key };
        version = imported.version;
      } else {
        if (!content.version) throw new Error("无法确认文件版本，请另存为副本。");
        const response = await fetch(docEndpoint(doc)!, {
          method: "PUT", headers: { "X-Konden": "1", "If-Match": content.version, "Content-Type": "text/plain;charset=UTF-8" },
          body: bytes,
        });
        if (response.status === 412 || response.status === 404) {
          setConflict(true);
          return;
        }
        if (!response.ok) {
          const detail = response.headers.get("content-type")?.includes("application/json") && (await response.json()).detail;
          throw new Error(typeof detail === "string" ? detail : "保存失败，草稿已保留。");
        }
        const saved = response.headers.get("ETag");
        if (!saved) throw new Error("无法确认保存后的版本，请核对文件。");
        version = saved;
        file = { ...doc, result: undefined, size: bytes.length };
      }
      commit(file, { ...content, text, version });
      setConflict(false);
      setReceipt(copy ? "已另存并切换到 " + file.path : "已保存");
      return {path:file.path, version};
    } catch (error) {
      notify(error instanceof Error ? error.message : String(error));
    } finally {
      setPending(false);
    }
  }

  return { draft, editing, dirty, pending, conflict, protectedView, setDraft, begin, save, finish, receipt };
}
