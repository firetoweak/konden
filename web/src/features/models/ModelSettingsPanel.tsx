import {
  ActionIcon, Alert, Badge, Button, Checkbox, Group,
  NumberInput, Skeleton, Stack, Tabs, Text, TextInput, Tooltip,
} from "@mantine/core";
import { IconCheck, IconRefresh, IconSearch, IconX } from "@tabler/icons-react";
import { useEffect, useRef, useState } from "react";
import { CHATGPT_PROVIDER, catalogFailure, providerName, type CatalogModel, type ModelSettingsApi, type Preferences } from "./modelUi";
import { SelectedModelsPanel } from "./SelectedModelsPanel";
import { SearchSettingsPanel } from "./SearchSettingsPanel";
import type { SearchApi } from "./searchTypes";
import { ImageSettingsPanel, type ImageApi } from "./ImageSettingsPanel";
import { ProviderPicker } from "./ProviderPicker";
import type { ChatGPTAuthorization } from "./useChatGPTAuthorization";

export function ModelSettingsPanel({ context, connectionsPath, refreshConnections, active, connected, preferences, allModels, onSaved, saveLabel = "保存配置", api, searchApi, imageApi, connections, chatGPT }: {
  context: boolean;
  connectionsPath: string;
  refreshConnections():void;
  active: boolean;
  connected: boolean;
  searchApi: SearchApi;
  imageApi: ImageApi;
  connections: {provider: string; configured: boolean}[];
  chatGPT: ChatGPTAuthorization;
  preferences: Preferences;
  allModels: CatalogModel[];
  onSaved(value: Preferences): void;
  saveLabel?: string;
  api: ModelSettingsApi;
}) {
  const [draft, setDraft] = useState(() => structuredClone(preferences));
  const [page, setPage] = useState<string | null>(preferences.defaultModel ? "selected" : "providers");
  const [provider, setProvider] = useState(() => preferences.defaultModel?.split("/")[0]
    ?? "openai");
  const [known, setKnown] = useState<CatalogModel[]>([]);
  const [selectedError, setSelectedError] = useState<string | null>(null);
  const [catalog, setCatalog] = useState<CatalogModel[]>([]);
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [rejectedAuthorization, setRejectedAuthorization] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const baseline = useRef(preferences);
  const authorization = chatGPT.completed ?? "";
  const chatGPTConnected = connections.some((item) => item.provider === CHATGPT_PROVIDER && item.configured)
    && rejectedAuthorization !== authorization;
  const selectedProvider = connections.find(item => item.provider === provider);
  const catalogBlocked = provider === CHATGPT_PROVIDER ? !chatGPTConnected : !selectedProvider?.configured;
  const catalogAuthorization = provider === CHATGPT_PROVIDER ? authorization : null;
  useEffect(() => {
    const previous = baseline.current;
    setDraft((current) => JSON.stringify(current) === JSON.stringify(previous) ? structuredClone(preferences) : current);
    baseline.current = preferences;
  }, [preferences]);
  useEffect(() => {
    if (!active || context || page !== "providers") return;
    setError(null);
    setCatalog([]);
    if (catalogBlocked) {
      setLoading(false);
      return;
    }
    let current = true;
    setLoading(true);
    api.loadModels(provider).then((models) => {
      if (current) { setCatalog(models); setKnown((previous) => mergeModels(previous, models)); }
    }, (cause: unknown) => {
      if (!current) return;
      const failure = catalogFailure(cause);
      if (failure.code && catalogAuthorization !== null) setRejectedAuthorization(catalogAuthorization);
      setError(failure.detail);
    }).finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [active, context, page, provider, refresh, api, catalogBlocked, catalogAuthorization]);

  const changed = JSON.stringify(draft) !== JSON.stringify(preferences);
  const hasInvalidThreshold = Object.values(draft.favorites).some((favorite) =>
    !Number.isSafeInteger(favorite.compactTokens) || favorite.compactTokens <= 0);
  const visible = catalog.filter((item) => `${item.name} ${item.id}`.toLowerCase().includes(query.trim().toLowerCase()));
  const selectedCount = Object.keys(draft.favorites).length;
  const availableModels = mergeModels(allModels, known);
  const selectedModels = availableModels.filter((item) => draft.favorites[item.id]);
  const disabled = saving || !connected;
  const selectedProviders = [...new Set(selectedModels.map((item) => item.provider))]
    .filter((item) => item !== CHATGPT_PROVIDER || chatGPTConnected).sort().join(",");
  useEffect(() => {
    if (!active || (!context && page !== "selected")) return;
    let current = true; setSelectedError(null);
    const requests = selectedProviders.split(",").filter(Boolean).map(async (name) => {
      const loaded = await api.loadModels(name);
      if (current) setKnown((previous) => mergeModels(previous, loaded));
    });
    Promise.allSettled(requests).then((results) => {
      if (!current) return;
      const failures = results.filter((item) => item.status === "rejected");
      if (failures.length) {
        const reasons = failures.map((item) => catalogFailure(item.reason));
        if (reasons.some((item) => item.code)) setRejectedAuthorization(authorization);
        setSelectedError(reasons.map((item) => item.detail).join("。"));
      }
    });
    return () => { current = false; };
  }, [active, context, page, selectedProviders, api, authorization]);

  function toggle(item: CatalogModel, checked: boolean) {
    setSavedNotice(false);
    setDraft((previous) => {
      const favorites = { ...previous.favorites };
      if (checked) favorites[item.id] = { effort: null, compactTokens: 500_000 };
      else delete favorites[item.id];
      return { ...previous, favorites, defaultModel: previous.defaultModel ?? item.id };
    });
  }
  function updateFavorite(id: string, values: Partial<Preferences["favorites"][string]>) {
    setSavedNotice(false);
    setDraft((previous) => ({ ...previous, favorites: {
      ...previous.favorites, [id]: { ...previous.favorites[id], ...values },
    } }));
  }
  async function save() {
    setSaving(true); setSaveError(null);
    try { onSaved(await api.savePreferences(draft)); setSavedNotice(true); }
    catch (cause) { setSaveError(cause instanceof Error ? cause.message : String(cause)); }
    finally { setSaving(false); }
  }

  return <div className="model-settings-content">
    {context && <div className="context-models">
      {selectedError && <Alert color="red">{selectedError}</Alert>}
      {!selectedModels.length && <p>请先在模型配置中选择对话模型。</p>}
      {selectedModels.map(model => <div className="setting-row" key={model.id}>
        <div><b>{model.name}</b><small>{providerName(model.provider)} · {model.contextTokens == null ?
          "上下文容量未知" : "容量 " + model.contextTokens.toLocaleString() + " tokens"}</small></div>
        <NumberInput label="整理阈值（tokens）" aria-label={model.name+" 上下文整理阈值"}
          value={draft.favorites[model.id].compactTokens} min={1} allowNegative={false} allowDecimal={false}
          disabled={disabled} onChange={v => updateFavorite(model.id, {compactTokens:typeof v==="number"?v:0})}/>
      </div>)}
    </div>}
    <Tabs style={context ? {display:"none"} : undefined} value={page} onChange={setPage} className="model-settings-pages">
      <Tabs.List aria-label="模型配置分页" className="model-settings-nav">
        <Tabs.Tab value="providers">供应商与模型</Tabs.Tab>
        <Tabs.Tab value="selected" rightSection={<Badge size="sm" variant="light" color="gray">{selectedCount}</Badge>}>已选模型</Tabs.Tab>
        <Tabs.Tab value="search">网络搜索</Tabs.Tab>
        <Tabs.Tab value="images">图片生成</Tabs.Tab>
      </Tabs.List>
      <Tabs.Panel value="providers" className="model-settings-page">
        <div className="catalog-toolbar">
          <div className="catalog-filters">
            <ProviderPicker provider={provider} disabled={disabled} chatGPT={chatGPT} chatGPTConnected={chatGPTConnected}
              onChange={(value) => { setProvider(value); setQuery(""); }} />
            <Button variant="default" leftSection={<IconRefresh size={15} />} loading={loading} disabled={catalogBlocked}
              onClick={() => setRefresh((value) => value + 1)}>刷新目录</Button>
          </div>
          <TextInput aria-label="搜索供应商模型" placeholder="搜索模型名称或 ID" value={query} disabled={catalogBlocked}
            onChange={(event) => setQuery(event.currentTarget.value)} leftSection={<IconSearch size={16} />}
            rightSection={query ? <ActionIcon variant="subtle" color="gray" aria-label="清空模型搜索" onClick={() => setQuery("")}><IconX size={14} /></ActionIcon> : null} />
        </div>
        <div className="catalog-scroll" aria-label="供应商模型目录" aria-busy={loading}>
          <div className="catalog-column-head" aria-hidden="true"><span>使用</span><span>模型</span></div>
          {catalogBlocked && provider !== CHATGPT_PROVIDER ? <div className="catalog-empty">
            <Text fw={600}>连接 {providerName(provider)}</Text>
            <Text size="sm">在本机编辑以下文件，填写 {provider} 的连接信息后重新读取。</Text>
            <code>{connectionsPath}</code>
            <Text size="xs">密钥只在本机填写。也可以在供应商列表中连接 ChatGPT。</Text>
            <Button variant="light" onClick={refreshConnections}>重新读取连接</Button>
          </div> : catalogBlocked ? <div className="catalog-empty">
            <Text size="sm" c="dimmed">{rejectedAuthorization === authorization
              ? "ChatGPT 授权已失效，请在供应商下拉列表重新授权。"
              : "在供应商下拉列表连接 ChatGPT 后，即可查看模型。"}</Text>
          </div>
            : loading ? <Stack gap={14} p="lg" aria-label="正在读取模型目录"><Skeleton height={48} /><Skeleton height={48} /><Skeleton height={48} /></Stack>
            : error ? <Alert color="red" title="模型目录读取失败" m="lg">
              <Text size="sm" style={{ whiteSpace: "pre-line", overflowWrap: "anywhere" }}>{error}</Text><Button size="xs" variant="subtle" color="red" mt="sm" onClick={() => setRefresh((value) => value + 1)}>重新加载</Button>
            </Alert>
            : visible.length === 0 ? <div className="catalog-empty"><IconSearch size={25} stroke={1.4} /><Text fw={500}>没有找到匹配的模型</Text>
              <Text size="sm" c="dimmed">{query ? "试试其他关键词，或清空搜索。" : "当前供应商没有可展示的模型。"}</Text>
              {query ? <Button size="xs" variant="subtle" onClick={() => setQuery("")}>清空搜索</Button> : null}</div>
            : <div role="list" aria-label={`${providerName(provider)} 模型`}>
              {visible.map((item) => {
                const favorite = draft.favorites[item.id];
                const isDefault = item.id === draft.defaultModel;
                return <div key={item.id} role="listitem" className={`catalog-row${favorite ? " is-favorite" : ""}`}>
                  <div className="catalog-check"><Tooltip label={isDefault ? "请先在“已选模型”页更换默认模型" : "显示在聊天输入框"}>
                    <Checkbox aria-label={`在输入框显示 ${providerName(item.provider)} ${item.name}`} checked={favorite !== undefined}
                      disabled={isDefault || saving} onChange={(event) => toggle(item, event.currentTarget.checked)} />
                  </Tooltip></div>
                  <div className="catalog-model">
                    <Group gap={8} wrap="nowrap"><Text fw={550} size="sm">{item.name}</Text>{isDefault ? <span className="default-model-label">默认</span> : null}</Group>
                    <Text className="model-id" size="xs" c="dimmed">{item.id.slice(item.id.indexOf("/") + 1)}</Text>
                    <Text className="model-description" size="xs" c="dimmed">{item.description}</Text>
                  </div>
                </div>;
              })}
            </div>}
        </div>
      </Tabs.Panel>
      <Tabs.Panel value="selected" className="model-settings-page">
        {selectedError ? <Alert color="red" m="md" title="部分模型能力读取失败">{selectedError}</Alert> : null}
        <SelectedModelsPanel models={selectedModels} preferences={draft} saving={disabled} onChange={updateFavorite}
          onRemove={(model) => toggle(model, false)}
          onDefaultChange={(value) => { setDraft((previous) => ({ ...previous, defaultModel: value })); setSavedNotice(false); }}
          testModel={api.testModel} />
      </Tabs.Panel>
      <Tabs.Panel value="search" className="model-settings-page"><SearchSettingsPanel api={searchApi} connections={connections} connected={connected} loadModels={api.loadModels} /></Tabs.Panel>
      <Tabs.Panel value="images" className="model-settings-page"><ImageSettingsPanel active={active && !context && page === "images"}
        api={imageApi} connected={connected} configured={connections.some((item) => item.provider === "openai" && item.configured)}/></Tabs.Panel>
    </Tabs>
    {context || (page !== "search" && page !== "images") ? <div className="catalog-footer">
      {hasInvalidThreshold ? <Text c="red" size="xs" role="alert">上下文整理阈值需要是正整数。</Text> : null}
      {saveError ? <Text c="red" size="xs" role="alert">{saveError}</Text> : null}
      <div className="catalog-actions">
        <Text size="xs" c={savedNotice ? "teal" : "dimmed"} role="status">
          {savedNotice ? <span className="saved-notice"><IconCheck size={13} />常用模型已保存</span>
            : changed ? "有未保存的修改" : "配置已保存"}
        </Text>
        <Group gap="xs" wrap="nowrap">
          <Button variant="subtle" color="gray" disabled={!changed || disabled}
            onClick={() => { setDraft(structuredClone(preferences)); setSavedNotice(false); setSaveError(null); }}>撤销修改</Button>
          <Button disabled={!changed || hasInvalidThreshold || disabled} loading={saving} onClick={() => void save()}>{saveLabel}</Button>
        </Group>
      </div>
    </div> : null}
  </div>;
}

function mergeModels(first: CatalogModel[], second: CatalogModel[]) {
  return [...new Map([...first, ...second].map((item) => [item.id, item])).values()];
}
