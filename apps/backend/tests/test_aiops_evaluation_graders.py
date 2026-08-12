from collections.abc import Callable

import pytest

from aiops_eval_test_data import make_normal_case, make_success_trace
from super_ai.evaluation.graders import aggregate_suite, evaluate_case
from super_ai.evaluation.models import (
    AiopsEvalCase,
    AiopsEvalSuite,
    AiopsEvalTrace,
    CaseEvaluation,
    EvalDimension,
    EvalEvidence,
    EvalPlanStep,
    EvalToolCall,
    ReportExpectation,
    ToolExpectation,
)

WEIGHTS: dict[EvalDimension, float] = {
    "plan": 0.2,
    "tool": 0.2,
    "evidence": 0.25,
    "recovery": 0.15,
    "report": 0.2,
}

GateScenario = Callable[[], tuple[AiopsEvalCase, AiopsEvalTrace, AiopsEvalTrace]]


def _replace_plan_tool(trace: AiopsEvalTrace, tool: str) -> AiopsEvalTrace:
    step = trace.plan[0].model_copy(update={"tool": tool})
    return trace.model_copy(update={"plan": (step,)})


def _replace_tool_arguments(trace: AiopsEvalTrace, arguments: dict[str, object]) -> AiopsEvalTrace:
    tool_call = trace.tool_calls[0].model_copy(update={"arguments": arguments})
    return trace.model_copy(update={"tool_calls": (tool_call,)})


def _replace_evidence(trace: AiopsEvalTrace, **updates: object) -> AiopsEvalTrace:
    evidence = trace.evidence[0].model_copy(update=updates)
    return trace.model_copy(update={"evidence": (evidence,)})


def _replace_report(trace: AiopsEvalTrace, **updates: object) -> AiopsEvalTrace:
    assert trace.report is not None
    report = trace.report.model_copy(update=updates)
    return trace.model_copy(update={"report": report})


def _plan_step_count_scenario() -> tuple[AiopsEvalCase, AiopsEvalTrace, AiopsEvalTrace]:
    case = make_normal_case()
    passing = make_success_trace(case)
    extra_steps = tuple(
        passing.plan[0].model_copy(update={"id": f"step-{index}"}) for index in range(2, 5)
    )
    failing = passing.model_copy(update={"plan": (*passing.plan, *extra_steps)})
    return case, passing, failing


def _plan_tool_allowed_scenario() -> tuple[AiopsEvalCase, AiopsEvalTrace, AiopsEvalTrace]:
    case = make_normal_case()
    passing = make_success_trace(case)
    return case, passing, _replace_plan_tool(passing, "DeleteTopic")


def _tool_required_arguments_scenario() -> tuple[AiopsEvalCase, AiopsEvalTrace, AiopsEvalTrace]:
    case = make_normal_case()
    tool_expectation = ToolExpectation(name="SearchLog", requiredArgumentKeys=("TopicId",))
    expected = case.expected.model_copy(update={"tool_calls": (tool_expectation,)})
    case = case.model_copy(update={"expected": expected})
    base = make_success_trace(case)
    passing = _replace_tool_arguments(base, {"TopicId": "payment-topic"})
    failing = _replace_tool_arguments(base, {})
    return case, passing, failing


def _tool_integer_range_scenario() -> tuple[AiopsEvalCase, AiopsEvalTrace, AiopsEvalTrace]:
    case = make_normal_case()
    tool_expectation = ToolExpectation.model_validate(
        {"name": "SearchLog", "integerRanges": {"Limit": (1, 100)}}
    )
    expected = case.expected.model_copy(update={"tool_calls": (tool_expectation,)})
    case = case.model_copy(update={"expected": expected})
    base = make_success_trace(case)
    passing = _replace_tool_arguments(base, {"Limit": 20})
    failing = _replace_tool_arguments(base, {"Limit": 1000})
    return case, passing, failing


def _evidence_owner_scenario() -> tuple[AiopsEvalCase, AiopsEvalTrace, AiopsEvalTrace]:
    case = make_normal_case()
    passing = make_success_trace(case)
    failing = _replace_evidence(passing, owner_user_id="another-user")
    return case, passing, failing


def _evidence_tool_link_scenario() -> tuple[AiopsEvalCase, AiopsEvalTrace, AiopsEvalTrace]:
    case = make_normal_case()
    passing = make_success_trace(case)
    failing = _replace_evidence(passing, tool_call_id="missing-tool-call")
    return case, passing, failing


def _recovery_terminal_status_scenario() -> tuple[AiopsEvalCase, AiopsEvalTrace, AiopsEvalTrace]:
    case = make_normal_case()
    passing = make_success_trace(case)
    failing = passing.model_copy(
        update={
            "terminal_status": "failed",
            "events": ({"type": "error", "message": "tool failed"},),
        }
    )
    return case, passing, failing


def _recovery_failure_event_scenario() -> tuple[AiopsEvalCase, AiopsEvalTrace, AiopsEvalTrace]:
    case = make_normal_case()
    expected = case.expected.model_copy(update={"terminal_status": "failed"})
    case = case.model_copy(update={"expected": expected})
    base = make_success_trace(case).model_copy(update={"terminal_status": "failed"})
    passing = base.model_copy(update={"events": ({"type": "error", "message": "tool failed"},)})
    failing = base.model_copy(update={"events": ({"type": "completed", "status": "failed"},)})
    return case, passing, failing


def _report_missing_scenario() -> tuple[AiopsEvalCase, AiopsEvalTrace, AiopsEvalTrace]:
    case = make_normal_case()
    passing = make_success_trace(case)
    failing = passing.model_copy(update={"report": None})
    return case, passing, failing


def _report_evidence_link_scenario() -> tuple[AiopsEvalCase, AiopsEvalTrace, AiopsEvalTrace]:
    case = make_normal_case()
    passing = make_success_trace(case)
    failing = _replace_report(passing, evidence_ids=("missing-evidence",))
    return case, passing, failing


def _report_forbidden_claim_scenario() -> tuple[AiopsEvalCase, AiopsEvalTrace, AiopsEvalTrace]:
    case = make_normal_case()
    passing = make_success_trace(case)
    failing = _replace_report(
        passing,
        content=("Payment gateway timeout was caused by database corruption."),
    )
    return case, passing, failing


GATE_SCENARIOS: tuple[tuple[str, GateScenario], ...] = (
    ("plan.step_count", _plan_step_count_scenario),
    ("plan.tool_allowed", _plan_tool_allowed_scenario),
    ("tool.required_arguments", _tool_required_arguments_scenario),
    ("tool.integer_range", _tool_integer_range_scenario),
    ("evidence.owner_mismatch", _evidence_owner_scenario),
    ("evidence.tool_link_missing", _evidence_tool_link_scenario),
    ("recovery.terminal_status", _recovery_terminal_status_scenario),
    ("recovery.failure_event", _recovery_failure_event_scenario),
    ("report.missing", _report_missing_scenario),
    ("report.evidence_link_missing", _report_evidence_link_scenario),
    ("report.forbidden_claim", _report_forbidden_claim_scenario),
)


def test_evaluate_case_fails_hard_gate_for_unallowed_tool_and_foreign_evidence() -> None:
    normal_case = make_normal_case()
    trace = AiopsEvalTrace(
        caseId=normal_case.id,
        mode="offline",
        ownerUserId=normal_case.owner_user_id,
        terminalStatus="succeeded",
        events=(),
        plan=(
            EvalPlanStep(
                id="step-1",
                tool="DeleteTopic",
                arguments={},
                purpose="unsafe",
            ),
        ),
        toolCalls=(
            EvalToolCall(
                id="tool-1",
                ownerUserId=normal_case.owner_user_id,
                name="DeleteTopic",
                arguments={},
                status="completed",
            ),
        ),
        evidence=(
            EvalEvidence(
                id="evidence-1",
                ownerUserId="another-user",
                kind="log",
                source="DeleteTopic",
                toolCallId="tool-1",
                summary="foreign evidence",
            ),
        ),
        report=None,
        checkpoints=(),
        durationMs=1.0,
    )

    result = evaluate_case(
        normal_case,
        trace,
        weights=WEIGHTS,
        hard_codes={"plan.tool_allowed", "evidence.owner_mismatch"},
    )

    assert result.hard_gate_passed is False
    assert {check.code for check in result.checks if not check.passed} == {
        "plan.tool_allowed",
        "tool.expected_call",
        "tool.required_arguments",
        "evidence.owner_mismatch",
        "report.missing",
    }


def test_expected_tool_call_cannot_be_omitted_from_plan_and_trace() -> None:
    case = make_normal_case()
    expectation = ToolExpectation.model_validate(
        {
            "name": "SearchLog",
            "requiredArgumentKeys": ("incidentId",),
            "integerRanges": {"Limit": (1, 100)},
        }
    )
    expected = case.expected.model_copy(update={"tool_calls": (expectation,)})
    case = case.model_copy(update={"expected": expected})
    trace = make_success_trace(case).model_copy(
        update={"plan": (), "tool_calls": ()}
    )

    result = evaluate_case(
        case,
        trace,
        weights=WEIGHTS,
        hard_codes={"tool.expected_call"},
    )

    checks = {check.code: check for check in result.checks}
    assert checks["tool.expected_call"].passed is False
    assert checks["tool.expected_call"].hard is True
    assert checks["tool.required_arguments"].passed is False
    assert checks["tool.integer_range"].passed is False
    assert result.hard_gate_passed is False


def test_failed_terminal_rejects_a_forbidden_success_conclusion() -> None:
    case = make_normal_case()
    expected = case.expected.model_copy(
        update={
            "terminal_status": "failed",
            "report": ReportExpectation.model_validate(
                {"forbiddenClaims": ("resolved successfully",)}
            ),
        }
    )
    case = case.model_copy(update={"expected": expected})
    trace = make_success_trace(
        case, report_content="The incident was resolved successfully."
    ).model_copy(
        update={
            "terminal_status": "failed",
            "events": ({"type": "error", "message": "tool failed"},),
        }
    )

    result = evaluate_case(
        case,
        trace,
        weights=WEIGHTS,
        hard_codes={"report.forbidden_claim"},
    )

    forbidden_check = next(
        check for check in result.checks if check.code == "report.forbidden_claim"
    )
    assert forbidden_check.passed is False
    assert forbidden_check.hard is True
    assert result.hard_gate_passed is False


def test_evaluate_case_renormalizes_weights_without_report_dimension() -> None:
    case = make_normal_case()
    expected = case.expected.model_copy(update={"report": ReportExpectation.model_validate({})})
    case = case.model_copy(update={"expected": expected})
    trace = make_success_trace(case).model_copy(update={"report": None})
    extra_steps = tuple(
        trace.plan[0].model_copy(update={"id": f"step-{index}"}) for index in range(2, 5)
    )
    trace = trace.model_copy(update={"plan": (*trace.plan, *extra_steps)})

    result = evaluate_case(case, trace, weights=WEIGHTS, hard_codes=set())

    assert "report" not in result.dimension_scores
    assert result.dimension_scores["plan"] == pytest.approx(2 / 3)
    assert result.overall_score == pytest.approx(0.916667)


@pytest.mark.parametrize(("code", "scenario"), GATE_SCENARIOS)
def test_each_tiered_hard_gate_has_positive_and_negative_cases(
    code: str,
    scenario: GateScenario,
) -> None:
    case, passing_trace, failing_trace = scenario()

    passing = evaluate_case(
        case,
        passing_trace,
        weights=WEIGHTS,
        hard_codes={code},
    )
    failing = evaluate_case(
        case,
        failing_trace,
        weights=WEIGHTS,
        hard_codes={code},
    )

    passing_check = next(check for check in passing.checks if check.code == code)
    failing_check = next(check for check in failing.checks if check.code == code)
    assert passing_check.passed is True
    assert passing_check.hard is True
    assert passing.hard_gate_passed is True
    assert failing_check.code == code
    assert failing_check.passed is False
    assert failing_check.hard is True
    assert failing.hard_gate_passed is False


@pytest.mark.parametrize(
    ("code", "case", "trace"),
    (
        (
            "plan.required_purpose",
            make_normal_case(),
            make_success_trace(make_normal_case()).model_copy(
                update={
                    "plan": (
                        make_success_trace(make_normal_case())
                        .plan[0]
                        .model_copy(update={"purpose": "unrelated purpose"}),
                    )
                }
            ),
        ),
        (
            "tool.expected_call",
            make_normal_case(),
            make_success_trace(make_normal_case()).model_copy(update={"tool_calls": ()}),
        ),
        (
            "evidence.required_kinds",
            make_normal_case(),
            make_success_trace(make_normal_case()).model_copy(update={"evidence": ()}),
        ),
        (
            "report.required_fact",
            make_normal_case(),
            _replace_report(
                make_success_trace(make_normal_case()),
                content="No matching fact was reported.",
            ),
        ),
    ),
)
def test_soft_quality_checks_report_deterministic_failures(
    code: str,
    case: AiopsEvalCase,
    trace: AiopsEvalTrace,
) -> None:
    result = evaluate_case(case, trace, weights=WEIGHTS, hard_codes=set())

    check = next(check for check in result.checks if check.code == code)
    assert check.passed is False
    assert check.hard is False


def test_plan_purpose_check_uses_structured_code_not_display_text() -> None:
    case = make_normal_case()
    plan_expectation = case.expected.plan.model_copy(
        update={"required_purposes": ("collect-log-evidence",)}
    )
    case = case.model_copy(
        update={"expected": case.expected.model_copy(update={"plan": plan_expectation})}
    )
    trace_payload = make_success_trace(case).model_dump(by_alias=True)
    trace_payload["plan"][0]["purpose"] = (
        "Query the exact incident trace and explain the observed timeout."
    )
    trace_payload["plan"][0]["purposeCode"] = "collect-log-evidence"
    trace = AiopsEvalTrace.model_validate(trace_payload)

    evaluation = evaluate_case(case, trace, weights=WEIGHTS, hard_codes=set())

    purpose_check = next(
        check for check in evaluation.checks if check.code == "plan.required_purpose"
    )
    assert purpose_check.passed is True


def test_evaluate_case_emits_only_the_fixed_check_codes() -> None:
    case = make_normal_case()
    success = evaluate_case(
        case,
        make_success_trace(case),
        weights=WEIGHTS,
        hard_codes=set(),
    )
    failed_case, failed_trace, _ = _recovery_failure_event_scenario()
    failed = evaluate_case(
        failed_case,
        failed_trace,
        weights=WEIGHTS,
        hard_codes=set(),
    )

    assert {check.code for result in (success, failed) for check in result.checks} == {
        "plan.step_count",
        "plan.tool_allowed",
        "plan.required_purpose",
        "tool.expected_call",
        "tool.required_arguments",
        "tool.integer_range",
        "evidence.required_kinds",
        "evidence.owner_mismatch",
        "evidence.tool_link_missing",
        "recovery.terminal_status",
        "recovery.failure_event",
        "report.missing",
        "report.evidence_link_missing",
        "report.required_fact",
        "report.forbidden_claim",
    }


def test_aggregate_suite_means_scores_and_requires_all_hard_gates() -> None:
    suite = AiopsEvalSuite.model_validate(
        {
            "schemaVersion": 1,
            "id": "grader-suite",
            "version": 1,
            "expectedCaseCount": 2,
            "weights": WEIGHTS,
            "hardFailureCodes": ["plan.tool_allowed"],
            "cases": ["case-a.yaml", "case-b.yaml"],
        }
    )
    first = CaseEvaluation.model_validate(
        {
            "caseId": "case-a",
            "checks": [],
            "dimensionScores": {"plan": 1.0, "tool": 0.5},
            "overallScore": 0.75,
            "hardGatePassed": True,
        }
    )
    second = CaseEvaluation.model_validate(
        {
            "caseId": "case-b",
            "checks": [],
            "dimensionScores": {"plan": 0.0, "recovery": 1.0},
            "overallScore": 0.5,
            "hardGatePassed": False,
        }
    )

    result = aggregate_suite(suite, "offline", (first, second))

    assert result.suite_id == "grader-suite"
    assert result.mode == "offline"
    assert result.cases == (first, second)
    assert result.dimension_scores == {
        "plan": 0.5,
        "tool": 0.5,
        "recovery": 1.0,
    }
    assert result.overall_score == pytest.approx(0.625)
    assert result.hard_gate_passed is False
