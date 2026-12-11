import { afterEach, expect, it, vi } from "vitest";

import { kondenApi } from "../src/api/kondenApi";
import type { AppDispatch } from "../src/app/store";
import { openEventBridge } from "../src/realtime/eventBridge";

afterEach(() => vi.unstubAllGlobals());

it.each(["s", "parent/sub-work"])("refreshes %s and its main projection before model output", (sessionId) => {
  const listeners = new Map<string, (event: MessageEvent) => void>();
  vi.stubGlobal("EventSource", class {
    addEventListener(name: string, listener: (event: MessageEvent) => void) {
      listeners.set(name, listener);
    }
    close() {}
  });
  const dispatch = vi.fn();
  const close = openEventBridge(dispatch as AppDispatch);
  try {
    listeners.get("preview.started")!(new MessageEvent("preview.started", {
      data: JSON.stringify({ session_id: sessionId, output_id: "decision" }),
    }));
    expect(dispatch.mock.calls.map(([action]) => action)).toContainEqual(
      kondenApi.util.invalidateTags([{ type: "Conversation", id: sessionId },
        ...(sessionId === "s" ? [] : [{ type: "Conversation" as const, id: "parent" }])]),
    );
  } finally {
    close();
  }
});
