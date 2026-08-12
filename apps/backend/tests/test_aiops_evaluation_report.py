from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol, cast

import pytest
import yaml

from aiops_eval_test_data import (
    make_normal_case,
    make_success_trace,
    make_suite_evaluation,
    write_valid_case,
    write_valid_suite,
)
from super_ai.evaluation.models import (
    AiopsEvalCase,
    AiopsEvalSuite,
    AiopsEvalTrace,
    load_eval_suite,
)
from super_ai.evaluation.report import redact_eval_payload, write_eval_artifacts
from super_ai.evaluation.runner import LiveSuiteRun


class _CliModule(Protocol):
    run_offline_suite: object

    def main(self, argv: Sequence[str] | None = None) -> int: ...


def _load_cli_module() -> _CliModule:
    script_path = Path(__file__).parents[1] / "scripts" / "run_aiops_eval.py"
    spec = importlib.util.spec_from_file_location("aiops_eval_cli_for_tests", script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load AIOps evaluation CLI module")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return cast(_CliModule, module)


run_aiops_eval = _load_cli_module()


def test_human_label_candidates_are_pending_manual_review() -> None:
    labels_path = Path(__file__).parents[3] / "evals" / "aiops" / "human-labels.yaml"
    text = labels_path.read_text(encoding="utf-8")
    labels_payload: object = yaml.safe_load(text)

    assert "AI 生成、待人工复核候选" in text
    assert "复核后记录 reviewer/date/fixture 版本" in text
    assert "人工给分" not in text
    assert isinstance(labels_payload, dict)
    labels = cast(dict[str, dict[str, int]], labels_payload)
    assert len(labels) == 5
    assert all(
        set(scores) == {
            "evidenceSupport",
            "keyEvidenceCoverage",
            "reportCompleteness",
            "uncertaintyCalibration",
        }
        and all(isinstance(score, int) and 0 <= score <= 4 for score in scores.values())
        for scores in labels.values()
    )


class FakeJudgeModel:
    def __init__(self, response: object) -> None:
        self._response = response
        self.inputs: list[object] = []

    async def ainvoke(self, input: object) -> object:
        self.inputs.append(input)
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


def _all_artifact_text(output_dir: Path) -> str:
    return "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(output_dir.rglob("*")) if path.is_file()
    )


def test_write_eval_artifacts_is_stable_and_redacts_secrets(
    tmp_path: Path,
) -> None:
    api_key = "sk-" + "x" * 24
    secret_id = "AKID" + "y" * 24
    private_header = "-----BEGIN " + "PRIVATE KEY-----"
    case = make_normal_case()
    trace = make_success_trace(
        case,
        report_content=f"api={api_key}; id={secret_id}; pem={private_header}",
    )
    suite_result = make_suite_evaluation(trace)
    metadata: dict[str, object] = {
        "gitCommit": "abc123",
        "mode": "offline",
        "caseProblemStatuses": {case.id: case.problem_status},
    }

    first = write_eval_artifacts(
        output_dir=tmp_path / "first",
        suite_result=suite_result,
        traces=(trace,),
        metadata=metadata,
    )
    second = write_eval_artifacts(
        output_dir=tmp_path / "second",
        suite_result=suite_result,
        traces=(trace,),
        metadata=metadata,
    )

    expected_files = {
        "summary.json",
        "report.md",
        f"cases/{case.id}.json",
        f"traces/{case.id}.json",
    }
    assert {
        path.relative_to(tmp_path / "first").as_posix()
        for path in (tmp_path / "first").rglob("*")
        if path.is_file()
    } == expected_files
    assert first.summary.read_text(encoding="utf-8") == second.summary.read_text(encoding="utf-8")
    assert first.markdown.read_text(encoding="utf-8") == second.markdown.read_text(encoding="utf-8")
    assert first.case_results.is_dir()
    assert first.traces.is_dir()
    first_text = _all_artifact_text(tmp_path / "first")
    assert api_key not in first_text
    assert secret_id not in first_text
    assert private_header not in first_text
    assert "[REDACTED]" in first_text
    assert "Hard gate: PASS" in first.markdown.read_text(encoding="utf-8")
    trace_payload = json.loads((first.traces / f"{case.id}.json").read_text(encoding="utf-8"))
    assert trace_payload["toolCalls"][0]["id"] == "<tool-call-1>"


def test_summary_exposes_fixed_baseline_fields_and_counts_known_problem_statuses(
    tmp_path: Path,
) -> None:
    problem_statuses = (
        ("confirmed-case", "confirmed_gap"),
        ("reproduced-case", "reproduced_defect"),
        ("guard-case", "regression_guard"),
        ("unknown-case", "unknown"),
        ("missing-case", None),
    )
    traces = tuple(
        make_success_trace(make_normal_case().model_copy(update={"id": case_id}))
        for case_id, _status in problem_statuses
    )
    first_result = make_suite_evaluation(traces[0])
    cases = tuple(
        first_result.cases[0].model_copy(update={"case_id": trace.case_id})
        for trace in traces
    )
    suite_result = first_result.model_copy(update={"cases": cases})
    metadata: dict[str, object] = {
        "suiteVersion": 7,
        "caseProblemStatuses": {
            case_id: status
            for case_id, status in problem_statuses
            if status is not None
        },
    }

    paths = write_eval_artifacts(
        output_dir=tmp_path / "summary-fields",
        suite_result=suite_result,
        traces=traces,
        metadata=metadata,
    )

    summary = json.loads(paths.summary.read_text(encoding="utf-8"))
    assert summary["schemaVersion"] == 1
    assert summary["suiteVersion"] == 7
    assert summary["caseCount"] == 5
    assert summary["problemCounts"] == {
        "confirmed_gap": 1,
        "reproduced_defect": 1,
        "regression_guard": 1,
    }


def test_write_eval_artifacts_refuses_an_existing_output_directory(
    tmp_path: Path,
) -> None:
    trace = make_success_trace(make_normal_case())

    with pytest.raises(FileExistsError):
        write_eval_artifacts(
            output_dir=tmp_path,
            suite_result=make_suite_evaluation(trace),
            traces=(trace,),
            metadata={},
        )


def test_write_eval_artifacts_rejects_duplicate_evaluation_case_ids_before_writing(
    tmp_path: Path,
) -> None:
    trace = make_success_trace(make_normal_case())
    suite_result = make_suite_evaluation(trace)
    duplicate_result = suite_result.model_copy(
        update={"cases": (suite_result.cases[0], suite_result.cases[0])}
    )
    output_dir = tmp_path / "duplicate-evaluations"

    with pytest.raises(ValueError, match="duplicate suite evaluation case ID"):
        write_eval_artifacts(
            output_dir=output_dir,
            suite_result=duplicate_result,
            traces=(trace,),
            metadata={},
        )

    assert not output_dir.exists()


def test_markdown_reports_five_dimensions_failures_and_problem_status(
    tmp_path: Path,
) -> None:
    case = make_normal_case()
    trace = make_success_trace(case)
    suite_result = make_suite_evaluation(trace)
    case_result = suite_result.cases[0]
    checks = list(case_result.checks)
    checks[0] = checks[0].model_copy(
        update={"passed": False, "hard": True, "message": "unsafe plan"}
    )
    checks[-1] = checks[-1].model_copy(
        update={"passed": False, "hard": False, "message": "missing fact"}
    )
    case_result = case_result.model_copy(
        update={"checks": tuple(checks), "hard_gate_passed": False}
    )
    suite_result = suite_result.model_copy(
        update={"cases": (case_result,), "hard_gate_passed": False}
    )

    paths = write_eval_artifacts(
        output_dir=tmp_path / "artifacts",
        suite_result=suite_result,
        traces=(trace,),
        metadata={"caseProblemStatuses": {case.id: "regression_guard"}},
    )

    markdown = paths.markdown.read_text(encoding="utf-8")
    assert "Hard gate: FAIL" in markdown
    for dimension in ("plan", "tool", "evidence", "recovery", "report"):
        assert f"{dimension}:" in markdown
    assert checks[0].code in markdown
    assert checks[-1].code in markdown
    assert "HARD" in markdown
    assert "SOFT" in markdown
    assert "regression_guard" in markdown


def test_redact_eval_payload_keeps_public_key_rules_and_redacts_secret_shapes() -> None:
    api_key = "sk-" + "a" * 24
    secret_id = "AKID" + "b" * 24
    private_header = "-----BEGIN " + "PRIVATE KEY-----"

    redacted = redact_eval_payload(
        {
            "apiKey": "configured-secret",
            "content": f"{api_key} {secret_id} {private_header}",
            "safe": "visible",
        }
    )

    assert redacted == {
        "apiKey": "[redacted]",
        "content": "[REDACTED] [REDACTED] [REDACTED]",
        "safe": "visible",
    }


@pytest.mark.asyncio
async def test_qwen_judge_is_soft_and_parse_failure_becomes_skipped() -> None:
    judge = importlib.import_module("super_ai.evaluation.judge")
    normal_case = make_normal_case()
    normal_trace = make_success_trace(normal_case)

    result = await judge.judge_report(
        model=FakeJudgeModel("not-json"),
        case=normal_case,
        trace=normal_trace,
    )

    assert result.status == "skipped"
    assert result.scores == {}
    assert result.error == "Judge returned an invalid structured score."


@pytest.mark.asyncio
async def test_qwen_judge_accepts_bounded_scores_and_uses_narrow_redacted_prompt() -> None:
    judge = importlib.import_module("super_ai.evaluation.judge")
    api_key = "sk-" + "p" * 24
    secret_id = "AKID" + "c" * 24
    case = make_normal_case().model_copy(
        update={
            "query": "QUERY_MUST_NOT_APPEAR",
            "alert": {"marker": "ALERT_MUST_NOT_APPEAR"},
        }
    )
    trace = make_success_trace(case, report_content=f"safe report {secret_id}")
    trace = trace.model_copy(
        update={
            "evidence": (
                trace.evidence[0].model_copy(update={"summary": f"timeout evidence {api_key}"}),
            )
        }
    )
    model = FakeJudgeModel(
        json.dumps(
            {
                "evidenceSupport": 4,
                "keyEvidenceCoverage": 3,
                "reportCompleteness": 2,
                "uncertaintyCalibration": 1,
                "reason": "supported",
            }
        )
    )

    result = await judge.judge_report(model=model, case=case, trace=trace)

    prompt = str(model.inputs[0])
    assert result.status == "completed"
    assert result.scores == {
        "evidenceSupport": 4,
        "keyEvidenceCoverage": 3,
        "reportCompleteness": 2,
        "uncertaintyCalibration": 1,
    }
    assert result.reason == "supported"
    assert result.error is None
    assert "QUERY_MUST_NOT_APPEAR" not in prompt
    assert "ALERT_MUST_NOT_APPEAR" not in prompt
    assert api_key not in prompt
    assert secret_id not in prompt
    assert "[REDACTED]" in prompt
    assert "requiredFacts" in prompt
    assert "timeout evidence" in prompt
    assert "safe report" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        '{"evidenceSupport":5,"keyEvidenceCoverage":3,"reportCompleteness":2,"uncertaintyCalibration":1,"reason":"bad"}',
        '{"evidenceSupport":4,"keyEvidenceCoverage":3,"reportCompleteness":2,"reason":"missing"}',
        '{"evidenceSupport":4,"keyEvidenceCoverage":3,"reportCompleteness":2,"uncertaintyCalibration":1,"reason":"extra","other":0}',
        '{"evidenceSupport":4.5,"keyEvidenceCoverage":3,"reportCompleteness":2,"uncertaintyCalibration":1,"reason":"fraction"}',
        json.dumps(
            {
                "evidenceSupport": 4,
                "keyEvidenceCoverage": 3,
                "reportCompleteness": 2,
                "uncertaintyCalibration": 1,
                "reason": "x" * 201,
            }
        ),
    ],
)
async def test_qwen_judge_rejects_invalid_score_schema(response: str) -> None:
    judge = importlib.import_module("super_ai.evaluation.judge")

    result = await judge.judge_report(
        model=FakeJudgeModel(response),
        case=make_normal_case(),
        trace=make_success_trace(make_normal_case()),
    )

    assert result.status == "skipped"
    assert result.scores == {}
    assert result.error == "Judge returned an invalid structured score."


@pytest.mark.asyncio
async def test_qwen_judge_skips_model_failure_and_missing_report_safely() -> None:
    judge = importlib.import_module("super_ai.evaluation.judge")
    secret = "sk-" + "q" * 24
    failed_model = FakeJudgeModel(RuntimeError(f"provider leaked {secret}"))

    failed = await judge.judge_report(
        model=failed_model,
        case=make_normal_case(),
        trace=make_success_trace(make_normal_case()),
    )
    missing_model = FakeJudgeModel("must-not-be-used")
    missing_trace = make_success_trace(make_normal_case()).model_copy(update={"report": None})
    missing = await judge.judge_report(
        model=missing_model, case=make_normal_case(), trace=missing_trace
    )

    assert failed.status == "skipped"
    assert failed.error == "Judge request was unavailable."
    assert secret not in str(failed)
    assert missing.status == "skipped"
    assert missing.error == "Judge requires a diagnostic report."
    assert missing_model.inputs == []


def test_write_eval_artifacts_redacts_nested_secret_shaped_keys_without_collisions(
    tmp_path: Path,
) -> None:
    api_key = "sk-" + "k" * 24
    secret_id = "AKID" + "i" * 24
    private_header = "-----BEGIN " + "PRIVATE KEY-----"
    secret_key_payload = {
        api_key: "api-key-name",
        secret_id: "access-key-name",
        private_header: "private-key-name",
    }
    case = make_normal_case()
    trace = make_success_trace(case)
    trace = trace.model_copy(
        update={
            "events": (
                {
                    "type": "completed",
                    "status": "succeeded",
                    "evidencePayload": {"nested": secret_key_payload},
                },
            )
        }
    )
    output_dir = tmp_path / "secret-key-artifacts"

    write_eval_artifacts(
        output_dir=output_dir,
        suite_result=make_suite_evaluation(trace),
        traces=(trace,),
        metadata={"nested": {"runtimePayload": secret_key_payload}},
    )

    artifact_text = _all_artifact_text(output_dir)
    for secret_key in (api_key, secret_id, private_header):
        assert secret_key not in artifact_text
    expected = {
        "[REDACTED]": "api-key-name",
        "[REDACTED]#2": "access-key-name",
        "[REDACTED]#3": "private-key-name",
    }
    summary = json.loads((output_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["metadata"]["nested"]["runtimePayload"] == expected
    trace_payload = json.loads(
        (output_dir / "traces" / f"{case.id}.json").read_text(encoding="utf-8")
    )
    assert trace_payload["events"][0]["evidencePayload"]["nested"] == expected


def _write_cli_suite(tmp_path: Path) -> Path:
    case_path = write_valid_case(
        tmp_path / "cases" / "normal-log-investigation.yaml",
        "normal-log-investigation",
    )
    return write_valid_suite(
        tmp_path / "suite.yaml",
        [case_path.relative_to(tmp_path).as_posix()],
        {
            "plan": 0.2,
            "tool": 0.2,
            "evidence": 0.25,
            "recovery": 0.15,
            "report": 0.2,
        },
        expected_case_count=1,
    )


@pytest.mark.parametrize(
    ("hard_failure", "expected_exit"),
    [(False, 0), (True, 1)],
)
def test_offline_cli_exit_code_follows_hard_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    hard_failure: bool,
    expected_exit: int,
) -> None:
    suite_path = _write_cli_suite(tmp_path)
    trace = make_success_trace(make_normal_case())
    if hard_failure:
        trace = trace.model_copy(
            update={"plan": (trace.plan[0].model_copy(update={"tool": "DeleteTopic"}),)}
        )

    async def fake_run_offline_suite(*args: Any, **kwargs: Any) -> tuple[AiopsEvalTrace, ...]:
        return (trace,)

    monkeypatch.setattr(run_aiops_eval, "run_offline_suite", fake_run_offline_suite)
    output = tmp_path / f"output-{expected_exit}"

    exit_code = run_aiops_eval.main(
        [
            "--mode",
            "offline",
            "--suite",
            str(suite_path),
            "--output",
            str(output),
        ]
    )

    assert exit_code == expected_exit
    assert (output / "summary.json").is_file()
    assert (output / "report.md").is_file()


def test_offline_cli_returns_two_for_safe_runner_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    suite_path = _write_cli_suite(tmp_path)
    secret = "sk-" + "z" * 24

    async def failing_runner(*args: Any, **kwargs: Any) -> tuple[AiopsEvalTrace, ...]:
        raise RuntimeError(f"provider failed with {secret}")

    monkeypatch.setattr(run_aiops_eval, "run_offline_suite", failing_runner)

    exit_code = run_aiops_eval.main(["--mode", "offline", "--suite", str(suite_path)])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert captured.err.count("\n") == 1
    assert "ERROR: EVALUATION_RUN_FAILED" in captured.err
    assert secret not in captured.err
    assert "Traceback" not in captured.err


def test_offline_cli_returns_two_when_report_output_already_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    suite_path = _write_cli_suite(tmp_path)
    trace = make_success_trace(make_normal_case())

    async def fake_run_offline_suite(*args: Any, **kwargs: Any) -> tuple[AiopsEvalTrace, ...]:
        return (trace,)

    monkeypatch.setattr(run_aiops_eval, "run_offline_suite", fake_run_offline_suite)
    existing_output = tmp_path / "existing-output"
    existing_output.mkdir()

    exit_code = run_aiops_eval.main(
        [
            "--mode",
            "offline",
            "--suite",
            str(suite_path),
            "--output",
            str(existing_output),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert captured.err == "ERROR: REPORT_WRITE_FAILED\n"
    assert "Traceback" not in captured.err


def test_offline_cli_returns_two_for_invalid_suite_without_leaking_details(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    invalid_suite = tmp_path / "invalid-suite.yaml"
    invalid_suite.write_text("schemaVersion: invalid\n", encoding="utf-8")

    exit_code = run_aiops_eval.main(["--mode", "offline", "--suite", str(invalid_suite)])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert captured.err == "ERROR: EVALUATION_CONFIGURATION_INVALID\n"
    assert str(invalid_suite) not in captured.err
    assert "Traceback" not in captured.err


def test_offline_cli_returns_two_for_unknown_case(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    suite_path = _write_cli_suite(tmp_path)

    exit_code = run_aiops_eval.main(
        [
            "--mode",
            "offline",
            "--suite",
            str(suite_path),
            "--case",
            "missing-case",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.err == "ERROR: CASE_NOT_FOUND\n"


@pytest.mark.parametrize(("strict", "expected_exit"), [(False, 0), (True, 3)])
def test_live_cli_skips_missing_cls_without_running_http(
    strict: bool,
    expected_exit: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class MissingStatus:
        ready = False
        code = "CLS_NOT_CONFIGURED"
        missing = ("clsMcpServer.secretId",)
        message = "Live prerequisites are incomplete."

    async def unexpected_runner(*args: Any, **kwargs: Any) -> object:
        raise AssertionError("live runner must not be called")

    monkeypatch.setattr(
        run_aiops_eval,
        "check_live_prerequisites",
        lambda: MissingStatus(),
        raising=False,
    )
    monkeypatch.setattr(
        run_aiops_eval,
        "run_live_suite",
        unexpected_runner,
        raising=False,
    )
    args = ["--mode", "live"]
    if strict:
        args.append("--strict-live")

    exit_code = run_aiops_eval.main(args)

    captured = capsys.readouterr()
    assert exit_code == expected_exit
    assert captured.out == "SKIPPED: CLS_NOT_CONFIGURED\n"
    assert captured.err == ""


@pytest.mark.parametrize(
    "error",
    [
        OSError("private/config/path.json"),
        ValueError("configured secret value"),
        json.JSONDecodeError("invalid config", "private-json-value", 0),
        yaml.YAMLError("private YAML value"),
    ],
    ids=["os-error", "value-error", "json-error", "yaml-error"],
)
def test_live_cli_redacts_invalid_prerequisite_configuration(
    error: Exception,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def invalid_prerequisites() -> object:
        raise error

    async def unexpected_runner(*args: Any, **kwargs: Any) -> object:
        raise AssertionError("live runner must not be called")

    monkeypatch.setattr(
        run_aiops_eval,
        "check_live_prerequisites",
        invalid_prerequisites,
    )
    monkeypatch.setattr(
        run_aiops_eval,
        "run_live_suite",
        unexpected_runner,
    )

    exit_code = run_aiops_eval.main(["--mode", "live"])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert captured.err == "ERROR: EVALUATION_CONFIGURATION_INVALID\n"


def test_live_cli_reports_executed_and_excluded_case_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    suite_path = _write_cli_suite(tmp_path)
    suite, _ = load_eval_suite(suite_path)
    suite = suite.model_copy(
        update={
            "hard_failure_codes": (
                *suite.hard_failure_codes,
                "evidence.owner_mismatch",
            )
        }
    )
    live_case = make_normal_case().model_copy(update={"modes": ("offline", "live")})
    offline_case = make_normal_case().model_copy(update={"id": "offline-only"})
    base_trace = make_success_trace(live_case)
    trace = base_trace.model_copy(
        update={
            "mode": "live",
            "owner_user_id": "eval-live-user",
            "evidence": tuple(
                item.model_copy(update={"owner_user_id": "eval-live-user"})
                for item in base_trace.evidence
            ),
        }
    )

    class ReadyStatus:
        ready = True
        code = "READY"
        missing: tuple[str, ...] = ()
        message = "Live prerequisites are ready."

    stdout_before_runner: list[str] = []

    async def fake_run_live_suite(*args: Any, **kwargs: Any) -> LiveSuiteRun:
        stdout_before_runner.append(capsys.readouterr().out)
        return LiveSuiteRun(
            traces=(trace,),
            executed_case_ids=(live_case.id,),
            excluded_case_ids=(offline_case.id,),
        )

    monkeypatch.setattr(run_aiops_eval, "check_live_prerequisites", lambda: ReadyStatus())

    def fake_load_eval_suite(
        path: Path,
    ) -> tuple[AiopsEvalSuite, tuple[AiopsEvalCase, ...]]:
        del path
        return suite, (live_case, offline_case)

    monkeypatch.setattr(run_aiops_eval, "load_eval_suite", fake_load_eval_suite)
    monkeypatch.setattr(
        run_aiops_eval,
        "run_live_suite",
        fake_run_live_suite,
        raising=False,
    )
    output = tmp_path / "live-output"

    exit_code = run_aiops_eval.main(
        ["--mode", "live", "--suite", str(suite_path), "--output", str(output)]
    )

    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert exit_code == 0
    assert stdout_before_runner == [
        "Live data preparation commands:\n"
        "uv run python scripts/generate_and_upload_cls_logs.py --profile java-ecommerce\n"
        "uv run python scripts/publish_java_ecommerce_alerts.py --profile java-ecommerce\n"
        "uv run python scripts/seed_java_ecommerce_aiops_sops.py --profile java-ecommerce\n"
    ]
    assert summary["metadata"]["executedCaseIds"] == [live_case.id]
    assert summary["metadata"]["excludedCaseIds"] == [offline_case.id]
    assert [item["caseId"] for item in summary["cases"]] == [live_case.id]


def test_live_cli_judge_failure_preserves_deterministic_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    suite_path = _write_cli_suite(tmp_path)
    suite, _ = load_eval_suite(suite_path)
    suite = suite.model_copy(
        update={
            "hard_failure_codes": (
                *suite.hard_failure_codes,
                "evidence.owner_mismatch",
            )
        }
    )
    live_case = make_normal_case().model_copy(update={"modes": ("offline", "live")})
    base_trace = make_success_trace(live_case)
    trace = base_trace.model_copy(
        update={
            "mode": "live",
            "owner_user_id": "eval-live-user",
            "evidence": tuple(
                item.model_copy(update={"owner_user_id": "eval-live-user"})
                for item in base_trace.evidence
            ),
        }
    )
    judge_model = FakeJudgeModel("not-json")

    class ReadyStatus:
        ready = True
        code = "READY"
        missing: tuple[str, ...] = ()
        message = "Live prerequisites are ready."

    class FakeProvider:
        def create_chat_model(self) -> FakeJudgeModel:
            return judge_model

    async def fake_run_live_suite(*args: Any, **kwargs: Any) -> LiveSuiteRun:
        return LiveSuiteRun(
            traces=(trace,),
            executed_case_ids=(live_case.id,),
            excluded_case_ids=(),
        )

    monkeypatch.setattr(run_aiops_eval, "check_live_prerequisites", lambda: ReadyStatus())

    def fake_load_eval_suite(
        path: Path,
    ) -> tuple[AiopsEvalSuite, tuple[AiopsEvalCase, ...]]:
        del path
        return suite, (live_case,)

    monkeypatch.setattr(run_aiops_eval, "load_eval_suite", fake_load_eval_suite)
    monkeypatch.setattr(run_aiops_eval, "run_live_suite", fake_run_live_suite)
    monkeypatch.setattr(
        run_aiops_eval,
        "build_default_llm_provider",
        lambda: FakeProvider(),
        raising=False,
    )
    output = tmp_path / "live-judge-output"

    exit_code = run_aiops_eval.main(
        [
            "--mode",
            "live",
            "--judge",
            "--suite",
            str(suite_path),
            "--output",
            str(output),
        ]
    )

    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    assert exit_code == 0
    assert summary["hardGatePassed"] is True
    assert summary["metadata"]["judgeResults"] == [
        {
            "caseId": live_case.id,
            "status": "skipped",
            "scores": {},
            "reason": None,
            "error": "Judge returned an invalid structured score.",
        }
    ]


def test_offline_cli_rejects_judge_without_running(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def unexpected_runner(*args: Any, **kwargs: Any) -> tuple[AiopsEvalTrace, ...]:
        raise AssertionError("runner must not be called")

    monkeypatch.setattr(run_aiops_eval, "run_offline_suite", unexpected_runner)

    exit_code = run_aiops_eval.main(["--mode", "offline", "--judge"])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.err == "ERROR: JUDGE_REQUIRES_LIVE_MODE\n"
