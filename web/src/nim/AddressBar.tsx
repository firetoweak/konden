import { useState } from "react";
import { IconRefresh } from "@tabler/icons-react";

export function AddressBar({ address, label, hint, refreshTitle = "刷新", disabled, loading, navigate, reload }: {
  address: string;
  label: string;
  hint: string;
  refreshTitle?: string;
  disabled?: boolean;
  loading?: boolean;
  navigate(address: string): void;
  reload(): void;
}) {
  const [draft, setDraft] = useState<string>();
  return <div className="nim-address" aria-busy={!!loading}>
    <input type="text" aria-label={label} title={hint} placeholder={hint} spellCheck={false} autoComplete="off"
      value={draft ?? address} disabled={disabled || loading}
      onChange={event => setDraft(event.target.value)}
      onFocus={event => event.currentTarget.select()}
      onBlur={() => setDraft(undefined)}
      onKeyDown={event => {
        if (event.nativeEvent.isComposing || event.keyCode === 229) return;
        if (event.key !== "Enter" && event.key !== "Escape") return;
        event.preventDefault();
        event.stopPropagation();
        const value = event.currentTarget.value.trim();
        event.currentTarget.blur();
        if (event.key === "Enter" && value) navigate(value);
      }}/>
    <button type="button" aria-label="刷新" title={refreshTitle} disabled={disabled || loading}
      onClick={reload}><IconRefresh size={17}/></button>
  </div>;
}
