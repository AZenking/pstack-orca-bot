# pstack 半自主编排试运行

本机原协调会话负责所有实际操作。脚本只读 Orca，写本机私有检查点，不替代授权、原生 Task、派前模型核查和人工验收判断。每次新任务、Orca 唤醒、会话恢复和交付前按此流程执行。命令从 Bot 目录下的 `.pstack/` 运行，格式为 `python3 -B scripts/orchestrator.py 操作 --input 文件`，省略文件从标准输入读单个 JSON。输出含 action 或非零退出时先处理阻塞，不直接派发。不可将旧版 recover --claim 与新版领取混用。

## 范围和兼容

- 仅新收到且已有委派权限的工程任务，简单问答沿用直接处理。先跑单仓，对照结果一致后纳入跨仓，真实业务验收按原指令。只读任务禁止写入时不登记。在途事项、旧 claim 和已存在的 Run 保持原方式。存量检查点没有对应关系时禁止以新任务名义迁移。
- 本机 `../.pstack-local/journal.sqlite3` 保存不可变历史版本。跨主机工作仍由同一协调会话串行写库。此处的 coordinator 是该 Item 关联的 本 Bot 的 chat ID，身份字段用于对账，不是身份认证。换会话只能查询和通知原协调者。原协调者不可用时保留检查点，核对后人工接管，禁止伪造身份或并行写入。
- 授权字段只存原消息或审批引用，禁止存凭据、完整聊天或原始敏感输出。每个动作回读引用核实范围。已有授权沿用，缺少时停在原生 Gate 或 needs_you，不代批。用户要求暂停时先停新动作，按原暂停流程处置活跃执行者。

## 一次任务的路径

1. 接单前用 `intake` 输入 source、coordinator。source 取来源 Bot 加原始消息 ID，手动请求取会话加原消息 ID。只有首次 create=true 才新建 Item。已有 item 复用，create=false 且无 item 时查原会话和活动记录，不能重建。标题相似仅核对。已有上游事项可直接 lookup 和 init。
2. 原协调者用 Orca CLI 建立或绑定主 Run。按 Playbook 创建 Task，`orca orchestration task-create --run <Run> --task-title <标题> --spec-file <说明> --deps '<上游Task ID数组>' --json --full`。先建依赖再建下游。Task 的说明列明所有权、验收、权限和证据。原生 deps 使用 Task ID，下面检查点 deps 使用阶段名。审查汇总、QA 和 Jenkins 使用协调者跟踪 Task，验收通过再用原生 task-update 标记完成。实施 Worker 用对应的原生 Task。双审用两个隔离的子 Task，在审查汇总阶段登记两份 Dispatch。
3. 用 `init` 登记，初始 observe。下面是格式示例，须替换真实 ID、摘要、工作区、权限和并发上限。unit 代表稳定的仓库和端，resource 代表互斥的写入工作区或共享登录域。不同事项间另查活跃工作区、共享并发及 BrowserQA 队列。没有返工权限则省略 repairRef。

```json
{
  "source":"bot:msg_1","item":123,"coordinator":"chat-id","run":"run_id","capacity":2,
  "repairRef":"原修复授权引用",
  "nodes":{
    "pc-fix":{"unit":"repo/pc","task":"task_1","kind":"worker","deps":[],"resource":"wt-pc","authorization":"实施授权引用","revision":"1","digest":"基线摘要","worktree":"/absolute/path"},
    "pc-qa":{"unit":"repo/pc","task":"task_2","kind":"qa","deps":["pc-fix"],"resource":"sst-domain","authorization":"验收授权引用","revision":"1","digest":"基线摘要","worktree":"/absolute/path"}
  }
}
```

4. `status`、`next` 输入 item。观察模式先对比原生就绪列表、任务依赖和实际计划，确认一致且已获执行权限，再 `mode` 设 active，reason 写对照依据。后续写操作都带 item、coordinator 和 status 最新 version。任何版本冲突重新读取。不能用观察结果直接派发。
5. 对 next.ready 中各阶段重新查权限、工作区、有效模型并运行 harness_check.py preflight。串行 `claim`，输入 phase、next 返回的 itemVersion、原 authorization、preflight=true。非 worker 还给实际 candidate。review 节点 init 增加 count、implementerModel，claim 再给实际 implementerModel。jenkins 节点需已知 job 和完整提交 digest，claim 额外给 targetSha。尚无目标 SHA 的后续发布保持原生授权流程，不预填未来 SHA。
6. 将返回的 intent 存入原 Item 并回读。只有本轮领取成功的原协调者可实际操作。Worker 使用 `orca orchestration worker-start --task <Task> --run <Run> --agent <路由结果> --worktree <已核准工作区> --json --full`，按本包路由配置追加模型、effort 等。收到回执立即 `receipt` 记录 phase、intent、receipt（全局唯一的 Dispatch 或原消息 ID）。审查还需 reviewIds 数组，每份发起意图及回执逐一记入原 Item。QA 原样传节点 supersedes，首次为 null。未知、部分启动或已领取无回执时查实际记录，禁止重发。暂停后可补登已发生的回执。
7. 收到 Orca 原生唤醒后读 status、Item、Run、Gate、Worker、inbox 并核对实际结果。原协调者直接继续已授权步骤，无需等待用户催促。外部等待用 waiting，涉及所有者决定用 needs_you。仅确认正在等本项证据时 verify 带 waitReason=evidence。等待解除后回到 in_progress。对运行中节点用 `verify`，输入 phase 和 evidence 引用，并按下表补充。只有新状态 passed 才推进。对照原生 Task 完成状态后重新运行 next，异步执行可并行的阶段。
8. 所有阶段通过后 `finish`，传 acceptance 整体复核证据引用、checks 对象（键为阶段名，值为该阶段最新 verify 证据字段）。重新核对本地摘要、QA 审计、审查和构建。验证跨端一致性，确认 mode=finished 后才按原授权报告或交付。关闭原 Item 由原协调者执行。

| 类别 | verify 需要的原始信息 |
|---|---|
| worker | 核对差异、测试和实际改动后给 verified=true、resultDigest。保留 worktree 至 finish。 |
| review | reviews 数组，每份含 taskId（用 --parent 关联审查汇总 Task）、dispatchId、reviewerId、reviewerModel、originItem、revision、candidateDigest、evidence、verdict。按原始回执核对上下文、模型和证据，不允许同一报告重复计数。冲突先裁决。 |
| qa | 按本包交接规范 question 发送，独立请求使用新 chat。脚本重读可见 inbox，缺失时对账。仅 delivered Pass 可通过。 |
| jenkins | 原请求 requestRef、归属证据 identityEvidence、jenkinsBuild 正整数和当次 jenkinsOutput。按本包交接规范复查队列归属。UNCONFIRMED 不重发，构建成功不能证明部署可用。 |

## 故障与返工

- 基础设施故障单独记录。旧 Worker 明确失败且已释放，核对工作区及授权后，`retry` 提交 phase、retryOf、terminationEvidence、authorization、preflight=true。领取新 intent 后原 Task 追加 --retry-of，保存替换 Dispatch。原生状态未知、旧写入者可能恢复、仅 abandon 或分页不足时停止并核对。模型变化保留 requested/effective，路由依旧受共享策略限制。
- 只有有效 Fail、授权引用和原事项累计少于两轮才进入 rework。Partial、Blocked、权限不足不改代码。失败阶段等待本批其他在途动作终止。修复前先判定影响，修复后再核对实际 diff 和依赖。共用契约、共享依赖变化或范围不明全量复验，未受影响的实施不重复。新发现影响超出已登记范围时暂停自动推进，补齐关联端复验并人工核对，不能沿用旧结论。
- `impact` 传 before、after，均为按 unit 索引的对象，每端给 digest、contract、dependencies、environment、scenarios 和实时 receiptValid 布尔值。后四个指纹来自实际共用契约、共享依赖、环境及验收条件。无法确认的指纹填 unknown，不能猜测代码摘要。先重新审计各端回执。仅复验本端时只替换本端旧请求。两个端共用一个 Item 时不要串用 supersedes。
- `revise` 在上述数据之外传全新 revision 和 tasks（需重建的阶段名到新 Task ID，含传递下游）。失败端新建修复、审查和复验阶段，未变端保留证据。新版本按实际候选重新领取和核验。新请求显式指向本端旧请求，原始链保留。若缺少已授权的实施节点，禁止自行扩展为写任务。
- 旧脚本的 stop、advance 都可返回 0。新流程只认明确的节点状态，异常巡检独立检查未决意图、执行终态和超时，不凭退出码推进。

## 巡检、试运行和回退

- Orca 规则 `pstack 任务异常巡检` 每 15 分钟运行只读预检，只关注 active 的新事项。未决意图或漏接续达到 15 分钟、外部回执达到 60 分钟才提示核对。正常无事返回 1，不启动模型。手动 Run 会绕过预检。收到巡检提醒时原协调者先核对最新状态，按本流程接续。
- 单项回退用 mode=paused、reason。全局暂停在 Bot 私有目录 .pstack-local 放置 paused 文件。disabled/ 下同名文件可独立禁用 worker、qa、review、jenkins、retry、revise、claim 或 finish。关闭巡检用 orca automations edit <本机规则ID> --disabled。不得清空领取、改版本绕过或同时启动旧流程。人工接管前核对外部副作用和在途写入者，按 Item 记录断点。恢复前先比较本机备份。
- 每个新试点结项或出现故障后，原协调者在私有目录按 trial-template.csv 追加 trial 及可比 baseline 行，group 分别填 trial、baseline。需有相同 cohort（任务类型、仓库数、验收范围）及证据引用。baselineItem 指向未重复使用的历史事项。不得把模拟、只读探针或既有事项算成新增试点。必要审批及外部等待另计，人工干预只计催促、纠偏、手动恢复。没有主会话 Token 数据留空。用 python3 -B scripts/trial.py 汇总。按同类组分别比较，至少 30 个有效配对后评估，缺失分母标未知。
- 误派、重复执行已完成阶段、误用证据、越权出现一次即暂停相关流程。恢复率目标 85%，干预中位数下降 50%，多阶段总耗时中位数下降 15%，主会话 Token 中位数下降 20%。达标也不自动扩大权限。模拟验证与真实数据分别报告。
