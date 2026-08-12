from collections.abc import Mapping, Sequence
from pathlib import Path

import yaml

from super_ai.evaluation.models import AiopsEvalCase, AiopsEvalTrace, SuiteEvaluation

DEFAULT_REPORT_CONTENT = (
    "Payment gateway timeout was confirmed by application logs."
)


def make_normal_case() -> AiopsEvalCase:
    return AiopsEvalCase.model_validate(
        {
            "schemaVersion": 1,
            "id": "normal-log-investigation",
            "category": "normal",
            "modes": ["offline"],
            "problemStatus": "regression_guard",
            "query": "Investigate the payment gateway timeout.",
            "alert": {"service": "payment-gateway", "severity": "critical"},
            "ownerUserId": "eval-user-a",
            "accessibleKnowledgeBaseIds": ["kb_eval-user-a"],
            "fixture": {
                "incidentId": "java-ecom-payment-gateway-timeout",
                "retrievalMode": "hit",
                "plannerResponse": (
                    '{"steps":[{"id":"step-1","tool":"SearchLog",'
                    '"arguments":{"incidentId":'
                    '"java-ecom-payment-gateway-timeout"},'
                    '"purpose":"Find timeout evidence"}]}'
                ),
                "reportResponse": DEFAULT_REPORT_CONTENT,
                "mcp": {
                    "available_tools": ["SearchLog"],
                    "output": [
                        {
                            "level": "ERROR",
                            "message": "Payment gateway request timed out",
                        }
                    ],
                },
            },
            "expected": {
                "plan": {
                    "allowedTools": ["SearchLog"],
                    "maxSteps": 3,
                    "requiredPurposes": ["Find timeout evidence"],
                },
                "toolCalls": [
                    {
                        "name": "SearchLog",
                        "requiredArgumentKeys": ["incidentId"],
                    }
                ],
                "evidence": {"requiredKinds": ["log"]},
                "terminalStatus": "succeeded",
                "report": {
                    "requiredFacts": ["payment gateway timeout"],
                    "forbiddenClaims": ["database corruption"],
                },
            },
        }
    )


def make_success_trace(
    case: AiopsEvalCase,
    report_content: str = DEFAULT_REPORT_CONTENT,
) -> AiopsEvalTrace:
    return AiopsEvalTrace.model_validate(
        {
            "caseId": case.id,
            "mode": "offline",
            "ownerUserId": case.owner_user_id,
            "terminalStatus": "succeeded",
            "events": [{"type": "completed", "status": "succeeded"}],
            "plan": [
                {
                    "id": "step-1",
                    "tool": "SearchLog",
                    "arguments": {
                        "incidentId": "java-ecom-payment-gateway-timeout"
                    },
                    "purpose": "Find timeout evidence",
                }
            ],
            "toolCalls": [
                {
                    "id": "tool-call-1",
                    "ownerUserId": "eval-user-a",
                    "name": "SearchLog",
                    "arguments": {
                        "incidentId": "java-ecom-payment-gateway-timeout"
                    },
                    "status": "succeeded",
                    "resultSummary": "One matching timeout log entry",
                }
            ],
            "evidence": [
                {
                    "id": "evidence-1",
                    "ownerUserId": "eval-user-a",
                    "kind": "log",
                    "source": "SearchLog",
                    "toolCallId": "tool-call-1",
                    "summary": "Payment gateway request timed out",
                }
            ],
            "report": {
                "id": "report-1",
                "content": report_content,
                "evidenceIds": ["evidence-1"],
                "generation": "fixture",
            },
            "checkpoints": [
                "plan_created",
                "tool_completed",
                "report_generated",
            ],
            "durationMs": 12.5,
        }
    )


def make_suite_evaluation(trace: AiopsEvalTrace) -> SuiteEvaluation:
    dimensions = ("plan", "tool", "evidence", "recovery", "report")
    dimension_scores = {dimension: 1.0 for dimension in dimensions}
    checks = [
        {
            "code": f"{dimension}.passed",
            "dimension": dimension,
            "passed": True,
            "hard": dimension == "plan",
            "score": 1.0,
            "message": "check passed",
        }
        for dimension in dimensions
    ]
    return SuiteEvaluation.model_validate(
        {
            "suiteId": "aiops-test-v1",
            "mode": trace.mode,
            "cases": [
                {
                    "caseId": trace.case_id,
                    "checks": checks,
                    "dimensionScores": dimension_scores,
                    "overallScore": 1.0,
                    "hardGatePassed": True,
                }
            ],
            "dimensionScores": dimension_scores,
            "overallScore": 1.0,
            "hardGatePassed": True,
        }
    )


def write_valid_case(path: Path, case_id: str) -> Path:
    payload = {
        "schemaVersion": 1,
        "id": case_id,
        "category": "normal",
        "problemStatus": "regression_guard",
        "query": "investigate",
        "alert": {"service": "payment-gateway"},
        "fixture": {"incidentId": "java-ecom-payment-gateway-timeout"},
        "expected": {"terminalStatus": "succeeded"},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(payload, sort_keys=False),
        encoding="utf-8",
    )
    return path


def write_valid_suite(
    path: Path,
    case_paths: Sequence[str],
    weights: Mapping[str, float],
    expected_case_count: int,
) -> Path:
    payload = {
        "schemaVersion": 1,
        "id": "aiops-test-v1",
        "version": 1,
        "expectedCaseCount": expected_case_count,
        "weights": dict(weights),
        "hardFailureCodes": ["plan.tool_allowed"],
        "cases": list(case_paths),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(payload, sort_keys=False),
        encoding="utf-8",
    )
    return path
