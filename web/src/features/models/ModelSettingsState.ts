import {useCallback, useEffect, useState} from "react";
import {settingsRequest, type Settings} from "./api";
import "./models.css";

export function useModelSettingsState(enabled:boolean, configure:()=>void) {
  const [data, update] = useState<Settings>();
  const [error, setError] = useState("");
  const refresh = useCallback(async () => {
    try {
      const value = await settingsRequest<Settings>();
      update(value);
      setError("");
    } catch (e) {setError(String(e));}
  }, []);
  useEffect(() => {if(enabled) void refresh();}, [enabled, refresh]);
  const fresh = data && !data.config.model.default;
  useEffect(() => {if (fresh) configure();}, [fresh, configure]);
  const provider = data?.config.model.default?.split("/")[0];
  const ready = data?.providers.some(item => item.provider === provider && item.configured);
  return {data, refresh, update, error, ready};
}
