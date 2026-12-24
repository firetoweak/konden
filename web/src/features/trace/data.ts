import { useEffect, useState } from "react";
import { request } from "../../request";

export type TraceScope = { trail:string };
type Usage = {input_tokens?:number;output_tokens?:number;cached_input_tokens?:number;cache_write_input_tokens?:number};
export type TraceEntry = {
  id:string;kind:"input"|"model"|"user"|"tool"|"compact"|"catalog"|"subtask"|"fact";
  sequence:number;at:number;start:number;end?:number|null;title:string;step?:number;user?:boolean;
  command?:number;users?:number[];on_axis?:boolean;usage?:Usage;preview?:string;result?:string;branch?:string;target?:string;
  status?:"passed"|"failed"|"unknown"|"pending"|"not_applicable";
};
export type TraceMessage = {role:string;content:unknown};
type ModelRequest = {model:string;messages:TraceMessage[];tools:unknown[]|null;tool_choice?:string};
type Trigger = {sequence:number;kind:string;text:string|null};
export type TraceDetail =
  | {kind:"input";request:ModelRequest|null;triggers:Trigger[]}
  | {kind:"model";reasoning?:string;output_source:"committed"|"recorded";output:unknown}
  | {kind:"tool";arguments:unknown;outcome:unknown;issued_at:number;dispatched_at:number|null;received_at:number|null;
      attempts:{number:number;phase:string;at:number}[]}
  | {kind:"fact";data:unknown;model:number|null}
  | {kind:"user";text:string;images:string[]}
  | {kind:"catalog";catalog:{toolsets:{id:string}[]}}
  | {kind:"compact";published:boolean;upto:number;summary?:string};
type WireEntry = Omit<TraceEntry,"usage">&{usage?:Usage&{cache_read_input_tokens?:number|null}};
export type Page = {entries:WireEntry[];first:number;end:number;last:number;focus:number|null};

export async function readPage(trail:string, signal:AbortSignal, anchor?:string, before?:number):Promise<Page>{
  const params=new URLSearchParams({trail});
  if(anchor)params.set("anchor",anchor);
  if(before)params.set("before",String(before));
  return (await request("trace?"+params,undefined,signal)).json();
}

// Derive display ordinals only within the loaded range. Journal IDs stay stable across pages.
export function project(pages:Page[]):TraceEntry[]{
  const entries=pages.flatMap(page=>page.entries);
  const consumed=new Set(entries.flatMap(entry=>entry.users??[]));
  const steps=new Map<number,number>();
  return entries.map(entry=>{
    const {usage,...row}=entry;
    if(row.kind==="user")return {...row,on_axis:!consumed.has(row.sequence)};
    if(row.kind==="input" && row.users)steps.set(row.sequence,steps.size+1);
    const step=steps.get(row.sequence);
    const title=step && (row.kind==="input"||row.kind==="model")?"第 "+step+" 步":row.title;
    return {...row,title,step,usage:usage?{
      input_tokens:usage.input_tokens??undefined,output_tokens:usage.output_tokens??undefined,
      cache_write_input_tokens:usage.cache_write_input_tokens??undefined,
      cached_input_tokens:usage.cache_read_input_tokens??undefined,
    }:undefined};
  });
}

async function readDetail(trail:string,entry:TraceEntry,signal:AbortSignal):Promise<TraceDetail>{
  const query=new URLSearchParams({trail,seq:String(entry.sequence)});
  if(entry.kind==="tool")query.set("command",String(entry.command));
  const data=await (await request("trace/detail?"+query,undefined,signal)).json();
  if(entry.kind==="input" || entry.kind==="model"){
    const manifest=data.archive?await (await request("trace/archive?"+query,undefined,signal)).json():null;
    if(entry.kind==="input")return {kind:"input",request:manifest?.request??null,triggers:data.triggers};
    const response=manifest?.response;
    return {kind:"model",output:response??data.decision,output_source:manifest?"recorded":"committed",
      reasoning:response?.message_extensions?.reasoning_content};
  }
  if(data.kind==="compact"&&!data.published){
    const summary=await (await request("trace/archive?"+query,undefined,signal)).json();
    return {...data,summary:summary.text};
  }
  return data;
}

export function useDetail({trail}:TraceScope,entry:TraceEntry){
  const [currentData,set]=useState<TraceDetail>();
  const [error,fail]=useState(false);
  const [version,retry]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    const {signal}=controller;
    fail(false);
    readDetail(trail,entry,signal).then(value=>{if(!signal.aborted)set(value)},()=>{
      if(!signal.aborted)fail(true);
    });
    return ()=>controller.abort();
  },[entry,trail,version]);
  return {currentData,error,refetch:()=>retry(version+1)};
}
