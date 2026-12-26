import { useRef, useState } from "react";

// File import may finish after the reader switches to another tab or starts
// composing a message. A successful delivery must not reclaim keyboard focus.
export function usePreviewCitation() {
  const submitting = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(add: () => void | Promise<void>, done?: () => void) {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError("");
    try {
      const result = add();
      if (result) await result;
    } catch (reason) {
      setError(reason instanceof Error && reason.message ? reason.message : "未能添加引用，请重试。");
      return;
    } finally {
      submitting.current = false;
      setBusy(false);
    }
    done?.();
  }
  return { busy, error, submit, reset: () => setError("") };
}
