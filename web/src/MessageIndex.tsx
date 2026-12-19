import {type Topic,type Summary,title} from "./features/conversation/topics";
import {useEffect, useState, type ReactNode} from "react";
import {Virtuoso} from "react-virtuoso";
import {IconX, IconSearch, IconSortAscending, IconSortDescending, IconFocus2} from "@tabler/icons-react";
import {request} from "./request";
import type {Directory} from "./features/conversation/pages";
import {excerpt, type TimedReply} from "./ConversationRail";
import {formatMessageTime} from "./index";

type Links = {
  data:Directory & {revision:number;space:string};
  openBookmark(id:string):void;
  bookmark(id:string,saved:boolean):ReactNode;
  locate(id:string):void;
  unread(m:Summary):boolean;
};

export function QuickLinks({data,openBookmark,bookmark,unread,close,all,topics,current}: Links & {
  close():void; all():void; topics: Map<string,Topic>; current: string|null;
}){
  return <div className="quick-links" role="region" aria-label="对话导航">
    <div className="quick-head">书签<button aria-label="收起书签" onClick={close}><IconX/></button></div>
    {!data.marks.length && <small>暂无书签</small>}
    {data.marks.map(id=>{
      const mark = data.links[id];
      const topic = topics.get(id);
      const source = topic?.source ?? mark;
      const latest = topic?.latest;
      return <div className="quick-row" key={id} aria-current={current===id}>
        <button className={"quick-link"+(unread(source)?" has-update":"")} onClick={()=>openBookmark(id)}>
          <strong>{title(mark)}</strong>
          <small>{latest && latest.sequence !== mark.sequence ? excerpt(latest)
            : formatMessageTime(mark.at).full + (mark.user?" · 你":" · Konden")}</small>
        </button>
        {bookmark(id,true)}
      </div>;
    })}
    <button className="quick-all" onClick={all}>查看全部书签<span>{data.markCount}　→</span></button>
  </div>;
}

type Entry = Summary & {replies:TimedReply[]};

export function MessageIndex({data,openBookmark,locate,unread,history=false,bookmark}:Links & {
  history?:boolean;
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
          return <div className={history?"index-row":"index-row bookmark-row"}>
            <div className="index-title"><button className={unread(m)?"has-update":""} onClick={()=>history?locate(id):openBookmark(id)}>
              {history?(m.user?"你":"Konden"):title(m)}</button>{bookmark(id,m.saved)}
              <button title="定位原文" aria-label="定位原文" onClick={()=>locate(id)}><IconFocus2/></button>
            </div>
            <small>{formatMessageTime(m.at).full}{!history && (m.user?" · 你":" · Konden")}</small>
            {(history || title(m)!==excerpt(m)) && <div>{excerpt(m)}</div>}
            {m.replies.map(reply=><div key={reply.sequence}><small>Konden 的回复</small>{excerpt(reply)}</div>)}
          </div>;
        }}/>
    }
  </div>
}
