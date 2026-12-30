import type { Attachment } from "../../Attachments";
import { createClientId } from "../conversation/clientId";

export type PreviewKind = "markdown" | "html" | "code" | "pdf" | "image" | "binary" | "docx" | "pptx" | "xlsx";

export type AttachmentPreviewSpec = {
  kind: PreviewKind;
  language?: string;
  label: string;
};

export type WorkspaceResult = { version: string; snapshot?: string; task?: string };

export type WorkbenchDoc =
  | { key: string; source: "browser"; opener?: string; name: string; url: string; size?: never; mime?: never; image?: never }
  | {
      key: string;
      source: "attachment";
      name: string;
      size?: number;
      mime?: string | null;
      image?: boolean;
      attachmentId: string;
    }
  | {
      key: string;
      source: "workspace";
      workingCopy?: true;
      result?: WorkspaceResult;
      name: string;
      path: string;
      size?: number;
      mime?: string | null;
      image?: boolean;
    }
  | {
      key: string;
      source: "local";
      originalPath?: string;
      name: string;
      size?: number;
      mime?: string | null;
      image?: boolean;
      file: File;
    };

export const MAX_TEXT_PREVIEW_BYTES = 2 * 1024 * 1024;

export function docFromWebAddress(url: URL): WorkbenchDoc {
  return { source: "browser", key: "browser:" + createClientId(), name: url.host, url: url.href };
}

export function docFromAttachment(file: Attachment): WorkbenchDoc {
  return {
    key: "att:" + createClientId(),
    source: "attachment",
    name: file.name,
    size: file.size,
    mime: file.mime,
    image: file.image,
    attachmentId: file.id,
  };
}

export function docFromWorkspaceFile(entry: { name: string; path: string; size: number | null }): Extract<WorkbenchDoc, { source: "workspace" }> {
  return {
    key: `ws:${createClientId()}`,
    source: "workspace",
    name: entry.name,
    path: entry.path,
    size: entry.size ?? undefined,
  };
}

export function docFromLocalFile(file: File, originalPath?: string): Extract<WorkbenchDoc, { source: "local" }> {
  return {
    // Two files in different folders can have identical names, lengths and timestamps.
    key: "local:" + createClientId(),
    source: "local",
    originalPath,
    name: file.name,
    size: file.size,
    mime: file.type || null,
    image: file.type.startsWith("image/"),
    file,
  };
}

const CODE_EXTENSIONS: Record<string, { language: string; label: string }> = {
  ts: { language: "typescript", label: "TypeScript" },
  tsx: { language: "typescript", label: "TSX" },
  js: { language: "javascript", label: "JavaScript" },
  jsx: { language: "javascript", label: "JSX" },
  mjs: { language: "javascript", label: "JavaScript" },
  cjs: { language: "javascript", label: "JavaScript" },
  py: { language: "python", label: "Python" },
  json: { language: "json", label: "JSON" },
  yaml: { language: "yaml", label: "YAML" },
  yml: { language: "yaml", label: "YAML" },
  toml: { language: "ini", label: "TOML" },
  ini: { language: "ini", label: "INI" },
  cfg: { language: "ini", label: "配置" },
  css: { language: "css", label: "CSS" },
  scss: { language: "scss", label: "SCSS" },
  less: { language: "less", label: "LESS" },
  sql: { language: "sql", label: "SQL" },
  sh: { language: "bash", label: "Shell" },
  bash: { language: "bash", label: "Shell" },
  zsh: { language: "bash", label: "Shell" },
  ps1: { language: "powershell", label: "PowerShell" },
  xml: { language: "xml", label: "XML" },
  svg: { language: "xml", label: "SVG" },
  csv: { language: "plaintext", label: "CSV" },
  tsv: { language: "plaintext", label: "TSV" },
  txt: { language: "plaintext", label: "文本" },
  log: { language: "plaintext", label: "日志" },
  rs: { language: "rust", label: "Rust" },
  go: { language: "go", label: "Go" },
  java: { language: "java", label: "Java" },
  c: { language: "c", label: "C" },
  h: { language: "c", label: "C" },
  cpp: { language: "cpp", label: "C++" },
  hpp: { language: "cpp", label: "C++" },
  cs: { language: "csharp", label: "C#" },
  rb: { language: "ruby", label: "Ruby" },
  php: { language: "php", label: "PHP" },
  swift: { language: "swift", label: "Swift" },
  kt: { language: "kotlin", label: "Kotlin" },
  diff: { language: "diff", label: "Diff" },
  patch: { language: "diff", label: "Patch" },
};

const SPECIAL_NAMES: Record<string, { language: string; label: string }> = {
  makefile: { language: "makefile", label: "Makefile" },
  dockerfile: { language: "dockerfile", label: "Dockerfile" },
  ".gitignore": { language: "plaintext", label: "Git 忽略" },
  ".env": { language: "ini", label: "环境变量" },
};

const IMAGE_EXTENSIONS = new Set(["png", "jpg", "jpeg", "gif", "webp", "bmp", "ico"]);

export function classifyAttachment(
  name: string,
  mime?: string | null,
  isImage = false,
): AttachmentPreviewSpec {
  const normalizedMime = (mime ?? "").split(";")[0].trim().toLowerCase();
  const lower = name.trim().toLowerCase();
  const base = lower.split("/").pop() ?? lower;
  const dot = base.lastIndexOf(".");
  const ext = dot > 0 ? base.slice(dot + 1) : "";

  if (isImage || normalizedMime.startsWith("image/") || (ext && IMAGE_EXTENSIONS.has(ext))) {
    return { kind: "image", label: "图片" };
  }
  if (ext === "md" || ext === "markdown" || ext === "mdx" || normalizedMime === "text/markdown") {
    return { kind: "markdown", language: "markdown", label: "Markdown" };
  }
  if (ext === "html" || ext === "htm" || normalizedMime === "text/html") {
    return { kind: "html", language: "xml", label: "HTML" };
  }
  if (ext === "pdf" || normalizedMime === "application/pdf") {
    return { kind: "pdf", label: "PDF" };
  }
  if (ext === "docx" || ext === "pptx" || ext === "xlsx") {
    return { kind: ext, label: {docx:"Word", pptx:"PowerPoint", xlsx:"Excel"}[ext] };
  }
  if (SPECIAL_NAMES[base]) {
    return { kind: "code", ...SPECIAL_NAMES[base] };
  }
  if (ext && CODE_EXTENSIONS[ext]) {
    return { kind: "code", ...CODE_EXTENSIONS[ext] };
  }
  if (normalizedMime.startsWith("text/") || normalizedMime === "application/json") {
    return {
      kind: "code",
      language: normalizedMime === "application/json" ? "json" : "plaintext",
      label: normalizedMime === "application/json" ? "JSON" : "文本",
    };
  }
  return { kind: "binary", label: ext ? ext.toUpperCase() : "文件" };
}

export function formatDocumentCitation(
  fileName: string,
  selectedText: string,
  existingBody: string,
): string {
  const cleaned = selectedText.trim();
  if (!cleaned) return existingBody;
  const block = `> [文档：${fileName}]\n> ${cleaned.replace(/\r?\n/g, "\n> ")}\n\n`;
  if (!existingBody.trim()) return block;
  return existingBody.endsWith("\n") ? `${existingBody}\n${block}` : `${existingBody}\n\n${block}`;
}

export function formatFileSize(size?: number): string {
  if (size === undefined) return "";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${Math.ceil(size / 1024)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}
