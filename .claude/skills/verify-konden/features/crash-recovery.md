# 异常恢复

从「消息」发起一次可控的模型失败，确认页面出现「重试」，可重试原输入或换话题。比对 GET /api/conversation 的 messages、failure 和 busy，输入只出现一次。用可重复的本地模型替身时标记证据类型。

先在没有在途工作的隔离主线验证空闲 Worker 退出。确认宿主健康后，核对 `failure` 和「执行意外中断」提示。点「重试」，检查 `failure` 清空、原有 `messages` 不变，再发送新消息验证能继续交流。见 `konden/assistant/host/session_host.py` 的 `worker_exited`。

在途命令另测。隔离项目中用一条追加标记后等待文件的命令，确认仅主线 Worker 退出、Host 和命令仍在时能接回原操作。完整重启沿用原 home 和项目（`run.py stop` 会删除 home，留到最终清理时再用），确认结果不明的操作没有重跑。仅在隔离实例中操作已确认身份的进程。
