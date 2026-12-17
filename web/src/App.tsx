import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Virtuoso, type StateSnapshot, type VirtuosoHandle } from "react-virtuoso";
import { fromMarkdown } from "mdast-util-from-markdown";
import type { Nodes } from "mdast";
import type { ReactNode } from "react";
import { Material, restoreFiles, saveFiles, upload, type Attachment } from "./Attachments";
import { IconActivity, IconPlus, IconMessageCircle, IconCompass, IconBulb, IconCalendarTime, IconPaperclip, IconArrowDown, IconArrowUp, IconArrowBackUp, IconBookmark, IconBookmarkFilled, IconHistory, IconGitBranch, IconX, IconSun, IconMoon, IconAdjustments } from "@tabler/icons-react";
import { createClientId, formatMessageTime, restoreComposerText, saveComposerText } from "./index";
import { ConversationRail, excerpt, useUnreadUpdates, type Message } from "./ConversationRail";
import "./main.css";
import { useModelSelector } from "./features/models/ModelSelector";
import { Settings, type Section } from "./Settings";
import { MessageIndex, QuickLinks } from "./MessageIndex";
import { MantineProvider } from "@mantine/core";

import { Approvals, QuestionCard, Retry, type Interactions } from "./Interactions";
import { request } from "./request";

type Status = Interactions & {
  modelSettings?:boolean;
  space: string; revision: number; busy: boolean; failure?: string;
};

type Snapshot = Status & {
  messages: Record<string, Message>; head: string | null;
  note?: {id: string; text: string; at: string} | null;
  marks: string[];
};

const NEW_CONVERSATION = "new";

const starters = [
  [IconMessageCircle, "我们先认识一下，你想问我什么？"],
  [IconCompass, "你能帮我做些什么？"],
  [IconBulb, "我有件事想和你一起理一理。"],
  [IconCalendarTime, "我想让你长期跟进一件事。"],
] as const;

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
            JSON.stringify(old.approvals) === JSON.stringify(next.approvals) &&
            JSON.stringify(old.controls) === JSON.stringify(next.controls) &&
            JSON.stringify(old.questions) === JSON.stringify(next.questions)) return old;
        return {...old, ...next};
      }
      return "messages" in next ? next : old;
    });
  }
  useEffect(() => {
    let closed = false;
    let timer: number;
    let cursor = "";
    async function refresh() {
      // Keep one read in flight. Changes during this window share the next snapshot.
      let delay = 50;
      try {
        const response = await request("conversation" + cursor);
        const next: Snapshot | Status = await response.json();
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
  return data ? <Conversation key={data.space} data={data} offline={offline}/>
    : <p className="loading">{offline ? "本地服务未连接，正在重试…" : "正在打开对话…"}</p>;
}

function Conversation({data, offline}: {data: Snapshot; offline: boolean}) {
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
  const [position, setPosition] = useState<string | null>(() => {
    const saved = localStorage.getItem(locationKey);
    return saved === NEW_CONVERSATION || (saved && messages[saved] && saved !== head) ? saved : null;
  });
  const [traceAnchor, setTraceAnchor] = useState<string>();
  const start = position === NEW_CONVERSATION;
  const peek = start ? null : position;
  const [section, setSection] = useState<Section|null>(null);
  const [history, setHistory] = useState(false);
  const [sideOpen, setSide] = useState<boolean>();
  const side = sideOpen ?? (!!head && !start && window.innerWidth > 1100);
  useEffect(()=>{
    const screen = window.matchMedia("(max-width:1100px)");
    const collapse = () => { if (screen.matches) setSide(false); };
    screen.addEventListener("change", collapse);
    return () => screen.removeEventListener("change", collapse);
  },[]);
  const [dark, setDark] = useState(() => localStorage.getItem("konden.theme") === "dark");
  const configure = useCallback(() => setSection("models"), []);
  const models = useModelSelector(!!data.modelSettings, configure);
  useEffect(() => {
    if (!side) return;
    const dismiss = (event:KeyboardEvent) => {
      if (event.key==="Escape" && !history && !section && !noteOpen) setSide(false);
    };
    document.addEventListener("keydown", dismiss);
    return () => document.removeEventListener("keydown", dismiss);
  },[side, history, section, noteOpen]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const draft = space + "." + (position ?? "live");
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
  const retry = useRef<{text: string; artifact_refs?: string[]; reply_to: string | null; new_conversation?: boolean; delivery_id: string} | null>(null);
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
    if (start) return items;
    for (let id = peek ?? head; id; id = messages[id].parent) items.push(messages[id]);
    return items.reverse();
  }, [start, peek, head, messages]);
  const unread = useUnreadUpdates(space, viewport, path);
  useLayoutEffect(() => {
    const field = input.current!;
    field.style.height = "auto";
    field.style.height = field.scrollHeight + "px";
  }, [text, start, head]);
  function navigate(id: string | null, compose = false) {
    if (sending || uploading) return;
    setNoteOpen(false);
    setSection(null);
    if (id === NEW_CONVERSATION) setSide(undefined);
    else if (window.innerWidth <= 1100) setSide(false);
    if (compose) requestAnimationFrame(()=>input.current?.focus({preventScroll:true}));
    const next = id === head ? null : id;
    if (id === head) requestAnimationFrame(scrollToBottom);
    if (!position && next) {
      savedPosition.current = undefined;
      if (!following) list.current?.getState(state => { savedPosition.current = state; });
    }
    if (next) localStorage.setItem(locationKey, next);
    else localStorage.removeItem(locationKey);
    setPosition(next);
    setText(restoreComposerText(space + "." + (next ?? "live")));
    setFiles(restoreFiles(space + "." + (next ?? "live")));
    popup.current?.close();
    setError("");
  }
  function locate(id:string) {
    const index = path.findIndex(message=>message.id===id);
    if (index<0) return navigate(id);
    setSection(null);
    popup.current?.close();
    requestAnimationFrame(()=>{
      const highlight = () => {
        const row = document.getElementById("msg-"+id);
        row?.scrollIntoView({block:"center"});
        row?.animate([{backgroundColor:"var(--pale)"},{backgroundColor:"transparent"}],1500);
      };
      if (document.getElementById("msg-"+id)) highlight();
      else list.current?.scrollIntoView({index,align:"center",done:highlight});
    });
  }
  const savedIds = useMemo(() => new Set(marks), [marks]);
  function title(id: string) {
    const m = messages[id];
    if (m.bookmarkTitle) return m.bookmarkTitle;
    const original = excerpt(!m.user && m.parent ? messages[m.parent] : m);
    if (!savedIds.has(id)) return original.slice(0, 60);
    const chars = Array.from(original.trim().slice(0, 22));
    return chars.length > 10 ? chars.slice(0, 9).join("") + "…" : chars.join("");
  }
  function bookmark(id: string) {
    const saved = savedIds.has(id);
    return <button className={"pin" + (saved ? " saved" : "")} title={saved ? "移除书签" : "保存书签"}
      aria-label={saved ? "移除书签" : "保存书签"} aria-pressed={saved} onClick={async () => {
        try {
          await request("bookmark", {message: id, saved: !saved, delivery_id: createClientId()});
          setError("");
        } catch { setError("未能更新书签，请重试。"); }
      }}>{saved ? <IconBookmarkFilled size={16}/> : <IconBookmark size={16}/>}</button>;
  }
  async function requestStop() {
    setSending(true);
    try {
      await request("send", {text:"请停止刚才正在进行的工作，不再继续。", reply_to:null, delivery_id:createClientId()});
      setError("");
    } catch { setError("未确认停止请求是否送达，请检查对话。"); }
    finally { setSending(false); }
  }
  async function send(message = text) {
    if ((!message.trim() && !files.length) || models.saving || sending || uploading) return;
    const old = retry.current;
    const refs = files.map(file => file.id);
    const sameInput = old?.text === message && old.reply_to === peek && !!old.new_conversation === start
      && JSON.stringify(old.artifact_refs ?? []) === JSON.stringify(refs);
    const payload = sameInput ? old : {
      text: message, delivery_id: createClientId(), reply_to: peek,
      ...(start ? {new_conversation: true} : {}),
      ...(refs.length ? {artifact_refs: refs} : {}),
    };
    if (message !== text) {
      setText(message);
      saveComposerText(draft, message);
    }
    retry.current = payload;
    setSending(true);
    try {
      await request("send", payload);
      retry.current = null;
      if (position && head) {
        const original = restoreComposerText(space + ".live");
        if (original) saveComposerText(space + "." + head, original);
        saveComposerText(space + ".live", "");
        const prior = restoreFiles(space + ".live");
        if (prior.length) saveFiles(space + "." + head, prior);
        saveFiles(space + ".live", []);
      }
      saveComposerText(draft, "");
      saveFiles(draft, []);
      savedPosition.current = undefined;
      navigate(null);
      requestAnimationFrame(() => { scrollToBottom(); input.current?.focus({preventScroll: true}); });
    } catch (e) {
      setError(e instanceof Error ? e.message : "未确认送达，请重试。");
    } finally { setSending(false); }
  }
  function openHistory(){
    setNoteOpen(false);
    setHistory(true);
    popup.current?.showModal();
  }
  const links = {messages,marks,navigate,locate,title,unread};
  const restored = position ? undefined : savedPosition.current;
  const landing = start || (!head && !data.busy && !data.failure && !data.approvals?.length && !data.controls?.length);
  const welcome = landing && !head;
  return <MantineProvider forceColorScheme={dark?"dark":"light"} theme={{primaryColor:"teal",defaultRadius:"md"}}>
  <div className={"shell"+(landing?" landing":"")}>
    <header><button type="button" className="brand" aria-label={start?"返回对话":"主页"} onClick={()=>{
      if (position) navigate(null);
      else if (head) navigate(NEW_CONVERSATION, true);
    }}><Logo/>konden</button>
      {head && !start && <button type="button" className="new-chat" title="新对话" aria-label="新对话"
        disabled={sending || uploading} onClick={()=>navigate(NEW_CONVERSATION,true)}><IconPlus/><span>新对话</span></button>}
      <div className="toolbar">
      {note && <button className={"note-tab" + (!noteOpen && seenNote !== note.id ? " has-update" : "")}
        aria-expanded={noteOpen} aria-controls="note" onClick={() => setNoteOpen(!noteOpen)}>便签</button>}
      <button className={Object.values(messages).some(unread) ? "has-update" : ""} title="历史" aria-label="历史" onClick={openHistory}><IconHistory/></button>
      <button title="书签与轮次" aria-expanded={side} onClick={()=>setSide(!side)}><IconBookmark/><span className="visually-hidden">书签 {marks.length}</span></button>
      <button aria-label="切换主题" title="切换主题" onClick={()=>{
        localStorage.setItem("konden.theme", dark?"light":"dark");setDark(!dark);
      }}>{dark?<IconSun/>:<IconMoon/>}</button>
      <button disabled={models.saving} aria-label="设置" onClick={()=>{setNoteOpen(false);configure();}}><IconAdjustments/><span>设置</span></button>
      </div>
    </header>
    {side && <>
      <button className="side-shade" aria-label="关闭导航" onClick={()=>setSide(false)}/>
      <QuickLinks {...links} close={()=>setSide(false)} all={turns=>{
        if (window.innerWidth<=1100) setSide(false);
        if(turns) openHistory();else setSection("marks");
      }}/>
    </>}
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
        {peek && <aside><IconBookmark/><div><strong>回到「{title(peek)}」</strong>
          <small>在这里发言后，原来的位置会保存在书签里。</small></div>
          <button onClick={() => navigate(null)}>返回原处</button></aside>}
        {!peek && data.busy && <div className="thinking" role="status"><Logo/>正在思考…<button type="button" disabled={sending} title="向主线发送停止当前工作的消息" onClick={requestStop}>请求停止</button></div>}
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
                <div className="message">{m.user ? m.text :
                  <QuestionCard reply={m} space={space} questions={data.questions}>
                    {renderText(fromMarkdown(m.text))}
                  </QuestionCard>}</div>}
              {m.updates.map((t,j) => <div className="update" key={j}><strong
                data-unread={j === m.updates.length - 1 && unread(m) ? m.id : undefined}
                data-count={j+1}>konden · 后续回复</strong>
                {t.attachments?.map(file => <Material key={file.id} file={file}/>)}
                <QuestionCard reply={t} space={space} questions={data.questions}>
                  {t.text && renderText(fromMarkdown(t.text))}
                </QuestionCard></div>)}
              <div className="meta"><time title={time.full}>{time.short}</time>{bookmark(m.id)}
                {!m.user && <button className="pin" aria-label="查看执行轨迹" title="查看执行轨迹"
                  onClick={()=>{setTraceAnchor(m.id);setSection("trace")}}><IconActivity/></button>}
                <button className="pin" aria-label="从这里接着聊" title="从这里接着聊" onClick={()=>navigate(m.id,true)}><IconArrowBackUp/></button></div>
            </div>
          </article>
        </div>;
      }}/>
    <ConversationRail key={"rail:" + draft} path={path} marks={marks} viewport={viewport} list={list}
      unread={unread} navigate={navigate}/>
    <footer className={welcome ? "welcome" : undefined}>
      {welcome && <div className="greeting">
        <h1>你好，我是 Konden<span>。</span></h1>
        <p>我会在聊天中慢慢了解你，记住重要的事，也能帮你持续跟进。<br/>我们从哪儿开始？</p>
      </div>}
      {start && <>
        <h1 className="new-heading">新对话</h1>
        <button className="resume" onClick={()=>navigate(null)}>返回最近对话</button>
      </>}
      {!landing && !following && <button className="bottom" onClick={scrollToBottom}><IconArrowDown/>回到底部</button>}
      {peek && <button className="return" onClick={() => navigate(null)}><IconArrowBackUp/>回到原处</button>}
      <Approvals controls={data.controls} approvals={data.approvals}/>
      {data.failure && <Retry message={data.failure} busy={data.busy}/>}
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
          placeholder={start ? "想聊点什么？" : peek ? "从这条消息接着聊…" : "跟 konden 说点什么…"}
          onChange={e => {setText(e.target.value);saveComposerText(draft,e.target.value);}}
          onKeyDown={e => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault(); void send();
            }
          }}/>
        {data.modelSettings && models.picker}
        <button className="send" aria-label="发送" disabled={(!text.trim() && !files.length) || uploading || sending || models.saving}><IconArrowUp/></button>
      </form>
      {welcome && <div className="starters" role="group" aria-label="选择一句话开始对话">
        {starters.map(([Icon, message]) => <button key={message} type="button"
          disabled={!!text || !!files.length || uploading || sending || models.saving || offline}
          onClick={() => void send(message)}>
          <Icon aria-hidden="true"/>{message}
        </button>)}
      </div>}
    </footer>
    <dialog onClose={() => setHistory(false)} ref={popup} aria-label="历史" onClick={e => {
      if (e.target === e.currentTarget) popup.current?.close();
    }}>
      <div className="panel history"><div className="panelTitle"><h2>历史</h2>
        <button aria-label="关闭" onClick={() => popup.current?.close()}><IconX/></button></div>
        {history && <MessageIndex {...links} history bookmark={bookmark}/>}
      </div>
    </dialog>
    {section && <Settings page={section} anchor={traceAnchor} select={page=>{setTraceAnchor(undefined);setSection(page)}} close={()=>{setTraceAnchor(undefined);setSection(null)}} managed={!!data.modelSettings} models={models}>
      <MessageIndex {...links} bookmark={bookmark}/>
    </Settings>}
  </div></MantineProvider>;
}
