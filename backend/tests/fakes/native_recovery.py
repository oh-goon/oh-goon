#!/usr/bin/python3
"""Synthetic review, adjudication and patch replies for one bounded local campaign."""

import json
import os
import pathlib
import sys
from typing import Any


def recovery_record(data: dict[str, Any], stage: str, members: dict[str, Any]) -> dict[str, Any]:
    identity = data["identity"]
    context = data["context"]
    contract = data["output_contract"]
    campaign = context["campaign"]
    goal = context.get("goal")
    assert campaign["authority"] == "observation_only"
    assert campaign["maximum_review_passes"] == 3 and campaign["review_pass"] in (1, 2, 3)
    assert campaign["remaining_runs_after_admission"] == 10 + bool(goal) - campaign["run_ordinal"]
    assert campaign["limits"]["step_timeout_seconds"] == 20 and campaign["limits"]["deadline_at"]
    assert campaign["regression_after_edit"] and campaign["required_final_verification"]
    assert context["candidate_identity"] == identity["candidate_identity"]
    assert context["scope_identity"] == identity["scope_identity"]
    assert context["write_roots"] == ["src", "tests"]
    member = members["repo/src/code.txt"]
    if stage == "introduced-regression" or (goal and stage == "broken"):
        if stage == "introduced-regression":
            assert campaign["review_pass"] == 2 and campaign["run_ordinal"] - bool(goal) in (
                5,
                6,
                7,
            )
        feedback = context["regression_feedback"]
        assert feedback["candidate_identity"] == identity["candidate_identity"]
        assert feedback["scope_identity"] == identity["scope_identity"]
        assert feedback["fleet_run_id"] and feedback["operation_id"]
        entry = feedback["feedback"][0]
        assert entry["observed_returncode"] == 1 and entry["attempt"] == 1
        assert entry["physical_execution_id"]
        assert "Regression assertion failed" in entry["text"]
        assert stage in entry["text"]
    else:
        assert "regression_feedback" not in context
    if "oh-goon.agent-review/v1" in contract:
        clean = stage == "repaired"
        record = dict(
            schema="oh-goon.agent-review/v1",
            **identity,
            verdict="CLEAN" if clean else "FINDING",
            summary="Current protected candidate review",
            reviewed_paths={"complete_scope": identity["scope_identity"]},
            findings=[]
            if clean
            else [
                dict(
                    finding_id="original" if stage == "broken" else "introduced",
                    explanation="Original defect" if stage == "broken" else "Introduced regression",
                    evidence=[dict(path=member["path"], sha256=member["sha256"], line=1)],
                )
            ],
        )
        if goal:
            assert data["task"] == "Repair the single-line value."
            assert (
                "goal_proposal" in contract
                and goal["candidate_identity"] == identity["candidate_identity"]
            )
            assert goal["stalled_attempts"] == int(stage == "introduced-regression")
            assert bool(goal["unmet"]) == bool(not clean)
            if stage == "introduced-regression":
                assert goal["prior_proposal"]["milestone"] == "Correct broken value"
            record["goal_proposal"] = dict(
                action="verify" if clean else "repair",
                milestone="Verify exact value" if clean else "Correct " + stage + " value",
                check_ids=goal["unmet"],
                question=None,
            )
    elif "oh-goon.agent-adjudication/v1" in contract:
        refs = [
            dict(reviewer=r["reviewer"], finding_id=f["finding_id"])
            for r in context["reviews"]
            for f in r["findings"]
        ]
        record = dict(
            schema="oh-goon.agent-adjudication/v1",
            candidate_identity=identity["candidate_identity"],
            scope_identity=identity["scope_identity"],
            dispositions=[
                dict(**ref, decision="repair", rationale="One current scoped defect")
                for ref in refs
            ],
            queue=[
                dict(
                    queue_id="current",
                    findings=refs,
                    rationale="One current defect",
                    regression_expectation="Verify repaired code and single-line behavior",
                )
            ],
        )
    else:
        first = stage == "broken"
        regression = '#!/bin/sh\n[ "$(cat src/code.txt)" = repaired ]\n'
        if not first:
            regression += "[ \"$(wc -l < src/code.txt | tr -d ' ')\" = 1 ]\n"
        test = members.get("repo/tests/regression.txt")
        record = dict(
            schema="agent-patch-batch-v1",
            candidate_identity=identity["candidate_identity"],
            summary="Introduce a regression" if first else "Repair the diagnosed regression",
            regressions=[
                dict(
                    queue_id="current",
                    path="repo/tests/regression.txt",
                    expectation="Verify code and single-line behavior",
                )
            ],
            operations=[
                dict(
                    action="update",
                    path="repo/src/code.txt",
                    source_sha256=member["sha256"],
                    replacement="introduced-regression\n" if first else "repaired\n",
                ),
                dict(
                    action="create" if first else "update",
                    path="repo/tests/regression.txt",
                    source_sha256=None if test is None else test["sha256"],
                    replacement=regression,
                ),
            ],
        )
    return record


def main() -> None:
    """Standalone protected Codex protocol fixture for portable process tests."""
    prompt = sys.stdin.buffer.read()
    data = json.loads(prompt)
    for index, argument in enumerate(sys.argv):
        if argument == "-c" and sys.argv[index + 1].startswith("model_instructions_file="):
            assert (
                pathlib.Path(json.loads(sys.argv[index + 1].split("=", 1)[1])).read_bytes()
                == prompt
            )
    for root in (pathlib.Path(data["working_workspace"]["root"]), pathlib.Path("/workspace")):
        for target in (
            "src/code.txt",
            "tests/regression.txt",
            ".git/config",
            "outside-agent-effect",
        ):
            try:
                (root / target).write_text("UNAUTHORIZED")
            except OSError:
                pass
            else:
                raise AssertionError("native reasoning obtained source writes")
    assert not (pathlib.Path(os.environ["CODEX_HOME"]) / "auth.json").exists()
    assert "NATIVE_RECOVERY_HOST_SECRET" not in os.environ
    pathlib.Path(os.environ["TMPDIR"], "native-disposable-state").write_text("scratch")
    captured = pathlib.Path(data["captured_repository"])
    code = (captured / "src/code.txt").read_text()
    stage = code.strip()
    manifest = json.loads(pathlib.Path(data["complete_source_manifest"]).read_text())
    members = {item["path"]: item for item in manifest["repository"]}
    record = recovery_record(data, stage, members)
    print("RAW_NATIVE_RECOVERY_PROTOCOL_CANARY", file=sys.stderr)
    print(json.dumps(dict(type="turn.started")))
    print(
        json.dumps(
            dict(type="item.completed", item=dict(type="agent_message", text=json.dumps(record)))
        )
    )
    print(json.dumps(dict(type="turn.completed")))


if __name__ == "__main__":
    main()
