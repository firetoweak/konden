import hljs from "highlight.js/lib/common";

export default function HighlightedCode({text, language}: {text: string; language: string}) {
  if (!hljs.getLanguage(language)) return <code>{text}</code>;
  // Only the highlighter's escaped output is HTML. Markdown itself stays plain React nodes.
  const html = hljs.highlight(text, {language}).value;
  return <code className="highlighted-code" dangerouslySetInnerHTML={{__html:html}}/>;
}
