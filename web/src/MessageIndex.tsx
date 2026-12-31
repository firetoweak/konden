import {Modal, Tooltip} from "@mantine/core";
import {useCallback, useEffect, useRef, useState} from "react";
import {Virtuoso} from "react-virtuoso";
import {
  IconSearch, IconPaperclip, IconPencil, IconCheck, IconX,
  IconPin, IconPinFilled, IconPinnedOff, IconChevronDown, IconChevronUp,
} from "@tabler/icons-react";
import {historyPage, replyRange, topicsPage} from "./features/conversation/history";
import type {Topic, Summary} from "./features/conversation/topics";
import {excerpt} from "./ConversationRail";
import {formatMessageTime} from "./index";

function topicTime(at:string) {
  const date = new Date(at), today = new Date();
  if (date.toDateString() === today.toDateString()) return formatMessageTime(at).short;
  today.setDate(today.getDate()-1);
  return date.toDateString() === today.toDateString() ? "昨天" : `${date.getMonth()+1}/${date.getDate()}`;
}

export function QuickLinks({
  space, sequence, directoryVersion, topics, moreTopics, openTopic, renameTopic, pinTopic, history, replies, current,
}:{
  space:string; sequence:number; directoryVersion?:number;
  topics:Topic[]; moreTopics:boolean; current:string|null; replies:Summary[];
  openTopic(id:string):void;
  renameTopic(id:string,title:string):Promise<{id:string; title:string|null}>;
  pinTopic(id:string,pinned:boolean):Promise<void>;
  history(filter?:string):void;
}) {
  const pinnedTopics = topics.filter(t => t.pinned);
  const recentTopics = topics.filter(t => !t.pinned).slice(0, 5);
  const [expanded, setExpanded] = useState(false);
  const [older, setOlder] = useState<Topic[]>([]);
  const [moreOlder, setMoreOlder] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [olderError, setOlderError] = useState("");
  const olderController = useRef<AbortController | null>(null);
  const [editing, setEditing] = useState<{id:string; original:string} | null>(null);
  const [draftTitle, setDraftTitle] = useState("");
  const [saving, setSaving] = useState(false);
  const [pinningId, setPinningId] = useState<string | null>(null);
  const [actionError, setActionError] = useState("");
  const editInput = useRef<HTMLInputElement>(null);
  const canceling = useRef(false);
  const savingRef = useRef(false);
  const failedDraft = useRef<string | null>(null);

  const loadOlder = useCallback((offset: number, append: boolean) => {
    olderController.current?.abort();
    const controller = new AbortController();
    olderController.current = controller;
    setLoadingOlder(true);
    setOlderError("");
    void topicsPage(offset, controller.signal).then(page => {
      if (controller.signal.aborted || page.space !== space) return;
      setOlder(prev => {
        if (!append) return page.entries;
        const seen = new Set(prev.map(item => item.id));
        return [...prev, ...page.entries.filter(item => !seen.has(item.id))];
      });
      setMoreOlder(page.more);
    }).catch(e => {
      if (!controller.signal.aborted) setOlderError(e instanceof Error ? e.message : "加载历史话题失败，请重试。");
    }).finally(() => {
      if (!controller.signal.aborted) setLoadingOlder(false);
    });
  }, [space]);

  const collapseOlder = useCallback(() => {
    olderController.current?.abort();
    olderController.current = null;
    setExpanded(false);
    setOlder([]);
    setMoreOlder(false);
    setLoadingOlder(false);
    setOlderError("");
  }, []);

  useEffect(() => {
    if (!expanded) return;
    loadOlder(recentTopics.length, false);
    return () => olderController.current?.abort();
  }, [expanded, space, sequence, directoryVersion, recentTopics.length, loadOlder]);

  const topIds = new Set([...pinnedTopics, ...recentTopics].map(t => t.id));
  const visibleOlder = expanded ? older.filter(t => !topIds.has(t.id)) : [];
  const allVisible = [...pinnedTopics, ...recentTopics, ...visibleOlder];

  useEffect(() => {
    if (expanded && !loadingOlder && !olderError && !moreTopics && !visibleOlder.length) {
      collapseOlder();
    }
  }, [expanded, loadingOlder, olderError, moreTopics, visibleOlder.length, collapseOlder]);

  useEffect(() => {
    if (editing && !allVisible.some(t => t.id === editing.id)) {
      setEditing(null);
      setActionError("");
    }
  }, [editing, allVisible]);

  function startEdit(id: string, title?: string) {
    if (savingRef.current) return;
    canceling.current = false;
    failedDraft.current = null;
    setActionError("");
    setEditing({id, original: title ?? ""});
    setDraftTitle(title ?? "");
    requestAnimationFrame(() => {
      editInput.current?.focus();
      editInput.current?.select();
    });
  }
  function cancelEdit() {
    canceling.current = true;
    failedDraft.current = null;
    setEditing(null);
    setActionError("");
  }
  async function commitEdit(fromBlur = false) {
    if (!editing || savingRef.current) return;
    const clean = draftTitle.trim().replace(/\s+/g, " ");
    if (fromBlur && failedDraft.current === clean) return;
    if (clean === editing.original.trim()) {
      setEditing(null);
      setActionError("");
      return;
    }
    savingRef.current = true;
    setSaving(true);
    setActionError("");
    try {
      const saved = await renameTopic(editing.id, clean);
      setOlder(prev => prev.map(item => {
        if (item.id !== saved.id) return item;
        if (saved.title) return {...item, title: saved.title};
        const rest = {...item};
        delete rest.title;
        return rest;
      }));
      failedDraft.current = null;
      setEditing(null);
    } catch (e) {
      failedDraft.current = clean;
      setActionError(e instanceof Error ? e.message : "保存话题名称失败，请重试。");
      requestAnimationFrame(() => editInput.current?.focus());
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }
  async function handlePin(id: string, nextPinned: boolean) {
    if (pinningId) return;
    setPinningId(id);
    setActionError("");
    try {
      await pinTopic(id, nextPinned);
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "更新话题置顶失败，请重试。");
    } finally {
      setPinningId(null);
    }
  }

  function renderRow({id, prompt, reply, latest, title, pinned}: Topic) {
    const fallback = excerpt(prompt ?? latest);
    const displayTitle = title || fallback;
    const hasUpdate = replies.some(m => m.topic === id);
    if (editing?.id === id) {
      return <div className="quick-row is-editing" key={id}>
        <form className="quick-rename" onSubmit={e => { e.preventDefault(); void commitEdit(); }}>
          <input ref={editInput} type="text" value={draftTitle} maxLength={80}
            placeholder={fallback} aria-label="话题名称" disabled={saving}
            onChange={e => setDraftTitle(e.target.value)}
            onKeyDown={e => {
              if (e.key === "Enter" && (e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229)) {
                e.preventDefault();
              } else if (e.key === "Escape" && !e.nativeEvent.isComposing) {
                e.preventDefault();
                e.stopPropagation();
                cancelEdit();
              }
            }}
            onBlur={() => { if (!canceling.current) void commitEdit(true); }}/>
          <button type="submit" className="quick-rename-action" title="保存名称" aria-label="保存名称"
            disabled={saving} onMouseDown={e => e.preventDefault()}><IconCheck/></button>
          <button type="button" className="quick-rename-action" title="取消编辑" aria-label="取消编辑"
            disabled={saving} onMouseDown={e => { e.preventDefault(); canceling.current = true; }}
            onClick={cancelEdit}><IconX/></button>
        </form>
      </div>;
    }
    return <div className={"quick-row" + (current === id ? " is-current" : "") + (pinned ? " is-pinned" : "")} key={id}>
      <Tooltip position="left" offset={16} openDelay={350} multiline w={242}
        events={{hover:true,focus:true,touch:false}} className="topic-preview"
        label={<><time>{formatMessageTime(latest.at).full}</time><b>{displayTitle}</b>
          {title && <span>{fallback}</span>}
          {prompt && reply && <span>{excerpt(reply)}</span>}</>}>
        <button type="button" className={"quick-link" + (hasUpdate ? " has-update" : "")}
          aria-current={current === id} onClick={() => openTopic(id)}
          onDoubleClick={e => { e.preventDefault(); startEdit(id, title); }}>
          <span className="quick-title">
            {pinned && <IconPinFilled className="quick-pin-mark" aria-hidden="true"/>}
            <strong id={"topic-label-" + id}>{displayTitle}</strong>
          </span>
          <time dateTime={latest.at}>{topicTime(latest.at)}</time>
        </button>
      </Tooltip>
      <div className="quick-row-actions">
        <button type="button" className="quick-action quick-pin"
          title={pinned ? "取消置顶" : "置顶话题"}
          aria-label={pinned ? "取消置顶" : "置顶话题"}
          aria-describedby={"topic-label-" + id}
          disabled={pinningId === id}
          onClick={() => void handlePin(id, !pinned)}>
          {pinned ? <IconPinnedOff/> : <IconPin/>}
        </button>
        <button type="button" className="quick-action quick-edit" title="编辑话题名称"
          aria-label="编辑话题名称" aria-describedby={"topic-label-" + id}
          onClick={() => startEdit(id, title)}><IconPencil/></button>
      </div>
    </div>;
  }

  return <div className="quick-links" data-keep-recent role="region" aria-label="对话导航"
    onScroll={e => {
      if (!expanded || loadingOlder || !moreOlder || olderError) return;
      const el = e.currentTarget;
      if (el.scrollHeight - el.scrollTop - el.clientHeight < 48) {
        loadOlder(recentTopics.length + older.length, true);
      }
    }}>
    <button type="button" className="topic-search" onClick={() => history()}><IconSearch/>搜索消息</button>
    {replies.length > 0 && <button type="button" className="quick-all has-update" onClick={() => history("未读")}>{replies.length} 条未读回复</button>}
    {!allVisible.length && !loadingOlder && <small>暂无话题</small>}
    {pinnedTopics.map(renderRow)}
    {pinnedTopics.length > 0 && (recentTopics.length > 0 || visibleOlder.length > 0) &&
      <div className="quick-divider" role="separator"/>}
    {recentTopics.map(renderRow)}
    {visibleOlder.map(renderRow)}
    {expanded && loadingOlder && <small className="quick-older-status">正在加载更早话题…</small>}
    {expanded && olderError && <div className="quick-error" role="alert">
      {olderError}
      <button type="button" className="quick-retry" onClick={() => loadOlder(recentTopics.length + older.length, older.length > 0)}>重试</button>
    </div>}
    {expanded && !loadingOlder && moreOlder && <button type="button" className="quick-more"
      onClick={() => loadOlder(recentTopics.length + older.length, true)}>加载更多话题</button>}
    {actionError && <div className="quick-error" role="alert">{actionError}</div>}
    {(moreTopics || expanded) && <button type="button" className="quick-all" aria-expanded={expanded}
      onClick={() => {
        if (expanded) collapseOlder();
        else setExpanded(true);
      }}>
      {expanded ? <>收起历史<IconChevronUp/></> : <>全部历史<IconChevronDown/></>}
    </button>}
  </div>;
}

function highlight(text:string,term:string) {
  const at = text.toLowerCase().indexOf(term.toLowerCase());
  if (!term || at<0) return text;
  return <>{text.slice(0,at)}<mark>{text.slice(at,at+term.length)}</mark>{text.slice(at+term.length)}</>;
}

export function MessageIndex({data,initialFilter,replies,locate,opened,close}:{
  opened:boolean;close():void;data:{sequence:number;space:string};initialFilter:string;replies:Summary[];locate(m:Summary):void;
}) {
  const lastIndex=useRef(0);
  const [query,setQuery]=useState("");
  const [filter,setFilter]=useState(initialFilter || "全部");
  const [date,setDate]=useState("");
  const [entries,setEntries]=useState<Summary[]>([]);
  const [more,setMore]=useState(false);
  const [offset,setOffset]=useState(0);
  const [error,setError]=useState("");
  const [loading,setLoading]=useState(false);
  const term=query.trim();
  const onlyUnread=filter==="未读";
  const from=new Date(date+"T00:00:00"), to=new Date(from);
  to.setDate(to.getDate()+1);
  const start=from.getTime(), end=to.getTime();
  useEffect(()=>{lastIndex.current=0;setOffset(0);setEntries([]);setMore(false);setError("")},[term,date,filter,data.sequence]);
  useEffect(()=>{
    const controller = new AbortController();
    setLoading(!onlyUnread || (!!term && !!replies.length));
    if (onlyUnread) {
      if (!term || !replies.length) return;
      void replyRange(data.space,replies[replies.length-1].sequence-1,data.sequence,term,controller.signal)
        .then(rows=>{if (!controller.signal.aborted) setEntries(rows)})
        .catch(e=>{if (!controller.signal.aborted) setError(String(e))})
        .finally(()=>{if (!controller.signal.aborted) setLoading(false)});
      return ()=>controller.abort();
    }
    const params = new URLSearchParams({query:term,through:String(data.sequence),offset:String(offset)});
    if (filter==="我" || filter==="Konden") params.set("author",filter==="我"?"user":"agent");
    if (filter==="附件") params.set("files","true");
    if (date) {
      params.set("start_at",String(start/1000));
      params.set("end_at",String(end/1000));
    }
    void historyPage(params,controller.signal).then(page=>{
      if (controller.signal.aborted || page.space!==data.space) return;
      setEntries(old=>offset ? [...old,...page.entries] : page.entries);
      setMore(page.more);
      setError("");
    }).catch(e=>{if (!controller.signal.aborted) setError(String(e));});
    return ()=>controller.abort();
  },[term,date,filter,data.sequence,offset,onlyUnread && replies]);
  const pendingIds=new Set(replies.map(m=>m.id));
  const visible = onlyUnread ? (term?entries:replies).filter(m=>
    pendingIds.has(m.id) && (!date || (Date.parse(m.at)>=start && Date.parse(m.at)<end))) : entries;
  return <Modal opened={opened} onClose={close} centered size="42rem" radius="lg" title="历史记录"
    classNames={{content:"history-modal",header:"history-header",body:"message-index"}} closeButtonProps={{"aria-label":"关闭历史"}}>

    <div className="filterbar" aria-busy={loading}>
      <label className="index-search"><IconSearch aria-hidden="true"/><input autoFocus type="search"
        placeholder="搜索所有话题的消息和文件名" aria-label="搜索历史" value={query} onChange={e=>setQuery(e.target.value)}/></label>
    </div>
    <div className="filterbar history-filters">
      {["全部","我","Konden","附件","未读"].map(f=><button key={f} aria-pressed={filter===f}
        onClick={()=>setFilter(f)}>{f}</button>)}
      <input type="date" aria-label="按日期筛选" value={date} onChange={e=>setDate(e.target.value)}/>
    </div>
    {error && <p role="alert">{error}</p>}
    {!visible.length ? !loading && !error && <p>{onlyUnread && !term && !date?"没有未读回复":"没有匹配的消息"}</p> :
      <Virtuoso key={term+filter+date} data={visible} endReached={()=>{if(!onlyUnread && more)setOffset(entries.length)}}
        initialTopMostItemIndex={Math.min(lastIndex.current,visible.length-1)} style={{flex:1}}
        initialItemCount={Math.min(8,visible.length)} computeItemKey={(_,m)=>m.id} itemContent={(i,m)=>{
          const day=new Date(m.at).toLocaleDateString("zh-CN");
          return <>
            {(!i || new Date(visible[i-1].at).toLocaleDateString("zh-CN")!==day) && <div className="history-day">{day}</div>}
            <button className="index-row" onClick={()=>{lastIndex.current=i;locate(m)}}>
              <small>{m.user?"我":"Konden"}　{formatMessageTime(m.at).short}<span>定位原文 ↗</span></small>
              <div>{highlight(m.text,term)}</div>
              {m.files.map((name,j)=><small key={j}><IconPaperclip/>{highlight(name,term)}</small>)}
            </button>
          </>;
        }}/>}
  </Modal>;
}
