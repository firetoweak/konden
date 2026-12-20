import { useLayoutEffect, useRef, useState } from "react";
import { restoreComposerText, saveComposerText } from "./index";
import { useDictation, type Dictation } from "./features/conversation/DictationControls";
import { request } from "./request";
import type { Reply } from "./ConversationRail";

type Approval = {
  owner: string; request: string; agent: string; directory: string; reason: string | null;
  operation: {title?: string; locations?: {path: string}[]};
  options: {optionId: string; kind: string; name: string}[];
};

const optionLabels: Record<string, string> = {
  allow_once: "允许一次", reject_once: "拒绝一次", allow_always: "始终允许", reject_always: "始终拒绝",
};

type Control = {
  owner: string; request: string; summary: string; risk: string;
  credential_transport?: "stdio" | "streamable_http";
};

type Question = {
  owner: string; id: string; question: string; options: string[];
  deadline: {at: string; plan: string; reached: boolean} | null;
};

export type Interactions = {
  approvals?: Approval[]; controls?: Control[]; questions?: Question[];
};

function useSubmission() {
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  async function post(path: string, body: object) {
    setSending(true);
    setError("");
    try {
      await request(path, body);
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : "提交失败，请重试。");
      return false;
    } finally {
      setSending(false);
    }
  }
  return {sending, post, error: error && <div role="alert">{error}</div>};
}

export function Retry({message, busy}: {message: string; busy: boolean}) {
  const {sending, post, error} = useSubmission();
  return <div className="retry" role="alert">
    <span>{message}</span>
    <button disabled={sending || busy} onClick={() => void post("retry", {})}>重试</button>
    {error}
  </div>;
}

function CredentialFields({http}: {http: boolean}) {
  const [rows, setRows] = useState(1);
  const kind = http ? "请求头" : "环境变量";
  return <details className="parameters">
    <summary>填写连接凭据（可选）</summary>
    <div className="connection-fields">
      <small>仅在批准时用于配置此服务，不写入对话。请核对上方的连接目标。</small>
      {http && <>
        <label>Bearer 令牌<input type="password" name="bearer" autoComplete="new-password"/></label>
        <label>查询参数<input type="password" name="query" autoComplete="new-password" placeholder="已编码，省略开头的 ?"/></label>
      </>}
      {Array.from({length: rows}, (_, i) => <div key={i}>
        <input name="key" aria-label={kind + "名称 " + (i + 1)} placeholder={kind + "名称"} autoComplete="off"/>
        <input name="value" aria-label={kind + "值 " + (i + 1)} placeholder="值" type="password" autoComplete="new-password"/>
      </div>)}
      <button type="button" onClick={() => setRows(n => n + 1)}>添加{kind}</button>
    </div>
  </details>;
}

function ExtensionApproval({item}: {item: Control}) {
  const {sending, post, error} = useSubmission();
  const {owner, request, summary, risk} = item;
  const [title, ...lines] = summary.split("\n");
  const form = useRef<HTMLFormElement>(null);
  const [invalid, setInvalid] = useState("");
  const http = item.credential_transport === "streamable_http";
  async function decide(approved: boolean) {
    setInvalid("");
    const credentials: Record<string, unknown> = {};
    if (approved && form.current) {
      const data = new FormData(form.current);
      const keys = data.getAll("key").map(k => String(k).trim());
      const values = data.getAll("value");
      const pairs = keys.map((key, i) => [key, String(values[i])]).filter(([k, v]) => k || v);
      if (pairs.some(([k, v]) => !k || !v) || new Set(pairs.map(([k]) => k.toLowerCase())).size !== pairs.length) {
        setInvalid("名称和值需成对填写，名称不可重复。");
        return;
      }
      if (pairs.length) credentials[http ? "headers" : "env"] = Object.fromEntries(pairs);
      if (data.get("bearer")) credentials.bearer = data.get("bearer");
      if (data.get("query")) credentials.query = data.get("query");
    }
    const body = {owner, request, approved, ...(Object.keys(credentials).length ? {credentials} : {})};
    if (await post("control/decision", body)) form.current?.reset();
  }
  return <details>
    <summary>扩展操作 · {title.replaceAll("`", "")}</summary>
    {lines.length > 0 && <p>{lines.join("\n")}</p>}
    <p>{risk}</p>
    {item.credential_transport && <form className="credentials" ref={form} onSubmit={e => e.preventDefault()} autoComplete="off">
      <CredentialFields http={http}/>
      {invalid && <div role="alert">{invalid}</div>}
    </form>}
    <button disabled={sending} onClick={() => void decide(false)}>拒绝</button>
    <button disabled={sending} onClick={() => void decide(true)}>批准并执行</button>
    {error}
  </details>;
}

function ExternalApproval({item}: {item: Approval}) {
  const {sending, post, error} = useSubmission();
  const {owner, request} = item;
  return <details>
    <summary>{item.agent} 请求确认 · {item.operation.title || "外部操作"} {item.operation.locations?.[0]?.path}</summary>
    {item.reason && <p>{item.reason}</p>}
    <code>{item.directory}</code>
    <details className="parameters"><summary>查看操作参数</summary>
      <pre>{JSON.stringify(item.operation, null, 2)}</pre>
    </details>
    {item.options.map(o => <button type="button" key={o.optionId} disabled={sending}
      onClick={() => void post("external/decision", {owner, request, option: o.optionId})}>
      {optionLabels[o.kind] ?? o.name}</button>)}
    {error}
  </details>;
}

export function Approvals({approvals, controls}: Interactions) {
  if (!approvals?.length && !controls?.length) return null;
  return <section className="approvals" aria-label="待确认操作">
    {controls?.map(item => <ExtensionApproval key={JSON.stringify([item.owner, item.request])} item={item}/>)}
    {approvals?.map(item => <ExternalApproval key={JSON.stringify([item.owner, item.request])} item={item}/>)}
  </section>;
}

export function QuestionCard({mic, reply, space, questions, children}: {
  mic: Dictation; reply: Reply; space: string; questions?: Question[]; children: React.ReactNode;
}) {
  const ref = reply.question;
  const card = ref && questions?.find(q => q.id === ref.id && q.owner === ref.owner);
  if (ref?.answer) return <>{children}<div className="answered"><span>你的回答</span>{ref.answer}</div></>;
  if (!card) return children;
  const draft = JSON.stringify([space, card.owner, card.id]);
  return <QuestionForm mic={mic} key={draft} card={card} draft={draft}/>;
}

function QuestionForm({mic, card, draft}: {mic: Dictation; card: Question; draft: string}) {
  const {sending, post, error} = useSubmission();
  const [text, setText] = useState(() => restoreComposerText(draft));
  const {question, options, deadline, id, owner} = card;
  const input = useRef<HTMLTextAreaElement>(null);
  const voice = useDictation(draft, text, input, value => {
    setText(value);
    saveComposerText(draft, value);
  }, sending, mic);
  const busy = sending || voice.active;
  useLayoutEffect(() => {
    const field = input.current!;
    field.style.height = "auto";
    field.style.height = field.scrollHeight + "px";
  }, [voice.field.value]);
  async function answer(value: string) {
    if (await post("answer", {owner, question: id, text: value})) {
      saveComposerText(draft, "");
      setText("");
    }
  }
  return <section className="question" aria-label="回答问题">
    <div>{question}</div>
    {options.map(option => <button key={option} disabled={busy}
      onClick={() => void answer(option)}>{option}</button>)}
    <form onSubmit={e => {e.preventDefault(); if (text.trim() && !busy) void answer(text.trim());}}>
      <textarea ref={input} aria-label="自定义回答" rows={1} readOnly={sending} {...voice.field}/>
      {voice.controls}
      <button disabled={busy || !text.trim()}>回答</button>
    </form>
    {voice.panel}
    {deadline && <small>{deadline.reached ? "等待时间已到，仍可补答" :
      "若 " + new Date(deadline.at).toLocaleString("zh-CN", {dateStyle: "short", timeStyle: "short"}) + " 前未答"}
      {" · "}{deadline.plan}</small>}
    {error}
  </section>;
}
