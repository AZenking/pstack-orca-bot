"""Coordinator CLI. Reads Orca, persists local intentions, never sends or launches."""

import argparse
from contextlib import closing
import hashlib
import json
import sqlite3
import subprocess
import time
import uuid

import checkpoint as cp
from checkpoint import require
import harness_check as hc
import lifecycle as lc
import scheduler as sch
from settings import settings

FIELDS = "kind unit task revision deps resource authorization digest count implementerModel job worktree".split()


def planned(nodes):
    sch.validate(nodes)
    return {k: planned_one(n) for k, n in nodes.items()}


def gate(s, n, read):
    gates = read("orchestration", "gate-list", "--run", s["run"], "--full", "--task", n["task"])
    require(
        gates["runId"] == s["run"]
        and gates["count"] == len(gates["gates"])
        and all(g["status"] == "resolved" for g in gates["gates"]),
        "审批未解决",
    )


def evidence_hash(n, d):
    # Persist a comparison value only. Never copy raw build output into the journal.
    keys = {
        "review": ["reviews"],
        "jenkins": ["requestRef", "jenkinsBuild", "identityEvidence", "jenkinsOutput"],
        "worker": ["resultDigest"],
        "qa": [],
    }[n["kind"]]
    proof = {key: d[key] for key in keys}
    if "reviews" in proof:
        proof["reviews"] = sorted(proof["reviews"], key=lambda r: r["dispatchId"])
    return hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()


def verify(s, n, d, item, read):
    kind = n["kind"]
    require(lc.text(d.get("evidence")), "需要原始证据引用")
    if kind == "worker":
        native = lc.run_state(dict(runId=s["run"], taskId=n["task"], dispatchChain=n["chain"]), read)
        require(
            not native["pendingGate"]
            and native["execution"] == "completed"
            and d.get("verified") is True
            and lc.text(d.get("resultDigest")),
            "核对实际结果及原生终态",
        )
        if n.get("worktree"):
            require(
                hc.snapshot_matches(hc.workspace_snapshot(n["worktree"]), d["resultDigest"]),
                "候选已变更",
            )
        return dict(action="advance")
    data = dict(
        originItem=s["item"],
        itemVersion=item["version"],
        revision=n["revision"],
        expectedDigest=n["digest"],
        requiredChecks=[kind],
        reworkCount=s["rounds"],
        noRun=True,
        waitReason=d.get("waitReason"),
        repairAuthorized=bool(s["repairRef"]),
        approvalRef=s["repairRef"],
    )
    if n.get("worktree"):
        data["worktree"] = n["worktree"]
    if kind == "qa":
        data["qaRequestId"] = n["receipt"]
        data["expectedSupersedes"] = n.get("supersedes")
    if kind == "review":
        require(len({r["taskId"] for r in d["reviews"]}) == n["count"], "需要独立审查任务")
        for report in d["reviews"]:
            require(
                lc.text(report["taskId"])
                and not report["taskId"].startswith("-")
                and report["taskId"] not in s["usedTasks"],
                "无效审查子任务",
            )
            native = lc.run_state(
                dict(
                    runId=s["run"],
                    taskId=report["taskId"],
                    dispatchChain=[report["dispatchId"]],
                    parentTask=n["task"],
                ),
                read,
            )
            require(native["execution"] == "completed" and not native["pendingGate"], "审查执行尚未确认")
        data.update(
            requiredReviewers=n["count"], implementerModel=n["implementerModel"], reviews=d["reviews"]
        )
        require(
            sorted(r["dispatchId"] for r in d["reviews"]) == sorted(n["reviewIds"]), "审查执行记录不符"
        )
    if kind == "jenkins":
        require(d["requestRef"] == n["receipt"] and lc.text(d["identityEvidence"]), "构建请求无归属")
        data.update(
            jenkinsJob=n["job"],
            targetSha=n["digest"],
            jenkinsBuild=d["jenkinsBuild"],
            jenkinsOutput=d["jenkinsOutput"],
        )
    return lc.recover(data, hc.run_postflight, hc.browserqa_contract, read)


def revise(s, d):
    require(
        all(n["state"] in ("passed", "rework", "planned") for n in s["nodes"].values()),
        "仍有未决意图、执行者或未解决阻塞",
    )
    failed = {n["unit"] for n in s["nodes"].values() if n["state"] == "rework"}
    require(failed and s["repairRef"] and s["rounds"] < 2, "无已确认返工或达到上限")
    units = {n["unit"] for n in s["nodes"].values()}
    require(set(d["before"]) == set(d["after"]) == units, "缺失端或仓库")
    affected = set(sch.impact(d["before"], d["after"])) | failed
    # Full retesting does not authorize a second implementation on an unaffected unit.
    reset = {
        k
        for k, n in s["nodes"].items()
        if n["unit"] in affected
        and (n["kind"] != "worker" or n["unit"] in failed or n["state"] != "passed")
    }
    for name, n in s["nodes"].items():
        if n["kind"] == "qa" and n["state"] == "passed":
            require(d["before"][n["unit"]]["digest"] == n["digest"], "原始候选不匹配")
    while True:
        more = {k for k, n in s["nodes"].items() if set(n["deps"]) & reset}
        if more <= reset:
            break
        reset.update(more)
    require(set(d["tasks"]) == reset, "需重建阶段 " + str(sorted(reset)))
    for name in reset:
        old = s["nodes"][name]
        task = d["tasks"][name]
        require(task not in s["usedTasks"], "需新 Task")
        s["usedTasks"].append(task)
        new = dict(old, task=task, revision=d["revision"], digest=d["after"][old["unit"]]["digest"])
        require(lc.text(new["revision"]) and new["revision"] not in s["revisions"], "版次已使用")
        node = planned_one(new)
        if old["kind"] == "qa":
            node["supersedes"] = old.get("receipt") or old.get("supersedes")
        s["nodes"][name] = node
    sch.validate(s["nodes"])
    s["revisions"].append(d["revision"])
    s["rounds"] += 1


def planned_one(n):
    return dict({f: n[f] for f in FIELDS if f in n}, state="planned", chain=[])


def execute(op, d, home=cp.HOME, read=lc.read_orca):
    if op == "intake":
        require(
            lc.text(d["source"]) and lc.text(d["coordinator"]) and not (home / "paused").exists(),
            "来源或协调者缺失或全局暂停",
        )
        return cp.intake(d["source"], d["coordinator"], home)
    if op == "lookup":
        return dict(item=cp.lookup(d["source"], home))
    if op == "impact":
        return dict(retest=sch.impact(d["before"], d["after"]))
    item = d["item"]
    require(type(item) is int and item > 0, "无效事项")
    if op == "init":
        require(not (home / "paused").exists(), "已暂停登记")
        require(
            all(lc.text(d[k]) for k in ("source", "coordinator", "run"))
            and not d["run"].startswith("-"),
            "缺少来源或执行身份",
        )
        require(type(d["capacity"]) is int and d["capacity"] > 0, "并行上限无效")
        nodes = planned(d["nodes"])
        if home == cp.HOME:
            config = settings()
            require(d["capacity"] <= config["capacity"], "超过本机并发上限")
            for node in nodes.values():
                if node["kind"] in ("qa","jenkins"):
                    require(config[node["kind"]+"Bot"],"请先配置对应的可选 Bot")
        s = dict(
            item=item,
            source=d["source"],
            coordinator=d["coordinator"],
            run=d["run"],
            nodes=nodes,
            capacity=d["capacity"],
            mode="observe",
            rounds=0,
            repairRef=d.get("repairRef") if lc.text(d.get("repairRef")) else None,
            usedTasks=[n["task"] for n in nodes.values()],
            revisions=sorted({n["revision"] for n in nodes.values()}),
        )
        require(sch.native_item(s, read)["status"] in ("in_progress", "in-progress"), "只登记新启动任务")
        return cp.save(s, 0, op, home=home)
    with closing(cp.connect(home, True)) as db:
        s = cp.latest(db, item)
    require(s, "未登记")
    if op == "status":
        return s
    if op == "next":
        return dict(version=s["version"], mode=s["mode"], **sch.eligible(s, read))
    require(s["coordinator"] == d["coordinator"] and s["version"] == d["version"], "协调者或版本不符")
    row = sch.native_item(s, read)
    receipt = None
    if op in ("claim", "retry", "revise", "finish") or (op == "mode" and d["mode"] == "active"):
        require(not (home / "paused").exists(), "全局暂停")
        require(not (home / "disabled" / op).exists(), "已关闭该操作")
    if op == "finish":
        require(
            s["mode"] == "active"
            and row["status"].replace("-", "_") == "in_progress"
            and all(n["state"] == "passed" for n in s["nodes"].values()),
            "阶段未全部通过",
        )
        for name, node in s["nodes"].items():
            gate(s, node, read)
            check = d["checks"][name]
            require(check["evidence"] == node["evidence"], "证据引用不符")
            require(node["proof"] == evidence_hash(node, check), "核验证据已变化")
            if node["kind"] == "worker":
                require(check["resultDigest"] == node["resultDigest"], "结果摘要不符")
            result = verify(s, node, check, row, read)
            require(result["action"] == "advance", "证据复核失败 " + name)
            if node["kind"] == "qa":
                require(node["deliveryId"] == result["deliveryId"], "QA 实际交付消息已变化")
        require(
            sch.native_item(s, read)["version"] == row["version"] and lc.text(d["acceptance"]),
            "Item 漂移或缺少整体验收",
        )
        s.update(mode="finished", acceptance=d["acceptance"])
    elif op == "mode":
        require(s["mode"] != "finished", "本轮已交付")
        require(d["mode"] in ("observe", "active", "paused") and lc.text(d["reason"]), "需要切换依据")
        s.update(mode=d["mode"], reason=d["reason"])
    elif op == "revise":
        require(s["mode"] == "active" and row["status"].replace("-", "_") == "in_progress", "未启用")
        revise(s, d)
    else:
        n = s["nodes"][d["phase"]]
        if op == "receipt":
            require(
                n["state"] == "intent" and n["intent"] == d["intent"] and lc.text(d["receipt"]),
                "回执不匹配",
            )
            receipt = d["receipt"]
            if n["kind"] == "review":
                ids = d["reviewIds"]
                require(
                    isinstance(ids, list)
                    and len(set(ids)) == len(ids) == n["count"]
                    and all(map(lc.text, ids)),
                    "审查派发数不符",
                )
                n["reviewIds"] = ids
            if n["kind"] == "qa":
                require(d.get("supersedes") == n.get("supersedes"), "只能替代本端上次请求")
            if n["kind"] == "worker":
                n["chain"].append(receipt)
            n.update(state="running", receipt=receipt, since=int(time.time()))
        else:
            require(
                s["mode"] == "active"
                and row["status"].replace("-", "_")
                in (("in_progress", "waiting") if op == "verify" else ("in_progress",)),
                "未启用或事项被阻塞",
            )
            gate(s, n, read)
            if op in ("claim", "retry"):
                require(not (home / "disabled" / n["kind"]).exists(), "该类阶段已暂停")
            if op == "claim":
                result = sch.eligible(s, read)
                require(
                    d["phase"] in result["ready"]
                    and result["itemVersion"] == d["itemVersion"]
                    and row["version"] == d["itemVersion"],
                    "未就绪或 Item 已变化",
                )
                require(
                    d["authorization"] == n["authorization"] and d.get("preflight") is True,
                    "核对原授权和派前检查",
                )
                # Bind the actual candidate only after all prerequisites are settled.
                if n["kind"] != "worker":
                    require(lc.text(d["candidate"]), "需绑定候选")
                    for key in n["deps"]:
                        prior = s["nodes"][key]
                        if prior["unit"] == n["unit"]:
                            require(
                                d["candidate"] == prior.get("resultDigest", prior["digest"]),
                                "上游候选不符",
                            )
                    if not any(s["nodes"][k]["unit"] == n["unit"] for k in n["deps"]):
                        require(n["digest"] == d["candidate"], "候选与计划不符")
                    if n["kind"] == "jenkins":
                        require(n["digest"] == d["candidate"], "授权构建目标不一致")
                    n["digest"] = d["candidate"]
                    if n["kind"] == "jenkins":
                        require(n["digest"] == d["targetSha"], "目标不符")
                    if n["kind"] == "review":
                        require(n["implementerModel"] == d["implementerModel"], "实施模型与检查点不符")
                    sch.validate(s["nodes"])
                if n.get("worktree"):
                    require(
                        hc.snapshot_matches(hc.workspace_snapshot(n["worktree"]), n["digest"]),
                        "候选漂移",
                    )
                n.update(state="intent", intent=uuid.uuid4().hex, since=int(time.time()))
            elif op == "retry":
                require(
                    n["kind"] == "worker"
                    and n["state"] == "running"
                    and d["retryOf"] == n["receipt"]
                    and lc.text(d["terminationEvidence"])
                    and d.get("preflight") is True
                    and d["authorization"] == n["authorization"],
                    "重试依据不足",
                )
                page = read("orchestration", "worker-list", "--run", s["run"], "--full")
                rows = [w for w in page["workers"] if w["taskId"] == n["task"]]
                require(
                    not page["page"]["hasMore"]
                    and page["scope"]["run"] == s["run"]
                    and {w["dispatchId"] for w in rows} == set(n["chain"])
                    and all(
                        w["terminalState"] == "released"
                        and w["dispatchStatus"] in ("failed", "stopped", "canceled")
                        and w["workerState"] in ("failed", "stopped", "canceled")
                        for w in rows
                    ),
                    "旧执行者未确认终止",
                )
                n.update(
                    state="intent",
                    intent=uuid.uuid4().hex,
                    retryOf=n["receipt"],
                    terminationEvidence=d["terminationEvidence"],
                    since=int(time.time()),
                )
            elif op == "verify":
                require(n["state"] == "running", "无待验执行")
                result = verify(s, n, d, row, read)
                if result["action"] not in ("advance", "rework"):
                    return result
                n.update(
                    state="passed" if result["action"] == "advance" else "rework",
                    evidence=d["evidence"],
                    proof=evidence_hash(n, d),
                )
                if n["kind"] == "qa":
                    n["deliveryId"] = result["deliveryId"]
                if n["kind"] == "worker":
                    n["resultDigest"] = d["resultDigest"]
            else:
                raise ValueError("未知操作")
            latest = sch.native_item(s, read)
            require(
                latest["version"] == row["version"] and latest["status"] == row["status"], "Item 已变化"
            )
    return cp.save(s, d["version"], op, receipt, home)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "op",
        choices="intake lookup init status next mode claim receipt retry verify impact revise finish".split(),
    )
    parser.add_argument("--input", default="-")
    args = parser.parse_args()
    try:
        out = execute(args.op, hc.read_payload(args.input))
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RuntimeError,
        sqlite3.Error,
        subprocess.TimeoutExpired,
    ) as exc:
        out = dict(action="reconcile", reason=str(exc))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    raise SystemExit(int("action" in out))
