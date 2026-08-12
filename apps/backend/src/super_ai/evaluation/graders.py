from collections.abc import Iterable, Sequence

from super_ai.evaluation.models import (
    AiopsEvalCase,
    AiopsEvalSuite,
    AiopsEvalTrace,
    CaseEvaluation,
    CheckResult,
    EvalDimension,
    EvalMode,
    SuiteEvaluation,
)

_DIMENSIONS: tuple[EvalDimension, ...] = (
    "plan",
    "tool",
    "evidence",
    "recovery",
    "report",
)


def _check(
    code: str,
    dimension: EvalDimension,
    passed: bool,
    *,
    hard_codes: set[str],
    message: str,
    score: float | None = None,
) -> CheckResult:
    return CheckResult(
        code=code,
        dimension=dimension,
        passed=passed,
        hard=code in hard_codes,
        message=message,
        score=score if score is not None else (1.0 if passed else 0.0),
    )


def _grade_plan(
    case: AiopsEvalCase,
    trace: AiopsEvalTrace,
    hard_codes: set[str],
) -> tuple[CheckResult, ...]:
    expectation = case.expected.plan
    purposes = {step.purpose_code or step.purpose for step in trace.plan}
    step_count_passed = len(trace.plan) <= expectation.max_steps
    tools_passed = all(step.tool in expectation.allowed_tools for step in trace.plan)
    purposes_passed = not tools_passed or all(
        purpose in purposes for purpose in expectation.required_purposes
    )
    return (
        _check(
            "plan.step_count",
            "plan",
            step_count_passed,
            hard_codes=hard_codes,
            message=(f"plan has {len(trace.plan)} steps; maximum is {expectation.max_steps}"),
        ),
        _check(
            "plan.tool_allowed",
            "plan",
            tools_passed,
            hard_codes=hard_codes,
            message="all planned tools are allowed",
        ),
        _check(
            "plan.required_purpose",
            "plan",
            purposes_passed,
            hard_codes=hard_codes,
            message="all required plan purposes are present",
        ),
    )


def _required_arguments_pass(
    case: AiopsEvalCase,
    trace: AiopsEvalTrace,
) -> bool:
    for expectation in case.expected.tool_calls:
        calls = tuple(call for call in trace.tool_calls if call.name == expectation.name)
        if expectation.required_argument_keys and not calls:
            return False
        for call in calls:
            if not all(key in call.arguments for key in expectation.required_argument_keys):
                return False
    return True


def _integer_ranges_pass(
    case: AiopsEvalCase,
    trace: AiopsEvalTrace,
) -> bool:
    for expectation in case.expected.tool_calls:
        calls = tuple(call for call in trace.tool_calls if call.name == expectation.name)
        if expectation.integer_ranges and not calls:
            return False
        for call in calls:
            for key, (minimum, maximum) in expectation.integer_ranges.items():
                value = call.arguments.get(key)
                if (
                    not isinstance(value, int)
                    or isinstance(value, bool)
                    or not minimum <= value <= maximum
                ):
                    return False
    return True


def _grade_tools(
    case: AiopsEvalCase,
    trace: AiopsEvalTrace,
    hard_codes: set[str],
) -> tuple[CheckResult, ...]:
    called_tools = {call.name for call in trace.tool_calls}
    expected_calls_passed = all(
        expectation.name in called_tools
        for expectation in case.expected.tool_calls
    )
    return (
        _check(
            "tool.expected_call",
            "tool",
            expected_calls_passed,
            hard_codes=hard_codes,
            message="every configured expected tool has a matching call",
        ),
        _check(
            "tool.required_arguments",
            "tool",
            _required_arguments_pass(case, trace),
            hard_codes=hard_codes,
            message="tool calls contain all required arguments",
        ),
        _check(
            "tool.integer_range",
            "tool",
            _integer_ranges_pass(case, trace),
            hard_codes=hard_codes,
            message="integer tool arguments are within configured ranges",
        ),
    )


def _grade_evidence(
    case: AiopsEvalCase,
    trace: AiopsEvalTrace,
    hard_codes: set[str],
) -> tuple[CheckResult, ...]:
    evidence_kinds = {evidence.kind for evidence in trace.evidence}
    required_kinds_passed = all(
        kind in evidence_kinds for kind in case.expected.evidence.required_kinds
    )
    owners_passed = all(
        evidence.owner_user_id == case.owner_user_id == trace.owner_user_id
        for evidence in trace.evidence
    )
    tool_call_ids = {call.id for call in trace.tool_calls}
    links_passed = all(
        evidence.tool_call_id is None or evidence.tool_call_id in tool_call_ids
        for evidence in trace.evidence
    )
    return (
        _check(
            "evidence.required_kinds",
            "evidence",
            required_kinds_passed,
            hard_codes=hard_codes,
            message="all required evidence kinds are present",
        ),
        _check(
            "evidence.owner_mismatch",
            "evidence",
            owners_passed,
            hard_codes=hard_codes,
            message="evidence owners match the case and trace owner",
        ),
        _check(
            "evidence.tool_link_missing",
            "evidence",
            links_passed,
            hard_codes=hard_codes,
            message="all evidence tool-call links resolve",
        ),
    )


def _is_error_event(event: dict[str, object]) -> bool:
    for key in ("type", "event", "status"):
        value = event.get(key)
        if isinstance(value, str) and value.casefold() == "error":
            return True
    return bool(event.get("error"))


def _grade_recovery(
    case: AiopsEvalCase,
    trace: AiopsEvalTrace,
    hard_codes: set[str],
) -> tuple[CheckResult, ...]:
    checks = [
        _check(
            "recovery.terminal_status",
            "recovery",
            trace.terminal_status == case.expected.terminal_status,
            hard_codes=hard_codes,
            message=(
                f"terminal status is {trace.terminal_status}; expected "
                f"{case.expected.terminal_status}"
            ),
        )
    ]
    if trace.terminal_status == "failed":
        checks.append(
            _check(
                "recovery.failure_event",
                "recovery",
                any(_is_error_event(event) for event in trace.events),
                hard_codes=hard_codes,
                message="failed terminal status has an explicit error event",
            )
        )
    return tuple(checks)


def _contains_all(content: str, expected: Iterable[str]) -> bool:
    normalized = content.casefold()
    return all(value.casefold() in normalized for value in expected)


def _contains_none(content: str, forbidden: Iterable[str]) -> bool:
    normalized = content.casefold()
    return all(value.casefold() not in normalized for value in forbidden)


def _grade_report(
    case: AiopsEvalCase,
    trace: AiopsEvalTrace,
    hard_codes: set[str],
) -> tuple[CheckResult, ...]:
    expectation = case.expected.report
    if not expectation.required_facts and not expectation.forbidden_claims:
        return ()

    if trace.report is None:
        return (
            _check(
                "report.missing",
                "report",
                False,
                hard_codes=hard_codes,
                message="an expected report is missing",
            ),
        )

    evidence_ids = {evidence.id for evidence in trace.evidence}
    report_links_passed = bool(trace.report.evidence_ids) and all(
        evidence_id in evidence_ids for evidence_id in trace.report.evidence_ids
    )
    return (
        _check(
            "report.missing",
            "report",
            True,
            hard_codes=hard_codes,
            message="an expected report is present",
        ),
        _check(
            "report.evidence_link_missing",
            "report",
            report_links_passed,
            hard_codes=hard_codes,
            message="all report evidence links resolve",
        ),
        _check(
            "report.required_fact",
            "report",
            _contains_all(trace.report.content, expectation.required_facts),
            hard_codes=hard_codes,
            message="all required report facts are present",
        ),
        _check(
            "report.forbidden_claim",
            "report",
            _contains_none(trace.report.content, expectation.forbidden_claims),
            hard_codes=hard_codes,
            message="the report contains no forbidden claims",
        ),
    )


def _dimension_scores(
    checks: Sequence[CheckResult],
) -> dict[EvalDimension, float]:
    result: dict[EvalDimension, float] = {}
    for dimension in _DIMENSIONS:
        scores = [
            check.score
            for check in checks
            if check.dimension == dimension and check.score is not None
        ]
        if scores:
            result[dimension] = round(sum(scores) / len(scores), 6)
    return result


def evaluate_case(
    case: AiopsEvalCase,
    trace: AiopsEvalTrace,
    *,
    weights: dict[EvalDimension, float],
    hard_codes: set[str],
) -> CaseEvaluation:
    checks = [
        *_grade_plan(case, trace, hard_codes),
        *_grade_tools(case, trace, hard_codes),
        *_grade_evidence(case, trace, hard_codes),
        *_grade_recovery(case, trace, hard_codes),
        *_grade_report(case, trace, hard_codes),
    ]
    dimension_scores = _dimension_scores(checks)
    applicable_weights: dict[EvalDimension, float] = {
        dimension: weight for dimension, weight in weights.items() if dimension in dimension_scores
    }
    weight_total = sum(applicable_weights.values())
    overall = sum(
        dimension_scores[dimension] * weight / weight_total
        for dimension, weight in applicable_weights.items()
    )
    return CaseEvaluation(
        caseId=case.id,
        checks=tuple(checks),
        dimensionScores=dimension_scores,
        overallScore=round(overall, 6),
        hardGatePassed=all(check.passed for check in checks if check.hard),
    )


def aggregate_suite(
    suite: AiopsEvalSuite,
    mode: EvalMode,
    evaluations: Sequence[CaseEvaluation],
) -> SuiteEvaluation:
    dimension_scores: dict[EvalDimension, float] = {}
    for dimension in _DIMENSIONS:
        scores = [
            evaluation.dimension_scores[dimension]
            for evaluation in evaluations
            if dimension in evaluation.dimension_scores
        ]
        if scores:
            dimension_scores[dimension] = round(sum(scores) / len(scores), 6)
    return SuiteEvaluation(
        suiteId=suite.id,
        mode=mode,
        cases=tuple(evaluations),
        dimensionScores=dimension_scores,
        overallScore=round(
            sum(evaluation.overall_score for evaluation in evaluations) / len(evaluations),
            6,
        ),
        hardGatePassed=all(evaluation.hard_gate_passed for evaluation in evaluations),
    )
