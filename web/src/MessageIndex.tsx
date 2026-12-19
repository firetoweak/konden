import type {Interactions} from "./Interactions";
import {type Topic,type Summary,title} from "./features/conversation/topics";
import {useEffect, useMemo, useState, type ReactNode} from "react";
import {Virtuoso} from "react-virtuoso";
import {IconX, IconSearch, IconSortAscending, IconSortDescending, IconFocus2, IconArrowBackUp} from "@tabler/icons-react";
import {request} from "./request";
import type {Directory} from "./features/conversation/pages";
import {excerpt, type TimedReply} from "./ConversationRail";
import {formatMessageTime} from "./index";

type Links = {
  data:Directory & {revision:number;space:string};
  navigate(id:string, compose?:boolean):void;
  locate(id:string, sequence?:number):void;
  unread(m:Summary):boolean;
};

export function QuickLinks({data,navigate,locate,unread,close,all,topics,current,open,questions}: Links & {
  close():void; all(turns:boolean):void;
  questions: Interactions["questions"]; topics: Map<string,Topic>; current?: string; open(topic:Topic):void;
}){
  const [tab,select]=useState("最近话题");
  const turns=tab==="我的发言";
  const ids=turns ? data.turns : data.marks;
  const messages=data.links;
  const [extra,setExtra]=useState<Topic[]>([]);
  const [loading,setLoading]=useState(false);
  const [error,setError]=useState("");
  const recent=useMemo(()=>{
    const all = new Map(extra.map(t=>[t.id,t]));
    for (const topic of topics.values()) all.set(topic.id,topic);
    return Array.from(all.values()).sort((a,b)=>b.latest.sequence-a.latest.sequence);
  },[topics,extra]);
  async function olderTopics() {
    setLoading(true);
    try {
      const response = await request("conversation?index=topics&offset="+(data.topics.length+extra.length));
      const page = await response.json();
      if (page.space===data.space) setExtra(old=>[...old,...page.topics]);
      setError("");
    } catch(e) {setError(String(e));}
    finally {setLoading(false);}
  }
  return <div className="quick-links" role="region" aria-label="对话导航">
    <div className="quick-head">
      {["最近话题","我的发言","书签"].map(label=>
        <button key={label} aria-pressed={tab===label} onClick={()=>select(label)}>{label}</button>)}
      <button aria-label="收起侧栏" onClick={close}><IconX/></button>
    </div>
    {tab==="最近话题" ? <>
      {!recent.length && <small>暂无话题</small>}
      {recent.map(topic=>{
        const fresh=unread(topic.source);
        const time=formatMessageTime(topic.latest.at);
        const ref=topic.latest.question;
        const pending=ref && !ref.answer && questions?.some(q=>q.owner===ref.owner && q.id===ref.id);
        return <button className="quick-link topic" key={topic.id} aria-current={current===topic.id}
          onClick={()=>open(topic)}>
          <span><strong>{topic.title}</strong><time title={time.full}>{time.short}</time></span>
          {topic.title !== excerpt(topic.latest) && <span className="preview">{excerpt(topic.latest)}</span>}
          {(fresh || pending) && <small className={fresh?"has-update":""}>
            {pending?"待你回答":"新回复"}
          </small>}
        </button>;
      })}
      {recent.length<data.topicCount && <button className="quick-all" disabled={loading} onClick={olderTopics}>更早话题</button>}
      {error && <small role="alert">{error}</small>}
    </> : <>
      {!ids.length && <small>{turns?"暂无发言":"暂无书签"}</small>}
      {ids.slice(0,6).map(id=><button className={"quick-link"+(unread(messages[id])?" has-update":"")} key={id}
        onClick={()=>turns?locate(id):navigate(id)}><strong>{turns ? excerpt(messages[id]) : title(messages[id])}</strong>
        <small>{formatMessageTime(messages[id].at).full}{!turns && (messages[id].user?" · 你":" · Konden")}</small></button>)}
      <button className="quick-all" onClick={()=>all(turns)}>{turns?"浏览历史":"查看全部书签"}<span>{turns?data.userCount:data.markCount}　→</span></button>
    </>}
  </div>;
}

type Entry = Summary & {updates:TimedReply[];replies:TimedReply[]};

export function MessageIndex({data,navigate,locate,unread,history=false,bookmark}:Links & {
  history?:boolean;bookmark(id:string,saved:boolean):ReactNode;
}){
  const [query,setQuery]=useState("");
  const [author,setAuthor]=useState("");
  const [reverse,sort]=useState(false);
  const [entries,setEntries]=useState<Entry[]>([]);
  const [more,setMore]=useState(false);
  const [offset,setOffset]=useState(0);
  const [error,setError]=useState("");
  useEffect(()=>{setOffset(0);setEntries([]);},[query,author,reverse,data.revision]);
  useEffect(()=>{
    const controller = new AbortController();
    const params = new URLSearchParams({index:history?"history":"marks",query,author,
      oldest:String(reverse),offset:String(offset)});
    void request("conversation?"+params,undefined,controller.signal).then(r=>r.json()).then(page=>{
      if (controller.signal.aborted || page.space!==data.space) return;
      setEntries(old=>offset ? [...old,...page.entries] : page.entries);
      setMore(page.more);
      setError("");
    }).catch(e=>{if (!controller.signal.aborted) setError(String(e));});
    return ()=>controller.abort();
  },[query,author,reverse,history,data.revision,offset]);
  const order = reverse ? "最早在前" : "最新在前";
  return <div className="message-index">
    <div className="filterbar">
      <label className="index-search"><IconSearch aria-hidden="true"/><input type="search" aria-label={history?"搜索历史":"搜索书签"} value={query} onChange={e=>setQuery(e.target.value)}/></label>
      <select aria-label="消息作者" value={author} onChange={e=>setAuthor(e.target.value)}>
        <option value="">全部</option><option value="user">你</option><option value="agent">Konden</option>
      </select>
      <button title={order} aria-label={order} onClick={()=>sort(!reverse)}>{reverse?<IconSortAscending/>:<IconSortDescending/>}</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {!entries.length ? <p>{query||author?"没有匹配的消息。":history?"暂无消息":"暂无书签"}</p> :
      <Virtuoso key={query+author+reverse} data={entries} endReached={()=>{if(more)setOffset(entries.length);}} style={{flex:1}} initialItemCount={Math.min(8,entries.length)}
        computeItemKey={(_,m)=>m.id} itemContent={(_,m)=>{
          const id=m.id;
          return <div className="index-row">
            <div className="index-title"><button className={unread(m)?"has-update":""} onClick={()=>locate(id)}>
              {history?(m.user?"你":"Konden"):title(m)}</button>{bookmark(id,m.saved)}
              <button title="定位原文" aria-label="定位原文" onClick={()=>locate(id)}><IconFocus2/></button>
              <button title="从这里接着聊" aria-label="从这里接着聊" onClick={()=>navigate(id,true)}><IconArrowBackUp/></button>
            </div>
            <small>{formatMessageTime(m.at).full}{!history && (m.user?" · 你":" · Konden")}</small>
            {!history && !m.user && m.parentText && title(m) !== m.parentText &&
              <div><small>你的提问</small>{m.parentText}</div>}
            {(history || title(m)!==excerpt(m)) && <div>{excerpt(m)}</div>}
            {m.replies.map(reply=><div key={reply.sequence}><small>Konden 的回复</small>{excerpt(reply)}</div>)}
            {m.updates.map(u=><div key={u.sequence}>
              <button onClick={()=>locate(id,u.sequence)}>后续回复 · {formatMessageTime(u.at).short}</button>{excerpt(u)}
            </div>)}
          </div>;
        }}/>
    }
  </div>
}
