import { useEffect, useState } from "react";
import { IconRefresh } from "@tabler/icons-react";
import { request } from "./request";

export type StandingAuthorization = {
  id: string;
  scope: string;
  rule: string;
  status: "active" | "revoked";
  created_at: string;
  updated_at: string;
  revoked_at: string | null;
};

type AuthorizationsView = {
  active: StandingAuthorization[];
  revoked: StandingAuthorization[];
};

function formatTime(at: string) {
  return new Date(at).toLocaleString("zh-CN", { hour12: false });
}

export function AuthorizationsPanel() {
  const [data, setData] = useState<AuthorizationsView>();
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [editing, setEditing] = useState<{ id: string; scope: string; rule: string } | null>(null);

  async function load() {
    setError("");
    try {
      const response = await request("authorizations");
      setData(await response.json() as AuthorizationsView);
    } catch (e) {
      setError(e instanceof Error ? e.message : "读取长期授权失败。");
    }
  }

  useEffect(() => {
    void load();
  }, []);

  async function saveEdit() {
    if (!editing) return;
    if (!editing.scope.trim() || !editing.rule.trim()) {
      setError("范围和规则不能为空。");
      return;
    }
    setPending(true);
    setError("");
    try {
      const response = await request("authorizations/update", {
        id: editing.id,
        scope: editing.scope.trim(),
        rule: editing.rule.trim(),
      });
      setData(await response.json() as AuthorizationsView);
      setEditing(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "保存失败，请重试。");
    } finally {
      setPending(false);
    }
  }

  async function revoke(id: string) {
    setPending(true);
    setError("");
    try {
      const response = await request("authorizations/revoke", { id });
      setData(await response.json() as AuthorizationsView);
      if (editing?.id === id) setEditing(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "撤销失败，请重试。");
    } finally {
      setPending(false);
    }
  }

  return <div className="settings-scroll">
    <div className="auth-panel-head">
      <p>以下长期授权均由你本人明确批准，供主线与分身在语义判断时核对，不拦截本机命令或文件操作。可随时编辑或撤销。</p>
      <button title="刷新" aria-label="刷新" disabled={pending} onClick={() => void load()}><IconRefresh /></button>
    </div>
    {error && <p role="alert">{error}</p>}
    {!data && !error && <p>正在读取…</p>}
    {data && <>
      {data.active.length === 0 ? (
        <p>暂无生效中的长期授权。主线在需要长期代理或管理员权限时会向你发起申请，你选择「允许并记住长期授权」后会出现在这里。</p>
      ) : (
        data.active.map(item => (
          <div className="setting-row" key={item.id}>
            {editing?.id === item.id ? (
              <div className="routine-editor">
                <label>授权范围
                  <input value={editing.scope} maxLength={120} disabled={pending}
                    onChange={e => setEditing({ ...editing, scope: e.target.value })} />
                </label>
                <label>长期授权规则
                  <textarea rows={3} value={editing.rule} maxLength={1000} disabled={pending}
                    onChange={e => setEditing({ ...editing, rule: e.target.value })} />
                </label>
                <div className="editor-actions">
                  <button disabled={pending} onClick={() => void saveEdit()}>保存</button>
                  <button disabled={pending} onClick={() => { setError(""); setEditing(null); }}>取消</button>
                </div>
              </div>
            ) : (
              <>
                <div>
                  <strong>{item.scope}</strong>
                  <div className="auth-rule-text">{item.rule}</div>
                  <small>更新于 {formatTime(item.updated_at)} · <code>{item.id}</code></small>
                </div>
                <div className="plan-actions">
                  <button disabled={pending} onClick={() => {
                    setError("");
                    setEditing({ id: item.id, scope: item.scope, rule: item.rule });
                  }}>编辑</button>
                  <button disabled={pending} onClick={() => void revoke(item.id)}>撤销</button>
                </div>
              </>
            )}
          </div>
        ))
      )}
      {data.revoked.length > 0 && (
        <details className="auth-revoked">
          <summary>已撤销（{data.revoked.length}）</summary>
          {data.revoked.map(item => (
            <div className="setting-row" key={item.id}>
              <div>
                <strong>{item.scope}</strong>
                <div className="auth-rule-text">{item.rule}</div>
                <small>已于 {formatTime(item.revoked_at ?? item.updated_at)} 撤销 · <code>{item.id}</code></small>
              </div>
            </div>
          ))}
        </details>
      )}
    </>}
  </div>;
}
