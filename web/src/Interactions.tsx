import { useLayoutEffect, useRef, useState } from "react";
import { IconChevronUp } from "@tabler/icons-react";
import { formatMessageTime, restoreComposerText, saveComposerText } from "./index";
import { useDictation, type Dictation } from "./features/conversation/DictationControls";
import { MarkdownMessage } from "./features/conversation/MarkdownMessage";
import { request } from "./request";
import type { InboxQuote, Reply } from "./ConversationRail";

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
  credential_requirement?: "oauth" | "bearer" | "credentials";
};

export type AuthorizationRequest = {
  owner: string; request: string; scope: string; action: string;
  standing_rule: string; reason: string; at?: string;
  update_id?: string; previous_scope?: string; previous_rule?: string;
};

export type Question = {
  owner: string; id: string; question: string; options: string[];
  in_inbox?: boolean; title?: string | null; at?: string;
  deadline: {at: string; plan: string; reached: boolean} | null;
};

export type Interactions = {
  approvals?: Approval[]; controls?: Control[]; authorizations?: AuthorizationRequest[]; questions?: Question[];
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

function CredentialFields({http, requirement}: {http: boolean; requirement: Control["credential_requirement"]}) {
  const [rows, setRows] = useState(1);
  const kind = http ? "请求头" : "环境变量";
  return <>
    {http && <div className="connection-fields">
      {requirement !== "bearer" && <strong>{requirement
        ? "请填写令牌或其他连接凭据" : "服务需要认证时，请在此填写凭据"}</strong>}
      <label><strong>Bearer 令牌{requirement === "bearer" && <span aria-hidden="true">（必填）</span>}</strong>
        <input type="password" name="bearer" autoComplete="new-password" aria-label="Bearer 令牌"
          placeholder="只粘贴令牌，不加 Bearer 前缀" required={requirement === "bearer"}/>
      </label>
      <small>仅在批准时用于此服务，不写入对话。请先核对服务地址。</small>
    </div>}
    <details className="parameters">
      <summary>{http ? "附加请求头或查询参数" : "填写环境变量"}</summary>
      <div className="connection-fields">
        {http ? <label>查询参数<input type="password" name="query" autoComplete="new-password" placeholder="已编码，省略开头的 ?"/></label>
          : <small>仅在批准时用于配置此服务，不写入对话。请核对上方的连接目标。</small>}
        {Array.from({length: rows}, (_, i) => <div key={i}>
          <input name="key" aria-label={kind + "名称 " + (i + 1)} placeholder={kind + "名称"} autoComplete="off"/>
          <input name="value" aria-label={kind + "值 " + (i + 1)} placeholder="值" type="password" autoComplete="new-password"/>
        </div>)}
        <button type="button" onClick={() => setRows(n => n + 1)}>添加{kind}</button>
      </div>
    </details>
  </>;
}

function ExtensionApproval({item}: {item: Control}) {
  const {sending, post, error} = useSubmission();
  const {owner, request, summary, risk} = item;
  const [title, ...lines] = summary.split("\n");
  const form = useRef<HTMLFormElement>(null);
  const [invalid, setInvalid] = useState("");
  const http = item.credential_transport === "streamable_http";
  const required = item.credential_requirement;
  const oauth = required === "oauth";
  const [ready, setReady] = useState(!required || oauth);
  function checkFields() {
    if (!form.current) return;
    const data = new FormData(form.current);
    const token = String(data.get("bearer") || "");
    const badToken = /[^!-~]/.test(token);
    setInvalid(badToken ? "只填写令牌本身，请去掉 Bearer 前缀和空格。" : "");
    const other = String(data.get("query") || "").trim() || data.getAll("value").some(value => String(value).trim());
    setReady(!badToken && (!required || !!token || (required === "credentials" && !!other)));
  }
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
    if (await post("control/decision", body)) {
      form.current?.reset();
      setReady(!required || oauth);
    }
  }
  return <details open={required ? true : undefined}>
    <summary>{!required && "扩展操作 · "}{title.replaceAll("`", "")}</summary>
    {lines.length > 0 && <p>{lines.join("\n")}</p>}
    <p>{risk}</p>
    {http && (oauth || !required) && <p>支持 OAuth 的服务可在运行 Konden 的电脑上打开浏览器授权，无需填写令牌。</p>}
    {item.credential_transport && !oauth && <form className="credentials" ref={form} onChange={checkFields}
      onSubmit={e => e.preventDefault()} autoComplete="off">
      <CredentialFields http={http} requirement={required}/>
      {invalid && <div role="alert">{invalid}</div>}
    </form>}
    <button disabled={sending} onClick={() => void decide(false)}>拒绝</button>
    <button disabled={sending || !ready} onClick={() => void decide(true)}>{required ? "批准并连接" : "批准并执行"}</button>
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

function AuthorizationApproval({item}: {item: AuthorizationRequest}) {
  const {sending, post, error} = useSubmission();
  const [scope, setScope] = useState(item.scope);
  const [rule, setRule] = useState(item.standing_rule);
  const [invalid, setInvalid] = useState("");

  async function decide(decision: "once" | "standing" | "denied") {
    setInvalid("");
    if (decision === "standing") {
      if (!scope.trim() || !rule.trim()) {
        setInvalid("记住长期授权时，范围和规则不能为空。");
        return;
      }
      await post("authorizations/decision", {
        owner: item.owner, request: item.request, decision, scope: scope.trim(), rule: rule.trim(),
      });
      return;
    }
    await post("authorizations/decision", {owner: item.owner, request: item.request, decision});
  }

  return <details open className="auth-card">
    <summary>{item.update_id ? "修订长期授权" : "授权申请"} · {item.scope}</summary>
    <p><strong>本次准备执行：</strong>{item.action}</p>
    <p><strong>原因与影响：</strong>{item.reason}</p>
    {item.previous_rule && <p className="auth-previous">
      <strong>原长期规则（{item.previous_scope ?? item.scope}）：</strong>{item.previous_rule}
    </p>}
    <div className="auth-fields">
      <label>长期授权范围
        <input value={scope} maxLength={120} disabled={sending} onChange={e => setScope(e.target.value)}/>
      </label>
      <label>记住为长期授权时的规则（可修改）
        <textarea rows={2} value={rule} maxLength={1000} disabled={sending} onChange={e => setRule(e.target.value)}/>
      </label>
      <small>仅在选择「允许并记住长期授权」时记入长期授权库，可在设置中随时编辑或撤销。</small>
    </div>
    {invalid && <div role="alert">{invalid}</div>}
    <div className="auth-actions">
      <button type="button" disabled={sending} onClick={() => void decide("denied")}>拒绝</button>
      <button type="button" disabled={sending} onClick={() => void decide("once")}>仅本次允许</button>
      <button type="button" className="auth-standing-btn" disabled={sending}
        onClick={() => void decide("standing")}>允许并记住长期授权</button>
    </div>
    {error}
  </details>;
}

export function Approvals({approvals, controls, authorizations}: Interactions) {
  if (!approvals?.length && !controls?.length && !authorizations?.length) return null;
  return <section className="approvals" aria-label="待确认操作">
    {authorizations?.map(item => <AuthorizationApproval key={JSON.stringify([item.owner, item.request])} item={item}/>)}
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

function useQuestionReply(mic: Dictation, card: Question, draft: string, onAnswered?: () => void) {
  const {sending, post, error} = useSubmission();
  const [text, setText] = useState(() => restoreComposerText(draft));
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
    if (await post("answer", {owner: card.owner, question: card.id, text: value})) {
      saveComposerText(draft, "");
      setText("");
      onAnswered?.();
    }
  }
  return {text, input, voice, busy, sending, answer, error};
}

function QuestionForm({mic, card, draft}: {mic: Dictation; card: Question; draft: string}) {
  const {question, options, deadline} = card;
  const {text, input, voice, busy, sending, answer, error} = useQuestionReply(mic, card, draft);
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

function ReviewInboxItem({mic, item, draft, onAnswered}: {
  mic: Dictation; item: Question; draft: string; onAnswered: () => void;
}) {
  const {text, input, voice, busy, sending, answer, error} = useQuestionReply(mic, item, draft, onAnswered);
  const time = item.at ? formatMessageTime(item.at) : null;
  return <div className="review-item">
    {(item.title || time) && <div className="review-head">
      {item.title && <strong className="review-title">{item.title}</strong>}
      {time && <time dateTime={item.at} title={time.full}>{time.short}</time>}
    </div>}
    <div className="review-body"><MarkdownMessage text={item.question}/></div>
    {item.deadline && <small className="review-deadline">
      {item.deadline.reached ? "等待时间已到，仍可表态" :
        "若 " + new Date(item.deadline.at).toLocaleString("zh-CN", {dateStyle: "short", timeStyle: "short"}) + " 前未答"}
      {" · "}{item.deadline.plan}
    </small>}
    {item.options.length > 0 && <div className="review-options">
      {item.options.map(option => <button type="button" key={option} disabled={busy}
        onClick={() => void answer(option)}>{option}</button>)}
    </div>}
    <form className="review-reply" onSubmit={e => {
      e.preventDefault();
      if (text.trim() && !busy) void answer(text.trim());
    }}>
      <textarea ref={input} rows={1} aria-label="回复待你过目" placeholder="或直接回复你的想法…"
        readOnly={sending} {...voice.field}
        onKeyDown={e => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            if (!busy) e.currentTarget.form?.requestSubmit();
          }
        }}/>
      {voice.controls}
      <button type="submit" disabled={busy || !text.trim()}>回复</button>
    </form>
    {voice.panel}
    {error}
  </div>;
}

export function ReviewInbox({mic, items, space, onAnswered, onClose}: {
  mic: Dictation;
  items: Question[]; space: string; onAnswered: () => void; onClose: () => void;
}) {
  return <section id="inbox" aria-label="待你过目">
    <div className="inbox-head">
      <span>待你过目（{items.length}）</span>
      <button type="button" aria-label="收起待你过目" title="收起待你过目" onClick={onClose}><IconChevronUp/></button>
    </div>
    <div className="inbox-list">
      {items.map(item => {
        const draft = JSON.stringify([space, item.owner, item.id]);
        return <ReviewInboxItem key={draft} mic={mic} item={item} draft={draft} onAnswered={onAnswered}/>;
      })}
    </div>
  </section>;
}

export function InboxQuoteBlock({quote}: {quote: InboxQuote}) {
  const [expanded, setExpanded] = useState(false);
  const heading = quote.title ? `待你过目 · ${quote.title}` : "待你过目";
  const collapsible = quote.text.length > 100 || quote.text.includes("\n");
  return <div className="inbox-quote" aria-label={`引用${heading}`}>
    <div className="inbox-quote-head">
      <strong>{heading}</strong>
      {collapsible && <button type="button" onClick={() => setExpanded(v => !v)}>
        {expanded ? "收起" : "展开全文"}
      </button>}
    </div>
    <div className={"inbox-quote-body" + (expanded ? " expanded" : "")}>{quote.text}</div>
  </div>;
}
