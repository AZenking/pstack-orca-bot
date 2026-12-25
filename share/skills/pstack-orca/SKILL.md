---
name: pstack-orca
description: 在 Orca 中初始化 Pstack，按项目授权选择研发工作流并接续任务。
disable-model-invocation: true
---
# 初次使用

从当前 Bot 目录检查 .pstack/README.md 和 .pstack-local/config.json。用户已提供可信本地仓库时，可先查看 README 和运行 python3 -B manage.py verify。使用 manage.py install 指定实际 Bot 目录及其 Orca 名称，只有在获准安装时执行。已有 Bot 的指令被修改前需明确确认。不要下载凭据或要求用户粘贴密钥。

缺少完整版时仍可直接解释代码，整理需求并列出待验证项。安装后读取本地路由和交接说明。只使用接收方可用且已授权的工具。默认无外部 Bot，未授权不得创建计划任务或修改项目。
