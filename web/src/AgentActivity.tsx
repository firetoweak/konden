import { useEffect, useState } from "react";
import { Popover } from "@mantine/core";
import { IconGitFork, IconRobot } from "@tabler/icons-react";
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

function CodexIcon() {
  return <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
    <path d="M7 20a6 6 0 0 1-2.4-11.5A7.5 7.5 0 0 1 19 9a5.6 5.6 0 0 1-2 11Z"/>
    <path d="m8 10 3 3-3 3m5 0h3"/>
  </svg>;
}

function ClaudeIcon() {
  return <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden>
    {Array.from({length:12}, (_, i) =>
      <path key={i} transform={`rotate(${i * 30} 12 12)`} d="M11 12 10.6 1h2.8L13 12Z"/>)}
  </svg>;
}

function icon(agent: string | null) {
  if (agent === null) return IconGitFork;
  if (/codex/i.test(agent)) return CodexIcon;
  if (/claude/i.test(agent)) return ClaudeIcon;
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
          const failed = states.some(s => ["failed", "unavailable", "unknown"].includes(s));
          const waiting = states.some(s => ["waiting", "review"].includes(s));
          const active = states.some(s => ["starting", "running", "stopping"].includes(s));
          return <span key={agent ?? ""} className="agent-icon" data-active={active}
            data-dot={failed ? "error" : waiting ? "waiting" : states.includes("quiet") || offline ? "idle" : undefined}>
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
