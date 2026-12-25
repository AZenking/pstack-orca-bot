# pstack-orca-bot

在自己的 Orca Bot 里用自然语言提出需求。Bot 按任务选择工作流，核对代码、审查结果和验收记录。适合先从单仓排查开始，再按需接入多 Worker、BrowserQA 和 Jenkins。

**分享者**请看 [发布与分享](docs/sharing.md)。**接收者**按下面的步骤安装。Orca 链接提供 Bot 指令和引导 Skill，完整的 60 个 Skills、22 个 Playbooks 和 Python 工具随此仓库分发。你使用自己的模型、项目、登录和授权。

## 开始使用

需要 macOS 或 Linux、Python 3.10 及以上、Git，以及能使用本机 Agent 的 Orca。编排适配以 Orca 1.4.322 为基准。安装器只使用 Python 标准库。个别上游工作流需要额外工具，按实际任务检查。

### 从 Orca 分享链接开始

导入 Pstack Community，打开新对话，发送 **初始化 Pstack**。Bot 会展示 GitHub 来源、提交号和写入范围。确认后，Bot 在临时目录下载，核对提交、Git 对象、安装器 SHA-256 和内容清单，然后安装并自检。信任基础是你核实过的分享入口和 GitHub 仓库，摘要不能替代作者签名。下载失败可先只读分析，稍后重试或使用离线包。

| 发送给 Bot | 效果 |
|---|---|
| 配置模型和并发 | 列出本机模型，按选择保存角色偏好和并发上限。默认自动选择，并发上限 2。 |
| 检查更新 | 对比本机记录与公开 main 的提交号，不写入。 |
| 升级 Pstack | 确认版本后升级，保留本机配置。安装器摘要变化时需核对新版说明或使用下方手动流程。 |
| 卸载 Pstack | 确认后离线移除运行文件，保留本机记录和原有引导。 |

这些是引导 Skill 识别的对话请求，需要 Agent 具备本地命令执行权限。若导入后缺少引导、入口有定制或需要手动安装，请使用以下步骤。

### 手动安装或使用离线包

1. 在 Orca 中导入分享者给的 Bot 链接，或新建一个独立 Bot。打开它的实际目录，确认有 SOUL.md。不要选择你正在使用的其他 Bot。
2. 下载并解压可信版本的 pstack-orca-bot。核对来源和分享者提供的校验值。打开终端，进入解压后的仓库根目录。
3. 把下面两项换成自己的目录及 Orca 显示的 Bot 名称。

```sh
BOT_DIR="$HOME/.orca/bots/pstack-demo"
BOT_NAME="pstack-demo"
python3 -B manage.py verify
python3 -B manage.py install --bot-dir "$BOT_DIR" --name "$BOT_NAME"
python3 -B manage.py doctor --bot-dir "$BOT_DIR"
```

如果是新建的空白 Bot，Orca 已生成默认 SOUL.md。先比较它与 share/SOUL.md，确认允许替换后才执行以下命令。安装器会备份原文件。其他同名自定义 Skill 不会被强制覆盖。

```sh
python3 -B manage.py install --bot-dir "$BOT_DIR" --name "$BOT_NAME" --replace-soul
python3 -B manage.py doctor --bot-dir "$BOT_DIR"
```

4. 在 Orca 打开该 Bot 的新会话，选择已登录的 Agent 和自己的项目。先发送这句话。

> 只读检查当前 Bot 的 Pstack 版本、可用模型和当前工程。告诉我哪些检查可以执行，哪些缺少配置。不要派发 Worker 或改文件。

之后可以这样使用。

> 定位这个项目的登录失败问题。先复现，再修复，回到原入口验证。允许改本地文件，不提交、不推送。

> 对比 PC 和 APP 的保存参数。独立审查两端差异，给出文件位置和复现条件，只读。

## 可选能力

| 能力 | 如何启用 |
|---|---|
| 基础调查与本地验证 | 使用当前主 Agent。没有第二个模型时明确标记独立审查缺口。 |
| 多 Worker | 在本机 Orca 配置可用 Agent 和工作区。默认并发上限 2，角色为 auto。 |
| BrowserQA、Jenkins | 在 .pstack-local/config.json 填入本机实际 Bot 名称。对端需支持 [交接协议](runtime/HANDOFF.md)，默认都关闭。 |
| 异常巡检 | 运行下方命令预览仅适用于本机的创建命令。检查名称、路径和提示词后自行执行一次，规则初始停用。 |
| 试运行统计 | 在 Bot 的 .pstack 目录执行 `python3 -B scripts/trial.py`。配对和证据由协调者按 [手册](runtime/README.md) 记录。 |

```sh
python3 -B manage.py watchdog-command --bot-dir "$BOT_DIR"
```

检查 Orca 中是否已有同名规则，确认预检脚本可执行后再启用。自动化仅发内部核对提醒，不代替原协调者。手动 Run 会绕过预检。跨 Bot 调用及构建必须在任务授权范围内。

## 升级和卸载

等待在途任务结束，先关闭手动创建的巡检。使用新版本仓库执行 upgrade，或用当前仓库执行 uninstall。升级保留本机配置，卸载恢复原 SOUL.md，并保留 .pstack-local 中的记录和备份。通过 Orca 链接导入的引导内容仍归原 Bot 所有。安装工具不注册或删除 Orca Bot。

```sh
python3 -B manage.py upgrade --bot-dir "$BOT_DIR"
python3 -B manage.py doctor --bot-dir "$BOT_DIR"
# 确认卸载时才运行
# python3 -B manage.py uninstall --bot-dir "$BOT_DIR"
```

若检测到本地修改、权限不符或安装锁，先核对现场和原始备份。不要删除在途任务、锁或检查点来绕过保护。请将自定义内容放在独立目录，运行包文件由安装器管理。

## 工作方式与验证边界

- [SOUL.md](share/SOUL.md) 和 [引导 Skill](share/skills/pstack-orca/SKILL.md) 是分享入口。完整 Skill 放在 Bot 的 .pstack/skills，由主 Agent 按需读取。
- [编排手册](runtime/README.md) 说明阶段依赖、重试、按影响范围复验和回退。脚本读取 Orca 并记账。主 Agent 负责核实授权、操作 Orca 和解释证据。此包不启动常驻服务。
- `verify` 检查仓库内文件与锁及摘要是否一致，不能代替发布者身份校验。`doctor` 检查本地安装及配置可读性，不验证实际模型额度、第三方登录和线上构建。
- 运行 `python3 -B -m unittest discover -s tests` 执行本地测试。使用临时目录和模拟回执，不连接真实业务系统。
- 上游来源、锁定版本及许可见 [第三方说明](NOTICE.md)。
