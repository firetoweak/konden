import {request} from "../../request";
import {catalogModels, type ModelCatalog, type ModelConfig, type ModelProfile} from "./modelUi";

export type Settings = {
  providers: {provider:string; configured:boolean; missing:string|null}[];
  config: ModelConfig;
  selected: ModelProfile | null;
  pending: boolean;
  connections_path: string;
};

export async function settingsRequest<T>(path = "", body?: object): Promise<T> {
  return (await request("model-settings" + path, body)).json();
}

export async function loadModels(provider: string) {
  return catalogModels(await settingsRequest<ModelCatalog>("/catalog/" + encodeURIComponent(provider)));
}
