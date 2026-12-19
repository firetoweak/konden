import {useCallback, useEffect, useState} from "react";
import {IconSettings} from "@tabler/icons-react";
import {ModelPicker, type Selection} from "./ModelPicker";
import {configuredModel, preferencesFrom, type CatalogModel} from "./modelUi";
import {settingsRequest, loadModels, type Settings} from "./api";
import "./models.css";

export function useModelSelector(enabled:boolean, configure:()=>void) {
  const [data, update] = useState<Settings>();
  const [error, setError] = useState("");
  const [catalog, setCatalog] = useState<CatalogModel[]>([]);
  const [saving, setSaving] = useState(false);
  const [showCatalog, setShowCatalog] = useState(false);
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
  const selected = data?.selected;
  const provider = selected?.model.split("/")[0];
  const ready = data?.providers.some(item => item.provider === provider && item.configured);
  useEffect(() => {
    let current = true;
    setCatalog([]);
    if (showCatalog && provider && ready) loadModels(provider).then(
      values => {if (current) setCatalog(values);},
      error => {if (current) setError(String(error));});
    return () => {current = false;};
  }, [provider, ready, showCatalog]);
  async function select(value:Selection) {
    setSaving(true);
    setError("");
    try {
      update(await settingsRequest<Settings>("/select", {model:value.model, reasoning_effort:value.effort}));
    } catch (e) {setError(String(e));}
    finally {setSaving(false);}
  }
  const models = data?.config.model.candidates.map(profile =>
    catalog.find(m => m.id === profile.model) ?? configuredModel(profile)) ?? [];
  const picker = <div className="model-bar">
    {data && models.length > 0 && <ModelPicker onOpen={() => setShowCatalog(true)} models={models} preferences={preferencesFrom(data.config)}
      selection={selected ? {model:selected.model,effort:selected.reasoning_effort ?? null} : null}
      onSelect={value => void select(value)} disabled={saving}
      disabledProviders={data.providers.filter(item => !item.configured).map(item => item.provider)}/>}
    {!ready && data && <button type="button" className="configure" onClick={configure}
      title={selected ? "请检查模型连接" : "模型配置"} aria-label={selected ? "请检查模型连接" : "模型配置"}>
      <IconSettings aria-hidden="true"/></button>}
    {error && <button type="button" onClick={refresh} role="alert">{error} · 重试</button>}
  </div>;
  return {picker, data, refresh, update, saving, ready};
}
