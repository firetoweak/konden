# 实时事件与连接

打开两个同话题页面，在第一页发送唯一标记，等第二页无需刷新就能看到同一发言及助手交付。检查 `web/src/features/conversation/useConversation.ts` 发起的 `GET /api/conversation` 长轮询，带 `X-Konden: 1`，后续请求携带 `space` 和 `after`。对照 `konden/assistant/main.py`，同一版本可省略 `messages`，无参数查询只取活跃话题末页。跨话题时单独用 `topic` 查询，较早消息按页查找。分页请求不能沿用轮询的 `after`，参数冲突会返回 422，见 `konden/channels/web.py`。重载后核对消息身份和数量不变。

让一个翻页响应晚于更新版本的轮询到达，核对旧页被重读、已更新的消息不倒退。可控交错见 `web/tests/paging.test.tsx`。
