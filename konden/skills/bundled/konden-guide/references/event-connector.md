# 写一个事件连接程序

连接程序是一个长期运行的命令。它从应用接收消息，每条转成一行 JSON 写到标准输出。有订阅时自动启动，取消订阅后自动停止，不要另行后台运行。优先用应用官方的 SDK 或长连接，不需要公网地址。

## 输出

每行一个 UTF-8 JSON 对象，写完立即 flush。保留完整事件，不必为模型上下文截断正文或拆成多条事件。日志写到标准错误，不要写进标准输出，也不要输出密钥。

启动并连上后：

```json
{"type": "ready", "source": "slack", "filter_fields": ["sender_id", "chat_id"]}
```

收到消息时：

```json
{"type": "event", "event": {
  "source": "slack",
  "source_key": "slack:my-workspace",
  "event_id": "消息在应用中的唯一 ID",
  "kind": "message.received",
  "occurred_at": "2026-01-01T08:00:00+00:00",
  "fields": {"sender_id": "U123", "sender": "显示名", "chat_id": "D456"},
  "payload": {"text": "消息正文"}
}}
```

- `source` 是小写字母开头的短名，与配置中的名字一致。`source_key` 以 `source:` 开头。
- `event_id` 必须稳定，重连后重复输出同一条消息不会重复送达。
- `occurred_at` 必须带时区。订阅只接收创建之后发生的事件。
- `fields` 只放标量，供 `filters` 精确匹配。务必包含不会变的发送者账号 ID 和会话 ID。
- 事件只描述发生了什么。送达方式由订阅决定，不要加入 `urgent`、`target` 等字段。
- 忽略机器人自己发出的消息，避免自问自答。

出错时：

```json
{"type": "status", "state": "unauthorized", "message": "给用户看的原因"}
```

`state` 可为 `ok`、`unauthorized`、`rate_limited`、`error`，限流时可加 `retry_after` 秒数。

标准输入会收到 `{"type": "ack", "event_id": "..."}` 和 `{"type": "shutdown"}`。要保存读取进度时，收到该事件的 ack 后再保存，否则意外退出会漏掉消息。收到 shutdown 或输入结束时退出。

## 登记

`list_subscriptions` 返回的 `adapters_file` 是配置文件的位置，没有就新建。保留其中已有的其他应用：

```json
{"adapters": {"slack": {
  "label": "Slack",
  "command": ["程序的绝对路径", "脚本的绝对路径"],
  "env": {"SLACK_TOKEN": "..."}
}}}
```

`label`、`env`、`cwd` 可省略。Windows 路径中的反斜杠要写成 `\\`。

## 试通

1. 单独运行几秒，确认输出 `ready` 且没有报错，然后停掉。
2. 写入配置，调用 `list_subscriptions`。有 `adapters_error` 时先修正。
3. 用 `subscribe_events` 订阅，请用户发一条测试消息。
4. 收到后核对字段，再聊定送达方式。没有收到时再查一次 `list_subscriptions` 的来源错误。

修改脚本后，改动配置中的任意一项（如 `label`）再调用 `list_subscriptions`，新版本才会启动。
