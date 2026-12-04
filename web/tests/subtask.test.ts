import { describe, expect, it } from "vitest";

import {
  isSubtaskTool,
  turnNeedsSubtaskHint,
} from "../src/features/conversation/subtask";

describe("subtask call identity", () => {
  it("treats only start_subtask and stop_subtask as Subtask tools", () => {
    expect(isSubtaskTool("start_subtask")).toBe(true);
    expect(isSubtaskTool("stop_subtask")).toBe(true);
    expect(isSubtaskTool("execute_command")).toBe(false);
  });
});

describe("subtask activity hint", () => {
  it("shows only on the latest turn while children are still pending", () => {
    expect(turnNeedsSubtaskHint(true, true)).toBe(true);
    expect(turnNeedsSubtaskHint(false, true)).toBe(false);
    expect(turnNeedsSubtaskHint(true, false)).toBe(false);
  });
});
