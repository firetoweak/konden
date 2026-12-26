import { createContext, useContext, useRef, type RefObject } from "react";
import { createPortal } from "react-dom";
import { useDictation, type Dictation } from "./DictationControls";

export const CommentMic = createContext<{ mic: Dictation; scope: string } | null>(null);

export function useCommentVoice(text: string, change: (value: string) => void, target: unknown,
                                ref?: RefObject<HTMLTextAreaElement | null>, disabled = false) {
  const context = useContext(CommentMic);
  const local = useRef<HTMLTextAreaElement>(null);
  const input = ref ?? local;
  const voice = useDictation(context?.scope ?? "", text, input, change, disabled, context?.mic ?? null, target);
  return {
    input,
    field: voice.field,
    active: voice.active,
    controls: context && <div className="comment-voice">
      {voice.controls}
      {voice.panel && createPortal(<div className="comment-voice-error">{voice.panel}</div>, document.body)}
    </div>,
  };
}
