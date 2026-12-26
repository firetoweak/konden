# 输入框附件

从「添加附件」打开浏览器文件选择器。先同时选两个正常文本文件，核对两项均可移除，刷新仍在待发区，`GET /api/conversation` 没有新增发言。按[对话地图](web-session-chat.md)另验图片预览。

再按顺序一次选入正常文本、扩展名为 PNG 且 MIME 为 `image/png` 的纯文本文件、另一份正常文本。对照 `/api/attachments` 的请求顺序、失败提示和刷新前后的待发文件名。第一项应上传成功，第二项应提示图片无法识别，第三项不再发起上传请求。刷新后检查首项仍可移除或单独发送。不能凭第一项成功判整批通过。入口见 `web/src/App.tsx` 的 `addFiles` 与 `konden/channels/web.py`。
