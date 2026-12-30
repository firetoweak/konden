import { ActionIcon, Button, Group, Select, Text, Tooltip } from "@mantine/core";
import { IconAlertCircle, IconCheck, IconPlayerPlay, IconTrash } from "@tabler/icons-react";
import { useState } from "react";
import { providerName, removalBlock, type CatalogModel, type Favorite, type ModelSettingsApi, type ModelTestResult, type Preferences } from "./modelUi";

type ModelRowProps = {
  model: CatalogModel;
  favorite: Favorite;
  isDefault: boolean;
  blocked: string | null;
  saving: boolean;
  onChange(values: Partial<Favorite>): void;
  onRemove(): void;
  testModel: ModelSettingsApi["testModel"];
};

function SelectedModelRow({ model, favorite, isDefault, blocked, saving, onChange, onRemove, testModel }: ModelRowProps) {
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<ModelTestResult | null>(null);
  const label = `${providerName(model.provider)} ${model.name}`;
  const defaultEffort = model.efforts.find(choice => choice.value === model.defaultEffort)?.label;

  async function test() {
    setTesting(true); setResult(null);
    try { setResult(await testModel(model, favorite.effort)); }
    catch (cause) { setResult({ ok: false, message: cause instanceof Error ? cause.message : String(cause) }); }
    finally { setTesting(false); }
  }

  return <div role="listitem" aria-label={label} className="selected-model-row">
    <div className="catalog-model">
      <Group gap={8} wrap="nowrap"><Text fw={550} size="sm">{model.name}</Text>{isDefault ? <span className="default-model-label">当前</span> : null}</Group>
      <Text className="model-id" size="xs" c="dimmed">
        {providerName(model.provider)} · {model.contextTokens === null
          ? "上下文容量未知"
          : `上下文容量：${model.contextTokens.toLocaleString()} tokens`}
      </Text>
    </div>
    <div className="catalog-effort selected-model-effort">
      {model.efforts.length ? <Select label="推理强度" aria-label={`${label} 推理强度`}
        data={[{ value: "default", label: defaultEffort ? `供应商默认（${defaultEffort}）` : "供应商默认" }, ...model.efforts]} value={favorite.effort ?? "default"}
        allowDeselect={false} disabled={saving || testing} size="xs"
        onChange={(value) => onChange({ effort: value === "default" ? null : value })} />
        : <Text size="xs" c="dimmed">暂无推理档位</Text>}
    </div>
    <Button className="selected-model-test" aria-label={`测试 ${label}`} size="xs" variant="default"
      loading={testing} disabled={saving} leftSection={<IconPlayerPlay size={13} />}
      onClick={() => void test()}>{result?.ok === false ? "重试" : "测试"}</Button>
    <Group gap={4} wrap="nowrap" className="selected-model-actions">
      <Tooltip label={blocked ?? "删除模型"}><span>
        <ActionIcon variant="subtle" color="gray" aria-label={`删除 ${label}`} disabled={!!blocked || saving} onClick={onRemove}>
          <IconTrash size={16} /></ActionIcon>
      </span></Tooltip>
    </Group>
    {testing || result ? <div className="model-test-result" role="status">
      {testing ? <Text size="xs" c="dimmed">正在测试…</Text>
        : result?.ok ? <Text size="xs" c="teal"><IconCheck size={13} />测试通过 · {result.latencyMs} ms</Text>
          : result ? <Text size="xs" c="red"><IconAlertCircle size={13} />{result.message}</Text> : null}
    </div> : null}
  </div>;
}

export function SelectedModelsPanel({ models, preferences, saving, onChange, onRemove, onSelectionChange, testModel }: {
  models: CatalogModel[];
  preferences: Preferences;
  saving: boolean;
  onChange(id: string, values: Partial<Favorite>): void;
  onRemove(model: CatalogModel): void;
  onSelectionChange(selection: {defaultModel: string} | {computerUseModel: string | null}): void;
  testModel: ModelSettingsApi["testModel"];
}) {
  const options = models.map(item => ({value: item.id, label: `${providerName(item.provider)} · ${item.name}`}));
  return <>
    <div className="selected-models-intro"><Text size="sm" c="dimmed">测试不会切换当前模型，移除模型会保留历史。</Text></div>
    <div className="selected-models-scroll">
      <div className="selected-models-column-head" aria-hidden="true"><span>模型</span><span>推理强度</span><span>连接测试</span><span /></div>
      <div role="list" aria-label="已选模型">
        {models.map((model) => <SelectedModelRow key={`${model.id}:${preferences.favorites[model.id].effort ?? "default"}`}
          model={model} favorite={preferences.favorites[model.id]} isDefault={model.id === preferences.defaultModel}
          blocked={removalBlock(model.id, preferences)} saving={saving} onChange={(values) => onChange(model.id, values)} onRemove={() => onRemove(model)} testModel={testModel} />)}
      </div>
    </div>
    <div className="selected-models-default catalog-default">
      <div><Text size="sm" fw={550}>当前模型</Text><Text size="xs" c="dimmed" mt={4}>所有会话从下一次判断起使用此模型。进行中的判断和上下文整理沿用原选择。</Text></div>
      <Select aria-label="当前模型" searchable allowDeselect={false} disabled={saving}
        value={preferences.defaultModel} data={options}
        onChange={(value) => { if (value) onSelectionChange({defaultModel: value}); }} />
    </div>
    <div className="selected-models-default catalog-default">
      <div><Text size="sm" fw={550}>Computer Use 模型</Text><Text size="xs" c="dimmed" mt={4}>操作工作面板网页时使用。需支持图片输入，新任务生效。</Text></div>
      <Select aria-label="Computer Use 模型" searchable allowDeselect={false} disabled={saving}
        value={preferences.computerUseModel ?? "follow"} data={[{value: "follow", label: "跟随主模型"}, ...options]}
        onChange={(value) => { if (value) onSelectionChange({computerUseModel: value === "follow" ? null : value}); }} />
    </div>
  </>;
}
