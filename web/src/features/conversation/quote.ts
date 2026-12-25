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

export type Quote = MessageQuote | DocumentQuote;

function serializeOne(quote: Quote): string {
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

export function splitQuotes(content: string): { body: string; quotes: Quote[] } {
  const quotes: Quote[] = [];
  let rest = content;
  const blockPattern =
    /^> (?:\[(我|Konden)\]\(#message-(\d+)\)|\[文档：([^\]]+)\])\n((?:> [^\n]*(?:\n|$))+)(?:\n|$)/;

  while (true) {
    const match = blockPattern.exec(rest);
    if (!match) break;
    const rawLines = match[4].replace(/\n$/, "").split("\n").map((line) => line.replace(/^> /, ""));
    const commentIndex = rawLines.findIndex((line) => line.startsWith("— "));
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
      quotes.push({
        kind: "document",
        fileName: match[3],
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
