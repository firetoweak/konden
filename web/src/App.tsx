import { AgentIndicators } from "./AgentActivity";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Virtuoso, type VirtuosoHandle } from "react-virtuoso";
import {MarkdownMessage} from "./features/conversation/MarkdownMessage";
import { Material, restoreFiles, saveFiles, upload, type Attachment } from "./Attachments";
import { IconMessageCircleUp, IconActivity, IconPlayerStopFilled, IconChevronUp, IconNote, IconInbox, IconPlus, IconPaperclip, IconArrowDown, IconArrowUp, IconArrowBackUp, IconBookmark, IconBookmarkFilled, IconSun, IconMoon, IconAdjustments, IconLayoutSidebarRight } from "@tabler/icons-react";
import { createClientId, formatMessageTime, restoreComposerText, saveComposerText } from "./index";
import { ConversationRail, useUnreadMessages, type TimedReply } from "./ConversationRail";
import {recentTranscript} from "./features/conversation/topics";
import {windowKey} from "./features/conversation/pages";
import {useConversation, type Snapshot, type Load} from "./features/conversation/useConversation";
import {MessageBody, QuoteCards} from "./features/conversation/MessageBody";
import {quoteImages, splitQuotes, withQuotes, type Quote} from "./features/conversation/quote";
import type { HighlightPin } from "./features/conversation/AnnotationOverlay";
import "./main.css";
import { CommentMic } from "./features/conversation/CommentVoice";
import { useDictation } from "./features/conversation/DictationControls";
import { useModelSettingsState } from "./features/models/ModelSettingsState";
import { Settings, type Section } from "./Settings";
import { MessageIndex, QuickLinks } from "./MessageIndex";
import { MantineProvider } from "@mantine/core";
import { useMediaQuery } from "@mantine/hooks";

import { Approvals, InboxQuoteBlock, QuestionCard, Retry, ReviewInbox } from "./Interactions";
import { DocumentPane } from "./features/document/DocumentPane";
import { useWorkspaceView } from "./features/document/useWorkspaceView";
import type { FilePin } from "./features/document/FileView";
import type { CitationSource } from "./features/document/useFileView";
import { docFromAttachment, type WorkbenchDoc } from "./features/document/preview";
import { request } from "./request";

const NEW_CONVERSATION = "new";

function Logo() {
  return <svg className="logo" viewBox="0 0 32 32" aria-hidden="true">
    <path d="M5 3v26m1-12C19 17 15 5 27 5M7 17c10 0 9 10 20 10" stroke="currentColor" strokeWidth="4" strokeLinecap="round" fill="none"/>
    <circle cx="25" cy="16" r="3.4" fill="#bf7638"/>
  </svg>;
}

const bottomThreshold = 24;

function ThreadFooter() {
  return <div className="thread thread-end"/>;
}

export function App() {
  const {data,offline,load,reading,refreshTail} = useConversation();
  return data ? <Conversation key={data.space} data={data} load={load} reading={reading} refreshTail={refreshTail} offline={offline}/>
    : offline ? <p className="loading">本地服务未连接，正在重试…</p> : null;
}

function Conversation({data, load, reading, refreshTail, offline}: {
  data: Snapshot; reading: React.RefObject<string|null>; load: Load; offline: boolean;
  refreshTail: () => Promise<void> | undefined;
}) {
  const {space, head, note, windows} = data;
  const reviewItems = useMemo(() => (data.questions ?? []).filter(q => q.in_inbox), [data.questions]);
  const [noteOpen, setNoteOpen] = useState(Boolean(note));
  const [inboxOpen, setInboxOpen] = useState(false);
  const [seenNote, setSeenNote] = useState(note?.id);
  useEffect(() => {
    if (!note) setNoteOpen(false);
    else if (noteOpen) setSeenNote(note.id);
  }, [note?.id, noteOpen]);
  useEffect(() => {
    if (!reviewItems.length) setInboxOpen(false);
  }, [reviewItems.length]);
  useEffect(() => {
    if (!noteOpen && !inboxOpen) return;
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape") { setNoteOpen(false); setInboxOpen(false); }
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [noteOpen, inboxOpen]);
  const topics = useMemo(()=>{
    const result = new Map(data.topics.map(t=>[t.id,t]));
    for (const view of Object.values(windows)) {
      if (view.info && !result.has(view.info.id)) result.set(view.info.id,view.info);
    }
    return result;
  },[data.topics,windows]);
  const topicKey = "konden.topic." + space;
  const [selected, selectTopic] = useState(()=>localStorage.getItem(topicKey));
  const current = selected ?? data.active;
  const topic = topics.get(current ?? "");
  const locationKey = "konden.location." + space;
  const [start, setStart] = useState(() => localStorage.getItem(locationKey) === NEW_CONVERSATION);
  const [traceAnchor, setTraceAnchor] = useState<string>();
  const viewKey = windowKey(current);
  const view = windows[viewKey];
  const messages = view?.messages;
  const live = !start && current === data.active;
  const replyTo = start ? null : selected ?? (topic?.user ? current : null);
  const [section, setSection] = useState<Section|null>(null);
  // Undefined until the reader opens or dismisses the panel.
  const [paneOpen, setPaneOpen] = useState<boolean>();
  const [openDocs, setOpenDocs] = useState<WorkbenchDoc[]>([]);
  const [activeDocKey, setActiveDocKey] = useState<string>("launcher");
  const [paneWidth, setPaneWidth] = useState(() => {
    const saved = Number(localStorage.getItem("konden.docPane.width"));
    return Number.isFinite(saved) && saved >= 30 && saved <= 68 ? saved : 48;
  });
  const resizePane = useCallback((nextWidth: number) => {
    setPaneWidth(nextWidth);
    localStorage.setItem("konden.docPane.width", String(nextWidth));
  }, []);
  const openDoc = useCallback((doc: WorkbenchDoc) => {
    setSide(false);
    const existing = openDocs.find(item => item.key === doc.key ||
      (item.source === "attachment" && doc.source === "attachment" && item.attachmentId === doc.attachmentId) ||
      (item.source === "workspace" && doc.source === "workspace" && item.path === doc.path));
    if (!existing) setOpenDocs(prev => [...prev, doc]);
    setActiveDocKey(existing?.key ?? doc.key);
    setPaneOpen(true);
  }, [openDocs]);
  const openPreview = useCallback((file: Attachment) => {
    openDoc(docFromAttachment(file));
  }, [openDoc]);
  const closeDocTab = useCallback((key: string) => {
    if (key.startsWith("browser:")) void window.workBrowser?.close(key);
    setOpenDocs((prev) => {
      const next = prev.filter((item) => item.key !== key);
      setActiveDocKey((currentKey) =>
        currentKey !== key ? currentKey : (next[Math.min(prev.findIndex(item=>item.key===key),next.length-1)]?.key ?? "launcher"),
      );
      return next;
    });
  }, []);
  const closePreview = useCallback(() => setPaneOpen(false), []);
  const [sideOpen, setSide] = useState<boolean>();
  const side = sideOpen ?? (!!data.markCount && !start && !paneOpen && window.innerWidth > 1100);
  useEffect(()=>{
    const screen = window.matchMedia("(max-width:1100px)");
    const collapse = () => { if (screen.matches) setSide(false); };
    screen.addEventListener("change", collapse);
    return () => screen.removeEventListener("change", collapse);
  },[]);
  const [dark, setDark] = useState(() => localStorage.getItem("konden.theme") === "dark");
  const configure = useCallback(() => setSection("models"), []);
  const models = useModelSettingsState(!!data.modelSettings, configure);
  const mobile = useMediaQuery("(max-width: 600px)");
  useEffect(() => {
    if (!side) return;
    const dismiss = (event:KeyboardEvent) => {
      if (event.key==="Escape" && !section && !noteOpen && !document.querySelector('[role="dialog"]')) setSide(false);
    };
    document.addEventListener("keydown", dismiss);
    return () => document.removeEventListener("keydown", dismiss);
  },[side, section, noteOpen]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const canGreet = data.firstVisit && (!data.modelSettings || models.ready);
  useEffect(() => {
    if (!canGreet) return;
    void request("greet?" + new URLSearchParams({space}), {}).catch(e => setError(String(e)));
  }, [canGreet, space]);
  const draft = space + "." + (start ? NEW_CONVERSATION : (selected || topic?.user) ? viewKey : "live");
  const [content, setContent] = useState("");
  const {body:text, quotes} = useMemo(() => splitQuotes(content), [content]);
  const [returnTo, setReturnTo] = useState<number>();
  const [files, setFiles] = useState<Attachment[]>([]);
  const materials = quoteImages(quotes, files);
  const activeDraft = useRef(draft);
  useLayoutEffect(()=>{
    activeDraft.current = draft;
    setContent(restoreComposerText(draft));
    setReturnTo(undefined);
    setFiles(restoreFiles(draft));
  },[draft]);
  const [uploads, setUploads] = useState<Record<string, string | null>>({});
  const uploading = uploads[draft] === null;
  function setUpload(status?: string | null) {
    setUploads(old => {
      const next = {...old};
      if (status === undefined) delete next[draft];
      else next[draft] = status;
      return next;
    });
  }
  const [dragging, setDragging] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  function changeFiles(next: Attachment[]) {
    saveFiles(draft, next);
    if (activeDraft.current === draft) setFiles(next);
  }
  async function addFiles(selected: File[]) {
    if (!selected.length || sending || uploading) return;
    setUpload(null);
    setError("");
    const next = [...files];
    try {
      for (const file of selected) {
        next.push(await upload(file));
        changeFiles([...next]);
      }
      setUpload();
    } catch (e) {
      setUpload(e instanceof Error ? e.message : "上传失败，请重试。");
    }
  }
  const input = useRef<HTMLTextAreaElement>(null);
  function changeDraft(value: string) {
    setContent(value);
    saveComposerText(draft, value);
  }
  function changeText(value: string) {
    changeDraft(withQuotes(value, quotes));
  }
  function addQuote(next: Quote) {
    if (sending) return;
    changeDraft(withQuotes(text, [...quotes, next]));
    input.current?.focus({preventScroll:true});
  }
  function removeQuote(index: number) {
    if (sending || uploading) return;
    const image = materials.inline[index];
    if (image) changeFiles(files.filter(file => file !== image));
    changeDraft(withQuotes(text, quotes.filter((_, i) => i !== index)));
  }
  async function citeDocument(name: string, excerpt: string, comment?: string, source?: CitationSource, image?: File) {
    if (!source && !image) {
      addQuote({ kind: "document", fileName: name, text: excerpt, comment });
      return;
    }
    if (sending || uploading) throw new Error("请等当前消息或附件发送完毕再引用");
    const focus = document.activeElement;
    setUpload(null);
    try {
      const target = await source?.();
      const attachment = image && await upload(image);
      // Keep typing and draft changes during a copy/upload. The callback is
      // bound to the draft and document from the original confirmation.
      const current = splitQuotes(restoreComposerText(draft));
      const next = withQuotes(current.body, [...current.quotes, {
        kind:"document", fileName:name, text:excerpt, comment, target, screenshot:attachment?.id,
      }]);
      saveComposerText(draft, next);
      if (attachment) changeFiles([...files, { ...attachment, citation: true }]);
      if (activeDraft.current === draft) {
        setContent(next);
        if (document.activeElement === focus || document.activeElement === document.body) {
          input.current?.focus({preventScroll:true});
        }
      }
    } finally {
      setUpload();
    }
  }
  const pinsByMessage = useMemo(() => {
    const map = new Map<number, HighlightPin[]>();
    quotes.forEach((item, idx) => {
      if (item.kind !== "message") return;
      const list = map.get(item.sequence) ?? [];
      list.push({ index: idx + 1, text: item.text });
      map.set(item.sequence, list);
    });
    return map;
  }, [quotes]);
  const pinsByFile = useMemo(() => {
    const record: Record<string, FilePin[]> = Object.create(null);
    quotes.forEach((item, idx) => {
      if (item.kind !== "document") return;
      (record[item.target?.path ?? item.fileName] ??= []).push({ index: idx + 1, text: item.text, target: item.target });
    });
    return record;
  }, [quotes]);
  const retry = useRef<{text: string; artifact_refs?: string[]; reply_to: string | null; new_conversation?: boolean; delivery_id: string} | null>(null);
  const list = useRef<VirtuosoHandle>(null);
  const viewport = useRef<HTMLElement | null>(null);
  const lastBottomScrollTop = useRef(0);
  const setViewportElement = useCallback((el: HTMLElement | Window | null) => {
    lastBottomScrollTop.current = 0;
    viewport.current = el instanceof HTMLElement ? el : null;
  }, []);
  const readings = useRef(new Map<string,{index:number; offset:number}>());
  const [landing,setLanding] = useState<{key:string;sequence:number}>();
  const followTail = useRef(false);
  const [following, setFollowing] = useState(true);
  useLayoutEffect(()=>{
    reading.current = !start && view && (view.newer || !following) ? viewKey : null;
  },[reading,viewKey,view,start,following]);
  function scrollToBottom() {
    readings.current.delete(draft);
    if (view?.newer && view.topic) {
      void fetchPage({topic:view.topic}).then(page=>{
        if (page) {setLanding(undefined);remount(n=>n+1);}
      });
      return;
    }
    list.current?.scrollToIndex({index: "LAST", align: "end"});
  }
  useLayoutEffect(()=>{
    if (!followTail.current || start || !view) return;
    followTail.current = false;
    const frame = requestAnimationFrame(scrollToBottom);
    return ()=>cancelAnimationFrame(frame);
  },[start,viewKey,!!view,sending]);
  function trackBottom(bottom: boolean) {
    if (bottom && viewport.current?.scrollTop && !view?.newer) {
      readings.current.delete(draft);
      setLanding(undefined);
    }
    setFollowing(bottom);
  }
  const path = useMemo(()=>start ? [] : Object.values(messages ?? {}).sort((a,b)=>a.sequence-b.sequence),[start,messages]);
  const availableFiles = useMemo(() => {
    const seen = new Set<string>();
    const result: Attachment[] = [];
    const push = (item: Attachment) => {
      if (item.image || seen.has(item.id)) return;
      seen.add(item.id);
      result.push(item);
    };
    for (let i = files.length - 1; i >= 0; i--) push(files[i]);
    for (let i = path.length - 1; i >= 0; i--) {
      const list = path[i].attachments ?? [];
      for (let j = list.length - 1; j >= 0; j--) push(list[j]);
    }
    return result;
  }, [files, path]);
  const togglePane = useCallback(() => {
    if (paneOpen) {
      setPaneOpen(false);
      return;
    }
    setSide(false);
    setPaneOpen(true);
  }, [paneOpen]);
  const [generation,remount] = useState(0);
  const pending = useRef<AbortController|null>(null);
  const [pageError,setPageError] = useState("");
  const [retryPage,retryLoad] = useState(0);
  const fetchPage = useCallback(async (params:Record<string,string>, direction?:"before"|"newer")=>{
    if (direction && pending.current) return;
    pending.current?.abort();
    const task = pending.current = new AbortController();
    setPageError("");
    try {
      return await load(params,task.signal,direction);
    } catch (e) {
      if (!task.signal.aborted) setPageError(String(e));
    } finally {
      if (pending.current===task) pending.current=null;
    }
  },[load]);
  useEffect(()=>()=>{
    pending.current?.abort();
    pending.current=null;
  },[viewKey,start]);
  useEffect(()=>{
    if (!start && !view && current) {
      void fetchPage({topic:current});
    }
  },[viewKey,!!view,start,fetchPage,retryPage]);
  function extend(direction:"before"|"newer") {
    if (!view?.topic || !path.length || (direction==="before" ? !view.start : !view.newer)) return;
    const edge = direction==="before" ? path[0] : path.at(-1)!;
    void fetchPage({topic:view.topic,[direction]:String(edge.sequence)},direction);
  }
  const speechContextKey = "konden.dictation.context." + space;
  const [micBusy, setMicBusy] = useState(false);
  const mic = {
    busy: micBusy || offline || (!start && !view), setBusy: setMicBusy,
    context: (prefix: string) => {
      const draft = localStorage.getItem(speechContextKey + ".draft") === "1" ? prefix : "";
      if (start || localStorage.getItem(speechContextKey) !== "1") return recentTranscript([],undefined,draft);
      if (view?.topic && (view.start || view.newer)) {
        const params = new URLSearchParams({index:"speech", topic:view.topic});
        return request("conversation?"+params).then(r=>r.json()).then(page=>{
          if (page.space!==space) throw new Error("对话已切换");
          return recentTranscript(page.turns,undefined,draft);
        });
      }
      return recentTranscript(path,undefined,draft);
    },
  };
  const voice = useDictation(draft, text, input, changeText, sending, mic);
  const visibleDoc = paneOpen ? openDocs.find(doc => doc.key === activeDocKey) : undefined;
  const workspace = useWorkspaceView(openDoc,
    !mobile && (visibleDoc?.source === "workspace" ||
      (live && !section && !sideOpen && !noteOpen && !inboxOpen && paneOpen === undefined &&
        !voice.active && !uploading && !content && !files.length && !quotes.length)),
    visibleDoc?.source === "workspace" ? visibleDoc : undefined,
  );
  const unread = useUnreadMessages(space, viewport, path, data.sequence);
  const fresh = useMemo(()=>path.findIndex(unread),[path,unread]);
  const hasUpdates = useMemo(()=>data.topics.some(t=>unread(t.source)) || path.some(unread),[data.topics,path,unread]);
  useLayoutEffect(() => {
    const field = input.current!;
    field.style.height = "auto";
    field.style.height = field.scrollHeight + "px";
  }, [voice.field.value, start, head, mobile]);
  function rememberReading() {
    const root = viewport.current;
    if (!root || start) return;
    readings.current.delete(draft);
    if (root.scrollHeight - root.clientHeight - root.scrollTop <= bottomThreshold) return;
    const top = root.getBoundingClientRect().top;
    for (const row of root.querySelectorAll<HTMLElement>("[data-row]")) {
      if (row.getBoundingClientRect().bottom > top) {
        readings.current.set(draft, {index:Number(row.dataset.row), offset:top-row.getBoundingClientRect().top});
        break;
      }
    }
  }
  function choose(id: string | null) {
    setLanding(undefined);
    selectTopic(id);
    if (id) localStorage.setItem(topicKey,id);
    else localStorage.removeItem(topicKey);
  }
  function openLatest() {
    const latest = data.latestUserTopic ?? data.active;
    if (sending || !latest) return;
    if (!start && current === latest && view) {
      setLanding(undefined);
      scrollToBottom();
    } else {
      rememberReading();
      choose(latest === data.active ? null : latest);
      followTail.current = true;
    }
    navigate(null);
  }
  function openBookmark(id:string) {
    if (sending) return;
    if (!start && current === id && view) {
      if (fresh >= 0) locate(path[fresh].id);
      else scrollToBottom();
    } else {
      rememberReading();
      choose(id);
    }
    navigate(null);
  }
  function navigate(id: typeof NEW_CONVERSATION | null, compose = false) {
    if (sending) return;
    setNoteOpen(false);
    setSection(null);
    if (id) {
      setSide(undefined);
      setLanding(undefined);
      rememberReading();
      localStorage.setItem(locationKey, id);
    } else {
      if (window.innerWidth <= 1100) setSide(false);
      localStorage.removeItem(locationKey);
    }
    if (compose) requestAnimationFrame(()=>input.current?.focus({preventScroll:true}));
    setPageError("");
    setStart(!!id);
    setError("");
  }
  function locate(id:string, sequence=messages?.[id]?.sequence) {
    if (sending) return;
    if (window.innerWidth <= 1100) setSide(false);
    const index = path.findIndex(row=>row.sequence===sequence);
    if (index<0) {
      void fetchPage(sequence===undefined ? {target:id} : {around:String(sequence)}).then(page=>{
        if (!page?.window.info) return;
        const target = page.window.info;
        if (target.id!==topic?.id) rememberReading();
        choose(target.id);
        navigate(null);
        readings.current.delete(space+"."+windowKey(target.id));
        setLanding({key:windowKey(target.id),sequence:sequence ?? page.messages[id].sequence});
        remount(n=>n+1);
      });
      return;
    }
    setSection(null);
    const rowId = "msg-"+path[index].id;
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
    const row = path.find(row => row.sequence === sequence);
    setReturnTo(from);
    locate(row?.id ?? "", sequence);
  }
  function messageBody(reply: TimedReply, user = false) {
    const {body, quotes: replyQuotes} = user ? splitQuotes(reply.text) : {body: reply.text, quotes: []};
    const {separate, inline} = quoteImages(replyQuotes, reply.attachments ?? []);
    return <>
      {!!separate.length && <div className="materials">
        {separate.map((file, i) => <Material key={file.id+i} file={file} onPreview={openPreview}/>)}
      </div>}
      {reply.text && (!user || !reply.attachments?.length || reply.text !== "［附件］") && <MessageBody
        source={{sequence:reply.sequence, author:user ? "我" : "Konden", text:body}}
        nextBadgeNumber={quotes.length + 1}
        pins={pinsByMessage.get(reply.sequence) ?? []}
        onQuote={addQuote}>
        {reply.inboxQuote && <InboxQuoteBlock quote={reply.inboxQuote}/>}
        {replyQuotes.length > 0 && <QuoteCards quotes={replyQuotes} images={inline} openDocument={workspace.visit}
          jump={sequence => jumpToQuote(sequence, reply.sequence)}/>}
        <QuestionCard mic={mic} reply={reply} space={space} questions={data.questions}>
          <MarkdownMessage text={body} openDocument={user ? undefined : workspace.visit}
            activePath={visibleDoc?.source === "workspace" ? visibleDoc.path : undefined}/>
        </QuestionCard>
      </MessageBody>}
    </>;
  }
  const marks = useMemo(()=>path.filter(m=>m.saved).map(m=>m.id),[path]);
  function bookmark(id: string, saved = !!messages?.[id]?.saved) {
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
  const empty = !voice.recording && !text.trim() && !files.length && !quotes.length;
  const sendDisabled = (!start && !view) || (voice.active && !voice.recording) || empty || sending || uploading;
  async function send() {
    if (sendDisabled) return;
    setSending(true);
    try {
      const body = voice.recording ? await voice.finishForSend() : text;
      if (body === undefined || (!body.trim() && !files.length && !quotes.length)) return;
      await deliver(voice.recording || materials.inline.some(Boolean) ? withQuotes(body, quotes, files) : content);
    } catch (e) {
      setError(e instanceof Error ? e.message : "未确认送达，请重试。");
    } finally { setSending(false); }
  }
  async function deliver(content: string) {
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
    await request("send", payload);
    retry.current = null;
    saveComposerText(draft, "");
    saveFiles(draft, []);
    if (uploads[draft]) setUpload();
    setContent("");
    setReturnTo(undefined);
    setFiles([]);
    // The first message and "new conversation" get a topic from the server.
    // Clear the accepted draft now, then wait for the new draft's identity.
    if (replyTo === null) await refreshTail();
    if (start) choose(null);
    readings.current.delete(draft);
    followTail.current = true;
    navigate(null);
    requestAnimationFrame(() => input.current?.focus({preventScroll: true}));
  }
  const links = {data,openBookmark,locate,unread,bookmark};
  const targetIndex = landing?.key===viewKey ? path.findIndex(r=>r.sequence===landing.sequence) : -1;
  // Virtuoso anchors existing rows when this decreases by the number prepended.
  const first = (view?.start ?? 0)+1;
  const restored = readings.current.get(draft);
  // Unread replies are an entry point when opening a conversation. Replacing
  // its tail while following (or on 回到底部) must land on the last row.
  const opened = useRef<string|null>(null);
  useLayoutEffect(()=>{ opened.current = view ? viewKey : null; },[viewKey,!!view]);
  const landingIndex = targetIndex>=0 ? {index:targetIndex,offset:0} : restored ??
    (opened.current!==viewKey && fresh>=0 ? {index:fresh,offset:0} : undefined);
  const greetingPending = live && !head && !data.failure && canGreet && !error;
  const running = !offline && (data.busy || greetingPending || data.agents?.some(
    item => item.state === "starting" || item.state === "running" || item.state === "stopping"
  ));
  const failed = !offline && !!data.failure;
  return <MantineProvider forceColorScheme={dark?"dark":"light"} theme={{primaryColor:"dark",defaultRadius:"md"}}>
  <CommentMic.Provider value={{mic, scope: JSON.stringify([draft, activeDocKey, paneOpen, section])}}>
  <div className={"shell"+(start?" landing":"")+(paneOpen?" has-doc-pane":"")}>
    <div className="conversation-pane">
    <header>{!start && <button type="button" className="brand" disabled={!head} aria-label="主页" onClick={()=>{
      if (head) navigate(NEW_CONVERSATION, true);
    }}><Logo/>{!mobile && "konden"}</button>}
      {head && <button className="latest-chat" title="最新会话" aria-label="最新会话" disabled={sending}
        onClick={openLatest}><IconMessageCircleUp/></button>}
      {!!data.agents?.length && <AgentIndicators items={data.agents} offline={offline}/>}
      {head && !start && <button type="button" className="new-chat" title="新对话" aria-label="新对话"
        disabled={sending} onClick={()=>navigate(NEW_CONVERSATION,true)}><IconPlus/></button>}
      <div className="toolbar">
      {reviewItems.length > 0 && <button className="inbox-tab has-update" aria-label={`待你过目（${reviewItems.length}）`}
        title={`待你过目（${reviewItems.length}）`} aria-expanded={inboxOpen} aria-controls="inbox"
        onClick={() => { setNoteOpen(false); setInboxOpen(!inboxOpen); }}>
        <IconInbox/><span>{reviewItems.length}</span>
      </button>}
      {note && <button className={"note-tab" + (!noteOpen && seenNote !== note.id ? " has-update" : "")}
        aria-label="便签" title="便签" aria-expanded={noteOpen} aria-controls="note"
        onClick={() => { setInboxOpen(false); setNoteOpen(!noteOpen); }}><IconNote/></button>}
      <button className={hasUpdates ? "has-update" : ""} title="书签" aria-label="打开书签" aria-expanded={side} onClick={()=>{
        const next = !side;
        if (next) setPaneOpen(false);
        setSide(next);
      }}><IconBookmark/></button>
      <button title="工作面板" aria-label="工作面板" aria-expanded={!!paneOpen} onClick={togglePane}><IconLayoutSidebarRight/></button>
      <button aria-label="切换主题" title="切换主题" onClick={()=>{
        localStorage.setItem("konden.theme", dark?"light":"dark");setDark(!dark);
      }}>{dark?<IconSun/>:<IconMoon/>}</button>
      <button aria-label="设置" title="设置" onClick={()=>{setNoteOpen(false);setInboxOpen(false);configure();}}><IconAdjustments/></button>
      </div>
    </header>
    {side && <>
      <button className="side-shade" aria-label="关闭导航" onClick={()=>setSide(false)}/>
      <QuickLinks {...links} topics={topics} current={start ? null : current} close={()=>setSide(false)} all={()=>{
        if (window.innerWidth<=1100) setSide(false);
        setSection("marks");
      }}/>
    </>}
    {reviewItems.length > 0 && inboxOpen && <ReviewInbox items={reviewItems} space={space}
      onClose={() => setInboxOpen(false)}
      onAnswered={() => { setInboxOpen(false); choose(null); navigate(null); }}/>}
    {note && noteOpen && <section id="note" aria-label="主线便签">
      <div>便签<time dateTime={note.at} title={formatMessageTime(note.at).full}>{formatMessageTime(note.at).short}</time>
        <button aria-label="收起便签" title="收起便签" onClick={() => setNoteOpen(false)}><IconChevronUp/></button></div>
      <div className="note-body">{note.text}</div>
    </section>}
    <Virtuoso key={draft+":"+generation+":"+view?.initialStart} className="viewport" ref={list} data={path}
      firstItemIndex={first}
      onScroll={event=>{
        const el=event.currentTarget;
        if (el.scrollHeight - el.clientHeight - el.scrollTop <= bottomThreshold) lastBottomScrollTop.current = el.scrollTop;
        else if (el.scrollTop + bottomThreshold < lastBottomScrollTop.current) setFollowing(false);
        if (el.scrollTop<320) extend("before");
        else if (el.scrollHeight-el.scrollTop-el.clientHeight<320) extend("newer");
      }}
      scrollerRef={setViewportElement}
      initialItemCount={Math.min(path.length, 10)}
      initialTopMostItemIndex={landingIndex === undefined ? {index:"LAST",align:"end"} : {...landingIndex,align:"start"}}
      atBottomThreshold={bottomThreshold} atBottomStateChange={trackBottom}
      // Initial measurement must not pull a restored reading position to the end.
      followOutput={!view?.newer && restored === undefined && targetIndex<0}
      // A late resize can precede Virtuoso's bottom notification. Check the
      // previous edge so a simultaneous scroll into history always wins.
      totalListHeightChanged={() => {
        const el = viewport.current;
        if (!el || !following || view?.newer || landingIndex) return;
        if (el.scrollTop + bottomThreshold >= lastBottomScrollTop.current && el.scrollHeight > el.scrollTop + el.clientHeight)
          el.scrollTop = el.scrollHeight;
      }}
      computeItemKey={(_, row) => row.sequence}
      components={{Footer: ThreadFooter}}
      itemContent={(absolute, m) => {
        const i = absolute-first;
        const time = formatMessageTime(m.at);
        const date = new Date(m.at);
        const previousDay = i ? new Date(path[i-1].at) : new Date();
        const divider = previousDay.toDateString() !== date.toDateString() &&
          <div className="date">{date.toLocaleDateString("zh-CN",{month:"short",day:"numeric",weekday:"short"})}</div>;
        return <div className="thread" id={"msg-" + m.id} data-row={i}>
          {divider}
          <article className={m.user ? "user" : "agent"}>
            {!m.user && <Logo/>}
            <div className="body">
              {!m.user && unread(m) && <i data-unread={m.id} aria-hidden="true"/>}
              {messageBody(m, m.user)}
              <div className="meta"><time title={time.full}>{time.short}</time>{bookmark(m.id)}
                {!m.user && <button className="pin" aria-label="查看执行轨迹" title="查看执行轨迹"
                  onClick={()=>{setTraceAnchor(m.id);setSection("trace")}}><IconActivity/></button>}</div>
            </div>
          </article>
        </div>;
      }}/>
    {!mobile && <ConversationRail key={"rail:" + draft} path={path} marks={marks} viewport={viewport} locateMessage={locate}
      unread={unread}/>}
    {returnTo === undefined && head && !start && (!following || view?.newer) && <div className="bottom-anchor">
      <button type="button" className="bottom" title="回到底部" aria-label="回到底部" onClick={scrollToBottom}><IconArrowDown aria-hidden="true"/></button>
    </div>}
    <footer>
      {start && <h1 className="greeting"><Logo/>konden</h1>}
      <Approvals controls={data.controls} approvals={data.approvals} authorizations={data.authorizations}/>
      {models.error && <div role="alert">{models.error} <button onClick={models.refresh}>重试</button></div>}
      {data.failure && <Retry message={data.failure} busy={data.busy}/>}
      {(error || pageError || offline) && <div role="alert">{error || pageError || "本地服务未连接，正在重试…"}
        {pageError && !view && <button onClick={()=>retryLoad(n=>n+1)}>重新加载</button>}
      </div>}
      {uploads[draft] && <div role="alert">{uploads[draft]}</div>}
      {workspace.result}
      {(materials.separate.length > 0 || uploading) && <div className="materials pending">
        {materials.separate.map((file,i) => <Material key={file.id+i} file={file} onPreview={openPreview}
          remove={sending || uploading ? undefined : () => changeFiles(files.filter(item => item !== file))}/>)}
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
        <span className="composer-activity" role="status" aria-hidden={!running && !failed}
          aria-label={failed ? "主线执行失败" : "正在执行"}
          data-running={running || undefined} data-failed={failed || undefined}/>
        {quotes.length > 0 && <QuoteCards quotes={quotes} images={materials.inline} openDocument={workspace.visit}
          jump={sequence => jumpToQuote(sequence)} remove={sending || uploading ? undefined : removeQuote}/>}
        <input type="file" hidden multiple ref={picker} onChange={e => {
          void addFiles(Array.from(e.target.files ?? [])); e.target.value = "";
        }}/>
        <textarea onPaste={e => {
          if (e.clipboardData.files.length) {e.preventDefault(); void addFiles(Array.from(e.clipboardData.files));}
        }} ref={input} onFocus={() => setNoteOpen(false)} rows={1} aria-label="消息" readOnly={sending} {...voice.field}
          aria-description={start ? undefined : topic?.title}
          onKeyDown={e => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.nativeEvent.keyCode !== 229) {
              e.preventDefault();
              if (!e.repeat) void send();
            }
          }}/>
        <div className="composer-actions">
          <button type="button" className="attach" title="添加附件" aria-label="添加附件" disabled={sending || uploading}
            onClick={() => picker.current?.click()}><IconPaperclip/></button>
          {live && data.busy && <button type="button" className="stop-reply" disabled={sending}
            title="请求停止" aria-label="请求停止" onClick={requestStop}><IconPlayerStopFilled/></button>}
          {returnTo !== undefined && <button type="button" className="quote-return" title="返回引用处" aria-label="返回引用处" onClick={()=>jumpToQuote(returnTo)}><IconArrowBackUp/></button>}
        </div>
        {voice.controls}
        <button className="send" hidden={empty} title="发送" aria-label="发送" disabled={sendDisabled}><IconArrowUp/></button>
      </form>
    </footer>
    </div>
    {(paneOpen || openDocs.length > 0) && (
      <DocumentPane
        hidden={!paneOpen}
        tabs={openDocs}
        activeKey={activeDocKey}
        conversationFiles={availableFiles}
        nextBadgeNumber={quotes.length + 1}
        pinsByFile={pinsByFile}
        width={paneWidth}
        onSelectTab={setActiveDocKey}
        onReorder={keys => setOpenDocs(keys.map(key => openDocs.find(doc => doc.key === key)!))}
        onOpenDoc={openDoc}
        onCloseTab={closeDocTab}
        onResize={resizePane}
        onClose={closePreview}
        view={workspace.view}
        onLink={(original, copy) => setOpenDocs(tabs => tabs.map(tab => tab === original ? copy : tab))}
        onCite={citeDocument}
        onClip={(name, text, comment, image, source) => citeDocument(name, text, comment, source, image)}
      />
    )}
    {section && <Settings speechContextKey={speechContextKey} page={section} anchor={traceAnchor} select={page=>{setTraceAnchor(undefined);setSection(page)}} close={()=>{setTraceAnchor(undefined);setSection(null)}} managed={!!data.modelSettings} models={models}>
      <MessageIndex {...links}/>
    </Settings>}
  </div></CommentMic.Provider></MantineProvider>;
}
