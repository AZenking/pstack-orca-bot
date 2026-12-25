"""Local settings are never taken from a shared SOUL or an upstream skill."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = dict(
    botName="pstack",
    capacity=2,
    qaBot=None,
    jenkinsBot=None,
    roles={k: "auto" for k in ("implementer", "reviewer", "investigator")},
)


def settings():
    path = ROOT.parent / ".pstack-local" / "config.json"
    if ROOT.name != ".pstack":
        return DEFAULT
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("拒绝读取链接配置")
    data = json.loads(path.read_text(encoding="utf8"))
    if (
        not isinstance(data, dict)
        or not data.get("botName")
        or type(data.get("capacity")) is not int
        or data["capacity"] < 1
    ):
        raise ValueError("请核对 botName 和 capacity")
    for key in ("botName", "qaBot", "jenkinsBot"):
        value = data[key]
        if value is None and key != "botName":
            continue
        if not isinstance(value, str) or not value.strip() or value.startswith("-"):
            raise ValueError("Bot 名称无效")
    return data
