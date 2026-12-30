# 接入外部执行助手（ACP）

外部助手用于把完整的开发、调研或改文件任务交给本机已安装的 ACP v1 兼容程序（如 Codex、Antigravity CLI 或其他 ACP Agent）。konden 不自动替用户安装或登录这些程序。

## 可用性判断

- 以当前工具列表中实际提供的 `delegate_external` 以及其中列出的 `agent` 选项为准。
- 如果当前没有 `delegate_external` 工具，或选项中没有某个助手，说明本机尚未安装或在「设置 → 能力与扩展 → 外部助手」中未启用。不要假设它存在，直接告知用户本机未提供，并说明安装或启用方式。
- 用户设置了默认外部助手时，除非用户明确要求切换，否则使用默认外部助手，不要擅自改用其他助手。

## 配置文件

在「设置 → 能力与扩展 → 外部助手」选择助手提供的默认模型、推理强度、权限模式和快速模式。切换模型后重新确认可选项。保存对新任务生效，继续已有任务沿用委派时的选择。「沿用助手默认值」会清除自定义选择，需保存后生效。

用户可在「设置 → 能力与扩展 → 外部助手」查看 `external_agents.json` 的路径、切换默认执行者、启停助手或点击「测试连接」。需要登记其他 ACP 助手时，由用户或经用户确认后编辑该文件（保留已有条目，修改后下一轮对话生效）：

```json
{
  "default": "codex",
  "agents": [
    {
      "id": "codex",
      "name": "Codex",
      "command": ["node", "..."],
      "mode": "workspace-write",
      "env": {},
      "enabled": true
    },
    {
      "id": "antigravity",
      "name": "Antigravity",
      "command": ["agy", "acp", "--process-per-session"],
      "mode": "accept-edits",
      "env": {},
      "enabled": true
    }
  ]
}
```

- `id`：小写字母或数字开头的短标识，不能重复。
- `command`：启动 ACP stdio 服务器的完整命令与参数。接入 Antigravity 时使用官方原版 `agy acp --process-per-session`，不要附加 `--agent`、`--dangerously-skip-permissions` 等覆盖或越权参数。
- `mode`：可选。省略或设为 `null` 时跳过权限模式切换，沿用该助手在本机的默认设置；Codex 常用 `"workspace-write"`，Antigravity 常用 `"accept-edits"` 或 `"default"`。
- `env`：可选，仅传给该外部助手子进程的环境变量（例如需要单独指定 API Key 时）。不要在对话中回显密钥。
- `default`：可选，须指向已登记且 `enabled` 为 `true` 的 `id`。修改默认项或重新启用已停用助手须由用户在设置页操作或明确确认。
