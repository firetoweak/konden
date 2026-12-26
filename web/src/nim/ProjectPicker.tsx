import { useEffect, useState } from "react";
import { IconArrowUp, IconFolder } from "@tabler/icons-react";

type Directory = {
  root_name: string;
  path: string;
  parent: string | null;
  entries: { name: string; path: string; is_dir: boolean }[];
  truncated?: boolean;
};

export function ProjectPicker({ origin, current, onSelect, onChooseLocal, onCancel }: {
  origin: string;
  current?: string;
  onSelect: (path: string | null) => void;
  onChooseLocal: () => void;
  onCancel: () => void;
}) {
  const [path, setPath] = useState("");
  const [listing, setListing] = useState<Directory>();
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setListing(undefined);
    setError("");
    void fetch("/api/workbench/files?" + new URLSearchParams({ path }), {
      headers: { "X-Konden": "1" }, signal: controller.signal, cache: "no-store",
    }).then(async response => {
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "无法打开目录");
      if (!controller.signal.aborted) setListing(data);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(reason.message);
    });
    return () => controller.abort();
  }, [path]);

  const folders = listing?.entries.filter(entry => entry.is_dir) ?? [];
  return <section className="nim-project" aria-label="关联项目">
    <strong>{origin}</strong>
    <p>请选择运行此页的项目目录。关联仅对本标签同源页面有效，不会自动共享网页。</p>
    {current && <div className="nim-project-current">
      <span>已关联 {current === "." ? "工作区根目录" : current}</span>
      <button type="button" onClick={() => onSelect(null)}>解除关联</button>
    </div>}
    <p>本机目录的完整路径会随批注发给 Konden，不会发送给网页。</p>
    <button type="button" className="nim-project-local" onClick={onChooseLocal}>选择本机项目…</button>
    <p>或选择工作区目录，批注只附相对路径。</p>
    {error ? <div role="alert">{error}</div> : !listing ? <p>读取目录中…</p> : <>
      <div className="nim-project-path">
        <button type="button" aria-label="上一级" disabled={listing.parent === null}
          onClick={() => setPath(listing.parent ?? "")}><IconArrowUp size={15}/></button>
        <span>{listing.root_name}{listing.path && "/" + listing.path}</span>
      </div>
      <div className="nim-project-list">
        {folders.map(folder => <button key={folder.path} type="button" onClick={() => setPath(folder.path)}>
          <IconFolder size={16} /> {folder.name}
        </button>)}
        {!folders.length && <p>没有子目录</p>}
        {listing.truncated && <p>当前目录仅显示部分条目。</p>}
      </div>
    </>}
    <footer>
      <button type="button" onClick={onCancel}>取消</button>
      <button type="button" disabled={!listing} onClick={() => listing && onSelect(listing.path || ".")}>关联此目录</button>
    </footer>
  </section>;
}
