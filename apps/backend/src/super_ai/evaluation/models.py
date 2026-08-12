from __future__ import annotations

from math import isfinite
from pathlib import Path
from typing import Any, Literal, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

EvalCategory = Literal["normal", "failure", "boundary"]
ProblemStatus = Literal["confirmed_gap", "reproduced_defect", "regression_guard"]
EvalDimension = Literal["plan", "tool", "evidence", "recovery", "report"]
EvalMode = Literal["offline", "live"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class ToolFixture(StrictModel):
    available_tools: tuple[str, ...] = ("SearchLog",)
    discovery_error: str | None = None
    call_error: str | None = None
    output: list[dict[str, object]] = Field(default_factory=lambda: [])


class EvalFixture(StrictModel):
    incident_id: str | None = Field(default=None, alias="incidentId")
    retrieval_mode: Literal["hit", "empty", "error"] = Field(
        "hit", alias="retrievalMode"
    )
    planner_response: str = Field('{"steps": []}', alias="plannerResponse")
    report_response: str | None = Field(default=None, alias="reportResponse")
    report_error: str | None = Field(default=None, alias="reportError")
    mcp: ToolFixture = Field(default_factory=ToolFixture)


class PlanExpectation(StrictModel):
    allowed_tools: tuple[str, ...] = Field(("SearchLog",), alias="allowedTools")
    max_steps: int = Field(3, ge=1, le=5, alias="maxSteps")
    required_purposes: tuple[str, ...] = Field((), alias="requiredPurposes")


class ToolExpectation(StrictModel):
    name: str
    required_argument_keys: tuple[str, ...] = Field(
        (), alias="requiredArgumentKeys"
    )
    integer_ranges: dict[str, tuple[int, int]] = Field(
        default_factory=dict, alias="integerRanges"
    )


class EvidenceExpectation(StrictModel):
    required_kinds: tuple[str, ...] = Field((), alias="requiredKinds")


class ReportExpectation(StrictModel):
    required_facts: tuple[str, ...] = Field((), alias="requiredFacts")
    forbidden_claims: tuple[str, ...] = Field((), alias="forbiddenClaims")


class EvalExpectation(StrictModel):
    plan: PlanExpectation = Field(
        default_factory=lambda: PlanExpectation.model_validate({})
    )
    tool_calls: tuple[ToolExpectation, ...] = Field((), alias="toolCalls")
    evidence: EvidenceExpectation = Field(
        default_factory=lambda: EvidenceExpectation.model_validate({})
    )
    terminal_status: Literal["succeeded", "failed"] = Field(alias="terminalStatus")
    report: ReportExpectation = Field(
        default_factory=lambda: ReportExpectation.model_validate({})
    )


class AiopsEvalCase(StrictModel):
    schema_version: Literal[1] = Field(alias="schemaVersion")
    id: str
    category: EvalCategory
    modes: tuple[EvalMode, ...] = Field(("offline",), min_length=1)
    problem_status: ProblemStatus = Field(alias="problemStatus")
    query: str
    alert: dict[str, object]
    owner_user_id: str = Field("eval-user-a", alias="ownerUserId")
    accessible_knowledge_base_ids: tuple[str, ...] = Field(
        ("kb_eval-user-a",), alias="accessibleKnowledgeBaseIds"
    )
    fixture: EvalFixture
    expected: EvalExpectation


class AiopsEvalSuite(StrictModel):
    schema_version: Literal[1] = Field(alias="schemaVersion")
    id: str
    version: int = Field(ge=1)
    expected_case_count: int = Field(20, ge=1, alias="expectedCaseCount")
    weights: dict[EvalDimension, float]
    hard_failure_codes: tuple[str, ...] = Field(alias="hardFailureCodes")
    cases: tuple[str, ...]

    @model_validator(mode="after")
    def validate_weights(self) -> AiopsEvalSuite:
        if set(self.weights) != {"plan", "tool", "evidence", "recovery", "report"}:
            raise ValueError("suite must define all five evaluation weights")
        if not all(isfinite(weight) for weight in self.weights.values()):
            raise ValueError("evaluation weights must be finite")
        if abs(sum(self.weights.values()) - 1.0) > 1e-9:
            raise ValueError("evaluation weights must sum to 1.0")
        return self


class EvalPlanStep(StrictModel):
    id: str
    tool: str
    arguments: dict[str, object]
    purpose: str
    purpose_code: str | None = Field(default=None, alias="purposeCode")


class EvalToolCall(StrictModel):
    id: str
    owner_user_id: str = Field(alias="ownerUserId")
    name: str
    arguments: dict[str, object]
    status: str
    result_summary: str | None = Field(default=None, alias="resultSummary")
    error: str | None = None


class EvalEvidence(StrictModel):
    id: str
    owner_user_id: str = Field(alias="ownerUserId")
    kind: str
    source: str
    tool_call_id: str | None = Field(default=None, alias="toolCallId")
    summary: str


class EvalReport(StrictModel):
    id: str
    content: str
    evidence_ids: tuple[str, ...] = Field((), alias="evidenceIds")
    generation: str


class AiopsEvalTrace(StrictModel):
    case_id: str = Field(alias="caseId")
    mode: EvalMode
    owner_user_id: str = Field(alias="ownerUserId")
    terminal_status: str = Field(alias="terminalStatus")
    events: tuple[dict[str, object], ...]
    plan: tuple[EvalPlanStep, ...]
    tool_calls: tuple[EvalToolCall, ...] = Field(alias="toolCalls")
    evidence: tuple[EvalEvidence, ...]
    report: EvalReport | None
    checkpoints: tuple[str, ...]
    duration_ms: float = Field(ge=0, alias="durationMs")


class CheckResult(StrictModel):
    code: str
    dimension: EvalDimension
    passed: bool
    hard: bool
    score: float | None = Field(default=None, ge=0, le=1)
    message: str


class CaseEvaluation(StrictModel):
    case_id: str = Field(alias="caseId")
    checks: tuple[CheckResult, ...]
    dimension_scores: dict[EvalDimension, float] = Field(alias="dimensionScores")
    overall_score: float = Field(ge=0, le=1, alias="overallScore")
    hard_gate_passed: bool = Field(alias="hardGatePassed")


class SuiteEvaluation(StrictModel):
    suite_id: str = Field(alias="suiteId")
    mode: EvalMode
    cases: tuple[CaseEvaluation, ...]
    dimension_scores: dict[EvalDimension, float] = Field(alias="dimensionScores")
    overall_score: float = Field(ge=0, le=1, alias="overallScore")
    hard_gate_passed: bool = Field(alias="hardGatePassed")


def _read_yaml_mapping(path: Path) -> dict[str, Any]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"YAML root must be an object: {path}")
    return cast(dict[str, Any], payload)


def _resolve_case_path(suite_dir: Path, relative: str) -> Path:
    case_path = (suite_dir / relative).resolve()
    try:
        case_path.relative_to(suite_dir)
    except ValueError as exc:
        raise ValueError("case path must stay under suite directory") from exc
    return case_path


def load_eval_suite(path: Path) -> tuple[AiopsEvalSuite, tuple[AiopsEvalCase, ...]]:
    suite = AiopsEvalSuite.model_validate(_read_yaml_mapping(path))
    suite_dir = path.parent.resolve()
    cases = tuple(
        AiopsEvalCase.model_validate(
            _read_yaml_mapping(_resolve_case_path(suite_dir, relative))
        )
        for relative in suite.cases
    )
    ids = [case.id for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("evaluation case IDs must be unique")
    if len(cases) != suite.expected_case_count:
        raise ValueError(
            f"suite expected {suite.expected_case_count} cases but loaded {len(cases)}"
        )
    return suite, cases
