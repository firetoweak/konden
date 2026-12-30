import { createContext, type ReactNode } from "react";
import { isWorkspacePath, targetFromLink, type WorkspaceTarget } from "./workspace";
import type { SourceRange } from "../../nim/location";

type FileReference = { path: string; absolute: boolean; lines?: SourceRange };
export type Reference = URL | WorkspaceTarget | FileReference;
export type OpenReference = (target: Reference, external?: boolean) => void;
export const ReferenceContext = createContext<{ visit: OpenReference; result: ReactNode } | undefined>(undefined);

export function referenceFromLink(href: string): Reference | undefined {
  if (/^https?:\/\//i.test(href)) return URL.canParse(href) ? new URL(href) : undefined;
  if (href.startsWith("#")) return targetFromLink(href);
  const match = /^([^?#]+)(?:#L([1-9]\d*)(?:-L([1-9]\d*))?)?$/.exec(href);
  if (!match || /%2f|%5c/i.test(match[1])) return;
  let path: string;
  try {
    path = decodeURIComponent(match[1].replace(/^file:\/\/(?=\/)/i, ""));
  } catch (error) {
    if (error instanceof URIError) return;
    throw error;
  }
  path = path.replace(/^\/(?=[a-z]:\/)/i, "").replace(/^\.\//, "");
  const root = /^(?:[a-z]:)?\//i.exec(path)?.[0] ?? "";
  if (!isWorkspacePath(path.slice(root.length))) return;
  const file = { path, absolute: !!root };
  if (!match[2]) return file;
  const start = Number(match[2]), end = Number(match[3] ?? match[2]);
  if (Number.isSafeInteger(end) && start <= end) return { ...file, lines: { start, end } };
}

export function ReferenceLink({ target, open, children }: {
  target: Reference; open?: OpenReference; children: ReactNode;
}) {
  if (target instanceof URL) {
    const desktop = open && window.workBrowser;
    return <a href={target.href} target="_blank" rel="noreferrer"
      title={desktop ? "在工作区打开 · Ctrl / ⌘ 单击用系统浏览器打开\n" + target.href : undefined}
      onClick={desktop ? event => {
        event.preventDefault();
        open(target, event.ctrlKey || event.metaKey);
      } : undefined}>{children}</a>;
  }
  if (!open) return <>{children}</>;
  const lines = "lines" in target && target.lines;
  const location = lines ? (lines.start === lines.end ? "第 " + lines.start + " 行" : "第 " + lines.start + "–" + lines.end + " 行") : "";
  return <button type="button" className="workspace-link" title={["在工作区打开", target.path, location].filter(Boolean).join(" · ")}
    onClick={() => open(target)}>{children}</button>;
}
