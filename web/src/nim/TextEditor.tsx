// Adapted from Nimbalyst 534f67f MonacoCodeEditor.tsx (MIT, see LICENSE).
// Copyright (c) 2024-2026 Nimbalyst Inc.
import { useLayoutEffect, useRef } from "react";
import { editor, KeyCode, KeyMod } from "monaco-editor/editor/editor.api";
import "monaco-editor/editor/contrib/find/browser/findController.js";
import "monaco-editor/basic-languages/monaco.contribution.js";
import EditorWorker from "monaco-editor/editor/editor.worker.js?worker";
import type { SourceRange } from "./location";

self.MonacoEnvironment = { getWorker: () => new EditorWorker() };

export default function TextEditor({ initial, language, onChange, onSave, range, outOfBounds }: {
  initial: string;
  language: string;
  onChange: (text: string) => void;
  onSave: (text: string) => void;
  range?: SourceRange;
  outOfBounds(count: number): void;
}) {
  const container = useRef<HTMLDivElement>(null);
  const editing = useRef<editor.IStandaloneCodeEditor>(null);
  const save = useRef(onSave);
  useLayoutEffect(() => { save.current = onSave; }, [onSave]);

  // Keep this model through tab changes and saves, including its undo stack.
  useLayoutEffect(() => {
    const root = document.documentElement;
    const theme = () => root.dataset.mantineColorScheme === "dark" ? "vs-dark" : "vs";
    const instance = editor.create(container.current!, {
      value: initial,
      language,
      theme: theme(),
      automaticLayout: true,
      fontSize: 14,
      minimap: { enabled: false },
      lineNumbers: "on",
      wordWrap: language === "markdown" || language === "plaintext" ? "on" : "off",
      renderWhitespace: "selection",
      scrollBeyondLastLine: false,
      folding: false,
      ariaLabel: "文件编辑器",
    });
    editing.current = instance;
    const observer = new MutationObserver(() => editor.setTheme(theme()));
    observer.observe(root, { attributes: true, attributeFilter: ["data-mantine-color-scheme"] });
    // addAction scopes the keybinding to this editor; hidden tabs share Monaco's command service.
    const saveAction = instance.addAction({
      id: "konden.save", label: "保存", keybindings: [KeyMod.CtrlCmd | KeyCode.KeyS],
      run: current => save.current(current.getValue()),
    });
    instance.onDidChangeModelContent(() => onChange(instance.getValue()));
    // Lazy loading may finish after the user has switched back to the chat.
    if (!container.current!.closest("[hidden]") &&
        !document.activeElement?.matches("input, textarea, [contenteditable=true]")) instance.focus();
    return () => {
      observer.disconnect();
      saveAction.dispose();
      instance.dispose();
    };
  }, []);
  useLayoutEffect(() => {
    if (!range) return;
    const instance = editing.current!;
    const count = instance.getModel()!.getLineCount();
    if (range.end > count) return outOfBounds(count);
    const selection = instance.createDecorationsCollection([{
      range: { startLineNumber: range.start, endLineNumber: range.end, startColumn: 1, endColumn: 1 },
      options: { isWholeLine: true, className: "doc-source-range" },
    }]);
    instance.layout();
    instance.setPosition({ lineNumber: range.start, column: 1 });
    instance.revealLineNearTop(range.start);
    return () => selection.clear();
  }, [range]);
  return <div className="doc-editor" ref={container} />;
}
