import {Modal, Tooltip} from "@mantine/core";
import {useEffect, useRef, useState} from "react";
import {Virtuoso} from "react-virtuoso";
import {IconSearch, IconPaperclip, IconArrowRight} from "@tabler/icons-react";
import {historyPage, replyRange} from "./features/conversation/history";
import type {Topic, Summary} from "./features/conversation/topics";
import {excerpt} from "./ConversationRail";
import {formatMessageTime} from "./index";

function topicTime(at:string) {
  const date = new Date(at), today = new Date();
  if (date.toDateString() === today.toDateString()) return formatMessageTime(at).short;
  today.setDate(today.getDate()-1);
  return date.toDateString() === today.toDateString() ? "昨天" : `${date.getMonth()+1}/${date.getDate()}`;
}

export function QuickLinks({topics,openTopic,history,replies,current}:{
  topics:Topic[]; current:string|null; replies:Summary[];
  openTopic(id:string):void; history(filter?:string):void;
}) {
  return <div className="quick-links" data-keep-recent role="region" aria-label="对话导航">
    <button className="topic-search" onClick={()=>history()}><IconSearch/>搜索消息</button>
    {replies.length>0 && <button className="quick-all has-update" onClick={()=>history("未读")}>{replies.length} 条未读回复</button>}
    {!topics.length && <small>暂无话题</small>}
    {topics.slice(0,5).map(({id,prompt,reply,latest})=>{
      const title = excerpt(prompt ?? latest);
      return <Tooltip key={id} position="left" offset={16} openDelay={350} multiline w={242}
        events={{hover:true,focus:true,touch:false}} className="topic-preview"
        label={<><time>{formatMessageTime(latest.at).full}</time><b>{title}</b>
          {prompt && reply && <span>{excerpt(reply)}</span>}</>}>
        <button className={"quick-link"+(replies.some(m=>m.topic===id)?" has-update":"")}
          aria-current={current===id} onClick={()=>openTopic(id)}>
          <strong>{title}</strong><time dateTime={latest.at}>{topicTime(latest.at)}</time>
        </button>
      </Tooltip>;
    })}
    <button className="quick-all" onClick={()=>history()}>查看全部历史<IconArrowRight/></button>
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
