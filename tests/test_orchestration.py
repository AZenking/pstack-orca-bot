"""Sanitized native response shapes and failure injection. Never dispatch real work."""

import sys
from pathlib import Path
import tempfile
import unittest
import sqlite3
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime" / "scripts"))
import lifecycle as lc
import orchestrator as oc
import scheduler
import watchdog
import test_lifecycle as fixtures
from test_harness_check import jenkins_payload


def node(kind="worker", task="task", unit="PC", **kw):
    return dict(
        kind=kind,
        task=task,
        unit=unit,
        revision="3",
        deps=[],
        resource=unit,
        authorization="request1",
        digest="mock#174",
        **kw,
    )


def fingerprint(digest="mock#174"):
    return dict(
        digest=digest,
        contract="v1",
        dependencies="v1",
        environment="staging",
        scenarios="A",
        receiptValid=True,
    )


class Native(fixtures.Orca):
    status = "in_progress"

    def __init__(self):
        super().__init__()
        self.status = "in_progress"
        self.ready = ["task", "app"]
        self.deps = {}

    def __call__(self, *args):
        if args[1] == "task-list" and "--ready" in args:
            return dict(
                count=len(self.ready),
                runId="run",
                tasks=[dict(id=k, run_id="run", deps=self.deps.get(k, "[]")) for k in self.ready],
            )
        response = super().__call__(*args)
        if "item" in response:
            response["item"].update(chat=dict(id="chat"), owner=dict(name="pstack"))
        return response


class Scenarios(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.read = Native()
        self.v = 0

    def call(self, op, **kw):
        args = dict(item=265, coordinator="chat", version=self.v)
        args.update(kw)
        out = oc.execute(op, args, self.home, self.read)
        self.v = out.get("version", self.v)
        return out

    def start(self, **nodes):
        self.call("init", source="test:1", capacity=2, run="run", nodes=nodes, repairRef="request1")
        self.assertEqual(self.call("next")["mode"], "observe")
        self.call("mode", mode="active", reason="trial")

    def claim(self, phase="pc", **kw):
        return self.call(
            "claim",
            phase=phase,
            itemVersion=7,
            authorization="request1",
            preflight=True,
            candidate="mock#174",
            **kw,
        )["nodes"][phase]["intent"]

    def launch(self, receipt="d1", phase="pc", **kw):
        return self.call("receipt", phase=phase, intent=self.claim(phase), receipt=receipt, **kw)

    def test_live_status_spelling(self):
        for value, expected in [
            ("needs_you", "needs_you"),
            ("in_progress", "advance"),
            ("unknown", "reconcile"),
            ("canceled", "stop"),
        ]:
            self.assertEqual(
                fixtures.decide(fixtures.payload(), fixtures.native(value))["action"], expected
            )

    def test_panel(self):
        data = fixtures.payload(
            requiredChecks=["qa", "review"], requiredReviewers=2, implementerModel="gpt-6"
        )
        r = dict(
            originItem=265,
            revision="3",
            candidateDigest="mock#174",
            reviewerModel="qwen4",
            verdict="Pass",
            dispatchId="a",
            reviewerId="u",
            evidence="a.md",
        )
        other = dict(r, dispatchId="b", reviewerId="v", evidence="b.md")
        for panel in [
            [r],
            [r, r],
            [r, dict(other, revision="2")],
            [r, dict(other, verdict="Fail")],
            [r, dict(other, reviewerId="u")],
            [r, dict(other, reviewerModel="gpt-5")],
        ]:
            self.assertFalse(fixtures.decide(dict(data, reviews=panel))["canAdvance"])
        self.assertTrue(fixtures.decide(dict(data, reviews=[r, other]))["canAdvance"])

    def test_origin_and_interrupt(self):
        self.start(pc=node())
        self.assertEqual(self.call("lookup", source="test:1")["item"], 265)
        intent = self.claim()
        self.assertEqual(self.call("next")["ready"], [])
        with self.assertRaises(ValueError):
            self.claim()
        with self.assertRaises(ValueError):
            self.call("receipt", phase="pc", intent="other", receipt="x")
        self.assertEqual(self.call("status")["nodes"]["pc"]["intent"], intent)

    def test_race(self):
        self.start(pc=node())

        def concurrent(_):
            try:
                oc.execute(
                    "claim",
                    dict(
                        item=265,
                        coordinator="chat",
                        version=2,
                        phase="pc",
                        itemVersion=7,
                        authorization="request1",
                        preflight=True,
                    ),
                    self.home,
                    self.read,
                )
                return 1
            except (ValueError, sqlite3.IntegrityError):
                return 0

        with ThreadPoolExecutor(6) as pool:
            self.assertEqual(sum(pool.map(concurrent, range(6))), 1)

    def test_deps(self):
        self.start(pc=node(), app=dict(node(task="app", unit="APP"), deps=["pc"]))
        self.read.deps["app"] = '["task"]'
        self.assertEqual(self.call("next")["ready"], ["pc"])
        self.read.gates = [dict(status="pending")]
        self.assertEqual(self.call("next")["ready"], [])
        self.read.gates = []
        self.launch()
        self.read.workers = [
            dict(
                runId="run",
                taskId="task",
                dispatchId="d1",
                terminalState="released",
                workerState="succeeded",
                dispatchStatus="completed",
            )
        ]
        self.call("verify", phase="pc", evidence="test", verified=True, resultDigest="a")
        self.assertEqual(self.call("next")["ready"], ["app"])

    def test_native_retry(self):
        self.start(pc=node())
        self.launch()
        old = dict(
            runId="run",
            taskId="task",
            dispatchId="d1",
            terminalState="active",
            dispatchStatus="failed",
            workerState="failed",
        )
        self.read.workers = [old]
        args = dict(
            phase="pc",
            preflight=True,
            retryOf="d1",
            authorization="request1",
            terminationEvidence="stop",
        )
        with self.assertRaises(ValueError):
            self.call("retry", **args)
        old["terminalState"] = "released"
        x = self.call("retry", **args)
        self.call("receipt", phase="pc", receipt="d2", intent=x["nodes"]["pc"]["intent"])
        self.read.workers.append(
            dict(old, dispatchId="d2", dispatchStatus="completed", workerState="succeeded")
        )
        self.assertEqual(
            lc.run_state(dict(runId="run", taskId="task"), self.read)["execution"], "unknown"
        )
        self.assertEqual(
            self.call("verify", phase="pc", evidence="test", verified=True, resultDigest="a")["nodes"][
                "pc"
            ]["state"],
            "passed",
        )

    def test_qa_and_finish(self):
        self.start(pc=node("qa"))
        self.launch("msg_10")
        self.read.inboxes = [self.read.inbox(None)]
        self.assertEqual(self.call("verify", phase="pc", evidence="qa")["action"], "wait")
        self.call("verify", phase="pc", evidence="qa")
        args = dict(checks=dict(pc=dict(evidence="qa")), acceptance="summary")
        self.read.inboxes = [self.read.inbox(replaced=True)]
        with self.assertRaises(ValueError):
            self.call("finish", **args)
        self.assertEqual(self.call("finish", **args)["mode"], "finished")

    def test_rework(self):
        self.start(pc=node("qa"))
        self.launch("msg_10")
        self.read.inboxes = [self.read.inbox("Fail")] * 2
        self.call("verify", phase="pc", evidence="qa")
        result = self.call(
            "revise",
            before=dict(PC=fingerprint()),
            after=dict(PC=fingerprint()),
            tasks=dict(pc="app"),
            revision="4",
        )
        self.assertEqual(result["rounds"], 1)
        self.assertEqual(result["nodes"]["pc"]["supersedes"], "msg_10")
        with self.assertRaises(ValueError):
            self.launch("msg_11", supersedes="msg_wrong")

    def test_impact(self):
        old = dict(PC=fingerprint(), APP=fingerprint())
        for field, expected in [
            ("digest", ["APP"]),
            ("contract", ["APP", "PC"]),
            ("environment", ["APP"]),
            ("dependencies", ["APP", "PC"]),
        ]:
            new = dict(old, APP=dict(fingerprint(), **{field: "new"}))
            self.assertEqual(scheduler.impact(old, new), expected)
        self.assertEqual(scheduler.impact(old, dict(old, APP={})), ["APP", "PC"])

    def test_jenkins(self):
        self.start(pc=dict(node("jenkins", job="mock"), digest="a" * 40))
        with self.assertRaises(ValueError):
            self.claim(targetSha="a" * 40)
        x = self.call(
            "claim",
            phase="pc",
            preflight=True,
            candidate="a" * 40,
            targetSha="a" * 40,
            itemVersion=7,
            authorization="request1",
        )
        self.call("receipt", intent=x["nodes"]["pc"]["intent"], phase="pc", receipt="queue1")
        data = dict(
            jenkins_payload(),
            requestRef="queue1",
            identityEvidence="queue",
            evidence="report",
            phase="pc",
        )
        self.assertEqual(self.call("verify", **dict(data, jenkinsBuild=15))["action"], "reconcile")
        self.assertEqual(self.call("verify", **data)["nodes"]["pc"]["state"], "passed")

    def test_watchdog(self):
        self.assertEqual(watchdog.alerts(self.home, self.read), [])
        self.start(pc=node())
        self.claim()

        def scan():
            return watchdog.alerts(self.home, self.read, now=10**10)

        key = scan()[0]["key"]
        watchdog.acknowledge(key, self.home)
        self.assertEqual(scan(), [])
        self.call("mode", mode="paused", reason="rollback")
        self.assertEqual(scan(), [])

    def test_conflicts_and_owner(self):
        self.start(pc=node(), app=node(task="app"))
        self.assertEqual(self.call("next")["ready"], ["pc"])
        with self.assertRaises(ValueError):
            self.call("mode", coordinator="other", mode="active", reason="takeover")
        self.read.status = "needs_you"
        with self.assertRaises(ValueError):
            self.claim()

    def test_final_drift(self):
        from unittest.mock import patch

        self.start(pc=node(worktree="/example"))
        snapshot = dict(candidateDigest="mock#174", clean=False)
        with patch.object(oc.hc, "workspace_snapshot", return_value=snapshot):
            self.launch()
            self.read.workers = [
                dict(
                    runId="run",
                    taskId="task",
                    dispatchId="d1",
                    terminalState="released",
                    workerState="succeeded",
                    dispatchStatus="completed",
                )
            ]
            check = dict(verified=True, resultDigest="mock#174", evidence="report")
            self.call("verify", phase="pc", **check)
            snapshot["candidateDigest"] = "changed"
            with self.assertRaisesRegex(ValueError, "候选已变更"):
                self.call("finish", checks=dict(pc=check), acceptance="summary")

    def test_independent_units(self):
        self.start(pc=node(), app=node(task="app", unit="APP"))
        self.assertEqual(self.call("next")["ready"], ["pc", "app"])
        self.launch()
        self.assertEqual(self.call("next")["ready"], ["app"])
        (self.home / "paused").touch()
        with self.assertRaises(ValueError):
            self.claim("app")

    def test_retest_only_failed_side(self):
        old = dict(PC=fingerprint(), APP=fingerprint())

        def flow():
            return dict(
                nodes=dict(
                    pc=dict(node("qa"), state="passed", receipt="pc-id"),
                    app=dict(node("qa", "app", "APP"), state="rework", receipt="app-id"),
                ),
                repairRef="owner",
                rounds=0,
                usedTasks=["task", "app"],
                revisions=["3"],
            )

        s = flow()
        d = dict(before=old, after=old, tasks=dict(app="new"), revision="4")
        oc.revise(s, d)
        self.assertEqual(s["nodes"]["pc"]["state"], "passed")
        self.assertEqual(s["nodes"]["app"]["supersedes"], "app-id")
        d.update(after=dict(old, APP=dict(fingerprint(), contract="changed")))
        with self.assertRaises(ValueError):
            oc.revise(flow(), d)
        d["tasks"]["pc"] = "new-pc"
        s = flow()
        oc.revise(s, d)
        self.assertEqual(s["nodes"]["pc"]["supersedes"], "pc-id")

    def test_invalid_authority(self):
        self.start(pc=node("jenkins", job="mock") | {"digest": "a" * 40})
        with self.assertRaises(ValueError):
            self.call(
                "claim",
                phase="pc",
                itemVersion=7,
                preflight=True,
                authorization="other",
                candidate="a" * 40,
                targetSha="a" * 40,
            )

    def test_paused_claim_keeps_late_receipt(self):
        self.start(pc=node())
        intent = self.claim()
        self.call("mode", mode="paused", reason="stop")
        self.call("receipt", phase="pc", intent=intent, receipt="d1")
        self.assertEqual(self.call("next")["ready"], [])

    def test_no_synthetic_sample_credit(self):
        import trial

        self.assertEqual(trial.summarize([], {})["remaining"], 30)
        r = dict.fromkeys(trial.COUNTS, 0)
        r.update(
            group="trial",
            item=7,
            baselineItem=2,
            cohort="fix",
            evidence="e",
            elapsedMinutes="10",
            mainTokens="",
        )
        with self.assertRaises(ValueError):
            trial.summarize([r], {})
        out = trial.summarize(
            [r, dict(r, group="baseline", item=2, elapsedMinutes="20")], {7: "finished"}
        )
        self.assertEqual(out["metrics"]["elapsedMinutes"]["reduction"], 0.5)
        self.assertIsNone(out["recoveryRate"])
        self.assertIsNone(out["metrics"]["mainTokens"]["reduction"])

    def test_duplicate_before_item(self):
        def intake(_):
            return oc.execute("intake", dict(source="bot:msg", coordinator="chat"), self.home, self.read)

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(x["create"] for x in pool.map(intake, range(4))), 1)
        self.assertFalse(intake(None)["create"])

    def test_full_repair_review_qa_cycle(self):
        import json

        self.start(
            pc=node(),
            review=dict(node("review", "review", count=2, implementerModel="gpt-6"), deps=["pc"]),
            qa=dict(node("qa", "qa"), deps=["review"]),
        )
        native = self.read

        def read(*args):
            if args[1] == "task-list" and "--ready" not in args:
                rows = [
                    dict(run_id="run", id=w["taskId"], parent_id=review, status="completed")
                    for w in native.workers
                ]
                return dict(runId="run", count=len(rows), tasks=rows)
            return native(*args)

        self.read = read
        for rev, worker, review, qa, msg in [
            ("3", "task", "review", "qa", "msg_10"),
            ("4", "fix4", "review4", "qa4", "msg_11"),
        ]:
            native.deps = {review: [worker], qa: [review]}
            native.ready = [worker, review, qa]
            native.workers = [
                dict(
                    taskId=worker,
                    runId="run",
                    terminalState="released",
                    workerState="succeeded",
                    dispatchStatus="completed",
                    dispatchId="dev" + rev,
                )
            ]
            self.launch("dev" + rev)
            dev = dict(evidence="tests" + rev, resultDigest="mock#174", verified=True)
            self.call("verify", phase="pc", **dev)
            ids = ["alpha" + rev, "beta" + rev]
            native.workers.extend(dict(native.workers[0], taskId="task-" + i, dispatchId=i) for i in ids)
            self.call(
                "receipt",
                phase="review",
                intent=self.claim("review", implementerModel="gpt-6"),
                receipt="panel" + rev,
                reviewIds=ids,
            )
            panel = dict(
                evidence="summary" + rev,
                reviews=[
                    dict(
                        originItem=265,
                        revision=rev,
                        candidateDigest="mock#174",
                        reviewerModel="qwen4",
                        evidence=i + ".md",
                        reviewerId=i,
                        taskId="task-" + i,
                        dispatchId=i,
                        verdict="Pass",
                    )
                    for i in ids
                ],
            )
            native.workers[-1]["terminalState"] = "active"
            with self.assertRaisesRegex(ValueError, "审查执行"):
                self.call("verify", phase="review", **panel)
            native.workers[-1]["terminalState"] = "released"
            self.call("verify", phase="review", **panel)
            prior = None if rev == "3" else "msg_10"
            self.launch(msg, phase="qa", supersedes=prior)
            history = native.inbox("Fail")
            if rev == "4":
                fresh = native.inbox("Pass")
                for m in fresh:
                    m.update(created_at=m["created_at"] + 5)
                    prefix, body = m["body"].split(" ", 1)
                    payload = json.loads(body)
                    payload["revision"] = rev
                    if prefix == "QA_REQUEST":
                        m["id"] = msg
                        payload["supersedes"] = prior
                    else:
                        payload["requestId"] = msg
                        m.update(id="reply4", thread_id=msg, payload=dict(requestId=msg, botAnswer={}))
                    m["body"] = prefix + " " + json.dumps(payload)
                history += fresh
            native.inboxes = [history] * 4
            check = dict(evidence="audit" + rev)
            state = self.call("verify", phase="qa", **check)
            if rev == "3":
                self.assertEqual(state["nodes"]["qa"]["state"], "rework")
                self.call(
                    "revise",
                    before=dict(PC=fingerprint()),
                    after=dict(PC=fingerprint()),
                    revision="4",
                    tasks=dict(pc="fix4", review="review4", qa="qa4"),
                )
            else:
                self.assertEqual(state["nodes"]["qa"]["state"], "passed")
                out = self.call(
                    "finish", checks=dict(pc=dev, review=panel, qa=check), acceptance="original-case"
                )
                self.assertEqual((out["mode"], out["rounds"]), ("finished", 1))

    def test_resource_across_items(self):
        self.start(pc=node())
        self.claim()

        def other(*args):
            value = self.read(*args)
            if "item" in value:
                value["item"]["number"] = 266
            return value

        def run(op, version, **kw):
            return oc.execute(
                op, dict(item=266, coordinator="chat", version=version, **kw), self.home, other
            )

        run("init", 0, source="test:2", capacity=1, run="run", nodes=dict(app=node(task="app")))
        run("mode", 1, mode="active", reason="test")
        with self.assertRaisesRegex(ValueError, "占用"):
            run("claim", 2, phase="app", itemVersion=7, authorization="request1", preflight=True)

    def test_jenkins_cannot_swap_build_on_finish(self):
        self.start(pc=dict(node("jenkins", job="mock"), digest="a" * 40))
        state = self.call(
            "claim",
            phase="pc",
            preflight=True,
            candidate="a" * 40,
            targetSha="a" * 40,
            itemVersion=7,
            authorization="request1",
        )
        self.call("receipt", intent=state["nodes"]["pc"]["intent"], phase="pc", receipt="request")
        proof = dict(
            jenkins_payload(), requestRef="request", identityEvidence="identity", evidence="url"
        )
        self.call("verify", phase="pc", **proof)
        proof.update(jenkinsBuild=175, jenkinsOutput=proof["jenkinsOutput"].replace("#174", "#175"))
        with self.assertRaisesRegex(ValueError, "证据已变化"):
            self.call("finish", checks=dict(pc=proof), acceptance="summary")

    def test_alert_lost_send_is_not_repeated(self):
        self.start(pc=node())
        self.claim()
        key = watchdog.alerts(self.home, self.read, 10**10)[0]["key"]
        watchdog.reserve_notice(key, self.home, self.read, 10**10)
        self.assertFalse(watchdog.alerts(self.home, self.read, 10**10))
        with self.assertRaises(ValueError):
            watchdog.reserve_notice(key, self.home, self.read, 10**10)

    def test_delivery_message_change(self):
        self.start(pc=node("qa"))
        self.launch("msg_10")
        self.call("verify", phase="pc", evidence="qa")
        replacement = self.read.inbox()
        replacement[-1]["id"] = "other-reply"
        self.read.inboxes = [replacement] * 2
        with self.assertRaisesRegex(ValueError, "实际交付"):
            self.call("finish", checks=dict(pc=dict(evidence="qa")), acceptance="summary")
