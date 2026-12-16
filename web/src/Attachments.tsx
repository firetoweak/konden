import { useEffect, useState } from "react";
import { IconFile, IconX } from "@tabler/icons-react";

export type Attachment = {id: string; name: string; image: boolean};

export function restoreFiles(draft: string): Attachment[] {
  return JSON.parse(localStorage.getItem(draft + ".files") ?? "[]");
}

export function saveFiles(draft: string, files: Attachment[]) {
  if (files.length) localStorage.setItem(draft + ".files", JSON.stringify(files));
  else localStorage.removeItem(draft + ".files");
}

export async function upload(file: File): Promise<Attachment> {
  const body = new FormData();
  body.append("file", file);
  const response = await fetch("/api/attachments", {method: "POST", headers: {"X-Konden": "1"}, body});
  if (!response.ok) throw new Error(response.status === 422 ? (await response.json()).detail : "上传失败，请重试。");
  return response.json();
}

async function load(id: string) {
  const response = await fetch("/api/attachments/" + encodeURIComponent(id), {headers: {"X-Konden": "1"}});
  if (!response.ok) throw new Error("附件读取失败");
  return URL.createObjectURL(await response.blob());
}

export function Material({file, remove}: {file: Attachment; remove?: () => void}) {
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!file.image) return;
    let closed = false;
    let objectURL = "";
    load(file.id).then(value => {
      if (closed) URL.revokeObjectURL(value);
      else { objectURL = value; setUrl(value); }
    }).catch(() => setFailed(true));
    return () => { closed = true; if (objectURL) URL.revokeObjectURL(objectURL); };
  }, [file.id, file.image]);

  async function download() {
    try {
      const link = document.createElement("a");
      link.href = await load(file.id);
      link.download = file.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      setFailed(false);
    } catch { setFailed(true); }
  }

  return <span className="material">
    {file.image ? <a href={url || undefined} target="_blank" rel="noreferrer">
      {url ? <img src={url} alt={file.name}/> : file.name}</a>
      : <button type="button" onClick={download}><IconFile/><span>{file.name}</span></button>}
    {failed && <span role="alert">无法读取</span>}
    {remove && <button type="button" aria-label={"移除 " + file.name} onClick={remove}><IconX/></button>}
  </span>;
}
