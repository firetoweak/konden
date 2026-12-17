import type {Interactions} from "./Interactions";
import type {Topic} from "./features/conversation/topics";
import {useMemo, useState, type ReactNode} from "react";
import {Virtuoso} from "react-virtuoso";
import {IconX} from "@tabler/icons-react";
import {excerpt, type Message} from "./ConversationRail";
import {formatMessageTime} from "./index";

type Links = {
  messages:Record<string,Message>;
  marks:string[];
  navigate(id:string, compose?:boolean):void;
  locate(id:string, sequence?:number):void;
  title(id:string):string;
  unread(m:Message):boolean;
};

export function QuickLinks({messages,marks,navigate,locate,title,unread,close,all,topics,current,open,questions}: Links & {
  close():void; all(turns:boolean):void;
  questions: Interactions["questions"]; topics: Map<string,Topic>; current?: string; open(topic:Topic):void;
}){
  const [tab,select]=useState("最近话题");
  const turns=tab==="我的发言";
  const ids=useMemo(()=>turns ? Object.keys(messages).reverse().filter(id=>messages[id].user) : marks,
    [turns,messages,marks]);
  const recent=useMemo(()=>Array.from(topics.values()).sort((a,b)=>b.latest.sequence-a.latest.sequence),[topics]);
  return <div className="quick-links" role="region" aria-label="对话导航">
    <div className="quick-head">
      {["最近话题","我的发言","书签"].map(label=>
        <button key={label} aria-pressed={tab===label} onClick={()=>select(label)}>{label}</button>)}
      <button aria-label="收起侧栏" onClick={close}><IconX/></button>
    </div>
    {tab==="最近话题" ? <>
      {!recent.length && <small>发言后，话题会出现在这里。</small>}
      {recent.map(topic=>{
        const fresh=topic.messages.some(unread);
        const time=formatMessageTime(topic.latest.at);
        const ref=topic.latest.question;
        const pending=ref && !ref.answer && questions?.some(q=>q.owner===ref.owner && q.id===ref.id);
        return <button className="quick-link topic" key={topic.id} aria-current={current===topic.id}
          onClick={()=>open(topic)}>
          <span><strong>{topic.title}</strong><time title={time.full}>{time.short}</time></span>
          <span className="preview">{excerpt(topic.latest)}</span>
          {(fresh || pending) && <small className={fresh?"has-update":""}>
            {pending?"待你回答":"新回复"}
          </small>}
        </button>;
      })}
    </> : <>
      {!ids.length && <small>{turns?"还没有发言":"点击消息下方的书签即可收藏。"}</small>}
      {ids.slice(0,6).map(id=><button className={"quick-link"+(unread(messages[id])?" has-update":"")} key={id}
        onClick={()=>turns?locate(id):navigate(id)}><strong>{turns ? excerpt(messages[id]) : title(id)}</strong>
        <small>{formatMessageTime(messages[id].at).full} · {messages[id].user?"你":"Konden"}</small></button>)}
      <button className="quick-all" onClick={()=>all(turns)}>{turns?"浏览历史":"查看全部书签"}<span>{ids.length}　→</span></button>
    </>}
  </div>;
}

export function MessageIndex({messages,marks,navigate,locate,title,unread,history=false,bookmark}:Links & {
  history?:boolean;bookmark(id:string):ReactNode;
}){
  const [query,setQuery]=useState("");
  const [author,setAuthor]=useState("");
  const [reverse,sort]=useState(false);
  const replies=useMemo(()=>{
    const result=new Map<string,Message[]>();
    if (history) return result;
    for (const m of Object.values(messages)) {
      if (m.user || !m.parent || !messages[m.parent].user) continue;
      const list=result.get(m.parent) ?? [];
      list.push(m);
      result.set(m.parent,list);
    }
    return result;
  },[history,messages]);
  const ids=useMemo(()=>{
    const term=query.toLowerCase().trim();
    const list=history?Object.keys(messages).reverse():marks;
    const filtered=list.filter(id=>{
      const m=messages[id];
      return (!author || m.user===(author==="user")) && (!term ||
        [title(id),excerpt(m),...(!history && !m.user && m.parent ? [excerpt(messages[m.parent])] : []),...m.updates.map(excerpt),...(replies.get(id)??[]).map(excerpt)].some(t=>t.toLowerCase().includes(term)));
    });
    return reverse?filtered.reverse():filtered;
  },[messages,marks,query,author,history,reverse,title,replies]);
  return <div className="message-index">
    <div className="filterbar">
      <input type="search" aria-label={history?"搜索历史":"搜索书签"} placeholder={history ? "搜索原文和后续回复" : "搜索标题、原文和回复"} value={query} onChange={e=>setQuery(e.target.value)}/>
      <select aria-label="消息作者" value={author} onChange={e=>setAuthor(e.target.value)}>
        <option value="">全部</option><option value="user">你</option><option value="agent">Konden</option>
      </select>
      <button onClick={()=>sort(!reverse)}>{reverse?"最早在前":"最新在前"}</button>
    </div>
    <small>{ids.length} 条{history?"消息":"书签"}</small>
    {!ids.length ? <p>{query||author?"没有匹配的消息。":history?"还没有消息。":"点击消息下方的书签，保存想回看的位置。"}</p> :
      <Virtuoso key={query+author+reverse} data={ids} style={{flex:1}} initialItemCount={Math.min(8,ids.length)}
        computeItemKey={(_,id)=>id} itemContent={(_,id)=>{
          const m=messages[id];
          return <div className="index-row">
            <div className="index-title"><button className={unread(m)?"has-update":""} onClick={()=>locate(id)}>
              {history?(m.user?"你":"Konden"):title(id)}</button>{bookmark(id)}</div>
            <small>{formatMessageTime(m.at).full} · {m.user?"你":"Konden"}</small>
            {!history && !m.user && m.parent && messages[m.parent].user && title(id) !== excerpt(messages[m.parent]) &&
              <div><small>你的提问</small>{excerpt(messages[m.parent])}</div>}
            {(history || title(id)!==excerpt(m)) && <div>{excerpt(m)}</div>}
            {replies.get(id)?.map(reply=><div key={reply.id}><small>Konden 的回复</small>{excerpt(reply)}</div>)}
            {m.updates.map(u=><div key={u.sequence}>
              <button onClick={()=>locate(id,u.sequence)}>后续回复 · {formatMessageTime(u.at).short}</button>{excerpt(u)}
            </div>)}
            <button onClick={()=>locate(id)}>定位原文</button>
            <button onClick={()=>navigate(id,true)}>从这里接着聊</button>
          </div>;
        }}/>
    }
  </div>
}
