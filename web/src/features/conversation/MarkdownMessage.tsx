import { lazy, memo, Suspense, useRef, type ReactNode } from "react";
import Markdown, { defaultUrlTransform, type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { useClipboard } from "@mantine/hooks";
import { IconArrowUpRight, IconCheck, IconCopy, IconFileTypeHtml } from "@tabler/icons-react";
import { AttachmentTile } from "./AttachmentTile";
import { isHtmlCard } from "../document/workspace";
import { ReferenceLink, referenceFromLink, type OpenReference } from "../document/ReferenceLink";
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
  img({src, alt}) {
    // An external image is only requested when the reader opens it.
    return typeof src === "string" && /^https?:\/\//i.test(src)
      ? <AttachmentTile remote key={src} src={src} name={alt || "图片"}/> : <>{alt}</>;
  },
  table({children}) {
    return <div className="table-scroll"><table>{children}</table></div>;
  },
};

export const MarkdownMessage = memo(function MarkdownMessage({text, openDocument, activePath}: {
  text: string; openDocument?: OpenReference; activePath?: string;
}) {
  const renderers: Components = {
    ...components,
    a({href, children}) {
      const target = href && referenceFromLink(href);
      if (!target) return <>{children}</>;
      if (openDocument && "version" in target && isHtmlCard(target)) {
        const name = target.path.split("/").at(-1)!;
        const title = typeof children === "string" && children.trim() && children !== "打开 HTML"
          ? children : name.replace(/\.html?$/i, "");
        const current = activePath === target.path;
        return <button aria-current={current || undefined} className="html-reply" type="button" title={(current ? "正在查看" : "在工作区打开") + " · " + target.path} aria-label={"打开 HTML " + name}
          onClick={() => openDocument(target)}>
          <IconFileTypeHtml size={28}/>
          <strong>{title}</strong>
          {current ? <IconCheck size={17}/> : <IconArrowUpRight size={17}/>}
        </button>;
      }
      return <ReferenceLink target={target} open={openDocument}>{children}</ReferenceLink>;
    },
  };
  return <div className="markdown">
    <Markdown remarkPlugins={[remarkGfm]} components={renderers}
      urlTransform={(url, key) => key === "href" && /^(?:file:\/\/\/|[a-z]:\/)/i.test(url) ? url : defaultUrlTransform(url)}
    >{text}</Markdown>
  </div>;
});
