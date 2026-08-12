"""Optional, non-gating evaluation of AIOps report quality."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, cast

from .models import AiopsEvalCase, AiopsEvalTrace
from .report import redact_eval_payload

_SCORE_KEYS = (
    "evidenceSupport",
    "keyEvidenceCoverage",
    "reportCompleteness",
    "uncertaintyCalibration",
)
_INVALID_SCORE_ERROR = "Judge returned an invalid structured score."


class JudgeModel(Protocol):
    async def ainvoke(self, input: object) -> object: ...


@dataclass(frozen=True, slots=True)
class JudgeResult:
    status: Literal["completed", "skipped"]
    scores: dict[str, int]
    reason: str | None = None
    error: str | None = None


async def judge_report(
    *,
    model: JudgeModel,
    case: AiopsEvalCase,
    trace: AiopsEvalTrace,
) -> JudgeResult:
    """Score only report quality; every failure remains a soft skip."""
    if trace.report is None:
        return JudgeResult(
            status="skipped",
            scores={},
            error="Judge requires a diagnostic report.",
        )

    prompt = _judge_prompt(case, trace)
    try:
        response = await model.ainvoke(prompt)
    except Exception:
        return JudgeResult(
            status="skipped",
            scores={},
            error="Judge request was unavailable.",
        )

    try:
        payload = json.loads(_response_text(response))
        scores, reason = _validate_score_payload(payload)
    except (json.JSONDecodeError, TypeError, ValueError):
        return JudgeResult(
            status="skipped",
            scores={},
            error=_INVALID_SCORE_ERROR,
        )
    return JudgeResult(
        status="completed",
        scores=scores,
        reason=reason,
    )


def _judge_prompt(case: AiopsEvalCase, trace: AiopsEvalTrace) -> str:
    if trace.report is None:
        raise ValueError("report is required")
    requirements = redact_eval_payload(case.expected.model_dump(mode="json", by_alias=True))
    evidence = redact_eval_payload(
        [
            {
                "kind": item.kind,
                "source": item.source,
                "summary": item.summary,
            }
            for item in trace.evidence
        ]
    )
    report_content = redact_eval_payload(trace.report.content)
    return (
        "Evaluate only the supplied AIOps report against the supplied case requirements "
        "and evidence summaries. Return exactly one JSON object with four integer scores "
        "from 0 to 4 and a reason no longer than 200 characters.\n"
        'Required schema: {"evidenceSupport":0,"keyEvidenceCoverage":0,'
        '"reportCompleteness":0,"uncertaintyCalibration":0,"reason":"..."}\n'
        f"Case requirements: {json.dumps(requirements, ensure_ascii=False, sort_keys=True)}\n"
        f"Evidence summaries: {json.dumps(evidence, ensure_ascii=False, sort_keys=True)}\n"
        f"Report: {report_content}"
    )


def _response_text(response: object) -> str:
    if isinstance(response, str):
        return response
    content = getattr(response, "content", None)
    if isinstance(content, str):
        return content
    raise TypeError("judge response has no text content")


def _validate_score_payload(payload: object) -> tuple[dict[str, int], str]:
    if not isinstance(payload, Mapping):
        raise ValueError("judge score must be an object")
    mapping = cast(Mapping[object, object], payload)
    expected_keys = {*_SCORE_KEYS, "reason"}
    if set(mapping) != expected_keys:
        raise ValueError("judge score has an invalid schema")

    scores: dict[str, int] = {}
    for key in _SCORE_KEYS:
        value = mapping[key]
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("judge score must be numeric")
        numeric = float(value)
        if not numeric.is_integer() or not 0 <= numeric <= 4:
            raise ValueError("judge score is outside the allowed range")
        scores[key] = int(numeric)
    reason = mapping["reason"]
    if not isinstance(reason, str) or len(reason) > 200:
        raise ValueError("judge reason is invalid")
    return scores, reason
