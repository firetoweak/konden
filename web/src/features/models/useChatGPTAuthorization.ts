import {useEffect, useState} from "react";
import {settingsRequest} from "./api";
const path = "/chatgpt/authorization";

export type ChatGPTAuthorization = {
  local: boolean;
  waiting: boolean;
  opening: boolean;
  message: string | null;
  completed: string | null;
  start(): void;
};

export function useChatGPTAuthorization(refresh: () => void): ChatGPTAuthorization {
  const [attempt, setAttempt] = useState<string | null>(null);
  const [completed, setCompleted] = useState<string | null>(null);
  const [isLoading, setLoading] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const local = location.protocol === "http:" && ["127.0.0.1","localhost"].includes(location.hostname);
  const waiting = attempt !== null;
  useEffect(() => {
    if (!attempt) return;
    let closed = false;
    let timer: number;
    async function poll() {
      try {
        const result = await settingsRequest<{state:string; message:string}>(path + "/" + attempt);
        if (closed) return;
        if (result.state === "waiting") { timer = window.setTimeout(poll, 1000); return; }
        if (result.state === "connected") setCompleted(attempt);
        else setMessage(result.message);
        setAttempt(null);
        refresh();
      } catch (error) {
        if (!closed) { setMessage(String(error)); setAttempt(null); }
      }
    }
    void poll();
    return () => {closed = true; clearTimeout(timer);};
  }, [attempt, refresh]);
  async function start() {
    if (!local || isLoading) return;
    setMessage(null);
    const tab = window.open("about:blank", "_blank");
    if (!tab) {
      setMessage("浏览器拦截了授权标签页，请允许打开后重试。");
      return;
    }
    tab.opener = null;
    setLoading(true);
    try {
      const { authorization_id: id } = await settingsRequest<{authorization_id:string}>(path, {});
      setAttempt(id);
      tab.location.replace(`${window.location.origin}/auth/open/${encodeURIComponent(id)}`);
    } catch (cause) {
      tab.close();
      setMessage(typeof cause === "string" ? cause : "无法打开 ChatGPT 授权，请重试。");
    } finally { setLoading(false); }
  }

  return { local, waiting, opening: isLoading, message, completed, start };
}
