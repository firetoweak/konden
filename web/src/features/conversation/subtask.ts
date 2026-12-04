import type { VisibleTool } from "./visibleTimeline";

export function isSubtaskTool(name: string): boolean {
  return name === "start_subtask" || name === "stop_subtask";
}

/** 当前轮次、父仍有未回收的子时，显示未结束协作的提示。不看 start_subtask 命令终态。 */
export function turnNeedsSubtaskHint(latest: boolean, active: boolean): boolean {
  return latest && active;
}

export function subtaskTask(tool: VisibleTool): string | null {
  const value = tool.arguments.task;
  return typeof value === "string" && value.trim() !== "" ? value.trim() : null;
}

export function subtaskChildSessionId(tool: VisibleTool): string | null {
  const value = tool.arguments.child_session_id;
  return typeof value === "string" && value !== "" ? value : null;
}
