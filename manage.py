"""Build an Orca share template or install a verified runtime in one Bot folder."""

import argparse
import hashlib
import json
import os
import sqlite3
from contextlib import closing
import shlex
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
UP = ROOT / "upstream/pstack"
sys.dont_write_bytecode = True
# ZIP extractors may discard POSIX permissions. Pin the upstream executable list.
EXECUTABLES = {
    "show-me-your-work/scripts/log.sh",
    "poteto-mode/scripts/watch-pr/watch-pr",
    "poteto-mode/scripts/worktree-audit.sh",
    "statechart/scripts/test/java.ts",
    "statechart/scripts/statechart",
}


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def hashes(folder):
    check(folder.is_dir() and not folder.is_symlink(), f"目录无效 {folder}")
    files = {}
    for p in folder.rglob("*"):
        check(not p.is_symlink() and (p.is_file() or p.is_dir()), f"不允许链接或特殊文件 {p}")
        if "__pycache__" in p.parts or p.name == ".DS_Store":
            continue
        if p.is_file():
            files[p.relative_to(folder).as_posix()] = digest(p)
    return files


def verify():
    for file in (UP / "upstream.lock", UP / "LICENSE", ROOT / "defaults.json", ROOT / "bundle.json"):
        check(file.is_file() and not file.is_symlink(), f"文件不安全 {file}")
    check(
        digest(ROOT / "defaults.json") == json.loads((ROOT / "bundle.json").read_text())["defaults"],
        "默认配置不符",
    )
    lock = json.loads((UP / "upstream.lock").read_text())
    files = hashes(UP / "skills")
    tree = hashlib.sha256("".join(f"{k}\t{files[k]}\n" for k in sorted(files)).encode()).hexdigest()
    check(tree == lock["tree"] and len(files) == lock["files"], "上游内容与锁文件不符")
    check(hashes(UP / "overrides") == lock["overrides"], "保护覆盖文件不符")
    check(digest(UP / "LICENSE") == lock["licenseSha256"], "许可证不符")
    for name in ("share", "runtime"):
        actual = hashes(ROOT / name)
        expected = json.loads((ROOT / "bundle.json").read_text())[name]
        check(actual == expected, f"{name} 与 bundle.json 不符")
    return lock


def copy_folder(source, dest, merge=False):
    shutil.copytree(
        source, dest, dirs_exist_ok=merge, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store")
    )


REMOTE = "https://github.com/AZenking/pstack-orca-bot.git"
ROLES = ("implementer", "reviewer", "investigator")


def model_catalog():
    cli = os.getenv("ORCA_CLI_COMMAND") or ("orca-ide" if sys.platform.startswith("linux") else "orca")
    result = subprocess.run(
        [cli, "agent", "models", "--json"], capture_output=True, text=True, check=True, timeout=60
    )
    data = json.loads(result.stdout)
    check(data.get("ok"), "Orca 不能列出模型")
    return sorted(
        {
            group["agent"] + "/" + model["id"]
            for group in data["result"]
            for model in group.get("models", [])
            if model.get("id")
        }
    )


def configure(config, options):
    capacity = options.get("capacity")
    selected = {r: options[r] for r in ROLES if options.get(r) is not None}
    check(capacity is not None or selected, "请指定并发或角色")
    check(capacity is None or capacity > 0, "并发必须为正整数")
    if set(selected.values()) - {"auto"}:
        check(set(selected.values()) <= set(model_catalog()) | {"auto"}, "所选模型不在本机可用列表")
    data = json.loads(config.read_text())
    if capacity is not None:
        data["capacity"] = capacity
    data["roles"].update(selected)
    with tempfile.TemporaryDirectory(dir=config.parent) as tmp:
        staged = Path(tmp) / "config.json"
        staged.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        staged.replace(config)
    return json.dumps({k: data[k] for k in ("capacity", "roles")}, ensure_ascii=False)


def revision():
    if not (ROOT / ".git").exists():
        return None
    return subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()


def shared_skill(skill):
    expected = ROOT / "share/skills/pstack-orca"
    if set(hashes(skill)) != {"SKILL.md"}:
        return False

    allowed = set((expected / "SKILL.md").read_text().split("---\n")[1].splitlines())

    def body(folder):
        text = (folder / "SKILL.md").read_text().strip()
        if text.startswith("---\n"):
            header, sep, body = text[4:].partition("\n---\n")
            check(
                sep and all(line in allowed for line in header.splitlines()),
                "Skill 元数据已修改",
            )
            return body.strip()
        return text

    return body(skill) == body(expected)


def assemble(dest):
    verify()
    copy_folder(ROOT / "runtime", dest)
    shutil.copyfile(ROOT / "manage.py", dest / "manage.py")
    copy_folder(UP / "skills", dest / "skills")
    copy_folder(UP / "overrides", dest / "skills", merge=True)
    for name in EXECUTABLES:
        (dest / "skills" / name).chmod(0o755)
    for name in ("LICENSE", "upstream.lock"):
        shutil.copyfile(UP / name, dest / name)
    (dest / "manifest.json").write_text(json.dumps(hashes(dest), sort_keys=True))


def intact(kit):
    files = hashes(kit)
    check(
        files.pop("manifest.json", None) and files == json.loads((kit / "manifest.json").read_text()),
        "安装内容已变化，请先保留自定义修改",
    )
    return files


def apply(op, bot, name=None, replace=False, options=None):
    check(not bot.is_symlink() and bot.is_dir(), "请指定真实存在的 Orca Bot 目录")
    bot = bot.resolve()
    check(
        bot != Path.home()
        and bot != ROOT
        and ROOT not in bot.parents
        and (
            bot not in ROOT.parents
            or (ROOT == bot / ".pstack" and op in ("doctor", "configure", "uninstall", "check-update"))
        ),
        "目标不能是主目录或源码目录",
    )
    local = bot / ".pstack-local"
    kit = bot / ".pstack"
    soul = bot / "SOUL.md"
    skill = bot / "skills/pstack-orca"
    for p in (local, kit, soul, skill.parent, skill):
        check(not p.is_symlink(), f"拒绝链接 {p}")
    check(soul.is_file(), "请先在 Orca 创建新 Bot 或导入分享链接")
    if op in ("doctor", "watchdog-command"):
        check(
            not (local / "config.json").is_symlink() and not (local / "install.json").is_symlink(),
            "链接配置",
        )
        entry = json.loads((local / "install.json").read_text())
        check(digest(soul) == entry["soul"] and hashes(skill) == entry["skill"], "入口已修改")
    if op == "watchdog-command":
        intact(kit)
        config = json.loads((local / "config.json").read_text())
        path = kit / "scripts/watchdog.py"
        cmd = shlex.join([sys.executable, "-B", str(path)])
        prompt = f"仅执行 {cmd}，无告警结束。核实告警 item 归属及原 chat 后，执行同脚本 --reserve <key>，只对成功领取的条目向原协调会话发一次 Orca question 提醒，确认后执行同脚本 --ack <key>。失败或未知不重发。禁止派发、改 Item、构建或外发。"
        return shlex.join(
            [
                os.getenv("ORCA_CLI_COMMAND")
                or ("orca-ide" if sys.platform.startswith("linux") else "orca"),
                "automations",
                "create",
                "--bot",
                config["botName"],
                "--name",
                config["botName"] + " 异常巡检",
                "--trigger",
                "*/15 * * * *",
                "--precheck",
                cmd,
                "--runs-in",
                "new",
                "--results-to",
                "none",
                "--prompt",
                prompt,
                "--disabled",
                "--json",
            ]
        )
    if op == "doctor":
        intact(kit)
        check(local.is_dir() and not (local / "config.json").is_symlink(), "配置缺失")
        subprocess.run(
            [sys.executable, "-B", "-c", 'from settings import settings;print(settings()["botName"])'],
            cwd=kit / "scripts",
            check=True,
        )
        return "安装文件与本机配置可读取"
    if op == "check-update":
        check(not (local / "install.json").is_symlink(), "链接安装记录")
        installed = json.loads((local / "install.json").read_text()).get("revision")
        latest = subprocess.check_output(
            ["git", "ls-remote", "--exit-code", REMOTE, "refs/heads/main"],
            text=True,
            timeout=45,
            env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
        ).split()[0]
        return json.dumps(dict(installed=installed, latest=latest, current=installed == latest))
    if op == "install" and not kit.exists():
        check(
            replace or soul.read_text().strip() == (ROOT / "share/SOUL.md").read_text().strip(),
            "已有 SOUL.md，核对后显式传 --replace-soul 才会备份并更换",
        )
    if op not in ("uninstall", "configure"):
        verify()
    local.mkdir(mode=0o700, exist_ok=True)
    check(
        local.stat().st_uid == os.getuid() and not local.stat().st_mode & 0o077,
        "本机配置目录必须为本人所有且私有",
    )
    marker = local / "install.json"
    backup = local / "original-soul.md"
    config = local / "config.json"
    for p in (marker, backup, config, local / "trial.csv"):
        check(not p.is_symlink(), f"拒绝链接 {p}")
    database = local / "journal.sqlite3"
    if database.exists():
        check(not database.is_symlink(), "拒绝链接数据库")
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(
                "SELECT body FROM history h WHERE version=(SELECT max(version) FROM history WHERE item=h.item)"
            )
            check(all(json.loads(r[0])["mode"] == "finished" for r in rows), "有在途任务，保留当前版本")
    lock = local / "install.lock"
    with lock.open("x"):
        pass
    try:
        existing = marker.exists()
        check(existing == kit.exists(), "安装记录不完整，保留现场，先查备份")
        check(existing or op == "install", "未安装")
        if existing:
            check(not name or json.loads(config.read_text())["botName"] == name, "Bot 名称不符")
            intact(kit)
            meta = json.loads(marker.read_text())
            check(
                digest(soul) == meta["soul"] and hashes(skill) == meta["skill"], "入口已修改，拒绝覆盖"
            )
            check(backup.is_file() and digest(backup) == meta["backup"], "原入口备份有变化")
        else:
            check(
                name and name.strip() and not name.startswith("-"),
                "首次安装需 --name 指定 Orca 中的实际名称",
            )
            if config.exists() or backup.exists():
                check(
                    config.is_file()
                    and backup.is_file()
                    and digest(backup) == digest(soul)
                    and json.loads(config.read_text())["botName"] == name,
                    "历史数据与当前入口不符，保留现场",
                )
            check(
                replace or soul.read_text().strip() == (ROOT / "share/SOUL.md").read_text().strip(),
                "已有 SOUL.md，核对后显式传 --replace-soul 才会备份并更换",
            )
            check(
                not skill.exists() or shared_skill(skill),
                "已有同名自定义 Skill",
            )
        if op == "configure":
            return configure(config, options or {})
        with tempfile.TemporaryDirectory(dir=local) as tmp:
            stage = Path(tmp)
            if op != "uninstall":
                assemble(stage / "kit")
                copy_folder(ROOT / "share/skills/pstack-orca", stage / "skill")
                shutil.copyfile(ROOT / "share/SOUL.md", stage / "soul")
                if not existing and not config.exists():
                    shutil.copyfile(soul, backup)
                    defaults = json.loads((ROOT / "defaults.json").read_text())
                    config.write_text(
                        json.dumps(dict(defaults, botName=name), indent=2, ensure_ascii=False) + "\n"
                    )
                    if not (local / "trial.csv").exists():
                        shutil.copyfile(stage / "kit/trial-template.csv", local / "trial.csv")
                meta = dict(
                    revision=revision(),
                    soul=digest(stage / "soul"),
                    skill=hashes(stage / "skill"),
                    backup=digest(backup),
                    createdSkill=meta["createdSkill"] if existing else not skill.exists(),
                )
                (stage / "marker").write_text(json.dumps(meta))
            else:
                shutil.copyfile(backup, stage / "soul")
            os.chmod(stage / "soul", soul.stat().st_mode & 0o777)
            skill.parent.mkdir(exist_ok=True)
            targets = [(soul, "soul"), (kit, "kit"), (marker, "marker")]
            if op != "uninstall" or meta["createdSkill"]:
                targets.append((skill, "skill"))
            moved = []
            try:
                for target, key in targets:
                    old = stage / ("old-" + key)
                    if target.exists():
                        target.rename(old)
                    moved.append((target, old))
                    if (stage / key).exists():
                        (stage / key).rename(target)
            except BaseException:
                for target, old in reversed(moved):
                    if target.exists():
                        target.rename(stage / ("failed-" + old.name))
                    if old.exists():
                        old.rename(target)
                raise
            if op == "uninstall":
                return "已恢复原 SOUL，保留本机配置、证据与备份"
            return "已安装，未创建自动化或启动 Worker"
    finally:
        lock.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("verify")
    sub.add_parser("export").add_argument("--out", required=True, type=Path)
    sub.add_parser("models")
    for action in (
        "configure",
        "check-update",
        "install",
        "upgrade",
        "doctor",
        "uninstall",
        "watchdog-command",
    ):
        p = sub.add_parser(action)
        p.add_argument("--bot-dir", type=Path, required=True)
        if action == "configure":
            p.add_argument("--capacity", type=int)
            for role in ROLES:
                p.add_argument("--" + role)
        if action == "install":
            p.add_argument("--name", required=True)
            p.add_argument("--replace-soul", action="store_true")
    args = parser.parse_args()
    if args.op == "verify":
        print(json.dumps(verify(), indent=2))
    elif args.op == "models":
        print(json.dumps(model_catalog(), ensure_ascii=False))
    elif args.op == "export":
        verify()
        check(not args.out.exists() and ROOT not in args.out.resolve().parents, "请选择仓库外的新目录")
        copy_folder(ROOT / "share", args.out)
        print(args.out)
    else:
        print(
            apply(
                args.op,
                args.bot_dir,
                getattr(args, "name", None),
                getattr(args, "replace_soul", False),
                vars(args),
            )
        )


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
