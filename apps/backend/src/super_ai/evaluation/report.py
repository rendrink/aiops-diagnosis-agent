"""Stable, secret-safe artifacts for AIOps evaluation runs."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from super_ai.observability import redact_payload

from .models import AiopsEvalTrace, CheckResult, EvalDimension, SuiteEvaluation
from .runner import canonical_trace

_DIMENSIONS: tuple[EvalDimension, ...] = (
    "plan",
    "tool",
    "evidence",
    "recovery",
    "report",
)
_PROBLEM_STATUSES: tuple[str, ...] = (
    "confirmed_gap",
    "reproduced_defect",
    "regression_guard",
)
_SECRET_SHAPE_PATTERN = re.compile(
    r"sk-[A-Za-z0-9_-]{8,}|AKID[A-Za-z0-9]{8,}|"
    r"-----BEGIN(?: [A-Z0-9]+)* " + r"PRIVATE KEY-----",
    flags=re.IGNORECASE,
)
_SAFE_CASE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")


@dataclass(frozen=True, slots=True)
class EvalArtifactPaths:
    summary: Path
    markdown: Path
    case_results: Path
    traces: Path


def redact_eval_payload(value: object) -> object:
    """Apply shared sensitive-key rules and evaluation-specific secret-shape rules."""
    return _redact_secret_shapes(redact_payload(value))


def write_eval_artifacts(
    *,
    output_dir: Path,
    suite_result: SuiteEvaluation,
    traces: Sequence[AiopsEvalTrace],
    metadata: Mapping[str, object],
) -> EvalArtifactPaths:
    """Write JSON and Markdown artifacts from one suite evaluation object."""
    evaluation_case_ids = _evaluation_case_ids(suite_result)
    trace_by_case = _trace_by_case(traces)
    if set(trace_by_case) != set(evaluation_case_ids):
        raise ValueError("suite evaluations and traces must contain the same case IDs")

    output_dir.mkdir(parents=True, exist_ok=False)
    case_dir = output_dir / "cases"
    trace_dir = output_dir / "traces"
    case_dir.mkdir()
    trace_dir.mkdir()

    problem_statuses = _problem_statuses(metadata)
    summary_payload = suite_result.model_dump(mode="json", by_alias=True)
    summary_payload["schemaVersion"] = 1
    summary_payload["suiteVersion"] = _suite_version(metadata)
    summary_payload["caseCount"] = len(suite_result.cases)
    summary_payload["problemCounts"] = _problem_counts(
        evaluation_case_ids,
        problem_statuses,
    )
    summary_payload["metadata"] = dict(metadata)
    summary_path = output_dir / "summary.json"
    markdown_path = output_dir / "report.md"
    _write_json(summary_path, summary_payload)
    for evaluation in suite_result.cases:
        case_id = _safe_case_id(evaluation.case_id)
        case_payload = evaluation.model_dump(mode="json", by_alias=True)
        case_payload["problemStatus"] = problem_statuses.get(case_id, "unknown")
        _write_json(case_dir / f"{case_id}.json", case_payload)
        _write_json(trace_dir / f"{case_id}.json", canonical_trace(trace_by_case[case_id]))

    markdown = _render_markdown(
        suite_result=suite_result,
        trace_by_case=trace_by_case,
        problem_statuses=problem_statuses,
    )
    _write_text(markdown_path, cast(str, redact_eval_payload(markdown)))
    return EvalArtifactPaths(
        summary=summary_path,
        markdown=markdown_path,
        case_results=case_dir,
        traces=trace_dir,
    )


def _redact_secret_shapes(value: object) -> object:
    if isinstance(value, dict):
        mapping = cast(dict[str, object], value)
        safe_keys = {key for key in mapping if _redact_secret_string(key) == key}
        redacted: dict[str, object] = {}
        for key, item in mapping.items():
            base_key = _redact_secret_string(key)
            redacted_key = base_key
            suffix = 2
            while redacted_key in redacted or (
                base_key != key and redacted_key in safe_keys
            ):
                redacted_key = f"{base_key}#{suffix}"
                suffix += 1
            redacted[redacted_key] = _redact_secret_shapes(item)
        return redacted
    if isinstance(value, list):
        return [_redact_secret_shapes(item) for item in cast(list[object], value)]
    if isinstance(value, str):
        return _redact_secret_string(value)
    return value


def _redact_secret_string(value: str) -> str:
    return _SECRET_SHAPE_PATTERN.sub("[REDACTED]", value)


def _write_json(path: Path, payload: object) -> None:
    encoded = json.dumps(
        redact_eval_payload(payload),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    _write_text(path, encoded)


def _write_text(path: Path, content: str) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
        handle.write("\n")


def _trace_by_case(traces: Sequence[AiopsEvalTrace]) -> dict[str, AiopsEvalTrace]:
    result: dict[str, AiopsEvalTrace] = {}
    for trace in traces:
        case_id = _safe_case_id(trace.case_id)
        if case_id in result:
            raise ValueError(f"duplicate trace case ID: {case_id}")
        result[case_id] = trace
    return result


def _evaluation_case_ids(suite_result: SuiteEvaluation) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for evaluation in suite_result.cases:
        case_id = _safe_case_id(evaluation.case_id)
        if case_id in seen:
            raise ValueError(f"duplicate suite evaluation case ID: {case_id}")
        seen.add(case_id)
        result.append(case_id)
    return tuple(result)


def _safe_case_id(case_id: str) -> str:
    if _SAFE_CASE_ID_PATTERN.fullmatch(case_id) is None or case_id in {".", ".."}:
        raise ValueError("case ID is not safe for an artifact filename")
    return case_id


def _problem_statuses(metadata: Mapping[str, object]) -> dict[str, str]:
    value = metadata.get("caseProblemStatuses")
    if not isinstance(value, Mapping):
        return {}
    statuses = cast(Mapping[object, object], value)
    return {
        str(case_id): str(status)
        for case_id, status in statuses.items()
        if isinstance(case_id, str) and isinstance(status, str)
    }


def _suite_version(metadata: Mapping[str, object]) -> int | None:
    value = metadata.get("suiteVersion")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    return None


def _problem_counts(
    evaluation_case_ids: Sequence[str],
    problem_statuses: Mapping[str, str],
) -> dict[str, int]:
    counts = {status: 0 for status in _PROBLEM_STATUSES}
    for case_id in evaluation_case_ids:
        status = problem_statuses.get(case_id)
        if status is not None and status in counts:
            counts[status] += 1
    return counts


def _render_markdown(
    *,
    suite_result: SuiteEvaluation,
    trace_by_case: Mapping[str, AiopsEvalTrace],
    problem_statuses: Mapping[str, str],
) -> str:
    lines = [
        "# AIOps Evaluation Report",
        "",
        f"- Suite: `{_one_line(suite_result.suite_id)}`",
        f"- Mode: `{suite_result.mode}`",
        f"- Hard gate: {'PASS' if suite_result.hard_gate_passed else 'FAIL'}",
        f"- Overall score: {suite_result.overall_score:.6f}",
        "",
        "## Dimension scores",
        "",
    ]
    lines.extend(
        f"- {dimension}: {_format_score(suite_result.dimension_scores.get(dimension))}"
        for dimension in _DIMENSIONS
    )
    lines.extend(["", "## Cases", ""])
    for evaluation in suite_result.cases:
        trace = trace_by_case[evaluation.case_id]
        status = problem_statuses.get(evaluation.case_id, "unknown")
        lines.extend(
            [
                f"### `{_one_line(evaluation.case_id)}`",
                "",
                f"- Problem status: `{_one_line(status)}`",
                f"- Terminal status: `{_one_line(trace.terminal_status)}`",
                f"- Hard gate: {'PASS' if evaluation.hard_gate_passed else 'FAIL'}",
                f"- Overall score: {evaluation.overall_score:.6f}",
                "- Dimension scores:",
            ]
        )
        lines.extend(
            f"  - {dimension}: {_format_score(evaluation.dimension_scores.get(dimension))}"
            for dimension in _DIMENSIONS
        )
        lines.append("- Failed checks:")
        failed_checks = tuple(check for check in evaluation.checks if not check.passed)
        if not failed_checks:
            lines.append("  - none")
        else:
            lines.extend(_format_failed_check(check) for check in failed_checks)
        lines.append("")
    return "\n".join(lines).rstrip()


def _format_score(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.6f}"


def _format_failed_check(check: CheckResult) -> str:
    severity = "HARD" if check.hard else "SOFT"
    return (
        f"  - [{severity}] `{_one_line(check.code)}` ({check.dimension}): "
        f"{_one_line(check.message)}"
    )


def _one_line(value: str) -> str:
    return " ".join(value.splitlines())
