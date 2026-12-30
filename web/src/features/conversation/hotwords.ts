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
