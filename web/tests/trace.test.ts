import { expect, test } from "vitest";
import { project, type Page } from "../src/features/trace/data";
import { buildAxis, cacheMiss } from "../src/features/trace/traceAxis";

test("跨页输入只在总轴显示一次，未报告缓存和实际零命中不能混淆", () => {
  const base = {title:"", sequence:1, at:1, start:1};
  const older:Page = {first:1, end:1, last:3, focus:null, entries:[
    {...base,kind:"user",id:"user:1",on_axis:true},
  ]};
  const recent:Page = {first:2, end:3, last:3, focus:null, entries:[
    {...base,sequence:2,kind:"input",id:"input:2",users:[1],user:true},
    {...base,sequence:2,kind:"model",id:"model:2",usage:{input_tokens:120,cache_read_input_tokens:0}},
    {...base,sequence:3,kind:"model",id:"model:3",status:"failed",usage:{input_tokens:140}},
  ]};
  const entries=project([older,recent]);
  expect(buildAxis(entries,null).marks.map(mark=>mark.entry.id)).toEqual(["input:2","model:2","model:3"]);
  expect(cacheMiss(entries[2])).toEqual({tokens:120,ratio:1});
  expect(cacheMiss(entries[3])).toBeNull();
  expect(entries[3].step).toBeUndefined();
});
