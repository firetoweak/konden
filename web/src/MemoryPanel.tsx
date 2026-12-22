import { useEffect, useState } from "react";
import { IconMoon } from "@tabler/icons-react";
import { createClientId } from "./index";
import "./memory.css";

type Memory = { version: number; ref: string | null; content: string; tokens: number; limit: number; running: boolean };
type Source = {
  session: string;
  sequence: number | null;
  at: string | null;
  request?: string | null;
  excerpts: { session: string; sequence: number; text: string }[];
};

async function api<T>(path: string, body?: object): Promise<T> {
  const response = await fetch("/api/" + path, {
    method: body ? "POST" : "GET",
    headers: { "X-Konden": "1", "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });
  if (!response.ok) {
    const detail = await response.json().then(d => d?.detail).catch(() => "");
    throw new Error(detail || "记忆请求失败");
  }
  return response.json();
}

export function MemoryPanel({ onOpenPlans }: { onOpenPlans?: () => void } = {}) {
  const [data, setData] = useState<Memory>();
  const [source, setSource] = useState<{ ref: string; value: Source }>();
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [requested, setRequested] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");

  useEffect(() => {
    if (pending || editing) return;
    let active = true;
    let timer: number;
    async function refresh() {
      try {
        const current = await api<Memory>("memory");
        if (active) {
          setData(current);
          if (current.running) setRequested(false);
        }
      } catch { if (active) setError("无法读取记忆，请稍后重试。"); }
      if (active) timer = window.setTimeout(refresh, 2000);
    }
    void refresh();
    return () => { active = false; window.clearTimeout(timer); };
  }, [pending, editing]);

  async function requestReview() {
    setPending(true);
    setError("");
    try {
      setData(await api<Memory>("dream", { delivery_id: createClientId() }));
      setRequested(true);
    } catch (e) { setError(e instanceof Error ? e.message : "请求未成功，请重试。"); }
    finally { setPending(false); }
  }

  async function saveMemory() {
    if (!data) return;
    setPending(true);
    setError("");
    try {
      const updated = await api<Memory>("memory", { version: data.version, content: draft });
      setData(updated);
      setSource(undefined);
      setEditing(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : "保存失败，请重试。");
      try { setData(await api<Memory>("memory")); } catch { /* ignore */ }
    } finally { setPending(false); }
  }

  async function trace(ref: string) {
    if (source?.ref === ref) { setSource(undefined); return; }
    try { setSource({ ref, value: await api<Source>("memory/" + encodeURIComponent(ref)) }); }
    catch { setError("暂时无法读取出处。"); }
  }

  const ref = data?.ref;
  const info = ref && source?.ref === ref ? source.value : undefined;
  function author(session: string) {
    if (session === "user") return "你";
    if (session === "main") return "主线";
    if (session === "self") return "内我";
    return session.startsWith("dream/") ? "梦游" : "分身";
  }

  return <div className="memories">
    {data && <>
      <div className="budget">
        <meter aria-label="记忆用量" max={data.limit} value={data.tokens} />
        <small>{data.tokens} / {data.limit} tokens</small>
        {!editing && <button className="memory-edit" disabled={pending} onClick={() => { setError(""); setDraft(data.content); setEditing(true); }}>编辑</button>}
      </div>
      {editing ? <div className="memory-editor">
        <textarea aria-label="长期记忆正文" rows={12} value={draft} disabled={pending} onChange={e => setDraft(e.target.value)} />
        <div className="editor-actions">
          <button disabled={pending} onClick={() => void saveMemory()}>保存</button>
          <button disabled={pending} onClick={() => { setError(""); setEditing(false); }}>取消</button>
        </div>
      </div> : <>
        {!data.content && <p>暂无长期记忆</p>}
        {(data.content || ref) && <div className="memory-entry">
          <div style={{ whiteSpace: "pre-wrap" }}>{data.content}</div>
          {ref && <button title="查看本次修订出处" aria-expanded={!!info} onClick={() => trace(ref)}>{ref}</button>}
          {info && <small>
            {info.session === "user"
              ? "你 · 在设置中直接编辑"
              : `${author(info.session)} · ${info.at ? new Date(info.at).toLocaleString() : ""} · 第 ${info.sequence} 条`}
            {info.request && <q>{info.request}</q>}
            {info.excerpts.map((item, i) => <span key={i}>
              回查 · {author(item.session)} · 第 {item.sequence} 条
              <q>{item.text}</q></span>)}
          </small>}
        </div>}
      </>}
      <div className="dream-title"><h2>经历回顾</h2>
        <button className="dream-start" disabled={pending || data.running} onClick={() => void requestReview()}>
          <IconMoon />{data.running ? "正在整理" : "立即回顾"}</button>
      </div>
      <p>
        请内我回顾近期经历并整理长期记忆。定期回顾由 Konden 自主安排，可在
        {onOpenPlans
          ? <button className="inline-link" onClick={onOpenPlans}>「节律与计划」</button>
          : "「节律与计划」"}
        中随时编辑或暂停。
      </p>
      {requested && <small role="status">已向内我提出回顾请求。</small>}
    </>}
    {error && <p role="alert">{error}</p>}
  </div>;
}
