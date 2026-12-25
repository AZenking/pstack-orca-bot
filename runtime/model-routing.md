# 模型选择

- `paused_providers`: none

先读相邻的 ../.pstack-local/config.json。roles 中的 auto 使用本机可用模型。显式值为本机 Agent 和模型标识，执行前用 Orca 的 agent models 核对可用性并检查实际派发回执。模型不足时保留未验证项，禁止声称完成独立双审。配置中不保存凭据。
