---
name: pstack-orca
description: 在 Orca 中初始化 Pstack，配置角色和并发，检查更新、升级或卸载。
disable-model-invocation: true
---
# Pstack Community

普通提问不触发安装。先确认当前 Bot 的真实目录和名称，避免在项目目录或其他 Bot 下操作。只读检查 SOUL.md、.pstack/README.md、.pstack-local/install.json、Python 3.10+、Git 和 Orca CLI。缺少权限、用户暂不安装或下载失败时可继续基础只读调查和整理验收项。已有本地安装可离线使用。不要索取凭据，不创建定时任务，不连接外部 Bot。

## 初始化 Pstack 或升级 Pstack

已安装时初始化只做自检。升级前先检查更新。请用户确认从 https://github.com/AZenking/pstack-orca-bot 下载并运行指定版本，会写入当前 Bot 的 .pstack 和 .pstack-local 并更新入口。用 git ls-remote https://github.com/AZenking/pstack-orca-bot.git refs/heads/main 取得并展示完整提交号。只在用户确认后运行以下 Python 代码，使用 python3 -I -B -，依次传入操作 install 或 upgrade、Bot 绝对路径、确认过的完整提交号。用参数传值，勿拼接用户输入。安装器摘要变化时停止并核对新版分享说明。禁止强制覆盖自定义入口。

```python
import hashlib, json, os, re, subprocess, sys, tempfile
from pathlib import Path

op, directory, sha = sys.argv[1:]
bot = Path(directory)
if sys.version_info < (3, 10) or op not in ("install", "upgrade") or not re.fullmatch("[a-f0-9]{40}", sha):
    sys.exit("检查 Python 版本、操作和提交号")
if not bot.is_absolute() or bot.resolve() != bot or not (bot / "SOUL.md").is_file() or (bot / "bot.json").is_symlink():
    sys.exit("检查当前 Bot 路径")
name = json.loads((bot / "bot.json").read_text())["name"]
url = "https://github.com/AZenking/pstack-orca-bot.git"
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp) / "source"
    env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp, env=env, text=True, timeout=180).strip()
    git("clone", "--depth=1", "--single-branch", "--branch=main", "--no-tags", "--template=", url, str(root))
    if git("-C", str(root), "rev-parse", "HEAD") != sha:
        sys.exit("远端版本已变，请重新确认")
    git("-C", str(root), "fsck", "--full")
    installer = root / "manage.py"
    if hashlib.sha256(installer.read_bytes()).hexdigest() != "7b6ffa0966c83330507873c00bf0847d5d27dfe4e9b2fa0105992763108d9cd7":
        sys.exit("安装器摘要变化，停止安装")
    def run(*args):
        subprocess.run([sys.executable, "-I", "-B", str(installer), *args], cwd=root, env=env, check=True)
    run("verify")
    target = ["--bot-dir", str(bot)]
    run(op, *target, *(["--name", name] if op == "install" else []))
    run("doctor", *target)
```

成功后报告提交号、自检结果和未验证项。提示使用自己的项目做一次只读试运行。安装异常时保留现场，禁止删除锁或绕过校验。离线包按可信仓库 README 处理。

## 已安装时的对话命令

以下从当前 Bot 根目录执行，命令前缀为 `python3 -I -B .pstack/manage.py`。缺少管理器的旧版按仓库 README 处理。

- “自检”执行 `doctor --bot-dir .`。自检只证明文件和配置可读。
- “配置模型和并发”先执行 `models`，展示本机实际选项。按用户选择执行 `configure --bot-dir . --capacity 2 --implementer auto --reviewer auto --investigator auto`，只传用户要改的项。可填列表中的完整 agent/model，按首个斜杠拆分。派发前读取 .pstack-local/config.json，遵循并发和角色偏好，重新核对可用性与独立审查条件，冲突时先报告。模型列表不保证实际鉴权成功。
- “检查更新”执行 `check-update --bot-dir .`，只报告已安装版本和远端版本。离线包版本未知时如实说明。升级另行确认。
- “卸载 Pstack”说明保留配置、备份和证据，恢复原 SOUL，导入的引导仍保留。确认无在途任务、停用已配置的巡检并获准后执行 `uninstall --bot-dir .`。不删 Bot 或其他数据。
