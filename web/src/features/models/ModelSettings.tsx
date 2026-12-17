import {Modal} from "@mantine/core";
import {useMemo} from "react";
import {ModelSettingsPanel} from "./ModelSettingsPanel";
import {configuredModel, configFrom, preferencesFrom, type ModelSettingsApi} from "./modelUi";
import type {SearchApi, SearchSettings, SearchConfig, SearchTestResult} from "./searchTypes";
import type {ImageApi} from "./ImageSettingsPanel";
import {useChatGPTAuthorization} from "./useChatGPTAuthorization";
import {settingsRequest, loadModels, type Settings} from "./api";

function fromSearch(value: SearchConfig): SearchSettings {
  return {enabled:value.enabled, provider:value.provider, openaiModel:value.openai_model};
}
function toSearch(value: SearchSettings): SearchConfig {
  return {enabled:value.enabled, provider:value.provider, openai_model:value.openaiModel};
}
const searchApi: SearchApi = {
  async loadSettings() { return fromSearch(await settingsRequest("/search")); },
  async saveSettings(value) { return fromSearch(await settingsRequest("/search", toSearch(value))); },
  async testSearch(query, value) {
    const result = await settingsRequest<Omit<SearchTestResult,"latencyMs"> & {elapsed_ms:number}>(
      "/search/test", {query, config:toSearch(value)});
    return {...result, latencyMs:result.elapsed_ms};
  }
};
const imageApi: ImageApi = {
  loadSettings: () => settingsRequest("/images"),
  loadModels: () => settingsRequest("/images/catalog"),
  saveSettings: value => settingsRequest("/images", value),
};

export function ModelSettings({data, refresh, update, close}: {
  data:Settings; refresh():void; update(value: Settings):void; close():void;
}) {
  const chatGPT = useChatGPTAuthorization(refresh);
  const preferences = useMemo(() => preferencesFrom(data.config), [data.config]);
  const api = useMemo<ModelSettingsApi>(() => ({
    loadModels,
    async savePreferences(value) {
      const saved = await settingsRequest<Settings>("", configFrom(value));
      update(saved);
      return preferencesFrom(saved.config);
    },
    async testModel(model, effort) {
      const result = await settingsRequest<{ok:boolean; elapsed_ms:number; message:string}>(
        "/test", {model:model.id, reasoning_effort:effort});
      return result.ok ? {ok:true,latencyMs:result.elapsed_ms} : {ok:false,message:result.message};
    },
  }), [update]);
  const fresh = !preferences.defaultModel;
  return <Modal opened onClose={close} size="54rem" radius="lg" centered padding={0}
    classNames={{header:"settings-heading",title:"settings-title"}}
    closeButtonProps={{"aria-label":"关闭模型配置"}} title={fresh ? "选择第一个对话模型" : "模型配置"}>
    <ModelSettingsPanel active connected preferences={preferences} connectionsPath={data.connections_path} refreshConnections={refresh}
      allModels={data.config.model.candidates.map(configuredModel)} onSaved={close}
      saveLabel={fresh ? "保存并开始" : "保存并返回"} api={api}
      searchApi={searchApi} imageApi={imageApi} connections={data.providers} chatGPT={chatGPT}/>
  </Modal>;
}
