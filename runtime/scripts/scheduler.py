"""Read native dependencies and gate eligibility. The coordinator owns external effects."""

import json
from checkpoint import require
from settings import settings
from lifecycle import text, read_orca

KINDS = ("worker", "review", "qa", "jenkins")
IMPACT = ("digest", "contract", "dependencies", "environment", "scenarios")


def validate(nodes):
    require(isinstance(nodes, dict) and nodes, "缺少阶段")
    tasks = set()
    for name, n in nodes.items():
        require(
            text(name)
            and n["kind"] in KINDS
            and all(
                text(n[k]) for k in ("unit", "revision", "task", "resource", "authorization", "digest")
            ),
            "阶段字段不完整",
        )
        require(n["task"] not in tasks and not n["task"].startswith("-"), "Task 重复或无效")
        tasks.add(n["task"])
        require(isinstance(n["deps"], list) and len(set(n["deps"])) == len(n["deps"]), "依赖格式无效")
        if n["kind"] == "review":
            require(
                type(n["count"]) is int and n["count"] > 0 and text(n["implementerModel"]),
                "审查人数或模型缺失",
            )
        if n["kind"] == "jenkins":
            import re

            require(
                text(n["job"]) and re.fullmatch("[a-fA-F0-9]{40}", n["digest"]),
                "需要明确 Job 与目标 SHA",
            )
    todo = set(nodes)
    while todo:
        ready = {k for k in todo if set(nodes[k]["deps"]) <= nodes.keys() - todo}
        require(ready, "缺失依赖或循环依赖")
        todo -= ready


def impact(previous, current):
    """Inputs are per-unit fingerprints, never a caller-supplied list of reusable passes."""
    units = set(previous) | set(current)
    if (
        not units
        or previous.keys() != current.keys()
        or any(
            not all(text(row.get(k)) for k in IMPACT) for row in [*previous.values(), *current.values()]
        )
    ):
        return sorted(units)
    if any(previous[u][k] != current[u][k] for u in units for k in ("contract", "dependencies")):
        return sorted(units)
    return sorted(
        u
        for u in units
        if any(previous[u][k] != current[u][k] for k in IMPACT)
        or current[u].get("receiptValid") is not True
    )


def native_item(s, read=read_orca):
    row = read("bot", "item", "show", str(s["item"]))["item"]
    require(
        row["number"] == s["item"]
        and row["owner"]["name"].lower() == settings()["botName"].lower()
        and row["chat"]["id"] == s["coordinator"],
        "原协调者或 Item 不匹配",
    )
    return row


def eligible(s, read=read_orca):
    item = native_item(s, read)
    status = item["status"].replace("-", "_")
    result = dict(itemVersion=item["version"], ready=[], status=status, blocked={})
    if status != "in_progress" or s["mode"] == "paused":
        return result
    run = s["run"]

    def query(cmd, *args):
        r = read("orchestration", cmd, "--run", run, "--full", *args)
        require(r["runId"] == run, "Run 不一致")
        return r

    rows = query("task-list", "--ready")
    gates = query("gate-list")
    require(
        rows["count"] == len(rows["tasks"]) and gates["count"] == len(gates["gates"]), "原生记录不完整"
    )
    tasks = {r["id"]: r for r in rows["tasks"] if r["run_id"] == run}
    active = [n for n in s["nodes"].values() if n["state"] in ("intent", "running")]
    occupied = {n["resource"] for n in active}
    for name, n in s["nodes"].items():
        if n["state"] != "planned":
            continue
        t = tasks.get(n["task"])
        deps = [s["nodes"][k] for k in n["deps"]]
        if not t or set(json.loads(t["deps"]) if isinstance(t["deps"], str) else t["deps"]) != {
            d["task"] for d in deps
        }:
            why = "native"
        elif any(
            g.get("status") != "resolved" and g.get("task_id", g.get("taskId")) in (None, n["task"])
            for g in gates["gates"]
        ):
            why = "gate"
        elif any(d["state"] != "passed" for d in deps):
            why = "evidence"
        elif n["resource"] in occupied or len(active) + len(result["ready"]) >= s["capacity"]:
            why = "resource"
        else:
            result["ready"].append(name)
            occupied.add(n["resource"])
            continue
        result["blocked"][name] = why
    return result
