// A visible Markdown citation travels with the message. It never selects a branch.
export type Quote = {sequence: number; author: "我" | "Konden"; text: string};

export function withQuote(body: string, quote?: Quote) {
  if (!quote) return body;
  return `> [${quote.author}](#message-${quote.sequence})\n> ${quote.text.replace(/\r?\n/g, "\n> ")}\n\n${body}`;
}

export function splitQuote(content: string): {body: string; quote?: Quote} {
  const match = /^> \[(我|Konden)\]\(#message-(\d+)\)\n((?:> [^\n]*\n)+)\n/.exec(content);
  if (!match) return {body: content};
  return {
    quote: {
      author: match[1] === "我" ? "我" : "Konden",
      sequence: Number(match[2]),
      text: match[3].slice(0,-1).replace(/^> /gm, ""),
    },
    body: content.slice(match[0].length),
  };
}
