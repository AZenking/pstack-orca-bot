"""Read-only scheduled precheck. Acknowledge only after a coordinator notification."""

import argparse
from contextlib import closing
import json
import re
import subprocess
import time
import checkpoint as cp
import lifecycle as lc
import scheduler as sch


def alerts(home=cp.HOME, read=lc.read_orca, now=None):
    if (home / "paused").exists() or not (home / "journal.sqlite3").exists():
        return []
    now = int(time.time()) if now is None else now
    found = []
    with closing(cp.connect(home, True)) as db:
        states = [cp.latest(db, row[0]) for row in db.execute("SELECT item FROM origins")]
    for s in states:
        if s["mode"] != "active":
            continue
        reasons = []
        try:
            item = sch.native_item(s, read)
            status = item["status"].replace("-", "_")
            if status in ("done", "canceled", "needs_you", "planned"):
                continue
            if status not in ("in_progress", "waiting"):
                raise ValueError("未知状态")
            for name, n in s["nodes"].items():
                age = now - n.get("since", s["updated"])
                if n["state"] == "intent" and age >= 900:
                    reasons.append([name, "派发回执未确认"])
                if n["state"] == "running" and age >= 900:
                    if n["kind"] == "worker":
                        native = lc.run_state(
                            dict(runId=s["run"], taskId=n["task"], dispatchChain=n["chain"]), read
                        )
                        if not native["pendingGate"] and native["execution"] != "active":
                            reasons.append([name, "核对执行终态"])
                    elif age >= 3600:
                        reasons.append([name, "核对外部回执"])
                if n["state"] == "rework" and now - s["updated"] >= 900:
                    reasons.append([name, "核对返工意图"])
            if status == "in_progress" and now - s["updated"] >= 900:
                if all(n["state"] == "passed" for n in s["nodes"].values()):
                    reasons.append(["finish", "等待整体验收"])
                elif sch.eligible(s, read)["ready"]:
                    reasons.append(["ready", "有待接续阶段"])
        except (OSError, KeyError, ValueError, TypeError, RuntimeError, subprocess.TimeoutExpired):
            reasons.append(["read", "原生状态无法核实"])
        if reasons:
            key = f"{s['item']}-{s['version']}"
            if not any((home / folder / key).exists() for folder in ("notified", "notifying")):
                found.append(dict(key=key, item=s["item"], chat=s["coordinator"], reasons=reasons))
    return found


def reserve_notice(key, home=cp.HOME, read=lc.read_orca, now=None):
    rows = [row for row in alerts(home, read, now) if row["key"] == key]
    cp.require(len(rows) == 1, "告警已变化或已领取")
    directory = home / "notifying"
    directory.mkdir(mode=0o700, exist_ok=True)
    with (directory / key).open("x") as f:
        f.write(str(int(time.time())))
    return rows[0]


def acknowledge(key, home=cp.HOME):

    cp.require(re.fullmatch(r"[1-9][0-9]*-[1-9][0-9]*", key), "告警编号错误")
    directory = home / "notified"
    directory.mkdir(mode=0o700, exist_ok=True)
    with (directory / key).open("x") as f:
        f.write(str(int(time.time())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ack")
    group.add_argument("--reserve")
    args = parser.parse_args()
    if args.reserve:
        print(json.dumps(reserve_notice(args.reserve), ensure_ascii=False))
    elif args.ack:
        acknowledge(args.ack)
    else:
        rows = alerts()
        print(json.dumps(rows, ensure_ascii=False))
        raise SystemExit(0 if rows else 1)
