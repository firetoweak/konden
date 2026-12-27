import {useCallback, useEffect, useState} from "react";
import {settingsRequest, type Settings} from "./api";
import "./models.css";

export function useModelSettingsState(enabled:boolean, configure:(page:"models"|"connections")=>void) {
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
  const provider = data?.config.model.default?.split("/")[0];
  const connection = data?.providers.find(item => item.provider === provider);
  const missingProvider = connection && !connection.configured ? connection.provider : undefined;
  useEffect(() => {
    if (fresh) configure("models");
    else if (missingProvider) configure("connections");
  }, [fresh, missingProvider, configure]);
  return {data, refresh, update, error, ready:connection?.configured, missingProvider};
}
