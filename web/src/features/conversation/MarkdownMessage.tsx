import { lazy, memo, Suspense, useRef, type ReactNode } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { useClipboard } from "@mantine/hooks";
import { IconCheck, IconCopy } from "@tabler/icons-react";
import { AttachmentTile } from "./AttachmentTile";
import "./markdown.css";

const HighlightedCode = lazy(() => import("./HighlightedCode"));

function CodeBlock({children}: {children?: ReactNode}) {
  const pre = useRef<HTMLPreElement>(null);
  const clipboard = useClipboard({timeout:1500});
  const label = clipboard.copied ? "已复制" : "复制代码";
  return <div className="code-block">
    <pre ref={pre}>{children}</pre>
    <button type="button" aria-label={label} title={label}
      onClick={() => clipboard.copy(pre.current!.textContent.replace(/\n$/, ""))}>
      {clipboard.copied ? <IconCheck/> : <IconCopy/>}
    </button>
    {clipboard.error && <span role="alert">复制失败，请手动复制</span>}
  </div>;
}

const components: Components = {
  pre: CodeBlock,
  code({className, children}) {
    const language = className?.match(/^language-(\S+)/)?.[1];
    const plain = <code>{children}</code>;
    if (!language || typeof children !== "string") return plain;
    return <Suspense fallback={plain}><HighlightedCode text={children} language={language}/></Suspense>;
  },
  a({href, children}) {
    return href && /^https?:\/\//i.test(href)
      ? <a href={href} target="_blank" rel="noreferrer">{children}</a> : <>{children}</>;
  },
  img({src, alt}) {
    // An external image is only requested when the reader opens it.
    return typeof src === "string" && /^https?:\/\//i.test(src)
      ? <AttachmentTile remote key={src} src={src} name={alt || "图片"}/> : <>{alt}</>;
  },
  table({children}) {
    return <div className="table-scroll"><table>{children}</table></div>;
  },
};

export const MarkdownMessage = memo(function MarkdownMessage({text}: {text: string}) {
  return <div className="markdown">
    <Markdown remarkPlugins={[remarkGfm]} components={components}>{text}</Markdown>
  </div>;
});
