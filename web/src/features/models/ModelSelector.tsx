import {useCallback, useEffect, useState} from "react";
import {IconAdjustmentsHorizontal} from "@tabler/icons-react";
import {ModelPicker, type Selection} from "./ModelPicker";
import {configuredModel, preferencesFrom, type CatalogModel} from "./modelUi";
import {ModelSettings} from "./ModelSettings";
import {settingsRequest, loadModels, type Settings} from "./api";
import "./models.css";

export function ModelSelector({onChanging}: {onChanging(value:boolean):void}) {
  const [data, update] = useState<Settings>();
  const [open, setOpen] = useState(false);
  const [error, setError] = useState("");
  const [catalog, setCatalog] = useState<CatalogModel[]>([]);
  const [saving, setSaving] = useState(false);
  const [showCatalog, setShowCatalog] = useState(false);
  const refresh = useCallback(async () => {
    try {
      const value = await settingsRequest<Settings>();
      update(value);
      setError("");
      if (!value.config.model.default) setOpen(true);
    } catch (e) {setError(String(e));}
  }, []);
  useEffect(() => {void refresh();}, [refresh]);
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
    onChanging(true);
    setSaving(true);
    setError("");
    try {
      update(await settingsRequest<Settings>("/select", {model:value.model, reasoning_effort:value.effort}));
    } catch (e) {setError(String(e));}
    finally {setSaving(false); onChanging(false);}
  }
  const models = data?.config.model.candidates.map(profile =>
    catalog.find(m => m.id === profile.model) ?? configuredModel(profile)) ?? [];
  return <div className="model-bar">
    {data && models.length > 0 && <ModelPicker onOpen={() => setShowCatalog(true)} models={models} preferences={preferencesFrom(data.config)}
      selection={selected ? {model:selected.model,effort:selected.reasoning_effort ?? null} : null}
      onSelect={value => void select(value)} disabled={saving}
      disabledProviders={data.providers.filter(item => !item.configured).map(item => item.provider)}/>}
    <button className="configure" disabled={saving} onClick={() => {setOpen(true); void refresh();}}>
      <IconAdjustmentsHorizontal/>模型配置</button>
    {!ready && data && <small>{selected ? "请检查模型连接" : "请选择可用模型"}</small>}
    {error && <small role="alert">{error}</small>}
    {open && data && <ModelSettings data={data} refresh={refresh} update={update} close={() => setOpen(false)}/>}
  </div>;
}
