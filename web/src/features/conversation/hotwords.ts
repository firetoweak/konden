export const hotwordLimit = 60;

export function normalizeHotwords(lines: string[]) {
  const words = new Map<string, string>();
  for (const line of lines) {
    const word = line.trim();
    const key = word.toLowerCase();
    if (word && !words.has(key)) words.set(key, word);
  }
  return [...words.values()];
}

export function saveHotwords(contextKey: string, words: string[]) {
  localStorage.setItem(contextKey + ".hotwords", words.join("\n"));
}

export function readHotwords(contextKey: string) {
  const text = localStorage.getItem(contextKey + ".hotwords") ?? "Konden";
  return normalizeHotwords(text.split(/\r\n?|\n/));
}
