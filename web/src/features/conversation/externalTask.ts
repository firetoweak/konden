import { useState } from "react";
import type { ExternalTask } from "../../api/externalContracts";
import { useActExternalMutation } from "../../api/kondenApi";

export function externalWorking(task: ExternalTask): boolean {
  return ["starting", "running", "stopping"].includes(task.status);
}

export function externalTaskLabel(task: ExternalTask): string {
  if (task.requests.some((request) => request.status === "user")) return "等待审批";
  if (task.status === "ended" && task.stop_reason === "cancelled") return "已停止";
  return { starting: "正在交付", running: "外部执行中", stopping: "正在停止", ended: "本轮已结束",
    unknown: "结果未知", unavailable: "暂时无法继续" }[task.status];
}

export function subtaskLabel(status: string | undefined, tasks: ExternalTask[]): string {
  if (status === "closed") return "协作已结束";
  if (status === "failed") return "执行失败";
  const external = tasks.find((task) => task.requests.some((request) => request.status === "user")) ?? tasks.find(externalWorking);
  if (external !== undefined) return `${externalTaskLabel(external)} · ${external.agent}`;
  return status === "creating" ? "正在创建" : status === "running" ? "运行中" : "等待中";
}

export function externalTaskTitle(task: ExternalTask): string {
  return `${task.agent} · ${task.directory.split(/[\\/]/).filter(Boolean).at(-1) ?? task.directory}`;
}

type Action = { action: "instruct"; text: string } | { action: "stop" } | { action: "decide"; request: string; option: string };

export function useExternalAction(task: ExternalTask, sessionId: string, connectionId: string | null, disabled: boolean) {
  const [act, acting] = useActExternalMutation();
  const [error, setError] = useState<string | null>(null);
  const blocked = disabled || connectionId === null || acting.isLoading || task.status === "stopping";
  async function run(input: Action): Promise<boolean> {
    if (blocked || connectionId === null) return false;
    setError(null);
    try {
      const result = await act(input.action === "decide" ? { connectionId, sessionId, ...input }
        : { connectionId, sessionId, task: task.task, ...input }).unwrap();
      if (result.ok !== true) setError(result.error ?? "操作结果未确认，请核对任务状态。");
      return result.ok === true;
    } catch { setError("操作结果未确认，请检查连接与任务的最新状态。"); return false; }
  }
  return { run, blocked, busy: acting.isLoading, error };
}
