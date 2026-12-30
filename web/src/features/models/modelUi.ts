export type ModelProfile = {model:string; reasoning_effort?:string; compact_threshold_tokens:number};
export type ModelConfig = {model:{default:string|null; computer_use?:string; candidates:ModelProfile[]}};
export type ModelCatalog = {model:string; name:string; reasoning_levels:string[];
  default_reasoning_effort:string|null; context_window:number|null; web_search?:boolean}[];
export type Effort = { value: string; label: string };
export type CatalogModel = { id: string; provider: string; name: string; description: string;
  efforts: Effort[]; defaultEffort: string | null; contextTokens: number | null; webSearch?: boolean };
export type Favorite = { effort: string | null; compactTokens: number };
export type Preferences = { favorites: Record<string, Favorite>; defaultModel: string | null; computerUseModel: string | null };
export type ModelTestResult = {ok: true; latencyMs: number} | {ok: false; message: string};
export type ModelSettingsApi = {
  loadModels(provider: string): Promise<CatalogModel[]>;
  savePreferences(value: Preferences): Promise<Preferences>;
  testModel(model: CatalogModel, effort: string | null): Promise<ModelTestResult>;
};
const providerLabels: Record<string,string> = {
  openai:"OpenAI", "openai-chatgpt":"ChatGPT 订阅", deepseek:"DeepSeek", stepfun:"StepFun",
  qwen:"Qwen · 百炼", bigmodel:"智谱", vllm:"vLLM", ollama:"Ollama", "doubao-asr":"豆包语音识别",
};
const EFFORTS: Record<string, string> = {none:"关闭思考", minimal:"最少", low:"低", medium:"中", high:"高", xhigh:"极高", max:"最高", ultra:"超高"};
export function providerName(id: string) { return providerLabels[id] ?? id; }
export function catalogFailure(cause: unknown) {
  if (cause instanceof Error && cause.name === "reauthorize") return "请在「供应商连接」重新授权 ChatGPT 订阅。";
  return cause instanceof Error ? cause.message : String(cause);
}
export function catalogModels(catalog: ModelCatalog): CatalogModel[] {
  return catalog.map((item) => ({id:item.model, provider:item.model.split("/")[0], name:item.name,
    description: "", efforts:item.reasoning_levels.map((value) => ({value,label:EFFORTS[value] ?? value})),
    defaultEffort:item.default_reasoning_effort, contextTokens:item.context_window, webSearch:item.web_search}));
}
export function configuredModel(profile: ModelProfile): CatalogModel {
  return {id:profile.model, provider:profile.model.split("/")[0], name:profile.model.slice(profile.model.indexOf("/")+1),
    description:"", efforts:[], defaultEffort:null, contextTokens:null};
}
export function preferencesFrom(config: ModelConfig): Preferences {
  return {defaultModel: config.model.default, computerUseModel: config.model.computer_use ?? null, favorites: Object.fromEntries(config.model.candidates.map((item) => [item.model,
    {effort:item.reasoning_effort ?? null, compactTokens:item.compact_threshold_tokens}]))};
}
export function configFrom(preferences: Preferences): ModelConfig {
  return {model:{default:preferences.defaultModel,
    ...(preferences.computerUseModel ? {computer_use: preferences.computerUseModel} : {}),
    candidates:Object.entries(preferences.favorites).map(([model, item]) => ({
    model, compact_threshold_tokens:item.compactTokens, ...(item.effort === null ? {} : {reasoning_effort:item.effort}),
  }))}};
}

export function removalBlock(id: string, draft: Preferences) {
  if (draft.defaultModel === id) return "请先在“已选模型”页更换当前模型";
  if (draft.computerUseModel === id) return "请先在“已选模型”页更换 Computer Use 模型";
  return null;
}
