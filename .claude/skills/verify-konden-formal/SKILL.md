---
name: verify-konden-formal
description: 按要保护的保证选择 konden 现有 TLA+ 检查，运行统一 TLC 命令并用 pstack statechart 解读状态与反例。用于已建模协议的实现或模型改动、提交前验证；覆盖源码漂移时衔接 maintain-formal-verification-skill。
---

# 验证 konden 的协议保证

从本次改动需要守住的保证选检查，再读对应条目、运行、解读并取证。TLC 适合这里的异步交错问题，穷尽检查的是声明范围内的模型；它不读取 Python／TypeScript，也不证明整个产品正确。

## 按保证选择检查

| 改动涉及的保证与破坏后果 | 检查条目 | 仓库根目录命令 |
|---|---|---|
| 命令接管后不盲目重跑，失权者不能补写终局；否则可能重复副作用或伪造结果。 | [01 命令执行与接管](../../../formal/01-CommandRecovery/README.md) | `python scripts/ci.py formal --model 1` |
| 用户和紧急输入优先，普通通知随冻结判断交付，取消只覆盖触发批次，冻结输入只消费一次，新发言或紧急事实抢占后旧判断不能提交，取消与提交互斥；否则会吞输入、重复处理或提交已取消批次。 | [02 决策与取消](../../../formal/02-DecisionCancellation/README.md) | `python scripts/ci.py formal --model 2` |
| 前台打断禁止旧命令再启动，关闭续步并停止原操作后登记未知，终局按原身份接纳一次；否则可能打断后仍启动或记录已中断却仍执行。 | [03 前台打断](../../../formal/03-ForegroundInterrupt/README.md) | `python scripts/ci.py formal --model 3` |
| 调用与结果按身份配对，收齐后最多续步一次。休息后仅明确未送达才有纠正机会，叫停后不唤醒。 | [04 并行收口与配对](../../../formal/04-ToolPairing/README.md) | `python scripts/ci.py formal --model 4` |
| 后台交接不阻塞原轮，补报独立去重，前台打断不误停后台，父级叫停后的补报不重新唤醒旧工作；否则会卡住会话、重复补报或误杀任务。 | [05 后台交接与补报](../../../formal/05-BackgroundReport/README.md) | `python scripts/ci.py formal --model 5` |
| 事实重放一致，已取消的轮询不能覆盖新投影，旧页不能越过轮询游标写入当前窗口，缓存不能反写当前值；否则会展示倒退或从旧观察恢复错误状态。 | [08 事实与投影](../../../formal/08-FactProjection/README.md) | `python scripts/ci.py formal --model 8` |
| MCP 句柄有唯一所有者，失效后不复用，启动与清理错误都保留；否则会泄漏连接或掩盖故障。 | [09 MCP 生命周期](../../../formal/09-McpLifecycle/README.md) | `python scripts/ci.py formal --model 9` |
| 外部事件先入箱，重试不重复接纳，补投沿用冻结身份。 | [10 收件箱投递](../../../formal/10-InboxDelivery/README.md) | `python scripts/ci.py formal --model 10` |
| 插话后又发出新工作时仍只有一条决策链，结果不重复唤醒也不丢失；否则会看不到刚发出的操作的结果就继续行动。 | [11 单一决策链](../../../formal/11-SingleContinuation/README.md) | `python scripts/ci.py formal --model 11` |
| 模型切换从下一次判断生效，纠偏和已开始的整理交接沿用原选择。 | [12 模型选择](../../../formal/12-ModelSelection/README.md) | `python scripts/ci.py formal --model 12` |
| 切换话题后附件只回原草稿，旧话题的迟到回复不改变最新会话目标。 | [13 话题与附件](../../../formal/13-DraftAttachments/README.md) | `python scripts/ci.py formal --model 13` |

这些 README 是本技能的检查条目：各自唯一保存覆盖的文件／函数、模型动作对应、有限范围、公平性假设、指定变异、源码同步提交和日落条件。按链接读取实际记录，不在入口复制同步提交或另建状态表。

一次改动可能涉及多个条目，例如取消前台和后台执行需要分别核对 02、03、05；读取所选条目及对应源码，不展开所有模型。找不到覆盖时报告验证缺口，需要新保证时使用 pstack `$create-formal-verification-skill`；相近模型通过不能填补缺口。

## 核对对应并运行

沿条目中的源码入口核对实际写入、恢复路径和回归断言，确认本次保护的性质、实际源码版本及范围。README 的历史结果不能作为本轮通过。源码同步尚未建立、覆盖入口搬移或改动未被模型描述时，按[维护与同步](references/maintenance.md)核对；没有确认对应前，只报告模型结果，源码证据标为未验证或 `blocked`。

```sh
git status --short
git rev-parse HEAD
python --version
java -version
```

Python 版本读 [.python-version](../../../.python-version)，Java 使用 PATH 中的 Temurin 21，TLC jar 版本与 SHA-256 由 [formal/toolchain.json](../../../formal/toolchain.json)固定。按表中命令运行所选检查；全量命令为 `python scripts/ci.py formal`。复用[统一入口](../../../scripts/ci.py)，不另包一套 runner。缺工具、超时或非零退出都如实保留，不沿用旧绿色结果。

模型需要调整时，先从源码解释动作的原子性与可观察交错，再改验证。保证有意改变须引用现行契约、测试或提交依据；不能仅因实现变了就降低性质。

## 用 `$statechart` 解读每次结果

每次所选 TLC 正向或模型负对照运行后，调用 pstack `$statechart`，按其当前技能说明解读同一模型和配置。这里只引用技能名，不复制它的命令、参数、安装路径或运行时版本。

按 `$statechart` 要求在仓库外建立独立临时目录，复制所选 `.tla`、`.cfg` 及依赖模块。让它复用仓库已校验的 TLC 和 Java，避免另装工具链。视图在临时目录中编写并先检查，用中文的行为与结果标注状态、箭头；动作名过粗时按前后状态的变化命名。不改原模型的范围、性质、公平性或死锁设置来换取一张图。

通过时给出状态图及已检查范围；失败时给出每条被破坏性质的最短路径，用代码中的身份和操作解释实际后果。图省略了步骤或合并了状态时说明省略内容。模型超过该技能出图预算、没有生成图，或报告有未检查规则时，保留其实际结果并说明范围；不手画一张图冒充验证输出。工具不可用则这部分 `blocked`，统一 TLC 结果单独保留。

`$statechart` 会再次运行检查，它的图和报告用于解释结果，不能替代仓库统一命令，也不能替代源码反例重放。状态图与原始报告留任务 `.tools/`，向用户提供 Mermaid 文本与反例说明；需要图片时遵循 `$statechart` 的渲染方式。

## 确认检查能抓错

在独立一次性副本中按本次所选保证在 README 中的指定变异，每次只破坏一项保证；运行同一选择命令，并用 `$statechart` 解读结果。必须命中指定性质，语法错误、缺 Java、超时或任意非零退出均不算有效负对照。结束后丢弃自己的变异，复跑原模型。

再在隔离源码中破坏本次要保护的检查或顺序，用已有最低成本回归或最小复现抓住实际错误；没有源码变化的验证也不能用模型变异代替这一层。没有合适检测时说明实现证据受阻，不加只断言内部布局的测试或测试专用生产接口。清理后复跑同一原始回归。隔离目录在 Windows 上使用可运行的短路径或扩展长度路径，先确认正向基线。

模型能抓住故意破坏、实现回归能抓住源码破坏、模型与源码对应，是分别取证的结论。单改 Python 后 TLC 仍绿是工具边界，不能当作实现负对照通过。

## 判读与交付

逐条重放反例：某一步在当前代码不可达，先修模型或验证方法；每步都可达，报告产品缺陷、引入提交和实际后果，保留正确性质。只改验证资产，产品修复另行处理。

每项检查分别报告实际提交与未提交补丁、保证和边界、统一命令结果、`$statechart` 的图／最短路径与未检查规则、模型及实现负对照、源码对应和未验证范围。缺少证据不写成通过；实例回归也不是穷尽证明。真实 Web 或进程行为仍按仓库原有验证入口取证。

源码已确认对应且检查通过为 `in sync`；验证按源码或有依据的新保证调整后通过为 `updated`；反例在实现可达为 `bug`，可同时是 `updated`；必要工具或证据无法完成为 `blocked`。仅在源码对应确认后推进该条目的同步提交，受阻时不推进。

## 持续维护

相关改动开发时使用 `$verify-konden-formal`。合并、重构或其他修改跳过了这次验证，使用 pstack `$maintain-formal-verification-skill`，从本技能的检查条目取得覆盖与同步记录，按[维护与同步](references/maintenance.md)追踪漂移，再回到上述运行、解读和负对照流程。校准时复核各条目的日落条件。
