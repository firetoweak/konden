import {useMemo, useState, type ReactNode} from "react";
import {Virtuoso} from "react-virtuoso";
import {IconX} from "@tabler/icons-react";
import {excerpt, type Message} from "./ConversationRail";
import {formatMessageTime} from "./index";

type Links = {
  messages:Record<string,Message>;
  marks:string[];
  navigate(id:string, compose?:boolean):void;
  locate(id:string):void;
  title(id:string):string;
  unread(m:Message):boolean;
};

export function QuickLinks({messages,marks,navigate,title,unread,close,all}: Links & {
  close():void; all(turns:boolean):void;
}){
  const [turns,select]=useState(false);
  const ids=useMemo(()=>turns ? Object.keys(messages).reverse().filter(id=>messages[id].user) : marks,
    [turns,messages,marks]);
  return <div className="quick-links" role="region" aria-label="对话导航">
    <div className="quick-head">
      <button aria-pressed={!turns} onClick={()=>select(false)}>最近书签</button>
      <button aria-pressed={turns} onClick={()=>select(true)}>对话轮次</button>
      <button aria-label="收起侧栏" onClick={close}><IconX/></button>
    </div>
    {!ids.length && <small>{turns?"还没有对话":"点击消息下方的书签即可收藏。"}</small>}
    {ids.slice(0,6).map(id=><button className={"quick-link"+(unread(messages[id])?" has-update":"")} key={id}
      onClick={()=>navigate(id)}><strong className={!turns && messages[id].bookmarkTitle ? "bookmark-title" : undefined}>
        {turns ? excerpt(messages[id]) : title(id)}
      </strong>
      <small>{formatMessageTime(messages[id].at).full} · {messages[id].user?"你":"Konden"}</small></button>)}
    <button className="quick-all" onClick={()=>all(turns)}>{turns?"浏览历史":"查看全部书签"}<span>{ids.length}　→</span></button>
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
            {!history && m.bookmarkTitle && !m.user && m.parent && messages[m.parent].user &&
              <div><small>你的提问</small>{excerpt(messages[m.parent])}</div>}
            {(history || title(id)!==excerpt(m)) && <div>{excerpt(m)}</div>}
            {replies.get(id)?.map(reply=><div key={reply.id}><small>Konden 的回复</small>{excerpt(reply)}</div>)}
            {m.updates.map((u,i)=><div key={i}><small>后续回复　</small>{excerpt(u)}</div>)}
            <button onClick={()=>locate(id)}>定位原文</button>
            <button onClick={()=>navigate(id,true)}>从这里接着聊</button>
          </div>;
        }}/>
    }
  </div>
}
