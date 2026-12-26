import { useEffect, useState } from "react";
import { AttachmentTile } from "./features/conversation/AttachmentTile";
import { IconDownload, IconFile, IconX } from "@tabler/icons-react";

export type Attachment = {
  id: string; name: string; image: boolean; mime?: string | null; size?: number;
  /** Draft-only origin. A manual upload may have the exact same pixels. */
  citation?: true;
};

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

async function load(id: string, mime?: string | null) {
  const response = await fetch("/api/attachments/" + encodeURIComponent(id), {headers: {"X-Konden": "1"}});
  if (!response.ok) throw new Error("附件读取失败");
  const blob = await response.blob();
  return URL.createObjectURL(mime ? blob.slice(0, blob.size, mime) : blob);
}

export function Material({file, remove, onPreview, inline = false}: {
  file: Attachment;
  inline?: boolean;
  remove?: () => void;
  onPreview?: (file: Attachment) => void;
}) {
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!file.image) return;
    let closed = false;
    let objectURL = "";
    load(file.id, file.mime).then(value => {
      if (closed) URL.revokeObjectURL(value);
      else { objectURL = value; setUrl(value); }
    }).catch(() => setFailed(true));
    return () => { closed = true; if (objectURL) URL.revokeObjectURL(objectURL); };
  }, [file.id, file.image, file.mime]);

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

  if (inline) return <span className="quote-image">
    {url ? <AttachmentTile src={url} name="选区截图"/> : failed ? "图片不可用" : "截图"}
  </span>;
  const crop = file.image && /^选区-\d+-\d+-\d+x\d+\.png$/.test(file.name);
  return <span className={crop ? "material clip-photo" : file.image ? "material photo" : "material"}>
    {file.image ? (url ? <AttachmentTile src={url} name={file.name}/> : file.name)
      : <button type="button" onClick={() => onPreview ? onPreview(file) : void download()}
        title={onPreview ? `预览 ${file.name}` : `下载 ${file.name}`}>
        <IconFile/><span>{file.name}</span>
        {file.size !== undefined && <small>{file.size < 1024 ? file.size + " B" : Math.ceil(file.size / 1024) + " KB"}</small>}
      </button>}
    {!file.image && onPreview && !remove && <button type="button" className="file-download"
      title={`下载 ${file.name}`} aria-label={`下载 ${file.name}`} onClick={download}><IconDownload size={16}/></button>}
    {file.image && url && !remove && <a className="download" href={url} download={file.name}
      title="下载原图" aria-label={"下载 " + file.name}><IconDownload size={18}/></a>}
    {failed && <span role="alert">无法读取</span>}
    {remove && <button type="button" aria-label={"移除 " + file.name} onClick={remove}><IconX/></button>}
  </span>;
}
