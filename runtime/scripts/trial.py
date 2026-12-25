"""Summarize real enrolled tasks and paired trial observations. No automatic promotion."""

import argparse
from contextlib import closing
import csv
import json
from statistics import median
from checkpoint import HOME, connect, latest, require

COUNTS = [
    "interventions",
    "eligibleFailures",
    "recovered",
    "duplicateLaunch",
    "duplicateStage",
    "stalePass",
    "unauthorized",
]
METRICS = ["interventions", "elapsedMinutes", "mainTokens"]


def enrolled(home=HOME):
    if not (home / "journal.sqlite3").exists():
        return {}
    with closing(connect(home, True)) as db:
        return {i: latest(db, i)["mode"] for (i,) in db.execute("SELECT item FROM origins")}


def summarize(rows, states):
    samples = {}
    for row in rows:
        key = (row["group"], int(row["item"]))
        require(key[0] in ("baseline", "trial") and key not in samples, "分组无效或 Item 重复")
        require(row["cohort"].strip() and row["evidence"].strip(), "缺少分层或证据")
        if key[0] == "trial":
            require(key[1] in states, "未登记的新任务")
        for k in COUNTS:
            if row[k] == "" and (key[0] == "baseline" or k == "interventions"):
                continue
            row[k] = int(row[k])
            require(row[k] >= 0, "不能为负数")
        if key[0] == "trial":
            require(row["recovered"] <= row["eligibleFailures"], "恢复数超出分母")
        else:
            require(key[1] not in states, "试点任务不能充当历史基线")
        samples[key] = row
    trial = [r for (g, i), r in samples.items() if g == "trial"]
    paired = [
        r
        for r in trial
        if states[int(r["item"])] == "finished"
        and r["baselineItem"]
        and ("baseline", int(r["baselineItem"])) in samples
    ]
    old = [samples["baseline", int(r["baselineItem"])] for r in paired]
    require(len({int(r["item"]) for r in old}) == len(old), "基线重复配对")
    require(
        all(
            a["cohort"] == b["cohort"] and int(a["item"]) != int(b["item"]) for a, b in zip(paired, old)
        ),
        "样本不可比",
    )
    result = {}
    for key in METRICS:
        pairs = [
            (float(a[key]), float(b[key])) for a, b in zip(paired, old) if a[key] != "" and b[key] != ""
        ]
        require(all(0 <= v < float("inf") for pair in pairs for v in pair), "数值无效")
        denom = median(y for _, y in pairs) if pairs else 0
        result[key] = dict(
            n=len(pairs), reduction=1 - median(x for x, _ in pairs) / denom if denom else None
        )
    failures = sum(r["eligibleFailures"] for r in trial)
    return dict(
        enrolled=len(states),
        paired=len(paired),
        remaining=max(0, 30 - len(paired)),
        eligibleFailures=failures,
        recoveryRate=sum(r["recovered"] for r in trial) / failures if failures else None,
        incidents={k: sum(r[k] for r in trial) for k in COUNTS[3:]} if trial else None,
        observed=len(trial),
        metrics=result,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    from pathlib import Path

    parser.add_argument("--csv", type=Path, default=HOME / "trial.csv")
    a = parser.parse_args()
    with a.csv.open(newline="", encoding="utf-8-sig") as source:
        rows = list(csv.DictReader(source))
    states = enrolled()
    report = summarize(rows, states)
    report["byCohort"] = {
        name: summarize([r for r in rows if r["cohort"] == name], states)["metrics"]
        for name in sorted({r["cohort"] for r in rows})
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
