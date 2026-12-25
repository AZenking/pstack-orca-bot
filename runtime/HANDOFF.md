# 运行规则

优先查看本机版本匹配的 orca skills get orca-cli 和 orca skills get orchestration。macOS 使用 orca，Orca 会话优先沿用 ORCA_CLI_COMMAND。Linux 本地使用 orca-ide。协调命令从当前 Bot 的 .pstack 目录执行，附带 -B 防止写入 Python 缓存。

## 路由与工作区

读取 model-routing.md 和 ../.pstack-local/config.json。roles 中 auto 表示从可用清单选取。角色可改成包含 agent、model、effort 的对象，按 Orca 实际支持的参数派发。派发前执行 python3 -B scripts/harness_check.py preflight --agent <agent> --model <model> --effort <effort>，保存实际请求与生效模型。共享项目只读调查不可写入，交叉改动使用隔离工作区，双审使用相同版本的独立副本。按需求使用 investigation、bug-fix、feature 等，不用单人自审冒充独立验收。

## 可选集成

- qaBot、jenkinsBot 初始为空。仅在确定对应的本机 Bot 存在、用户允许交接且它支持约定的协议时填写实际名称。缺少专业 Bot 时采用已授权的本地测试，报告未做的专项验证。已经承诺的检查不允许静默删减。
- QA 用 question 请求，每个独立验收开新 chat。请求正文单独一行写 `QA_REQUEST {"originItem":123,"revision":"1","candidateDigest":"<实际摘要>","supersedes":null}`，附验收入口、场景、预期、环境、禁止动作。用实际消息 ID 关联回复，更新仅替换同一端的上一请求。
- 回复原线程，正文单行 `QA_RECEIPT {"requestId":"<消息ID>","originItem":123,"revision":"1","candidateDigest":"<实际摘要>","state":"delivered","verdict":"Pass","evidence":"<报告引用>"}`。仅真实通过才用 Pass。可用 Fail、Partial、Blocked，接单状态不是交付。
- Jenkins 仅按已有构建授权发起。保留原请求和归属证据，原始输出逐行提供 JENKINS_JOB、JENKINS_BUILD（#加数字）、JENKINS_IDENTITY（QUEUE、REQUEST_ID 或 CORROBORATED）、JENKINS_RESULT、JENKINS_CHECKED_OUT_SHA，格式为键=值。未知结果查原队列，不重发。
- 每次跨 Bot 交接只发送任务所需的最少材料，禁止发送密钥、个人聊天、无关源码和历史记录。
