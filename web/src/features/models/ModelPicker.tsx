import { Button, Group, Menu, Text } from "@mantine/core";
import { useMediaQuery } from "@mantine/hooks";
import { IconCheck, IconChevronDown, IconCpu } from "@tabler/icons-react";
import { useState } from "react";
import { effortName, providerName, type CatalogModel, type Preferences } from "./modelUi";

export type Selection = { model: string; effort: string | null };

function ModelLabel({ model, nameClass, providerClass, labelClass }: {
  model: CatalogModel;
  nameClass: string;
  providerClass: string;
  labelClass: string;
}) {
  return <span className={labelClass}>
    <span className={nameClass}>{model.name}</span>
    <span className={providerClass}>（{providerName(model.provider)}）</span>
  </span>;
}

export function ModelPicker({ onOpen, models, preferences, selection, onSelect, disabled = false, disabledProviders = [] }: {
  onOpen():void;
  models: CatalogModel[];
  preferences: Preferences;
  selection: Selection | null;
  onSelect(value: Selection): void;
  disabled?: boolean;
  disabledProviders?: string[];
}) {
  const [modelOpened, setModelOpened] = useState(false);
  const [effortOpened, setEffortOpened] = useState(false);
  const submenuPosition = useMediaQuery("(max-width: 48em)") ? "top-end" : "right-start";
  const selected = models.find((item) => item.id === selection?.model);
  const visible = models.filter((item) => preferences.favorites[item.id]);
  const effort = selected && selection ? effortName(selected, selection.effort) : null;

  const desktop = useMediaQuery("(min-width: 601px)");
  const label = selected ? `模型设置：${providerName(selected.provider)} ${selected.name}${selected.efforts.length ? `，推理强度：${effort}` : ""}` : "选择模型";

  return <div className="composer-model-controls">
    <Menu onOpen={onOpen} position="top-end" width={280} withinPortal shadow="md" onClose={() => { setModelOpened(false); setEffortOpened(false); }}>
      <Menu.Target><Button variant="subtle" color="gray" size="compact-sm" radius="sm"
        disabled={disabled}
        className="model-picker-trigger" aria-label={label} title={label}
        rightSection={desktop ? null : <IconChevronDown size={13} />}>
        {desktop ? <IconCpu aria-hidden="true"/> : <>
          {selected ? <ModelLabel model={selected} labelClass="current-model-label" nameClass="current-model-name" providerClass="current-model-provider" />
            : <span className="current-model-name">选择模型</span>}
          {selected?.efforts.length ? <span className="current-model-effort">· {effort}</span> : null}
        </>}
      </Button></Menu.Target>
      <Menu.Dropdown className="model-picker-dropdown" p={6}>
        {selected && selection && selected.efforts.length ? <Menu.Sub width={240} position={submenuPosition} opened={effortOpened} onChange={setEffortOpened}>
          <Menu.Sub.Target><Menu.Sub.Item className="model-picker-option" aria-label={`推理强度：${effort}`}
            onClick={() => setEffortOpened(true)}>
            <span className="model-setting-row"><span>推理强度</span><span className="model-setting-value">{effort}</span></span>
          </Menu.Sub.Item></Menu.Sub.Target>
          <Menu.Sub.Dropdown className="model-picker-dropdown model-picker-options" p={6}>
            <Menu.Item className="model-picker-option" rightSection={selection.effort === null ? <IconCheck size={14} /> : null}
              onClick={() => onSelect({ ...selection, effort: null })}>供应商默认（{effortName(selected, null)}）</Menu.Item>
            <Menu.Divider />
            {selected.efforts.map((choice) => <Menu.Item key={choice.value} className="model-picker-option"
              rightSection={selection.effort === choice.value ? <IconCheck size={14} /> : null}
              onClick={() => onSelect({ ...selection, effort: choice.value })}>{choice.label}</Menu.Item>)}
          </Menu.Sub.Dropdown>
        </Menu.Sub> : null}
        <Menu.Sub width={280} position={submenuPosition} opened={modelOpened} onChange={setModelOpened}>
          <Menu.Sub.Target><Menu.Sub.Item className="model-picker-option" aria-label={selected ? `切换模型：${providerName(selected.provider)} ${selected.name}` : "切换模型"}
            onClick={() => setModelOpened(true)}>
            <span className="model-setting-row"><span>模型</span><span className="model-setting-value">
              {selected ? <ModelLabel model={selected} labelClass="model-option-label" nameClass="model-option-name" providerClass="model-option-provider" /> : "请选择"}
            </span></span>
          </Menu.Sub.Item></Menu.Sub.Target>
          <Menu.Sub.Dropdown className="model-picker-dropdown model-picker-options" p={6}>
            {visible.length === 0 ? <Menu.Item disabled>暂无已选模型</Menu.Item> : null}
            {visible.map((item) => <Menu.Item key={item.id} aria-current={item.id === selected?.id ? true : undefined}
              disabled={disabled || disabledProviders.includes(item.provider)}
              aria-label={`${providerName(item.provider)} ${item.name}`} className="model-picker-option"
              rightSection={item.id === selected?.id ? <IconCheck size={15} /> : null}
              onClick={() => onSelect({ model: item.id, effort: preferences.favorites[item.id].effort })}>
              <ModelLabel model={item} labelClass="model-option-label" nameClass="model-option-name" providerClass="model-option-provider" />
            </Menu.Item>)}
          </Menu.Sub.Dropdown>
        </Menu.Sub>
        <Menu.Divider /><Group gap={5} className="selection-pending"><span className="pending-dot" /><Text size="xs" c="dimmed">下一次请求使用新模型</Text></Group>
      </Menu.Dropdown>
    </Menu>
  </div>;
}
