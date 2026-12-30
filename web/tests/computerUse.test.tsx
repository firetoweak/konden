import {useState} from "react";
import {cleanup, fireEvent, render, screen, within} from "@testing-library/react";
import {MantineProvider} from "@mantine/core";
import {afterEach, expect, test, vi} from "vitest";
import {SelectedModelsPanel} from "../src/features/models/SelectedModelsPanel";
import {configuredModel, configFrom, preferencesFrom} from "../src/features/models/modelUi";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView"); });

test("Computer Use 跟随主模型或固定到已选模型，取消固定后允许移除", async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn();
  vi.stubGlobal("matchMedia", (media: string) => Object.assign(new EventTarget(), {
    media, matches: false, addListener() {}, removeListener() {},
  }));
  vi.stubGlobal("ResizeObserver", class {observe() {} unobserve() {} disconnect() {}});
  const candidates = ["vllm/main", "vllm/vision"].map(model => ({model, compact_threshold_tokens: 64000}));
  const initial = {model:{default:"vllm/main", candidates}};
  const saved = vi.fn();
  function Form() {
    const [preferences, set] = useState(preferencesFrom(initial));
    return <SelectedModelsPanel models={candidates.map(configuredModel)} preferences={preferences} saving={false}
      onRemove={vi.fn()} onChange={vi.fn()} testModel={vi.fn()} onSelectionChange={change => {
        const config = configFrom({...preferences, ...change});
        saved(config);
        set(preferencesFrom(config));
      }} />;
  }
  render(<MantineProvider env="test"><Form /></MantineProvider>);
  const select = screen.getByRole("combobox", {name:"Computer Use 模型"}) as HTMLInputElement;
  const options = () => within(screen.getByRole("listbox", { name:"Computer Use 模型" }));
  const remove = screen.getByLabelText("删除 vLLM vision") as HTMLButtonElement;
  expect(select.value).toBe("跟随主模型");
  fireEvent.click(select);
  fireEvent.click(await options().findByRole("option", {name:"vLLM · vision"}));
  expect(saved).toHaveBeenLastCalledWith({model:{...initial.model, computer_use:"vllm/vision"}});
  expect(remove.disabled).toBe(true);
  fireEvent.click(select);
  fireEvent.click(await options().findByRole("option", {name:"跟随主模型"}));
  expect(saved).toHaveBeenLastCalledWith(initial);
  expect(remove.disabled).toBe(false);
});
