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
  text: string;
  comment?: string;
};

export type ElementQuote = {
  kind: "element";
  url: string;
  selector: string;
  text: string;
  xpath?: string;
  htmlSnippet?: string;
  styles?: Record<string, string>;
  consoleErrors?: string[];
  networkFailures?: string[];
  comment?: string;
};

export type Quote = MessageQuote | DocumentQuote | ElementQuote;

function oneLine(value: string): string {
  return value.replace(/\s+/g, " ").trim();
}

function serializeOne(quote: Quote): string {
  if (quote.kind === "element") {
    const header = `> [网页元素：${oneLine(quote.url)} | ${oneLine(quote.selector)}]`;
    const lines: string[] = [];
    const text = oneLine(quote.text);
    if (text) lines.push(`> 文本：${text}`);
    if (quote.xpath) lines.push(`> XPath：${oneLine(quote.xpath)}`);
    if (quote.htmlSnippet) lines.push(`> HTML：${oneLine(quote.htmlSnippet)}`);
    if (quote.styles && Object.keys(quote.styles).length > 0) {
      const stylePairs = Object.entries(quote.styles)
        .filter(([, v]) => v !== "")
        .map(([k, v]) => `${k}=${oneLine(v)}`);
      if (stylePairs.length) lines.push(`> 样式：${stylePairs.join("; ")}`);
    }
    if (quote.consoleErrors?.length) {
      lines.push(`> 控制台报错：${quote.consoleErrors.slice(-3).map(oneLine).join(" | ")}`);
    }
    if (quote.networkFailures?.length) {
      lines.push(`> 请求失败：${quote.networkFailures.slice(-3).map(oneLine).join(" | ")}`);
    }
    if (!lines.length) {
      lines.push(`> 文本：${oneLine(quote.selector)}`);
    }
    const comment = quote.comment?.trim();
    if (comment) {
      const commentLines = comment.replace(/\r?\n/g, "\n> ");
      lines.push(`> — ${commentLines}`);
    }
    return `${header}\n${lines.join("\n")}`;
  }

  const header =
    quote.kind === "message"
      ? `> [${quote.author}](#message-${quote.sequence})`
      : `> [文档：${quote.fileName}]`;
  const excerpt = quote.text.replace(/\r?\n/g, "\n> ");
  const comment = quote.comment?.trim();
  if (!comment) {
    return `${header}\n> ${excerpt}`;
  }
  const commentLines = comment.replace(/\r?\n/g, "\n> ");
  return `${header}\n> ${excerpt}\n> — ${commentLines}`;
}

export function withQuotes(body: string, quotes: Quote[]): string {
  if (!quotes.length) return body;
  const prefix = quotes.map(serializeOne).join("\n\n");
  return `${prefix}\n\n${body}`;
}

function parseElementQuote(url: string, selector: string, bodyLines: string[], comment?: string): ElementQuote {
  let text = "";
  let xpath: string | undefined;
  let htmlSnippet: string | undefined;
  let styles: Record<string, string> | undefined;
  let consoleErrors: string[] | undefined;
  let networkFailures: string[] | undefined;
  const fallback: string[] = [];

  for (const line of bodyLines) {
    if (line.startsWith("文本：")) {
      text = line.slice(3).trim();
    } else if (line.startsWith("XPath：")) {
      xpath = line.slice(6).trim() || undefined;
    } else if (line.startsWith("HTML：")) {
      htmlSnippet = line.slice(5).trim() || undefined;
    } else if (line.startsWith("样式：")) {
      const parsed: Record<string, string> = {};
      for (const pair of line.slice(3).split(";")) {
        const eq = pair.indexOf("=");
        if (eq > 0) {
          const k = pair.slice(0, eq).trim();
          const v = pair.slice(eq + 1).trim();
          if (k && v) parsed[k] = v;
        }
      }
      if (Object.keys(parsed).length) styles = parsed;
    } else if (line.startsWith("控制台报错：")) {
      const items = line.slice(6).split(" | ").map((s) => s.trim()).filter(Boolean);
      if (items.length) consoleErrors = items;
    } else if (line.startsWith("请求失败：")) {
      const items = line.slice(5).split(" | ").map((s) => s.trim()).filter(Boolean);
      if (items.length) networkFailures = items;
    } else if (line.trim()) {
      fallback.push(line.trim());
    }
  }

  return {
    kind: "element",
    url,
    selector,
    text: text || fallback.join(" ") || selector,
    ...(xpath ? { xpath } : {}),
    ...(htmlSnippet ? { htmlSnippet } : {}),
    ...(styles ? { styles } : {}),
    ...(consoleErrors ? { consoleErrors } : {}),
    ...(networkFailures ? { networkFailures } : {}),
    ...(comment ? { comment } : {}),
  };
}

export function splitQuotes(content: string): { body: string; quotes: Quote[] } {
  const quotes: Quote[] = [];
  let rest = content;
  const blockPattern =
    /^> (?:\[(我|Konden)\]\(#message-(\d+)\)|\[文档：([^\]]+)\]|\[网页元素：(.+?) \| (.+)\])\n((?:> [^\n]*(?:\n|$))+)(?:\n|$)/;

  while (true) {
    const match = blockPattern.exec(rest);
    if (!match) break;
    const rawLines = match[6].replace(/\n$/, "").split("\n").map((line) => line.replace(/^> /, ""));
    const commentIndex = rawLines.findIndex((line) => line.startsWith("— "));
    let contentLines: string[];
    let comment: string | undefined;
    if (commentIndex >= 0) {
      contentLines = rawLines.slice(0, commentIndex);
      const commentParts = [
        rawLines[commentIndex].slice(2),
        ...rawLines.slice(commentIndex + 1),
      ];
      comment = commentParts.join("\n").trim() || undefined;
    } else {
      contentLines = rawLines;
    }

    if (match[1]) {
      quotes.push({
        kind: "message",
        author: match[1] === "我" ? "我" : "Konden",
        sequence: Number(match[2]),
        text: contentLines.join("\n"),
        ...(comment ? { comment } : {}),
      });
    } else if (match[3]) {
      quotes.push({
        kind: "document",
        fileName: match[3],
        text: contentLines.join("\n"),
        ...(comment ? { comment } : {}),
      });
    } else {
      quotes.push(parseElementQuote(match[4], match[5], contentLines, comment));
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
