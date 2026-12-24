import { useEffect, useState } from "react";
import { Popover } from "@mantine/core";
import { IconGitFork, IconRobot } from "@tabler/icons-react";
import chatgptIcon from "./chatgpt.svg";
import "./AgentActivity.css";

export type AgentActivity = {
  id: string; agent: string | null; name: string; task: string; progress: string;
  state: "starting" | "running" | "stopping" | "waiting" | "review" | "failed" | "unknown" | "unavailable";
  started: string; updated: string | null;
};

const labels = {
  starting: "正在连接", running: "执行中", stopping: "正在停止", waiting: "等你确认",
  review: "等待智能体审批", failed: "执行失败", unknown: "结果未知", unavailable: "无法启动",
  quiet: "暂无新进展", offline: "连接中断，状态待确认",
};

function CodexIcon({size = 21}: {size?: number}) {
  return <img className="codex-icon" src={chatgptIcon} width={size} height={size} alt=""/>;
}

function ClaudeIcon({size = 20}: {size?: number}) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="currentColor" aria-hidden>
    {Array.from({length:12}, (_, i) =>
      <path key={i} transform={`rotate(${i * 30} 12 12)`} d="M11 12 10.6 1h2.8L13 12Z"/>)}
  </svg>;
}

function AntigravityIcon({size = 20}: {size?: number}) {
  return <svg className="antigravity-icon" width={size} height={size} viewBox="0 0 24 24" fill="currentColor" aria-hidden>
    <path d="M12 2.5C9.4 2.5 5.6 13.8 3.6 19.3c-.4 1.1.7 2 1.8 1.5 2.4-1.1 4.4-4 6.6-4s4.2 2.9 6.6 4c1.1.5 2.2-.4 1.8-1.5C18.4 13.8 14.6 2.5 12 2.5Zm0 5.4c1 2.5 2.1 5.6 2.9 7.6-.9-.5-1.9-.8-2.9-.8s-2 .3-2.9.8c.8-2 1.9-5.1 2.9-7.6Z"/>
  </svg>;
}

function icon(agent: string | null) {
  if (agent === null) return IconGitFork;
  if (/codex/i.test(agent)) return CodexIcon;
  if (/claude/i.test(agent)) return ClaudeIcon;
  if (/antigravity|agy/i.test(agent)) return AntigravityIcon;
  return IconRobot;
}

function duration(ms: number) {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  return seconds < 60 ? seconds + " 秒" : Math.floor(seconds / 60) + " 分 " + seconds % 60 + " 秒";
}

function status(item: AgentActivity, now: number, offline: boolean) {
  if (offline) return "offline";
  if (item.state === "running" && item.updated && now - Date.parse(item.updated) >= 90000) return "quiet";
  return item.state;
}

function signal(states: (keyof typeof labels)[]) {
  if (states.some(s => ["failed", "unavailable", "unknown", "offline"].includes(s))) return "error";
  if (states.some(s => s === "waiting" || s === "review")) return "waiting";
  return states.includes("quiet") ? "quiet" : "active";
}

export function AgentIndicators({items, offline}: {items: AgentActivity[]; offline: boolean}) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const groups = new Map<string | null, AgentActivity[]>();
  for (const item of items) {
    const group = groups.get(item.agent) ?? [];
    group.push(item);
    groups.set(item.agent, group);
  }
  const description = items.map(item => item.name + " " + labels[status(item, now, offline)]).join("，");
  return <Popover position="bottom" width="min(330px, calc(100vw - 24px))" shadow="md">
    <Popover.Target>
      <button type="button" className="agent-indicators" aria-label={description}>
        {[...groups].map(([agent, group]) => {
          const Icon = icon(agent);
          const states = group.map(item => status(item, now, offline));
          return <span key={agent ?? ""} className="agent-icon" data-signal={signal(states)}>
            <Icon/>{group.length > 1 && <small>{group.length}</small>}
          </span>;
        })}
      </button>
    </Popover.Target>
    <Popover.Dropdown tabIndex={0} className="agent-details" aria-label="任务详情">
      {items.map(item => {
        const Icon = icon(item.agent);
        const state = status(item, now, offline);
        const ended = ["failed", "unknown", "unavailable"].includes(item.state);
        return <section key={item.id}>
          <strong><Icon size={18}/>{item.name} · {labels[state]}</strong>
          <div>{item.task}</div>
          {item.progress && <div className="agent-progress">{item.progress}</div>}
          <small>
            {!offline && !ended && <>已用 {duration(now - Date.parse(item.started))}　</>}
            {item.updated && <>最近活动 {duration(now - Date.parse(item.updated))}前</>}
          </small>
        </section>;
      })}
    </Popover.Dropdown>
  </Popover>;
}
