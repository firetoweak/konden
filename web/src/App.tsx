import { AgentIndicators, type AgentActivity } from "./AgentActivity";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Virtuoso, type VirtuosoHandle } from "react-virtuoso";
import {MarkdownMessage} from "./features/conversation/MarkdownMessage";
import type { ReactNode } from "react";
import { Material, restoreFiles, saveFiles, upload, type Attachment } from "./Attachments";
import { IconMessageCircle, IconActivity, IconPlayerStopFilled, IconChevronUp, IconNote, IconInbox, IconPlus, IconPaperclip, IconArrowDown, IconArrowUp, IconArrowBackUp, IconBookmark, IconBookmarkFilled, IconHistory, IconGitBranch, IconX, IconSun, IconMoon, IconAdjustments } from "@tabler/icons-react";
import { createClientId, formatMessageTime, restoreComposerText, saveComposerText } from "./index";
import { ConversationRail, excerpt, useUnreadUpdates, type Message, type TimedReply } from "./ConversationRail";
import {collectTopics, recentTranscript, timeline, type Topic} from "./features/conversation/topics";
import {MessageBody, QuoteBar} from "./features/conversation/MessageBody";
import {splitQuote, withQuote, type Quote} from "./features/conversation/quote";
import "./main.css";
import { useDictation } from "./features/conversation/DictationControls";
import { useModelSelector } from "./features/models/ModelSelector";
import { Settings, type Section } from "./Settings";
import { MessageIndex, QuickLinks } from "./MessageIndex";
import { MantineProvider } from "@mantine/core";
import { useMediaQuery } from "@mantine/hooks";

import { Approvals, QuestionCard, Retry, type Interactions } from "./Interactions";
import { request } from "./request";

type InboxItem = {
  id: string; source: string; fact_type: string; summary: string;
  created_at: string; deadline_at: string | null;
};

type Status = Interactions & {
  modelSettings?:boolean;
  agents?: AgentActivity[];
  inbox?: InboxItem[];
  space: string; revision: number; busy: boolean; failure?: string;
};

type Snapshot = Status & {
  messages: Record<string, Message>; head: string | null;
  firstVisit?: boolean;
  note?: {id: string; text: string; at: string} | null;
  marks: string[];
};

const NEW_CONVERSATION = "new";

// The first assistant reply continues the empty composer's draft, including live dictation.
function topicSlot(topic?: Topic) {
  return topic?.messages[0].user ? "topic." + topic.id : "live";
}

function Logo() {
  return <svg className="logo" viewBox="0 0 32 32" aria-hidden="true">
    <path d="M5 3v26m1-12C19 17 15 5 27 5M7 17c10 0 9 10 20 10" stroke="currentColor" strokeWidth="4" strokeLinecap="round" fill="none"/>
    <circle cx="25" cy="16" r="3.4" fill="#bf7638"/>
  </svg>;
}

function ThreadFooter({context}: {context?: ReactNode}) {
  return <div className="thread thread-end">{context}</div>;
}

export function App() {
  const [data, setData] = useState<Snapshot>();
  const [offline, setOffline] = useState(false);
  const typingAt = useRef(0);
  const noteTyping = useCallback(() => { typingAt.current = Date.now(); }, []);
  function update(next: Snapshot | Status) {
    setData(old => {
      if (!old || old.space !== next.space) return "messages" in next ? next : old;
      if (old.revision > next.revision) return old;
      if (old.revision === next.revision) {
        if (old.busy === next.busy && old.failure === next.failure &&
            JSON.stringify(old.agents) === JSON.stringify(next.agents) &&
            JSON.stringify(old.inbox ?? []) === JSON.stringify(next.inbox ?? []) &&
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
        const typing = Date.now() - typingAt.current < 6000;
        const response = await request(
          "conversation" + cursor, undefined, undefined,
          typing ? {"X-Konden-Typing": "1"} : undefined,
        );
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
  return data ? <Conversation key={data.space} data={data} offline={offline} onTyping={noteTyping}/>
    : offline ? <p className="loading">本地服务未连接，正在重试…</p> : null;
}

function Conversation({data, offline, onTyping}: {data: Snapshot; offline: boolean; onTyping(): void}) {
  const {space, head, messages, marks, note} = data;
  const inbox = data.inbox ?? [];
  const [noteOpen, setNoteOpen] = useState(Boolean(note));
  const [inboxOpen, setInboxOpen] = useState(false);
  const [inboxBusy, setInboxBusy] = useState(false);
  const [seenNote, setSeenNote] = useState(note?.id);
  useEffect(() => {
    if (!note) setNoteOpen(false);
    else if (noteOpen) setSeenNote(note.id);
  }, [note?.id, noteOpen]);
  useEffect(() => {
    if (!inbox.length) setInboxOpen(false);
  }, [inbox.length]);
  useEffect(() => {
    if (!noteOpen && !inboxOpen) return;
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape") { setNoteOpen(false); setInboxOpen(false); }
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [noteOpen, inboxOpen]);
  const topics = useMemo(()=>collectTopics(messages),[messages]);
  const topicKey = "konden.topic." + space;
  const [selected, selectTopic] = useState(()=>localStorage.getItem(topicKey));
  const topic = topics.get(selected ?? "") ?? (head ? topics.get(messages[head].topic) : undefined);
  const tail = topic?.messages.at(-1)?.id;
  const locationKey = "konden.location." + space;
  const [position, setPosition] = useState<string | null>(() => {
    const saved = localStorage.getItem(locationKey);
    return saved === NEW_CONVERSATION || (saved && messages[saved] && saved !== tail) ? saved : null;
  });
  const [traceAnchor, setTraceAnchor] = useState<string>();
  const start = position === NEW_CONVERSATION;
  const peek = start ? null : position;
  const live = !position && (tail ?? null) === head;
  const replyTo = peek ?? (start || tail === head ? null : tail ?? null);
  const [section, setSection] = useState<Section|null>(null);
  const [history, setHistory] = useState(false);
  const [sideOpen, setSide] = useState<boolean>();
  const greetingOnly = topics.size === 1 && topic?.messages.length === 1 && !topic.messages[0].user;
  const side = sideOpen ?? (!!head && !start && !greetingOnly && window.innerWidth > 1100);
  useEffect(()=>{
    const screen = window.matchMedia("(max-width:1100px)");
    const collapse = () => { if (screen.matches) setSide(false); };
    screen.addEventListener("change", collapse);
    return () => screen.removeEventListener("change", collapse);
  },[]);
  const [dark, setDark] = useState(() => localStorage.getItem("konden.theme") === "dark");
  const configure = useCallback(() => setSection("models"), []);
  const models = useModelSelector(!!data.modelSettings, configure);
  const mobile = useMediaQuery("(max-width: 600px)");
  const headerPicker = mobile && models.ready;
  useEffect(() => {
    if (!side) return;
    const dismiss = (event:KeyboardEvent) => {
      if (event.key==="Escape" && !history && !section && !noteOpen && !document.querySelector('[role="dialog"]')) setSide(false);
    };
    document.addEventListener("keydown", dismiss);
    return () => document.removeEventListener("keydown", dismiss);
  },[side, history, section, noteOpen]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const canGreet = data.firstVisit && (!data.modelSettings || models.ready);
  useEffect(() => {
    if (!canGreet) return;
    void request("greet?" + new URLSearchParams({space}), {}).catch(e => setError(String(e)));
  }, [canGreet, space]);
  const draft = space + "." + (position ?? topicSlot(topic));
  const [content, setContent] = useState("");
  const {body:text, quote} = splitQuote(content);
  const [returnTo, setReturnTo] = useState<number>();
  const [files, setFiles] = useState<Attachment[]>([]);
  useLayoutEffect(()=>{
    setContent(restoreComposerText(draft));
    setReturnTo(undefined);
    setFiles(restoreFiles(draft));
  },[draft]);
  const [uploading, setUploading] = useState(false);
  const [dragging, setDragging] = useState(false);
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
  function changeDraft(value: string) {
    setContent(value);
    saveComposerText(draft, value);
    if (value.trim()) onTyping();
  }
  async function flushInbox(delivery_id?: string) {
    setInboxBusy(true);
    try {
      await request("inbox/flush", delivery_id ? {delivery_id} : {});
      setError("");
    } catch { setError("未能交付待看消息，请重试。"); }
    finally { setInboxBusy(false); }
  }
  async function dismissInbox(delivery_id: string) {
    setInboxBusy(true);
    try {
      await request("inbox/dismiss", {delivery_id});
      setError("");
    } catch { setError("未能忽略这条消息，请重试。"); }
    finally { setInboxBusy(false); }
  }
  function changeText(value: string) {
    changeDraft(withQuote(value, quote));
  }
  function changeQuote(next?: Quote) {
    if (sending) return;
    changeDraft(withQuote(text, next));
    input.current?.focus({preventScroll:true});
  }
  const popup = useRef<HTMLDialogElement>(null);
  const retry = useRef<{text: string; artifact_refs?: string[]; reply_to: string | null; new_conversation?: boolean; delivery_id: string} | null>(null);
  const list = useRef<VirtuosoHandle>(null);
  const viewport = useRef<HTMLElement | null>(null);
  const setViewportElement = useCallback((el: HTMLElement | Window | null) => {
    viewport.current = el instanceof HTMLElement ? el : null;
  }, []);
  const readings = useRef(new Map<string,{index:number; offset:number}>());
  const [following, setFollowing] = useState(true);
  function scrollToBottom() {
    readings.current.delete(draft);
    list.current?.scrollToIndex({index: "LAST", align: "end"});
  }
  function trackBottom(bottom: boolean) {
    if (bottom && viewport.current?.scrollTop) readings.current.delete(draft);
    setFollowing(bottom);
  }
  const path = useMemo(() => {
    const items: Message[] = [];
    if (start) return items;
    if (!peek) return topic?.messages ?? items;
    for (let id: string | null = peek; id; id = messages[id].parent) items.push(messages[id]);
    return items.reverse();
  }, [start, peek, topic, messages]);
  const rows = useMemo(()=>timeline(path),[path]);
  const speechContextKey = "konden.dictation.context." + space;
  const [micBusy, setMicBusy] = useState(false);
  const mic = {
    busy: micBusy || offline, setBusy: setMicBusy,
    context: (prefix: string) => recentTranscript(localStorage.getItem(speechContextKey) === "1" ? rows : [],
      peek ? messages[peek].sequence : undefined,
      localStorage.getItem(speechContextKey + ".draft") === "1" ? prefix : ""),
  };
  const voice = useDictation(draft, text, input, changeText, sending, mic);
  const unread = useUnreadUpdates(space, viewport, path, messages);
  const fresh = useMemo(()=>rows.findIndex(({message,count})=>count===message.updates.length && unread(message)),[rows,unread]);
  const hasUpdates = useMemo(()=>Object.values(messages).some(unread),[messages,unread]);
  useLayoutEffect(() => {
    const field = input.current!;
    field.style.height = "auto";
    field.style.height = field.scrollHeight + "px";
  }, [voice.field.value, start, head, mobile]);
  function rememberReading() {
    const root = viewport.current;
    if (!root || position) return;
    readings.current.delete(draft);
    if (root.scrollHeight - root.clientHeight - root.scrollTop <= 24) return;
    const top = root.getBoundingClientRect().top;
    for (const row of root.querySelectorAll<HTMLElement>("[data-row]")) {
      if (row.getBoundingClientRect().bottom > top) {
        readings.current.set(draft, {index:Number(row.dataset.row), offset:top-row.getBoundingClientRect().top});
        break;
      }
    }
  }
  function choose(id: string | null) {
    selectTopic(id);
    if (id) localStorage.setItem(topicKey,id);
    else localStorage.removeItem(topicKey);
  }
  function openTopic(next: Topic) {
    if (sending || uploading) return;
    if (!position && next === topic) {
      if (fresh >= 0) locate(rows[fresh].message.id,rows[fresh].reply.sequence);
      else scrollToBottom();
      if (window.innerWidth <= 1100) setSide(false);
      return;
    }
    rememberReading();
    choose(next.id);
    navigate(null);
  }
  function navigate(id: string | null, compose = false) {
    if (sending || uploading) return;
    setNoteOpen(false);
    setSection(null);
    if (id === NEW_CONVERSATION) setSide(undefined);
    else if (window.innerWidth <= 1100) setSide(false);
    if (compose) requestAnimationFrame(()=>input.current?.focus({preventScroll:true}));
    const next = id === tail ? null : id;
    if (id === tail && !position) requestAnimationFrame(scrollToBottom);
    if (next) rememberReading();
    if (next) localStorage.setItem(locationKey, next);
    else localStorage.removeItem(locationKey);
    setPosition(next);
    popup.current?.close();
    setError("");
  }
  function locate(id:string, sequence=messages[id].sequence) {
    if (window.innerWidth <= 1100) setSide(false);
    const index = rows.findIndex(row=>row.reply.sequence===sequence);
    if (index<0) {
      const target = topics.get(messages[id].topic)!;
      readings.current.set(space+"."+topicSlot(target), {index:timeline(target.messages).findIndex(row=>row.reply.sequence===sequence), offset:0});
      openTopic(target);
      return;
    }
    setSection(null);
    popup.current?.close();
    const rowId = rows[index].count ? "update-"+sequence : "msg-"+id;
    requestAnimationFrame(()=>{
      const highlight = () => {
        const row = document.getElementById(rowId);
        (row?.querySelector("[data-unread]") ?? row)?.scrollIntoView({block:"center"});
        row?.animate([{backgroundColor:"var(--pale)"},{backgroundColor:"transparent"}],1500);
      };
      if (document.getElementById(rowId)) highlight();
      else list.current?.scrollIntoView({index,align:"center",done:highlight});
    });
  }
  function jumpToQuote(sequence: number, from?: number) {
    const row = rows.find(row => row.reply.sequence === sequence);
    if (!row) return;
    setReturnTo(from);
    locate(row.message.id, sequence);
  }
  function messageBody(reply: TimedReply, user = false) {
    const {body, quote} = user ? splitQuote(reply.text) : {body: reply.text};
    return <MessageBody source={{sequence:reply.sequence, author:user ? "我" : "Konden", text:body}} onQuote={changeQuote}>
      {quote && <QuoteBar quote={quote} jump={sequence => jumpToQuote(sequence, reply.sequence)}/>}
      <QuestionCard mic={mic} reply={reply} space={space} questions={data.questions}>
        <MarkdownMessage text={body}/>
      </QuestionCard>
    </MessageBody>;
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
  async function send() {
    if (voice.active || (!text.trim() && !files.length) || models.saving || sending || uploading) return;
    const old = retry.current;
    const refs = files.map(file => file.id);
    const sameInput = old?.text === content && old.reply_to === replyTo && !!old.new_conversation === start
      && JSON.stringify(old.artifact_refs ?? []) === JSON.stringify(refs);
    const payload = sameInput ? old : {
      text:content, delivery_id: createClientId(), reply_to: replyTo,
      ...(start ? {new_conversation: true} : {}),
      ...(refs.length ? {artifact_refs: refs} : {}),
    };
    retry.current = payload;
    setSending(true);
    try {
      await request("send", payload);
      retry.current = null;
      saveComposerText(draft, "");
      saveFiles(draft, []);
      setContent("");
      setReturnTo(undefined);
      setFiles([]);
      if (start) choose(null);
      else if (peek) choose(messages[peek].topic);
      readings.current.delete(draft);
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
  const restored = readings.current.get(draft);
  const landingIndex = restored ?? (fresh >= 0 ? {index:fresh,offset:0} : undefined);
  const greetingPending = !head && !data.failure && (data.busy || (canGreet && !offline && !error));
  return <MantineProvider forceColorScheme={dark?"dark":"light"} theme={{primaryColor:"teal",defaultRadius:"md"}}>
  <div className={"shell"+(start?" landing":"")}>
    <header>{!start && <button type="button" className="brand" disabled={!head} aria-label="主页" onClick={()=>{
      if (position) navigate(null);
      else if (head) navigate(NEW_CONVERSATION, true);
    }}><Logo/>{!headerPicker && "konden"}</button>}
      {start && <button title="返回最近对话" aria-label="返回最近对话" onClick={()=>navigate(null)}><IconArrowBackUp/></button>}
      {headerPicker && models.picker}
      {!!data.agents?.length && <AgentIndicators items={data.agents} offline={offline}/>}
      {head && !start && <button type="button" className="new-chat" title="新对话" aria-label="新对话"
        disabled={sending || uploading} onClick={()=>navigate(NEW_CONVERSATION,true)}><IconPlus/></button>}
      <div className="toolbar">
      {inbox.length > 0 && <button className="inbox-tab has-update" aria-label={`待看收件箱（${inbox.length}）`}
        title={`待看收件箱（${inbox.length}）`} aria-expanded={inboxOpen} aria-controls="inbox"
        onClick={() => { setNoteOpen(false); setInboxOpen(!inboxOpen); }}>
        <IconInbox/><span>{inbox.length}</span>
      </button>}
      {note && <button className={"note-tab" + (!noteOpen && seenNote !== note.id ? " has-update" : "")}
        aria-label="便签" title="便签" aria-expanded={noteOpen} aria-controls="note"
        onClick={() => { setInboxOpen(false); setNoteOpen(!noteOpen); }}><IconNote/></button>}
      <button className={hasUpdates ? "has-update" : ""} title="历史" aria-label="历史" onClick={openHistory}><IconHistory/></button>
      <button className={hasUpdates ? "has-update" : ""} title="话题、发言与书签" aria-expanded={side} onClick={()=>setSide(!side)}><IconBookmark/><span className="visually-hidden">话题 {topics.size}</span></button>
      <button aria-label="切换主题" title="切换主题" onClick={()=>{
        localStorage.setItem("konden.theme", dark?"light":"dark");setDark(!dark);
      }}>{dark?<IconSun/>:<IconMoon/>}</button>
      <button disabled={models.saving} aria-label="设置" title="设置" onClick={()=>{setNoteOpen(false);configure();}}><IconAdjustments/></button>
      </div>
    </header>
    {side && <>
      <button className="side-shade" aria-label="关闭导航" onClick={()=>setSide(false)}/>
      <QuickLinks {...links} questions={data.questions} topics={topics} current={position ? undefined : topic?.id} open={openTopic} close={()=>setSide(false)} all={turns=>{
        if (window.innerWidth<=1100) setSide(false);
        if(turns) openHistory();else setSection("marks");
      }}/>
    </>}
    {inbox.length > 0 && inboxOpen && <section id="inbox" aria-label="待看收件箱">
      <div className="inbox-head">
        <span>待看收件箱（{inbox.length}）</span>
        <button type="button" disabled={inboxBusy} onClick={() => void flushInbox()}>全部交给主线</button>
        <button type="button" aria-label="收起收件箱" title="收起收件箱" onClick={() => setInboxOpen(false)}><IconChevronUp/></button>
      </div>
      <div className="inbox-list">
        {inbox.map(item => <div className="inbox-item" key={item.id}>
          <div className="inbox-info">
            <div className="inbox-summary">{item.summary}</div>
            <time dateTime={item.created_at} title={formatMessageTime(item.created_at).full}>
              {formatMessageTime(item.created_at).short}
            </time>
          </div>
          <div className="inbox-actions">
            <button type="button" disabled={inboxBusy} onClick={() => void flushInbox(item.id)}>交给主线</button>
            <button type="button" disabled={inboxBusy} onClick={() => void dismissInbox(item.id)}>忽略</button>
          </div>
        </div>)}
      </div>
    </section>}
    {note && noteOpen && <section id="note" aria-label="主线便签">
      <div>便签<time dateTime={note.at} title={formatMessageTime(note.at).full}>{formatMessageTime(note.at).short}</time>
        <button aria-label="收起便签" title="收起便签" onClick={() => setNoteOpen(false)}><IconChevronUp/></button></div>
      <div className="note-body">{note.text}</div>
    </section>}
    <Virtuoso key={draft} className="viewport" ref={list} data={rows}
      scrollerRef={setViewportElement}
      initialItemCount={Math.min(rows.length, 10)}
      initialTopMostItemIndex={landingIndex === undefined ? {index:"LAST",align:"end"} : {...landingIndex,align:"start"}}
      atBottomThreshold={24} atBottomStateChange={trackBottom}
      // Initial measurement must not pull a restored reading position to the end.
      followOutput={restored === undefined}
      computeItemKey={(_, row) => row.reply.sequence}
      components={{Footer: ThreadFooter}}
      context={<>
        {live && (head ? data.busy : greetingPending) && <>
          <article className="agent"><Logo/>
            <span className="typing" role="status" aria-label="konden 正在输入"><i/><i/><i/></span>
            {data.busy && <button type="button" className="stop-reply" disabled={sending}
              title="请求停止" aria-label="请求停止" onClick={requestStop}><IconPlayerStopFilled/></button>}
          </article>
        </>}
      </>}
      itemContent={(i, {message:m, reply, count, pathIndex}) => {
        const time = formatMessageTime(reply.at);
        const date = new Date(reply.at);
        const previousDay = i ? new Date(rows[i-1].reply.at) : new Date();
        const divider = previousDay.toDateString() !== date.toDateString() &&
          <div className="date">{date.toLocaleDateString("zh-CN",{month:"short",day:"numeric",weekday:"short"})}</div>;
        if (count) return <div className="thread" id={"update-"+reply.sequence} data-row={i} data-index-in-path={pathIndex}>
          {divider}
          <article className="agent"><Logo/>
            <div className="body">
              <div className="update">
                <button className="update-source" onClick={()=>locate(m.id)}
                  data-unread={count === m.updates.length && unread(m) ? m.id : undefined}
                  data-count={count} title={`回看 ${formatMessageTime(m.at).full} 的消息`}>
                  <IconArrowBackUp/>后续回复 · 查看原消息
                </button>
                {reply.attachments?.map(file => <Material key={file.id} file={file}/>)}
                {reply.text && messageBody(reply)}
              </div>
              <div className="meta"><time title={time.full}>{time.short}</time></div>
            </div>
          </article>
        </div>;
        return <div className="thread" id={"msg-" + m.id} data-row={i} data-index-in-path={pathIndex}>
          {divider}
          {m.branch && m.parent && m.parent !== path[pathIndex-1]?.id &&
            <button className="branch" onClick={()=>locate(m.parent!)}><IconGitBranch/>接续「{excerpt(messages[m.parent]).slice(0,24)}」</button>}
          <article className={m.user ? "user" : "agent"}>
            {!m.user && <Logo/>}
            <div className="body">
              {!m.user && !m.updates.length && unread(m) && <i data-unread={m.id} aria-hidden="true"/>}
              {!!m.attachments?.length && <div className="materials">
                {m.attachments.map((file, i) => <Material key={file.id+i} file={file}/>)}
              </div>}
              {m.text && (!m.user || !m.attachments?.length || m.text !== "［附件］") && messageBody(m,m.user)}
              <div className="meta"><time title={time.full}>{time.short}</time>{bookmark(m.id)}
                {!m.user && <button className="pin" aria-label="查看执行轨迹" title="查看执行轨迹"
                  onClick={()=>{setTraceAnchor(m.id);setSection("trace")}}><IconActivity/></button>}
                <button className="pin" aria-label="从这里接着聊" title="从这里接着聊" onClick={()=>navigate(m.id,true)}><IconArrowBackUp/></button></div>
            </div>
          </article>
        </div>;
      }}/>
    {!mobile && <ConversationRail key={"rail:" + draft} path={path} marks={marks} viewport={viewport} locateMessage={locate}
      unread={unread} navigate={navigate}/>}
    <footer>
      {start && <h1 className="greeting"><Logo/>konden</h1>}
      {peek && <aside><IconGitBranch/><strong>{title(peek)}</strong>
        <button title="返回原处" aria-label="返回原处" onClick={()=>navigate(null)}><IconArrowBackUp/></button>
      </aside>}
      <Approvals controls={data.controls} approvals={data.approvals}/>
      {data.failure && <Retry message={data.failure} busy={data.busy}/>}
      {(error || offline) && <div role="alert">{error || "本地服务未连接，正在重试…"}</div>}
      {(files.length > 0 || uploading) && <div className="materials pending">
        {files.map((file,i) => <Material key={file.id+i} file={file}
          remove={sending || uploading ? undefined : () => changeFiles(files.filter((_,j) => i !== j))}/>)}
        {uploading && <span>正在上传…</span>}
      </div>}
      {voice.panel}
      <form onSubmit={e => {e.preventDefault(); void send();}}
        data-dragging={dragging || undefined}
        onDragOver={e => {
          if (!e.dataTransfer.types.includes("Files")) return;
          e.preventDefault();
          e.dataTransfer.dropEffect = sending || uploading ? "none" : "copy";
          setDragging(!sending && !uploading);
        }}
        onDragLeave={e => {
          if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false);
        }}
        onDrop={e => {
          setDragging(false);
          if (!e.dataTransfer.files.length) return;
          e.preventDefault();
          void addFiles(Array.from(e.dataTransfer.files));
        }}>
        {quote && <QuoteBar quote={quote} jump={sequence => jumpToQuote(sequence)} remove={() => changeQuote()}/>}
        <input type="file" hidden multiple ref={picker} onChange={e => {
          void addFiles(Array.from(e.target.files ?? [])); e.target.value = "";
        }}/>
        <textarea onPaste={e => {
          if (e.clipboardData.files.length) {e.preventDefault(); void addFiles(Array.from(e.clipboardData.files));}
        }} ref={input} onFocus={() => setNoteOpen(false)} rows={1} aria-label="消息" readOnly={sending} {...voice.field}
          aria-description={peek ? "接续「"+title(peek)+"」" : start ? undefined : topic?.title}
          onKeyDown={e => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault(); void send();
            }
          }}/>
        <div className="composer-actions">
          <button type="button" className="attach" title="添加附件" aria-label="添加附件" disabled={sending || uploading}
            onClick={() => picker.current?.click()}><IconPaperclip/></button>
          {!position && fresh >= 0 && <button type="button" className="return has-update" title="查看新回复" aria-label="查看新回复" onClick={()=>locate(rows[fresh].message.id,rows[fresh].reply.sequence)}><IconMessageCircle/></button>}
          {returnTo !== undefined ? <button type="button" className="bottom" title="返回引用处" aria-label="返回引用处" onClick={()=>jumpToQuote(returnTo)}><IconArrowBackUp/></button>
            : head && !start && !following && <button type="button" className="bottom" title="回到底部" aria-label="回到底部" onClick={scrollToBottom}><IconArrowDown/></button>}
        </div>
        {data.modelSettings && !headerPicker && models.picker}
        {voice.controls}
        <button className="send" hidden={mobile && !text.trim() && !files.length} title="发送" aria-label="发送" disabled={voice.active || (!text.trim() && !files.length) || uploading || sending || models.saving}><IconArrowUp/></button>
      </form>
    </footer>
    <dialog onClose={() => setHistory(false)} ref={popup} aria-label="历史" onClick={e => {
      if (e.target === e.currentTarget) popup.current?.close();
    }}>
      <div className="panel history"><div className="panelTitle"><h2>历史</h2>
        <button aria-label="关闭" onClick={() => popup.current?.close()}><IconX/></button></div>
        {history && <MessageIndex {...links} history bookmark={bookmark}/>}
      </div>
    </dialog>
    {section && <Settings speechContextKey={speechContextKey} page={section} anchor={traceAnchor} select={page=>{setTraceAnchor(undefined);setSection(page)}} close={()=>{setTraceAnchor(undefined);setSection(null)}} managed={!!data.modelSettings} models={models}>
      <MessageIndex {...links} bookmark={bookmark}/>
    </Settings>}
  </div></MantineProvider>;
}
