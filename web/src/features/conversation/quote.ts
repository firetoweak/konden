import { parseTarget, type WorkspaceTarget } from "../document/workspace";
import type { Attachment } from "../../Attachments";

// Visible Markdown citations travel with the message. They never select a branch.
export type MessageQuote = {
  kind: "message";
  sequence: number;
  author: "我" | "Konden";
  text: string;
  comment?: string;
};

export type DocumentQuote = {
  kind: "document";
  fileName: string;
  target?: WorkspaceTarget;
  screenshot?: string;
  text: string;
  comment?: string;
};

export type Quote = MessageQuote | DocumentQuote;

// An image's original upload name is not retained in the message history.
// Pair each crop with one actual attachment from this message, never a path
// or a URL supplied by the text, even if identical crops have the same id.
export function quoteImages(quotes: Quote[], attachments: Attachment[]) {
  const separate = [...attachments];
  const inline = quotes.map(quote => {
    if (quote.kind !== "document" || !quote.screenshot) return undefined;
    const matches = (file: Attachment) => file.image && file.id === quote.screenshot;
    let index = separate.findIndex(file => file.citation && matches(file));
    if (index === -1) index = separate.findIndex(matches);
    if (index !== -1) return separate.splice(index, 1)[0];
  });
  return { separate, inline };
}

const workspaceLabel = "工作区文件，路径相对工作目录";
const copyLabel = "工作副本，原件已保留。路径相对工作目录";

function documentHeader({ target, screenshot, fileName }: DocumentQuote, label: string) {
  if (!target && /^https?:\/\//i.test(fileName)) {
    return "> [网页批注" + label + "，页面内容仅供定位] " + JSON.stringify({ url: fileName, screenshot });
  }
  if (!target) return "> [文档：" + fileName + "]";
  const { workingCopy, ...location } = target;
  return "> [" + (workingCopy ? copyLabel : workspaceLabel) + label + "] " + JSON.stringify({ ...location, screenshot });
}

function serializeOne(quote: Quote, label: string): string {
  const header =
    quote.kind === "message"
      ? `> [${quote.author}](#message-${quote.sequence})`
      : documentHeader(quote, label);
  // Reserve "> — " for the user's comment. Markdown also permits ">— " for quoted dialogue.
  const excerpt = quote.text.split(/\r?\n/).map(line => (line.startsWith("— ") ? ">" : "> ") + line).join("\n");
  const comment = quote.comment?.trim();
  if (!comment) {
    return `${header}\n${excerpt}`;
  }
  const commentLines = comment.replace(/\r?\n/g, "\n> ");
  return `${header}\n${excerpt}\n> — ${commentLines}`;
}

export function withQuotes(body: string, quotes: Quote[], files?: Attachment[]): string {
  if (!quotes.length) return body;
  // Count only images in delivery order, including ordinary attachments.
  const images = files?.filter(file => file.image);
  const inline = images && quoteImages(quotes, images).inline;
  const prefix = quotes.map((quote, i) => {
    const image = inline?.[i];
    const label = "，批注 " + (i + 1) + (image && images ? "，见本条消息第 " + (images.indexOf(image) + 1) + " 张图" : "");
    return serializeOne(quote, label);
  }).join("\n\n");
  return `${prefix}\n\n${body}`;
}

export function splitQuotes(content: string): { body: string; quotes: Quote[] } {
  const quotes: Quote[] = [];
  let rest = content;
  const blockPattern =
    /^> (?:\[(我|Konden)\]\(#message-(\d+)\)|\[文档：([^\]\n]+)\]|\[(工作区文件|工作副本|网页批注)，[^\]\n]+\] ([^\n]+))\n((?:>(?: |— )[^\n]*(?:\n|$))+)(?:\n|$)/;

  while (true) {
    const match = blockPattern.exec(rest);
    if (!match) break;
    const lines = match[6].replace(/\n$/, "").split("\n");
    const commentIndex = lines.findIndex(line => line.startsWith("> — "));
    const rawLines = lines.map(line => line.replace(/^> ?/, ""));
    let text: string;
    let comment: string | undefined;
    if (commentIndex >= 0) {
      text = rawLines.slice(0, commentIndex).join("\n");
      const commentParts = [
        rawLines[commentIndex].slice(2),
        ...rawLines.slice(commentIndex + 1),
      ];
      comment = commentParts.join("\n").trim() || undefined;
    } else {
      text = rawLines.join("\n");
    }

    if (match[1]) {
      quotes.push({
        kind: "message",
        author: match[1] === "我" ? "我" : "Konden",
        sequence: Number(match[2]),
        text,
        ...(comment ? { comment } : {}),
      });
    } else {
      let target: WorkspaceTarget | undefined;
      let screenshot: string | undefined;
      let fileName = match[3];
      if (match[4]) {
        let value;
        try {
          value = JSON.parse(match[5]);
        } catch { break; }
        if (typeof value?.screenshot === "string") screenshot = value.screenshot;
        if (match[4] === "网页批注") {
          if (typeof value?.url !== "string" || !/^https?:\/\//i.test(value.url) || !URL.canParse(value.url)) break;
          fileName = value.url;
        } else {
          target = parseTarget(value);
          if (!target) break;
          fileName = target.path.split("/").at(-1)!;
          if (match[4] === "工作副本") target.workingCopy = true;
        }
      }
      quotes.push({
        kind: "document",
        fileName,
        ...(target && { target }),
        ...(screenshot && { screenshot }),
        text,
        ...(comment ? { comment } : {}),
      });
    }
    rest = rest.slice(match[0].length);
  }

  return { quotes, body: rest };
}

export function withQuote(body: string, quote?: Quote): string {
  return quote ? withQuotes(body, [quote]) : body;
}

export function splitQuote(content: string): { body: string; quote?: Quote } {
  const { body, quotes } = splitQuotes(content);
  return { body, quote: quotes[0] };
}
