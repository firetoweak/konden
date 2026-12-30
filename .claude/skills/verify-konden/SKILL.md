---
name: verify-konden
description: 在独立数据目录启动并验证 konden 单主线 Web，核对用户操作、进程恢复和实际交付，保留可复查的页面证据。
---

# 验证单主线 Web

## 选择验收场景

先按已确认的需求想清楚用户从哪里开始、要办成什么、到哪一步才能看出成功。再查[功能地图](features/README.md)、源码和相关测试，补上地图遗漏的关键步骤。地图与实现不符时实测区分验证偏差和产品缺陷，不以历史结果代替本次证据。

从用户的实际入口走到结果，按改动影响复核失败后重试、中断恢复或下次使用。比如验证桌面偏好能否保留，要保存后退出应用，用同一数据目录重新启动再看偏好是否生效。只刷新原页面无法覆盖重启换端口的情况。

## 启动与检查

在任务 worktree 使用项目 Python 和构建好的 web/dist。缺少依赖时按[快速开始](../../../README.md#快速开始)准备，前端变更后先执行 `python scripts/ci.py web`。验证首次安装和网页模型配置时直接用 `run.py start`，不传 `--model` 或 `--require-model`。固定模型验证其他功能时，将以下命令的模型和连接路径换成当前可用配置。

```sh
python .claude/skills/verify-konden/run.py start --model openai-chatgpt/gpt-6.3-astra --connections ~/.konden/connections.json --require-model
python .claude/skills/verify-konden/run.py status --run-dir <dir> --require-model
```

每次启动只使用新建的 home、项目、端口和进程。已有连接文件只作读取。测试凭据的保存、替换和移除时，仅使用隔离 home 自己的连接文件。勿把密钥写入日志或证据。

Windows 启动前把 TEMP 和 TMP 指向同一个已创建的短目录（如用户目录下的 `kv`），后续命令保持不变。若短文件名的上传也返回 500，先查 `web.err` 中暂存文件与目标文件的完整路径，并用 `tests/assistant/test_file_attachments.py` 的深目录用例复核。保留证据并停止本次实例后，再用更短的临时根复测同一文件。启动报告中的 run_dir 供后续命令使用。

仅在 `ok: true` 后驱动。Doctor 核对进程、页面标题、主线快照与本次 Journal 的首条事件身份。启动失败或操作异常先检查日志并重新运行 status。live_model_ready 只表示能解析连接配置，真实回复另验。首次配置前 live_model_ready 可以为 false。网页保存后重新执行带 --require-model 的 status，再验证对话。若仍无可用连接，跳过模型交互并说明原因。模型替身只用于可控的失败和交错，单独标记。

## 操作与证据

从浏览器按角色和可访问名称操作，桌面至少 1280×800，另验窄屏。时间线使用虚拟列表，先确认 requestAnimationFrame 和 ResizeObserver 工作，调整窗口后重新读取页面。等待可见的「消息」输入框、预期回复和本轮活动结束。只有实际的 send_message 交付能证明用户收到回复。点选、审批、重试必须从页面操作，HTTP 只作只读佐证。

```sh
python .claude/skills/verify-konden/run.py evidence --run-dir <dir> --feature <id>
python .claude/skills/verify-konden/run.py stop --run-dir <dir>
```

每条路径在 evidence_dir 下保存同一状态的 snapshot.txt、page.png、带 `X-Konden: 1` 的无参数 `GET /api/conversation` 返回的 state.json 和 note.txt。保留实际截图格式，在 note.txt 中对照记录版本、场景、预期、实际观察和结论。区分真实操作、受控替身和自动化测试各自证明的行为，未实测的部分说明原因和影响。一条路径通过不代表全部需求通过。停止后核对进程及子进程已退出，运行目录已清理，证据仍能打开。

入口、文案或流程变化时按 maintain-verification-skill 从实际页面修正地图。
