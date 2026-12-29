// Adapted from Nimbalyst 2ce2db3, renderer/components/TabManager/TabBar.tsx.
// Copyright (c) 2024-2026 Nimbalyst Inc. (MIT)
import { useEffect, useRef, useState, type DragEvent } from "react";
import { IconPlus, IconX } from "@tabler/icons-react";
import "./tabs.css";

interface WorkTabsProps {
  tabs: { key: string; name: string; path?: string }[];
  activeKey: string;
  unsaved: Record<string, "dirty" | "pending">;
  onSelect(key: string): void;
  onClose(key: string): void;
  onReorder(keys: string[]): void;
  onNew(): void;
}

export function WorkTabs({ tabs, unsaved, activeKey, onSelect, onClose, onReorder, onNew }: WorkTabsProps) {
  const [draggedKey, setDraggedKey] = useState<string | null>(null);
  const [dragOverKey, setDragOverKey] = useState<string | null>(null);
  const tabRefs = useRef(new Map<string, HTMLButtonElement>());

  useEffect(() => {
    tabRefs.current.get(activeKey)?.scrollIntoView?.({
      behavior: "smooth",
      block: "nearest",
      inline: "nearest",
    });
  }, [activeKey]);

  function handleDragStart(e: DragEvent, key: string) {
    setDraggedKey(key);
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("application/x-konden-tab", key);
  }

  function handleDragOver(e: DragEvent, key: string) {
    if (draggedKey === null) return; // Let document drops reach the workbench.
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    if (draggedKey !== key) setDragOverKey(key);
  }

  function handleDragEnd() {
    setDraggedKey(null);
    setDragOverKey(null);
  }

  function handleDrop(e: DragEvent, dropIndex: number) {
    if (draggedKey === null) return;
    e.preventDefault();
    const keys = tabs.map(tab => tab.key);
    const draggedIndex = keys.indexOf(draggedKey);
    if (draggedIndex !== -1 && draggedIndex !== dropIndex) {
      keys.splice(draggedIndex, 1);
      keys.splice(dropIndex, 0, draggedKey);
      onReorder(keys);
    }
    handleDragEnd();
  }

  return (
    <>
      <div className="nim-tabs" onWheel={e=>{
        if (!e.deltaX && e.currentTarget.scrollWidth > e.currentTarget.clientWidth)
          e.currentTarget.scrollLeft += e.deltaY;
      }} role="tablist" aria-label="已打开的文档">
        {tabs.map(({ key, name, path }, index) => (
          <div
            key={key}
            className="nim-tab"
            data-active={key === activeKey}
            data-dragging={key === draggedKey}
            data-drop={key === dragOverKey ? (tabs.findIndex(t => t.key === draggedKey) < index ? "after" : "before") : undefined}
            draggable
            onDragStart={e => handleDragStart(e, key)}
            onDragOver={e => handleDragOver(e, key)}
            onDragLeave={() => setDragOverKey(null)}
            onDrop={e => handleDrop(e, index)}
            onDragEnd={handleDragEnd}
            onMouseDown={e => {
              if (e.button === 1) {
                e.preventDefault();
                onClose(key);
              }
            }}
          >
            <button
              type="button"
              ref={el => {
                if (el) tabRefs.current.set(key, el);
                else tabRefs.current.delete(key);
              }}
              role="tab"
              aria-selected={key === activeKey}
              title={path ?? name}
              onClick={() => onSelect(key)}
              onKeyDown={e => {
                if (e.key === "Delete") {
                  onClose(key);
                  return;
                }
                if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
                e.preventDefault();
                const step = e.key === "ArrowLeft" ? -1 : 1;
                const next = tabs[(index + step + tabs.length) % tabs.length];
                tabRefs.current.get(next.key)?.focus();
                onSelect(next.key);
              }}
            >
              {unsaved[key] && <span className="nim-dirty" aria-label={unsaved[key] === "pending" ? "正在处理" : "未保存"}>● </span>}
              {name}
            </button>
            <button
              type="button"
              className="nim-tab-close"
              aria-label={`关闭标签 ${name}`}
              title="关闭标签"
              onClick={() => onClose(key)}
            >
              <IconX size={13} />
            </button>
          </div>
        ))}
      </div>
      {tabs.length > 0 && (
        <label className="nim-tab-menu" title="所有标签">
          <svg width="12" height="12" viewBox="0 0 12 12" fill="currentColor" aria-hidden="true">
            <path d="M6 8L2 4h8z" />
          </svg>
          <select aria-label="所有标签" value={activeKey} onChange={e => onSelect(e.target.value)}>
            <option hidden disabled value="launcher">所有标签</option>
            {tabs.map(({ key, name }) => <option key={key} value={key}>{name}</option>)}
          </select>
        </label>
      )}
      <button
        type="button"
        className="nim-tab-new"
        aria-pressed={activeKey === "launcher"}
        title="打开文件"
        aria-label="新标签"
        onClick={onNew}
      >
        <IconPlus size={16} />
      </button>
    </>
  );
}
