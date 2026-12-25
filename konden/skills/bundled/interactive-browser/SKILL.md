---
name: interactive-browser
description: 需要保留网页登录态、请用户在可见浏览器里完成登录/扫码/二次确认，或需要在 Chrome DevTools 中接收用户对页面元素、样式与网络请求的批注反馈时使用。
---

# 可见工作浏览器与 DevTools 批注

仅在需要保留登录状态、人工介入认证/确认，或与用户在 Chrome DevTools 中协作审阅页面时，加载 `mcp:builtin-chrome-interactive`。公开网页查询、后台检查与隔离测试优先使用无头的 `mcp:builtin-chrome-devtools` 或 `mcp:builtin-playwright`。

## 人工登录与二次确认

1. 用 `new_page` 或 `navigate_page` 打开目标网址。
2. 遇到登录、扫码、验证码、人机校验或需要用户亲自拍板的操作时，**不要索要账号密码或代替确认**；用 `ask_user` 请用户在刚打开的 Chrome 窗口中完成操作。
3. 用户回复完成后再继续读取页面或执行后续步骤。该窗口的登录状态会自动保留，后续任务可直接复用。

## Chrome DevTools 批注审阅（Elements / Styles / Network / Performance）

1. 打开目标页面（本地 HTML 文件、`localhost` 开发页或线上网页），记下 `pageId`。
2. 调用 `open_devtools(pageId)` 打开 DevTools 窗口。如想引导用户关注特定位置，可调用 `reveal_in_devtools(pageId, panelName=..., uid=... 或 reqid=...)`（`uid` 与 `reqid` 二选一）。
3. 告知用户可以直接在 DevTools 的 Elements、Styles、Network 或 Performance 面板中添加批注并点击发送，发送后在对话里说一声即可；**不要在未获明确要求时在当前轮长时间空转轮询**，也不要把批注读取交给无法访问该窗口的分身。
4. 用户通知已发送批注（或明确要求当场等待）时，调用 `get_devtools_comments(pageId, timeout=10000)` 读取评论线程（若明确只查一次则 `timeout=0`）。
5. 针对每条 `Thread`：
   - 携带 `uid` 时，先用 `take_snapshot(verbose=True)`、`get_css_styles` 或 `take_screenshot` 在页面刷新前检查目标元素；
   - 携带 `reqid` 时，用 `get_network_request` 查看请求详情；
   - 用户在 Styles 面板做的实时样式修改也会随评论到达，按需同步到项目源码。
6. 若某条评论含义不明确，**暂不调用 `resolve_devtools_comment`**，保留 `threadId` 并在对话里先向用户确认。
7. 处理完成后，对每条已解决的评论调用 `resolve_devtools_comment(pageId, threadId, replyText)` 写回 1~2 句简洁说明（改了哪个文件或根因结论），再在对话中做简短汇总。
