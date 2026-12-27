import { useState, type ReactNode } from "react";

export type WorkspaceListing = {
  root_name: string;
  path: string;
  parent: string | null;
  entries: { name: string; path: string; is_dir: boolean; size: number | null }[];
};

// Filter the complete listing first. Only the number of rendered rows is bounded.
const batch = 300;

export function DirectoryEntries({ entries, children }: {
  entries: WorkspaceListing["entries"];
  children: (entry: WorkspaceListing["entries"][number]) => ReactNode;
}) {
  const [shown, setShown] = useState(batch);
  return <>
    {entries.slice(0, shown).map(children)}
    {shown < entries.length && <button type="button" className="doc-file-row"
      onClick={() => setShown(n => n + batch)}>显示更多（剩余 {entries.length - shown} 项）</button>}
  </>;
}
