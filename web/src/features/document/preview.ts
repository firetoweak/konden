import type { Attachment } from "../../Attachments";

export type PreviewKind = "markdown" | "html" | "code" | "pdf" | "image" | "binary";

export type AttachmentPreviewSpec = {
  kind: PreviewKind;
  language?: string;
  label: string;
};

export type WorkbenchDoc =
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
      name: string;
      path: string;
      size?: number;
      mime?: string | null;
      image?: boolean;
    }
  | {
      key: string;
      source: "local";
      name: string;
      size?: number;
      mime?: string | null;
      image?: boolean;
      file: File;
    };

export type WorkbenchBrowserTab = {
  key: "browser";
  source: "browser";
  name: string;
  url: string;
  navSeq: number;
};

export type WorkbenchTab = WorkbenchDoc | WorkbenchBrowserTab;

export const MAX_TEXT_PREVIEW_BYTES = 2 * 1024 * 1024;

export function browserTab(url = ""): WorkbenchBrowserTab {
  return {
    key: "browser",
    source: "browser",
    name: "浏览器",
    url,
    navSeq: url ? 1 : 0,
  };
}

export function docFromAttachment(file: Attachment): WorkbenchDoc {
  return {
    key: `att:${file.id}`,
    source: "attachment",
    name: file.name,
    size: file.size,
    mime: file.mime,
    image: file.image,
    attachmentId: file.id,
  };
}

export function docFromWorkspaceFile(entry: { name: string; path: string; size: number | null }): WorkbenchDoc {
  return {
    key: `ws:${entry.path}`,
    source: "workspace",
    name: entry.name,
    path: entry.path,
    size: entry.size ?? undefined,
  };
}

export function docFromLocalFile(file: File): WorkbenchDoc {
  return {
    key: `local:${file.name}:${file.size}:${file.lastModified}`,
    source: "local",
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

const FILE_LIKE_EXTENSIONS = new Set([
  "md", "markdown", "mdx", "html", "htm", "pdf", "txt", "log", "csv", "tsv",
  "json", "yaml", "yml", "toml", "ini", "cfg", "xml", "svg", "sql", "lock",
  "ts", "tsx", "js", "jsx", "mjs", "cjs", "py", "rs", "go", "java", "c", "h",
  "cpp", "hpp", "cs", "rb", "php", "swift", "kt", "sh", "bash", "zsh", "ps1",
  "css", "scss", "less", "png", "jpg", "jpeg", "gif", "webp", "bmp", "ico",
  "zip", "tar", "gz", "tgz", "rar", "7z", "diff", "patch", "env",
]);

export function parseQuickUrl(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed || /\s/.test(trimmed)) return null;
  if (/^https?:\/\//i.test(trimmed) || trimmed === "about:blank") return trimmed;
  if (/^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(\/.*)?$/i.test(trimmed)) return `http://${trimmed}`;
  const match = /^([a-z0-9-]+(?:\.[a-z0-9-]+)+)(:\d+)?(\/.*)?$/i.exec(trimmed);
  if (!match) return null;
  const host = match[1];
  const hasPortOrPath = Boolean(match[2] || match[3]);
  const lastLabel = host.split(".").pop()?.toLowerCase() ?? "";
  if (!hasPortOrPath && FILE_LIKE_EXTENSIONS.has(lastLabel)) return null;
  return `https://${trimmed}`;
}
