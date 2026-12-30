import { Tabs } from "@mantine/core";
import { useEffect, useState } from "react";
import { IconMoon } from "@tabler/icons-react";
import { createClientId } from "./index";
import "./memory.css";

type Postponement = { id: number; checked_at: string; next_due: string; purpose: string };
type Memory = {
  soul: string;
  version: number; ref: string | null; content: string; tokens: number; limit: number;
  running: boolean; failure: string | null;
  last_wake: { at: string; reason: string } | null;
  next_check: { at: string; purpose: string } | null;
  postponements: Postponement[];
};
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

function when(at: string) {
  return new Date(at).toLocaleString("zh-CN", {hour12: false});
}

function Postponements({recent}: {recent: Postponement[]}) {
  const [older, setOlder] = useState<Postponement[]>([]);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [end, setEnd] = useState(recent.length < 10);
  const rows = [...recent, ...older];
  async function more() {
    setLoading(true);
    setFailed(false);
    try {
      const page = await api<Postponement[]>("dream/postponements?before=" + rows[rows.length - 1].id);
      setOlder([...older, ...page]);
      setEnd(page.length < 10);
    } catch { setFailed(true); }
    finally { setLoading(false); }
  }
  return <details className="dream-skips">
    <summary>顺延记录 · 最近 {when(recent[0].checked_at)}</summary>
    <p>检查时没有新经历，未唤醒内我。</p>
    <ol>{rows.map(row => <li key={row.id}>
      {when(row.checked_at)} → {when(row.next_due)}
      <small>{row.purpose}</small>
    </li>)}</ol>
    {!end && <button disabled={loading} onClick={more}>{failed ? "读取失败，重试" : loading ? "读取中…" : "加载更早"}</button>}
  </details>;
}

export function MemoryPanel({openTrace}: {openTrace: () => void}) {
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

  return <>
    {data && <Tabs defaultValue="memory" className="memory-tabs" color="var(--accent)">
      <Tabs.List aria-label="长期记忆分页">
        <Tabs.Tab value="memory">长期记忆</Tabs.Tab>
        <Tabs.Tab value="soul">SOUL</Tabs.Tab>
      </Tabs.List>
      <Tabs.Panel value="memory" className="memories">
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
        <div className="dream-status">
          <div className="dream-heading">
            <strong>内我 · {data.running ? "运行中" : data.failure ? "运行失败" : data.last_wake ? "休眠中" : "尚无运行记录"}</strong>
            <button onClick={openTrace}>查看内我轨迹 →</button>
          </div>
          {data.failure && <p role="alert">{data.failure}</p>}
          <dl>
            <dt>上次唤醒</dt>
            <dd>{data.last_wake ? `${when(data.last_wake.at)} · ${data.last_wake.reason}` : "暂无"}</dd>
            <dt>下次检查</dt>
            <dd>{data.next_check ? <>{when(data.next_check.at)}<small>{data.next_check.purpose}</small></> : "尚未安排"}</dd>
          </dl>
          {data.next_check && <small>到点有新经历才会唤醒，否则按原间隔顺延，最长顺延 3 小时。</small>}
          {data.postponements.length > 0 && <Postponements key={data.postponements[0].id} recent={data.postponements}/>}
        </div>
        {requested && <small role="status">已向内我提出回顾请求。</small>}
      </Tabs.Panel>
      <Tabs.Panel value="soul" className="settings-scroll memory-entry">
        <p>主线、内我和分身共享这份人格，只有内我可以修改。</p>
        <div style={{ whiteSpace: "pre-wrap" }}>{data.soul || "暂无人格内容"}</div>
      </Tabs.Panel>
    </Tabs>}
    {error && <p role="alert">{error}</p>}
  </>;
}
