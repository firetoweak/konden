import { useEffect, useRef, useState } from "react";
import { IconMoon, IconX } from "@tabler/icons-react";
import { createClientId } from "./index";
import "./memory.css";

type Memory = { content: string; tokens: number; limit: number; time: string | null; enabled: boolean; running: boolean };
type Source = { session: string; sequence: number; at: string; request?: string; excerpts: {session: string; sequence: number; text: string}[] };

async function api<T>(path: string, body?: object): Promise<T> {
  const response = await fetch("/api/" + path, {
    method: body ? "POST" : "GET",
    headers: { "X-Konden": "1", "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });
  if (!response.ok) throw new Error("记忆请求失败");
  return response.json();
}

export function MemoryPanel() {
  const dialog = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Memory>();
  const [source, setSource] = useState<{ref: string; value: Source}>();
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [requested, setRequested] = useState(false);

  useEffect(() => {
    if (!open || pending) return;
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
  }, [open, pending]);

  async function change(time?: string | null) {
    setPending(true);
    setError("");
    try {
      if (time === undefined) {
        setData(await api<Memory>("dream", {delivery_id: createClientId()}));
        setRequested(true);
      } else {
        setData(await api<Memory>("dream/schedule", {time}));
      }
    } catch { setError("请求未成功，请重试。"); }
    finally { setPending(false); }
  }

  async function trace(ref: string) {
    if (source?.ref === ref) { setSource(undefined); return; }
    try { setSource({ref, value: await api<Source>("memory/" + encodeURIComponent(ref))}); }
    catch { setError("暂时无法读取出处。"); }
  }

  return <>
    <button title="记忆与梦游" aria-label="记忆与梦游" onClick={() => {
      setError(""); setSource(undefined); setRequested(false); setOpen(true); dialog.current?.showModal();
    }}><IconMoon/></button>
    <dialog ref={dialog} aria-label="记忆与梦游" onClose={() => setOpen(false)}
      onClick={e => { if (e.target === dialog.current) dialog.current.close(); }}>
      <div className="panel memories">
        <div className="panelTitle"><h2>长期记忆</h2>
          <button aria-label="关闭记忆" onClick={() => dialog.current?.close()}><IconX/></button>
        </div>
        {data && <>
          <div className="budget"><meter aria-label="记忆用量" max={data.limit} value={data.tokens}/>
            <small>{data.tokens} / {data.limit} tokens</small></div>
          {!data.content && <p>还没有长期记忆。你可以在对话中告诉主线，希望它以后记住什么。</p>}
          {data.content.split("\n").filter(Boolean).map(line => {
            const end = line.indexOf("] ");
            const ref = line.slice(1,end);
            const info = source?.ref === ref ? source.value : undefined;
            return <div key={ref} className="memory-entry">
              {line.slice(end+2)} <button title="查看出处" aria-expanded={!!info} onClick={() => trace(ref)}>{ref}</button>
              {info && <small>{info.session === "main" ? "主线" : "梦游"} · {new Date(info.at).toLocaleString()} · 第 {info.sequence} 条
                {info.request && <q>{info.request}</q>}
                {info.excerpts.map((item,i) => <span key={i}>
                  回查 · {item.session === "main" ? "主线" : item.session.startsWith("dream/") ? "梦游" : "分身"} · 第 {item.sequence} 条
                  <q>{item.text}</q></span>)}
              </small>}
            </div>;
          })}
          <div className="dream-title"><h2>梦游</h2>
            <button className="dream-start" disabled={pending || data.running} onClick={() => change()}>
              <IconMoon/>{data.running ? "正在整理" : "立即梦游"}</button>
          </div>
          <p>由主线发起，独立回顾近期经历，整理长期记忆。</p>
          <div className="daily">
            <label><input type="checkbox" checked={data.enabled} disabled={pending}
              onChange={e => change(e.target.checked ? data.time || "02:00" : null)}/>每天提醒主线</label>
            <input type="time" aria-label="每日梦游时间" disabled={pending || !data.enabled} value={data.time || "02:00"}
              onChange={e => { if (e.target.value) void change(e.target.value); }}/>
          </div>
          {requested && <small role="status">已向主线提出梦游请求。</small>}
        </>}
        {error && <p role="alert">{error}</p>}
      </div>
    </dialog>
  </>;
}
