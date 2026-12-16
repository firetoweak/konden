import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Virtuoso, type StateSnapshot, type VirtuosoHandle } from "react-virtuoso";
import { fromMarkdown } from "mdast-util-from-markdown";
import type { Nodes } from "mdast";
import type { ReactNode } from "react";
import { Material, restoreFiles, saveFiles, upload, type Attachment } from "./Attachments";
import { IconPaperclip, IconArrowDown, IconArrowUp, IconArrowBackUp, IconBookmark, IconBookmarkFilled, IconHistory, IconGitBranch, IconX } from "@tabler/icons-react";
import { createClientId, formatMessageTime, restoreComposerText, saveComposerText } from "./index";
import { ConversationRail, excerpt, useUnreadUpdates, type Message } from "./ConversationRail";
import "./main.css";
import { MemoryPanel } from "./MemoryPanel";

type Approval = {
  owner: string; request: string; agent: string; directory: string; reason: string | null;
  operation: {title?: string; locations?: {path: string}[]};
  options: {optionId: string; kind: string; name: string}[];
};

const optionLabels: Record<string, string> = {
  allow_once: "允许一次", reject_once: "拒绝一次", allow_always: "始终允许", reject_always: "始终拒绝",
};

type Snapshot = {
  approvals?: Approval[];
  space: string; messages: Record<string, Message>; head: string | null;
  note?: {id: string; text: string; at: string} | null;
  marks: string[]; busy: boolean; revision: number; failure?: string;
};

type Status = Pick<Snapshot, "space" | "revision" | "busy" | "failure" | "approvals">;

async function request<T = Snapshot>(path: string, body?: object): Promise<T> {
  const response = await fetch("/api/" + path, {
    method: body ? "POST" : "GET",
    headers: { "X-Konden": "1", "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });
  if (!response.ok) {
    if (response.status === 409) throw new Error((await response.json()).detail);
    throw new Error("请求没有完成，请检查本地服务。");
  }
  return response.json();
}

function Logo() {
  return <svg className="logo" viewBox="0 0 32 32" aria-hidden="true">
    <path d="M5 3v26m1-12C19 17 15 5 27 5M7 17c10 0 9 10 20 10" stroke="currentColor" strokeWidth="4" strokeLinecap="round" fill="none"/>
    <circle cx="25" cy="16" r="3.4" fill="#bf7638"/>
  </svg>;
}

function renderText(node: Nodes, key = 0): ReactNode {
  const children = "children" in node ? node.children.map(renderText) : null;
  switch (node.type) {
    case "text": return node.value;
    case "strong": return <strong key={key}>{children}</strong>;
    case "emphasis": return <em key={key}>{children}</em>;
    case "inlineCode": return <code key={key}>{node.value}</code>;
    case "code": return <pre key={key}>{node.value}</pre>;
    case "heading": return <h3 key={key}>{children}</h3>;
    case "list": return node.ordered ? <ol key={key}>{children}</ol> : <ul key={key}>{children}</ul>;
    case "listItem": return <li key={key}>{children}</li>;
    case "paragraph": return <p key={key}>{children}</p>;
    case "break": return <br key={key}/>;
    case "link": return /^https?:\/\//i.test(node.url)
      ? <a key={key} href={node.url} target="_blank" rel="noreferrer">{children}</a> : children;
    case "image": return node.alt;
    case "html": return node.value;
    default: return children;
  }
}

function ThreadFooter({context}: {context?: ReactNode}) {
  return <div className="thread thread-end">{context}</div>;
}

export function App() {
  const [data, setData] = useState<Snapshot>();
  const [offline, setOffline] = useState(false);
  function update(next: Snapshot | Status) {
    setData(old => {
      if (!old || old.space !== next.space) return "messages" in next ? next : old;
      if (old.revision > next.revision) return old;
      if (old.revision === next.revision) {
        if (old.busy === next.busy && old.failure === next.failure &&
            JSON.stringify(old.approvals) === JSON.stringify(next.approvals)) return old;
        return {...old, busy: next.busy, failure: next.failure, approvals: next.approvals};
      }
      return "messages" in next ? next : old;
    });
  }
  useEffect(() => {
    let closed = false;
    let timer: number;
    let cursor = "";
    async function refresh() {
      let delay = 50;
      try {
        const next = await request<Snapshot | Status>("conversation" + cursor);
        if (closed) return;
        update(next);
        setOffline(false);
        cursor = "?" + new URLSearchParams({space: next.space, after: String(next.revision)});
      } catch {
        delay = 2000;
        if (!closed) setOffline(true);
      }
      if (!closed) timer = window.setTimeout(refresh, delay);
    }
    void refresh();
    return () => { closed = true; clearTimeout(timer); };
  }, []);
  return data ? <Conversation key={data.space} data={data} update={update} offline={offline}/>
    : <p className="loading">{offline ? "本地服务未连接，正在重试…" : "正在打开对话…"}</p>;
}

function Conversation({data, update, offline}: {data: Snapshot; update: (s: Snapshot) => void; offline: boolean}) {
  const {space, head, messages, marks, note} = data;
  const [noteOpen, setNoteOpen] = useState(Boolean(note));
  const [seenNote, setSeenNote] = useState(note?.id);
  useEffect(() => {
    if (!note) setNoteOpen(false);
    else if (noteOpen) setSeenNote(note.id);
  }, [note?.id, noteOpen]);
  useEffect(() => {
    if (!noteOpen) return;
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape") setNoteOpen(false);
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [noteOpen]);
  const locationKey = "konden.location." + space;
  const [peek, setPeek] = useState<string | null>(() => {
    const saved = localStorage.getItem(locationKey);
    return saved && messages[saved] && saved !== head ? saved : null;
  });
  const [panel, setPanel] = useState<"marks" | "history" | null>(null);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [deciding, setDeciding] = useState(false);
  async function decide({owner, request: id}: Approval, option: string) {
    setDeciding(true);
    setError("");
    try {
      update(await request("external/decision", {owner, request: id, option}));
    } catch (e) {
      setError(e instanceof Error ? e.message : "未能提交决定，请重试。");
    } finally {
      setDeciding(false);
    }
  }
  const draft = space + "." + (peek ?? "live");
  const [text, setText] = useState(() => restoreComposerText(draft));
  const [files, setFiles] = useState(() => restoreFiles(draft));
  const [uploading, setUploading] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  function changeFiles(next: Attachment[]) {
    setFiles(next);
    saveFiles(draft, next);
  }
  async function addFiles(selected: File[]) {
    if (!selected.length || sending || uploading) return;
    setUploading(true);
    setError("");
    const next = [...files];
    try {
      for (const file of selected) {
        next.push(await upload(file));
        changeFiles([...next]);
      }
    } catch (e) { setError(e instanceof Error ? e.message : "上传失败，请重试。"); }
    finally { setUploading(false); }
  }
  const input = useRef<HTMLTextAreaElement>(null);
  const popup = useRef<HTMLDialogElement>(null);
  const retry = useRef<{text: string; artifact_refs?: string[]; reply_to: string | null; delivery_id: string} | null>(null);
  const list = useRef<VirtuosoHandle>(null);
  const viewport = useRef<HTMLElement | null>(null);
  const setViewportElement = useCallback((el: HTMLElement | Window | null) => {
    viewport.current = el instanceof HTMLElement ? el : null;
  }, []);
  const savedPosition = useRef<StateSnapshot | undefined>(undefined);
  const [following, setFollowing] = useState(true);
  const scrollToBottom = () => list.current?.scrollToIndex({index: "LAST", align: "end"});
  const path = useMemo(() => {
    const items: Message[] = [];
    for (let id = peek ?? head; id; id = messages[id].parent) items.push(messages[id]);
    return items.reverse();
  }, [peek, head, messages]);
  const unread = useUnreadUpdates(space, viewport, path);
  useLayoutEffect(() => {
    const field = input.current!;
    field.style.height = "auto";
    field.style.height = field.scrollHeight + "px";
  }, [text]);
  function navigate(id: string | null) {
    if (sending || uploading) return;
    setNoteOpen(false);
    const next = id === head ? null : id;
    if (!peek && next) {
      savedPosition.current = undefined;
      if (!following) list.current?.getState(state => { savedPosition.current = state; });
    }
    if (next) localStorage.setItem(locationKey, next);
    else localStorage.removeItem(locationKey);
    setPeek(next);
    setText(restoreComposerText(space + "." + (next ?? "live")));
    setFiles(restoreFiles(space + "." + (next ?? "live")));
    popup.current?.close();
    setError("");
  }
  function title(id: string) {
    const m = messages[id];
    return excerpt(!m.user && m.parent ? messages[m.parent] : m).slice(0, 60);
  }
  function bookmark(id: string) {
    const saved = marks.includes(id);
    return <button className={"pin" + (saved ? " saved" : "")} title={saved ? "移除书签" : "保存书签"}
      aria-label={saved ? "移除书签" : "保存书签"} aria-pressed={saved} onClick={async () => {
        try {
          update(await request("bookmark", {message: id, saved: !saved, delivery_id: createClientId()}));
          setError("");
        } catch { setError("未能更新书签，请重试。"); }
      }}>{saved ? <IconBookmarkFilled size={16}/> : <IconBookmark size={16}/>}</button>;
  }
  async function send() {
    if ((!text.trim() && !files.length) || sending || uploading || data.failure) return;
    const old = retry.current;
    const refs = files.map(file => file.id);
    const payload = old?.text === text && old.reply_to === peek && JSON.stringify(old.artifact_refs ?? []) === JSON.stringify(refs) ? old
      : {text, delivery_id: createClientId(), reply_to: peek, ...(refs.length ? {artifact_refs: refs} : {})};
    retry.current = payload;
    setSending(true);
    try {
      const next = await request("send", payload);
      retry.current = null;
      if (peek && head) {
        const original = restoreComposerText(space + ".live");
        if (original) saveComposerText(space + "." + head, original);
        saveComposerText(space + ".live", "");
        const prior = restoreFiles(space + ".live");
        if (prior.length) saveFiles(space + "." + head, prior);
        saveFiles(space + ".live", []);
      }
      saveComposerText(draft, "");
      saveFiles(draft, []);
      update(next);
      savedPosition.current = undefined;
      navigate(null);
      requestAnimationFrame(() => { scrollToBottom(); input.current?.focus({preventScroll: true}); });
    } catch (e) {
      setError(e instanceof Error ? e.message : "未确认送达，请重试。");
    } finally { setSending(false); }
  }
  function open(mode: "marks" | "history") {
    setNoteOpen(false);
    setPanel(mode);
    popup.current?.showModal();
  }
  const entries = useMemo(() => panel === "marks" ? marks : panel ? Object.keys(messages).reverse() : [],
    [panel, marks, messages]);
  const restored = peek ? undefined : savedPosition.current;
  return <div className="shell">
    <header><div className="brand"><Logo/>konden</div>
      <MemoryPanel/>
      {note && <button className={"note-tab" + (!noteOpen && seenNote !== note.id ? " has-update" : "")}
        aria-expanded={noteOpen} aria-controls="note" onClick={() => setNoteOpen(!noteOpen)}>便签</button>}
      <button className={Object.values(messages).some(unread) ? "has-update" : ""} onClick={() => open("history")}><IconHistory/>历史</button>
      <button className="marks" onClick={() => open("marks")}><IconBookmark/>书签 {marks.length}</button>
    </header>
    {note && noteOpen && <section id="note" aria-label="主线便签">
      <div>便签<time dateTime={note.at} title={formatMessageTime(note.at).full}>{formatMessageTime(note.at).short}</time>
        <button onClick={() => setNoteOpen(false)}>收起 ↑</button></div>
      <div className="note-body">{note.text}</div>
    </section>}
    <Virtuoso key={draft} className="viewport" ref={list} data={path}
      scrollerRef={setViewportElement}
      initialItemCount={Math.min(path.length, 10)}
      {...(restored ? {restoreStateFrom: restored} : {initialTopMostItemIndex: {index: "LAST" as const, align: "end" as const}})}
      atBottomThreshold={24} atBottomStateChange={setFollowing} followOutput
      computeItemKey={(_, m) => m.id}
      components={{Footer: ThreadFooter}}
      context={<>
        {!head && <div className="empty"><Logo/><h1>今天想聊些什么？</h1></div>}
        {peek && <aside><IconBookmark/><div><strong>回到「{title(peek)}」</strong>
          <small>在这里发言后，原来的位置会保存在书签里。</small></div>
          <button onClick={() => navigate(null)}>返回原处</button></aside>}
        {!peek && data.busy && <div className="thinking" role="status"><Logo/>正在思考…</div>}
      </>}
      itemContent={(i, m) => {
        const time = formatMessageTime(m.at);
        return <div className="thread" id={"msg-" + m.id} data-index-in-path={i}>
          {(!i || new Date(path[i-1].at).toDateString() !== new Date(m.at).toDateString()) &&
            <div className="date">{new Date(m.at).toLocaleDateString("zh-CN",{month:"long",day:"numeric",weekday:"short"})}</div>}
          {m.branch && <div className="branch"><IconGitBranch/>从这里接着聊</div>}
          <article className={m.user ? "user" : "agent"}>
            {!m.user && <Logo/>}
            <div className="body">
              {!!m.attachments?.length && <div className="materials">
                {m.attachments.map((file, i) => <Material key={file.id+i} file={file}/>)}
              </div>}
              {m.text && (!m.user || !m.attachments?.length || m.text !== "［附件］") &&
                <div className="message">{m.user ? m.text : renderText(fromMarkdown(m.text))}</div>}
              {m.updates.map((t,j) => <div className="update" key={j}><strong
                data-unread={j === m.updates.length - 1 && unread(m) ? m.id : undefined}
                data-count={j+1}>konden · 后续回复</strong>
                {t.attachments?.map(file => <Material key={file.id} file={file}/>)}
                {t.text && renderText(fromMarkdown(t.text))}</div>)}
              <div className="meta">{bookmark(m.id)}<time title={time.full}>{time.short}</time></div>
            </div>
          </article>
        </div>;
      }}/>
    <ConversationRail key={"rail:" + draft} path={path} marks={marks} viewport={viewport} list={list}
      unread={unread} navigate={navigate}/>
    <footer>
      {!following && <button className="bottom" onClick={scrollToBottom}><IconArrowDown/>回到底部</button>}
      {peek && <button className="return" onClick={() => navigate(null)}><IconArrowBackUp/>回到原处</button>}
      {!!data.approvals?.length && <section className="approvals" aria-label="待确认操作">
        {data.approvals.map(item => <details key={JSON.stringify([item.owner, item.request])}>
          <summary>{item.agent} 请求确认 · {item.operation.title || "外部操作"} {item.operation.locations?.[0]?.path}</summary>
          {item.reason && <p>{item.reason}</p>}
          <code>{item.directory}</code>
          <details className="parameters"><summary>查看操作参数</summary>
            <pre>{JSON.stringify(item.operation, null, 2)}</pre>
          </details>
          {item.options.map(o => <button type="button" key={o.optionId} disabled={deciding}
            onClick={() => void decide(item, o.optionId)}>{optionLabels[o.kind] ?? o.name}</button>)}
        </details>)}
      </section>}
      {data.failure && <div role="alert">{data.failure}</div>}
      {(error || offline) && <div role="alert">{error || "本地服务未连接，正在重试…"}</div>}
      {(files.length > 0 || uploading) && <div className="materials pending">
        {files.map((file,i) => <Material key={file.id+i} file={file}
          remove={sending || uploading ? undefined : () => changeFiles(files.filter((_,j) => i !== j))}/>)}
        {uploading && <span>正在上传…</span>}
      </div>}
      <form onSubmit={e => {e.preventDefault(); void send();}}>
        <input type="file" hidden multiple ref={picker} onChange={e => {
          void addFiles(Array.from(e.target.files ?? [])); e.target.value = "";
        }}/>
        <button type="button" className="attach" aria-label="添加附件" disabled={sending || uploading}
          onClick={() => picker.current?.click()}><IconPaperclip/></button>
        <textarea onPaste={e => {
          if (e.clipboardData.files.length) {e.preventDefault(); void addFiles(Array.from(e.clipboardData.files));}
        }} ref={input} onFocus={() => setNoteOpen(false)} rows={1} aria-label="消息" readOnly={sending} value={text}
          placeholder={peek ? "从这条消息接着聊…" : "跟 konden 说点什么…"}
          onChange={e => {setText(e.target.value);saveComposerText(draft,e.target.value);}}
          onKeyDown={e => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault(); void send();
            }
          }}/>
        <button className="send" aria-label="发送" disabled={(!text.trim() && !files.length) || uploading || sending || !!data.failure}><IconArrowUp/></button>
      </form>
    </footer>
    <dialog onClose={() => setPanel(null)} ref={popup} aria-label={panel === "marks" ? "书签" : "历史"} onClick={e => {
      if (e.target === e.currentTarget) popup.current?.close();
    }}>
      <div className="panel"><div className="panelTitle"><h2>{panel === "marks" ? "书签" : "历史"}</h2>
        <button aria-label="关闭" onClick={() => popup.current?.close()}><IconX/></button></div>
        <small>选择一个位置，回到当时的对话</small>
        {!entries.length && <p>{panel === "marks" ? "点击消息旁的书签，保存想回看的位置。" : "还没有消息。"}</p>}
        {panel && <Virtuoso key={panel} data={entries} className="entries"
          style={{height: `min(54dvh, ${entries.length * 86}px)`}}
          initialItemCount={Math.min(entries.length, 8)} computeItemKey={(_, id) => id}
          itemContent={(_, id) => <div className="entry">
          <button className={unread(messages[id]) ? "jump has-update" : "jump"} onClick={() => navigate(id)}>
            <strong>{panel === "marks" ? title(id) : messages[id].user ? "你" : "konden"}</strong>
            <small>{excerpt(messages[id].updates.at(-1) ?? messages[id])}</small>
          </button>{bookmark(id)}
        </div>}/>}
      </div>
    </dialog>
  </div>;
}
